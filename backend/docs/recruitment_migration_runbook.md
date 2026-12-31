# Between AI — Recruitment & Proctoring Migration Backup, Recovery & Rollback Runbook

> **Status:** Pre-production reference for Phase 1 migration (`0042_phase1_recruitment_schema_and_templates`).
> **Do NOT run against live Neon DB until explicitly approved.**

## 1. Migration Design Guarantees

- **Strictly additive & backward-compatible:** Every new column added to `sessions`, `session_rounds`, `candidates`, and `applicant_round_attempts` is nullable or has a safe default (`location_mode` defaults to `"required_gps"`; supported modes: `off`, `coarse_ip`, `optional_gps`, `required_gps`).
- **Zero destructive DDL:** No existing columns, tables, or rows are dropped, renamed, or truncated.
- **No `UniqueConstraint` enforced yet:** Deduplication uniqueness on `(session_id, normalized_email)` is deferred until Phase 2 after verifying existing rows have zero duplicates.
- **Zero video BLOBs in PostgreSQL:** `proctoring_recordings` and `proctoring_recording_chunks` store metadata, checksums, and external Cloudflare R2 object keys only.
- **Reversible seed data:** The 8 system `EmailTemplate` rows can be cleanly rolled back.

---

## 2. Pre-Migration Backup (Mandatory Before Any Production Migrate)

1. **Create a Neon Branch / Point-in-Time Restore Snapshot**
   - Open Neon Console → Project → **Branches** → create a backup branch from `main` named `pre-migration-0042-<YYYYMMDD>`.
   - Record the exact LSN/timestamp so PITR recovery is instant.
2. **Export logical dump (`pg_dump`) of affected tables + full DB**
   ```bash
   # Use the direct (non-pooler) Neon connection string stored outside git
   pg_dump "$DATABASE_URL_DIRECT" \
     --format=custom \
     --file="backup_pre_0042_$(date +%Y%m%d_%H%M).dump"
   ```
   - Verify dump integrity: `pg_restore --list backup_pre_0042_*.dump | head -n 40`.
   - Store dump encrypted off-server (never commit `.dump` files to git).

---

## 3. Pre-Migration Verification Checks (Read-Only)

Run against production **before** applying `0042`:

```bash
python manage.py showmigrations api --skip-checks
python manage.py sqlmigrate api 0042_phase1_recruitment_schema_and_templates --skip-checks
```

Check for duplicate candidate emails (informational for Phase 2):
```sql
SELECT session_id, LOWER(TRIM(email)) AS norm_email, COUNT(*)
FROM candidates
WHERE deleted_at IS NULL AND email IS NOT NULL AND TRIM(email) <> ''
GROUP BY session_id, LOWER(TRIM(email))
HAVING COUNT(*) > 1;
```

Confirm all existing `api` migrations `0001`–`0041` show `[X]` before proceeding.

---

## 4. Production Apply Steps (After Approval Only)

1. Keep `EMAIL_PROVIDER=zeptomail` (or rollback `brevo`) unchanged during migration.
2. Apply **Phase 1 migration** during a low-traffic window:
   ```bash
   python manage.py migrate api 0042_phase1_recruitment_schema_and_templates --skip-checks
   ```
3. Immediately verify:
   - `python manage.py showmigrations api --skip-checks` shows `0042` as `[X]`.
   - Smoke-test existing endpoints: `/health`, Job Seeker login & applications, Recruiter sessions, Mock tests, Admin dashboard login, and `/api/v1/admin/recruitment/templates` (returns 8 system templates).
   - Verify `/api/v1/admin/recruitment/storage-status` returns clean JSON (`status: "not_configured"` if R2 keys are not yet set, HTTP 200).

---

## 5. Rollback Strategy

### Option A — Schema & Seed Rollback (Preferred if app bug found quickly)
Revert cleanly back to `0041`:
```bash
python manage.py migrate api 0041_populate_session_salaries --skip-checks
```
- Removes only the new Phase 1 tables and new nullable/defaulted columns.
- Leaves all pre-existing `0001`–`0041` tables and production rows intact.

### Option B — Full Point-in-Time Recovery (Worst-case data incident)
1. Stop Render Web & Celery services (or switch to maintenance).
2. Restore the Neon branch `pre-migration-0042-<YYYYMMDD>` or run PITR to the timestamp recorded in Section 2.
3. Alternatively restore the logical dump into a fresh staging branch and swap `DATABASE_URL` after verification:
   ```bash
   pg_restore --clean --if-exists --no-owner --dbname="$RESTORE_DB_URL" backup_pre_0042_*.dump
   ```
4. Re-deploy the previous git commit (`0d175a4` or prior stable tag) and confirm `/health` + login flows.

---

## 6. Post-Rollback Verification Checklist

- [ ] `python manage.py showmigrations api --skip-checks` matches `0041`.
- [ ] Existing Job Seeker login, job list, and applications load normally.
- [ ] Existing Recruiter sessions, candidate list, and mock tests load normally.
- [ ] Email OTP (`POST /api/v1/auth/verification/send-email-otp`) and password reset function normally.
- [ ] Admin dashboard loads without errors.

---

## 7. Scheduled 30-Day Retention Cleanup (Enable at Production Deploy)

Configure a daily Render Cron Job (or Celery Beat schedule) to execute:
```bash
# Preview counts without modifying rows
python manage.py cleanup_expired_proctoring_data --dry-run --skip-checks

# Execute idempotent cleanup (clears expired coordinates & anonymizes expired consent PII)
python manage.py cleanup_expired_proctoring_data --skip-checks
```
Alternatively, invoke Celery task `cleanup_expired_proctoring_data` on a daily schedule.
The cleanup preserves `ApplicantRoundAttempt` scores, answers, `Candidate`, `Session`, and `AdminAuditLog` records.
*(Do not claim automated deletion is active in production until this schedule is enabled in Render/Celery Beat.)*

---

## 8. Phase 2 Migration Prerequisites (`0043_phase2_candidate_pipeline`)

> **Status:** Local/offline verified only. **Do NOT apply to live Neon DB until explicitly approved.**

- **Depends on:** `0042_phase1_recruitment_schema_and_templates` (must show `[X]` first).
- **Additive only:**
  - Adds nullable/defaulted columns on `candidates`: `assigned_recruiter_id`, `assigned_recruiter_email`, `applied_at`, `version` (default `1`), `updated_at`.
  - Adds `notes` and nullable unique `idempotency_key` on `candidate_stage_events`.
  - Creates append-only table `candidate_notes`.
  - Adds non-unique composite indexes (`idx_cand_sess_stage_del`, `idx_cand_sess_email_del`, `idx_cand_sess_phone_del`, `idx_cand_stage_created`, `idx_stage_evt_cand_created`, `idx_cand_note_type_created`).
- **Deferred DB unique constraint on `(session_id, normalized_email)`:**
  - No production unique constraint is introduced in `0043` because live Neon duplicate rows have not yet been audited.
  - Application-level duplicate detection blocks same-session normalized email duplicates on API create/update.
  - **Remaining concurrency limitation:** Without a partial DB unique index, two simultaneous `POST /candidates` requests for the exact same new email in the same session could theoretically race past the application-level check until a partial unique index (`WHERE deleted_at IS NULL`) is approved after running the duplicate audit query in Section 3.
- **Apply & rollback (after approval):**
  ```bash
  # Apply Phase 1 then Phase 2
  python manage.py migrate api 0042_phase1_recruitment_schema_and_templates --skip-checks
  python manage.py migrate api 0043_phase2_candidate_pipeline --skip-checks

  # Rollback Phase 2 only (preserves 0042 tables)
  python manage.py migrate api 0042_phase1_recruitment_schema_and_templates --skip-checks
  ```
  Backfill optional `normalized_email` / `normalized_phone` / `applied_at` only after inspecting live duplicates and approving a separate backfill script.
