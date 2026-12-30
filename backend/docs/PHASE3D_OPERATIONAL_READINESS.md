# Phase 3D — Operational Readiness Runbook & External Blocker Checklist

> **Scope:** Between AI backend email reliability, proctoring retention scheduling, production configuration audit, and launch-readiness blockers.
> **Security:** This document contains **zero** real secrets, API keys, passwords, OTPs, raw tokens, or private connection URLs. All values shown are placeholders.
> **Status:** Local/offline verified only. Do **NOT** claim production launch readiness until every launch-blocking item in Section 3 is completed and verified in the target environment.

---

## 1. Daily Proctoring Retention Cleanup Scheduling

The retention service (`backend/api/services/proctoring_retention.py`) and management command (`backend/api/management/commands/cleanup_expired_proctoring_data.py`) implement idempotent cleanup for expired proctoring location coordinates and consent metadata.

### Safety & Preservation Guarantees

- **Purged (expired rows only):**
  - `ProctoringRecording`: rows where `deleted_at IS NULL`, `retention_expires_at IS NOT NULL`, and `retention_expires_at <= now` have `initial_lat`, `initial_lng`, `initial_accuracy_m`, `latest_lat`, `latest_lng`, `latest_accuracy_m`, `location_drift_m` cleared to `NULL`, `location_history` set to `[]`, `browser_info` set to `{}`, `recording_status` set to `"deleted"`, `deleted_at` stamped, and `deletion_reason="retention_expired"`.
  - `ProctoringConsent`: rows linked to expired recordings OR older than their disclosed `retention_days` (fallback: `PROCTORING_DEFAULT_RETENTION_DAYS`, default `30`) have `ip_address`, `user_agent`, `accommodation_note`, and `location_purpose` cleared, while `policy_snapshot` is replaced with minimal non-PII compliance markers (`retention_anonymized: true`, `anonymized_at`, `policy_version`, `retention_days`).
- **Preserved (NEVER deleted or mutated):**
  - `ApplicantRoundAttempt` records, including `status`, `mcq_answers`, `mcq_score`, `coding_submissions`, `coding_score`, `interview_score`, `human_interview_score`, and `overall_score`
  - `Candidate`, `Session`, `SessionRound`, `VerificationReview`, `RecruitmentEmailLog`, and prior `AdminAuditLog` entries
  - All unexpired `ProctoringRecording` and `ProctoringConsent` rows
- **Idempotency:** Safe to retry or run multiple times per day. A second execution immediately after a successful run reports `recordings_purged: 0`, `consents_anonymized: 0`, and writes no duplicate `AdminAuditLog` row.
- **Audit Logging:** Writes one `AdminAuditLog` entry (`action="proctoring_retention_cleanup"`) with counts only (no coordinates, IP addresses, or candidate PII) when `dry_run=False` and at least one record is modified.
- **Current Activation Status:** **NOT yet scheduled in production.** Neither `render.yaml` nor a Celery Beat schedule exists in this repository; do not state that automated 30-day deletion is active until one of the options below is enabled.

### Option A — Render Cron Job (Recommended)

1. In Render Dashboard, create a **Cron Job** connected to the same repository and backend root directory (`backend`).
2. Attach the same environment group as the production web service (must include `DATABASE_URL`, `JWT_SECRET`, `GEMINI_API_KEY` or configured LLM key required by `settings.py` startup validation, and `PROCTORING_DEFAULT_RETENTION_DAYS=30`).
3. Set **Build Command:**
   ```bash
   pip install -r requirements.txt
   ```
4. **First manual dry-run (mandatory before enabling destructive runs):**
   ```bash
   python manage.py cleanup_expired_proctoring_data --dry-run
   ```
   Confirm the JSON output reports `dry_run: true` and expected counts (`recordings_purged`, `consents_anonymized`) before proceeding.
5. Set **Schedule (UTC):** `15 2 * * *` (daily at 02:15 UTC / 07:45 IST, low-traffic window).
6. Set **Start Command:**
   ```bash
   python manage.py cleanup_expired_proctoring_data
   ```
   *(If unrelated Django checks block execution during staged rollout, temporarily append `--skip-checks` and track removal of the flag.)*
7. Verify first real run outputs JSON with `dry_run: false`, exits `0`, and a repeat manual run outputs `recordings_purged: 0` and `consents_anonymized: 0`.
8. Configure Render failure notifications (email/Slack) for non-zero cron exit codes.

### Option B — Celery Beat (Alternative when Celery Worker + Redis are running)

> **Architecture note:** `backend/workers/celery_worker.py` defines `celery_app = Celery("vishleshan", ...)` with the registered task name `"cleanup_expired_proctoring_data"`, while `backend/vishleshan_backend/celery.py` defines a separate `Celery("vishleshan")` instance with `autodiscover_tasks()` and **no `beat_schedule`**. Before enabling Celery Beat, point Beat directly at `workers.celery_worker:celery_app` (or unify the two Celery app modules in a follow-up code change).

1. **Dry-run verification via existing task symbol:**
   ```bash
   python -c "from workers.celery_worker import cleanup_expired_proctoring_data; print(cleanup_expired_proctoring_data(dry_run=True))"
   ```
2. Add the daily beat schedule configuration (do not enable until dry-run counts are reviewed):
   ```python
   from celery.schedules import crontab

   celery_app.conf.beat_schedule = {
       "daily-proctoring-retention-cleanup": {
           "task": "cleanup_expired_proctoring_data",
           "schedule": crontab(hour=2, minute=15),
           "kwargs": {"dry_run": False},
       },
   }
   ```
3. Run the Beat process alongside the Celery worker using the same `REDIS_URL`, `DATABASE_URL`, and `timezone="Asia/Kolkata"` (adjust `crontab(hour=..., minute=...)` to match `Asia/Kolkata` local time — e.g., `hour=7, minute=45` for 07:45 IST):
   ```bash
   celery -A workers.celery_worker:celery_app beat --loglevel=info
   ```
4. **Single-scheduler rule:** Run **exactly one** Beat instance (or Render Cron Job, not both) to avoid duplicate concurrent cleanup attempts (even though the task is idempotent and transactional).

### Operational Caveat

- `purge_expired_proctoring_location_data()` currently iterates `ProctoringConsent.objects.all()` inside one transaction. This is safe at early production scale; plan batched keyset pagination before exceeding ~50,000 consent rows.

---

## 2. Read-Only Code & Configuration Audit Findings

### 2.1 `email_service.py` & `zeptomail_backend.py` (Hardened in Phase 3D Agent 6)

- **Hardening applied:**
  - `email_service.send_email_with_metadata`: now logs only masked recipient (`***@domain`), `type(exc).__name__`, and `outcome` — raw exception strings and backend error strings are no longer written to logs. Returned `error` and `provider_request_id` redact both `ZOHO_CPAAS_API_KEY` and `ANYMAIL["BREVO_API_KEY"]`, auth header values, query-string tokens, ASCII control characters, and email local parts.
  - `email_service.send_new_job_notification_to_follower`: fixed SMS failure warning that previously logged raw `err`; now logs `type(err).__name__` only.
  - `email_service._get_trusted_origins`: now checks `parsed.hostname`, `parsed.port`, and rejects `@` in `netloc` inside `try ... except ValueError`, ensuring malformed `FRONTEND_URL` values (`javascript:evil`, `http://[::1`, `https://example.com:badport`, `https://user:pass@evil`, blank) fail safely without crashing.
  - `zeptomail_backend.sanitize_error_text`: now strips ASCII control characters and redacts query-string tokens (`token`, `access_token`, `jwt`, `secret`) in addition to API keys, `Zoho-enczapikey`, `Bearer`, `api_key`, and email local parts.
- **Verified invariants:**
  - Zero invented idempotency header is sent by `ZohoCPaaSEmailBackend` (headers are strictly `Accept`, `Content-Type`, `Authorization`).
  - **Zoho India CPaaS v1.1 (`https://cpaas.zoho.in/v1.1/email`) idempotency header support is UNVERIFIED externally** — do NOT fabricate an idempotency header until verified against official Zoho documentation or Zoho support.
  - Timeout classification: `ConnectTimeout` / `PoolTimeout` / `4xx` / `5xx` -> `outcome="failed"`; `ReadTimeout` / `WriteTimeout` / base `TimeoutException` -> `outcome="unknown"`.
  - `provider_request_id` is extracted from JSON `request_id`, sanitized, and capped at 128 chars.
  - `build_between_email_html` and `_validate_rendered_cta_url` remain unchanged and block non-HTTP(S), multi-entity-encoded unsafe schemes, userinfo, backslashes, protocol-relative URLs, malformed ports/IPv6, quotes, angle brackets, and control chars.
  - **Note for future follow-up:** `httpx.ReadError`, `httpx.WriteError`, and `httpx.RemoteProtocolError` currently fall under `except httpx.RequestError` (`outcome="failed"`). Post-connect transport failures can theoretically occur after Zoho receives the request; consider reviewing separately if Zoho logs show phantom sends on transport errors.

### 2.2 `assessment_result_release_service.py` (Read-Only Audit)

- **Verified Phase 3B / 3C guarantees:**
  - `mark_attempt_evaluated` enforces `EVALUATE_ROLES` and `_has_evaluable_result` (unverified coding submissions and unverified MCQ scores are blocked).
  - `approve_result_release` enforces `RELEASE_ROLES`, requires `confirmed=True`, rejects direct release of `submitted` attempts (`attempt.status == "evaluated"` required), supports idempotency replay, emits neutral post-commit notification, and never auto-sends email or advances pipeline stages.
  - `is_attempt_released_to_candidate` returns `True` only when stored `release_state == "released"`. `get_candidate_released_payload` strips internal AI summaries, recommendations, hiring likelihood, transcripts, and internal notes; numeric scores appear only when `include_score=True` (and coding is verified).
  - `send_approved_result_email` uses a 3-phase claim (`select_for_update`), unlocked HTTP dispatch, and locked persistence. Preserves `release_state="released"` on failure/timeout, flags `email_status="unknown_delivery"` (HTTP 504) on non-connect timeout, requires **both** `confirm_possible_duplicate=True` and non-empty `override_reason` to override `unknown_delivery`, preserves `original_email_idempotency_key`, persists sanitized `provider_request_id`, and refuses to downgrade concurrently reconciled `"sent"` rows (slow-worker guard -> `assessment_result_email_late_outcome_ignored`).
  - `is_email_sending_stale` dynamically reads `RESULT_EMAIL_STALE_MINUTES` (default `10`), surfaces stale `sending` rows in `failed_email_delivery`, and blocks blind retry.
  - `AdminAuditLog` records safe metadata scalars only (no raw tokens, `token_hash`, passwords, full code, OTPs, or GPS coordinates); `RecruitmentEmailLog` stores `redact_tokens_in_text(html_body)` and sanitized `error_summary`.
- **Minor observations (no edits made — owned elsewhere):**
  1. Line 841 reads `getattr(settings, "FRONTEND_URL", "https://between.indevs.in")`, but `settings.py` does not define `FRONTEND_URL` (unlike `email_service.py` which reads `os.getenv("FRONTEND_URL")`). Custom `FRONTEND_URL` env values will not take effect in result-release email CTAs until `settings.FRONTEND_URL` is declared.
  2. `RecruitmentEmailLog.status` stores `"failed"` when `outcome == "unknown"` (recording `metadata["delivery_outcome"] = "unknown"`). Acceptable today because the model choice set does not include `"unknown_delivery"`.
  3. `RESULT_EMAIL_STALE_MINUTES` is not declared in `settings.py` or `.env.example`.
  4. Admins should not paste sensitive tokens/OTPs into free-text `reason` / `override_reason` fields (persisted up to 500 chars in `AdminAuditLog.details["reason"]`).

### 2.3 `proctoring_retention.py` & `cleanup_expired_proctoring_data.py` (Read-Only Audit)

- Confirmed cleanup targets **only** expired `ProctoringRecording` location/browser fields and expired `ProctoringConsent` PII fields.
- Confirmed cleanup **never** deletes or mutates assessment answers, scores, `Candidate`, `ApplicantRoundAttempt`, `Session`, `SessionRound`, or prior `AdminAuditLog` records.
- Confirmed `--dry-run` performs zero writes and zero audit log creation.
- Confirmed repeat runs are idempotent.

### 2.4 `settings.py` Production-Readiness Gaps (Read-Only Audit)

| Setting / Env Var | Current Code Behavior | Production-Readiness Gap |
|---|---|---|
| `ALLOWED_HOSTS` | Hardcoded `["*"]` (line 79) | **Gap:** Permits Host-header spoofing. Should read an explicit comma-separated env list of production hostnames. |
| `CORS_ALLOWED_ORIGINS` / `ALLOWED_ORIGINS` | Uses `ALLOWED_ORIGINS` if non-empty; else falls back to localhost + `https://between.indevs.in` (lines 176–180) | **Gap:** Must explicitly set production origin(s) in Render so localhost origins are excluded. |
| `DEBUG` | `os.getenv("DEBUG", "False").lower() in ("true", "1")` (line 77) | Safe default (`False`). Confirm `DEBUG=false` in Render production. |
| `FRONTEND_URL` | **Not defined in `settings.py`** | **Gap:** Read inconsistently across modules (`email_service.py` defaults `https://between.indevs.in`; `apikey_auth.py` defaults `http://localhost:5173`; `assessment_result_release_service.py` reads `settings.FRONTEND_URL` with fallback). Define once in `settings.py` and validate scheme/origin. |
| `JWT_SECRET` / `SECRET_KEY` | `SECRET_KEY = os.getenv("JWT_SECRET")`; fails closed if missing/blank (lines 54–59) | **Gap:** No minimum entropy/length check (weak or placeholder strings are accepted). `SECRET_KEY` and `JWT_SECRET` share the same secret (no separation). |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | Not read in `settings.py`; consumed in `api/apps.py` (bootstrap skips if unset) and `candidate_pipeline_service.py` | **Gap:** Confirm strong unique credentials in Render or leave unset once DB `AdminUser` accounts are provisioned. |
| `EMAIL_PROVIDER` | Defaults to `"brevo"`; raises `ValueError` for unknown values (lines 220–233) | **Gap:** Render Free blocks outbound SMTP; production must explicitly set `EMAIL_PROVIDER=zeptomail` (or confirmed `brevo` API key). |
| `ZOHO_CPAAS_API_KEY` | Defaults to `""` with **no startup validation** even when `EMAIL_PROVIDER=zeptomail` (line 222) | **Gap:** Missing key fails at send time rather than at boot. Same for `BREVO_API_KEY` (`None`) when `EMAIL_PROVIDER=brevo`. |
| `DATABASE_URL` | Required at boot (line 62); `CONN_MAX_AGE` defaults `0`; `DISABLE_SERVER_SIDE_CURSORS=True`; `sslmode="require"` when `not DEBUG` (lines 130–149) | Good pooling/SSL defaults for PgBouncer; live Neon pooled URL and separate direct URL for `pg_dump`/migrations still require external verification. |
| Django cookie / HTTPS flags | `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_PROXY_SSL_HEADER` are **not set** in `settings.py` | **Gap:** Review alongside `api.middleware.SecurityHeadersMiddleware` and Render TLS termination before launch. |
| `RESULT_EMAIL_STALE_MINUTES` | Read dynamically in `assessment_result_release_service.py`; not declared in `settings.py` | Minor gap: document and configure explicitly if tuning beyond default `10` minutes. |

---

## 3. Nine-Item External Operational Blocker Checklist

> Do not mark any item complete without capturing evidence (timestamps, non-secret status output, or ticket references) outside git.

### Item 1 — Live Neon Duplicate-Candidate Audit
- **Current state:** Unverified against live Neon DB. Migration `0043_phase2_candidate_pipeline` intentionally defers a partial DB unique index on `(session_id, normalized_email)` until live duplicates are audited. Application-level duplicate checks protect sequential API writes, not simultaneous races.
- **Why local verification is insufficient:** Local tests run on isolated empty SQLite `:memory:` databases and cannot reveal historical duplicate rows in production PostgreSQL.
- **Exact manual action:** Run read-only SQL against the production Neon branch (or a fresh cloned branch):
  ```sql
  SELECT session_id, LOWER(TRIM(email)) AS norm_email, COUNT(*) AS dup_count
  FROM candidates
  WHERE deleted_at IS NULL AND email IS NOT NULL AND TRIM(email) <> ''
  GROUP BY session_id, LOWER(TRIM(email))
  HAVING COUNT(*) > 1
  ORDER BY dup_count DESC;
  ```
  If duplicates exist, review and merge/deduplicate with recruiter/product sign-off **before** proposing a follow-up migration for a partial unique index (`WHERE deleted_at IS NULL`).
- **Owner / permission needed:** Database Owner / Backend Lead with read-only Neon SQL Editor access (write access only after approved dedupe plan).
- **Safe verification procedure:** Save query row count (`0` duplicate groups required before adding a unique constraint) without committing candidate emails to git.
- **Launch-blocking:** **YES** (for enforcing DB-level uniqueness & before applying `0043` backfill scripts; informational for additive `0042` + `0043` if dedupe migration remains deferred).

### Item 2 — Neon Pooled Connection URL Verification
- **Current state:** `settings.py` sets `CONN_MAX_AGE=0`, `conn_health_checks=True`, `DISABLE_SERVER_SIDE_CURSORS=True`, and defaults `sslmode="require"` when `DEBUG=False`. Actual live Render `DATABASE_URL` has not been inspected from this environment.
- **Why local verification is insufficient:** Local verification uses SQLite and does not exercise Neon PgBouncer transaction pooling, TLS certificates, or connection saturation under Gunicorn workers.
- **Exact manual action:** Confirm Render's `DATABASE_URL` points to the Neon **pooled** hostname (`-pooler`) with `sslmode=require`, and keep a separate **direct** (non-pooler) URL exclusively for `pg_dump` and DDL migrations (do not put real URLs in git or docs). Confirm `CONN_MAX_AGE=0` (or unset).
- **Owner / permission needed:** Infrastructure / DevOps Lead with Render Environment & Neon Console access.
- **Safe verification procedure:** Without printing the secret URL, verify hostname contains `-pooler`, verify `sslmode` is `require`, and run a read-only check (`SELECT current_setting('ssl')` or `python manage.py check --database default`) on a staging/maintenance shell; confirm zero prepared-statement errors under concurrent requests.
- **Launch-blocking:** **YES**

### Item 3 — Render Production Environment Variables
- **Current state:** Production Render dashboard variables are not visible locally. Key gaps observed in code: `FRONTEND_URL` is not declared in `settings.py`; `ZOHO_CPAAS_API_KEY` has no startup validation when `EMAIL_PROVIDER=zeptomail`. Note: `ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` is now implemented as a default-OFF (`False`) gate in `assessment_invitation_service.py` (reads `settings.ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` then env var).
- **Why local verification is insufficient:** `.env.example` and local test overrides do not reflect actual Render production service or cron environment values.
- **Exact manual action:** In Render Dashboard → Production Web Service (and Worker/Cron services), verify/set:
  - `DEBUG=false`
  - `ADMIN_EMAIL=<PROD_ADMIN_EMAIL>` and `ADMIN_PASSWORD=<STRONG_UNIQUE_PASSWORD>` (or unset after `AdminUser` provisioning if bootstrap login is disabled)
  - `FRONTEND_URL=https://between.indevs.in` (exact production HTTPS origin, no trailing slash, no `javascript:`/userinfo)
  - `ALLOWED_ORIGINS=https://between.indevs.in` (comma-separated exact production origins only; remove localhost)
  - `EMAIL_PROVIDER=zeptomail` (or `brevo` with valid `BREVO_API_KEY` if rolling back)
  - `ZOHO_CPAAS_API_KEY=<ZOHO_AGENT_API_KEY>` (and confirm `MAIL_FROM` sender domain is verified in Zoho)
  - `ALLOW_DEMO_OTP=false`
  - `ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=false` *(keep explicitly `false` in production; default-OFF gate implemented in `assessment_invitation_service.py`.)*
  - `PROCTORING_DEFAULT_RETENTION_DAYS=30`
  - `RESULT_EMAIL_STALE_MINUTES=10` (optional explicit override)
  - Follow-up code hardening needed before tightening `ALLOWED_HOSTS` via env (currently hardcoded `["*"]` in `settings.py`).
- **Owner / permission needed:** Platform / DevOps Admin with Render Dashboard write permission and Zoho Mail Admin access.
- **Safe verification procedure:** Verify variable **presence and non-empty status only** (never print values) in Render UI; confirm `/health` returns `200`, CORS rejects an untrusted `Origin`, and `verification._is_demo_otp_enabled()` evaluates to `False` in production.
- **Launch-blocking:** **YES**

### Item 4 — High-Entropy `JWT_SECRET` Provisioning
- **Current state:** `settings.py` and `api/decorators.py` fail closed if `JWT_SECRET` is missing/empty/whitespace, **but do not enforce length or entropy**, and `SECRET_KEY` currently reuses `JWT_SECRET`.
- **Why local verification is insufficient:** Local tests use dummy test secrets and cannot inspect or validate production secret entropy or check whether a placeholder value is deployed.
- **Exact manual action:** Generate a fresh CSPRNG secret (>= 64 bytes / 256+ bits entropy, e.g. `python -c "import secrets; print(secrets.token_urlsafe(64))"`), store it strictly in Render secret environment variables as `JWT_SECRET`, and schedule rotation communication (rotation invalidates active JWTs, password reset links, and portal launch tokens). Do not commit or paste the generated secret into chat/tickets/git.
- **Owner / permission needed:** Security / DevOps Lead with Render secret environment write permission.
- **Safe verification procedure:** Check `len(os.environ["JWT_SECRET"]) >= 43` via a one-line shell assertion printing only `True`/`False` (never the secret or a prefix); confirm old tokens signed with a previous key are rejected with HTTP `401`.
- **Launch-blocking:** **YES**

### Item 5 — Daily Proctoring Retention Cleanup Scheduling
- **Current state:** Management command `cleanup_expired_proctoring_data` and Celery task `cleanup_expired_proctoring_data` exist and are locally verified, **but no Render Cron Job or Celery Beat schedule is active in this repo**.
- **Why local verification is insufficient:** Privacy disclosures promise 30-day retention; without an active production scheduler, expired GPS coordinates and consent PII remain indefinitely in Neon.
- **Exact manual action:** Provision **either** Render Cron Job (Option A in Section 1) **or** Celery Beat (Option B in Section 1 — after unifying/targeting `workers.celery_worker:celery_app`). Run `--dry-run` first, inspect counts, then enable daily execution at 02:15 UTC (07:45 IST) with failure alerts.
- **Owner / permission needed:** DevOps / Backend Owner with Render Cron Job (or Worker) creation rights.
- **Safe verification procedure:** Check Render Cron execution history shows exit `0`, JSON output has `dry_run: false`, repeat run yields `0`/`0`, and `AdminAuditLog` records `action="proctoring_retention_cleanup"` with counts only while sample completed `ApplicantRoundAttempt` rows retain scores/answers.
- **Launch-blocking:** **YES** (compliance/privacy disclosure requirement before collecting real candidate GPS/consent data).

### Item 6 — Zoho CPaaS v1.1 Idempotency Header Support Verification
- **Current state:** **UNVERIFIED externally.** `backend/api/services/zeptomail_backend.py` intentionally sends **zero** idempotency header. Application-level mitigation relies on `email_claimed_at`, `unknown_delivery` blocking (HTTP 504), `stale_sending` detection, `original_email_idempotency_key` audit tracking, and manual reconciliation via `reconcile-email`.
- **Why local verification is insufficient:** Mocked `httpx.Client` tests cannot confirm what undocumented or regional headers `https://cpaas.zoho.in/v1.1/email` accepts, enforces, or rejects. Fabricating a header risks silent non-deduplication or HTTP `400` failures.
- **Exact manual action:** Consult official Zoho ZeptoMail / CPaaS India v1.1 API documentation or open a Zoho Support ticket asking whether `POST https://cpaas.zoho.in/v1.1/email` supports a server-side idempotency key header, exact header name, retention window, conflict semantics, and replay response format. If supported, approve a tracked code PR with integration tests against a sandbox domain. If unsupported, keep the current manual Zoho log reconciliation runbook as the permanent duplicate-prevention control.
- **Owner / permission needed:** Backend Lead + Zoho CPaaS Account Owner (support portal access).
- **Safe verification procedure:** Record Zoho's official doc URL or support ticket resolution; if a header is later implemented, verify in a non-production Zoho sandbox mail agent that two identical requests with the same key result in exactly one delivered email.
- **Launch-blocking:** **NO** (current `unknown_delivery` + manual reconciliation workflow safely prevents blind duplicate sends; **required** before enabling any automated retry of timed-out emails).

### Item 7 — Secure Isolated Coding Sandbox Provisioning
- **Current state:** `backend/api/services/piston_sandbox.py` disables unsafe local `exec()`/Node subprocess execution and fails closed when unavailable, falling back only to unauthenticated public Piston (`emkc.org`) / Wandbox endpoints. Authoritative coding submissions remain unverified pending dedicated sandbox infrastructure.
- **Why local verification is insufficient:** Public third-party execution endpoints lack tenant isolation, SLA guarantees, authentication, secrets isolation, and deterministic grading reproducibility.
- **Exact manual action:** Provision a self-hosted, network-isolated, resource-capped code execution sandbox (e.g., dedicated Judge0 / gVisor / Firecracker / isolated container pool with zero DB/internal-network egress, strict CPU/memory/PID/wall-clock limits, and authenticated `PISTON_API_KEY` or replacement adapter). Configure private `PISTON_API_URL` / `PISTON_API_KEY` (or new adapter env vars) in Render. Until provisioned, keep coding grading flagged as `pending_verification` / human-reviewed only.
- **Owner / permission needed:** Infrastructure / Security Engineer with cloud container/VM provisioning permissions.
- **Safe verification procedure:** Execute sandbox escape smoke tests (outbound network blocked, filesystem read-only outside scratch dir, fork bomb/infinite loop killed within timeout, zero access to host env vars), confirm rate limiting returns HTTP `429`, and verify grading results are reproducible before enabling `verified=True`.
- **Launch-blocking:** **YES** for automated/verified coding round grading (**NO** if coding rounds are disabled or kept strictly manual/unverified).

### Item 8 — Legacy Plaintext-Token Compatibility Retirement
- **Current state:** `backend/api/services/assessment_invitation_service.py` now gates the temporary legacy `token_hash IS NULL` plaintext fallback behind `ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` (default `False`, rejecting `hashed:` sentinels and comparing with `hmac.compare_digest`). When disabled (default), pre-Phase-3A unexpired links with `token_hash IS NULL` fail closed with HTTP `401` (`invalid_token`) until re-issued. However, the fallback code branch itself still exists until retired.
- **Why local verification is insufficient:** Local SQLite tests have no legacy production `ApplicantRoundAttempt` rows with `token_hash IS NULL`. Only production Neon data shows whether any active unexpired invitations would be impacted by leaving the gate `false`.
- **Exact manual action:**
  1. Run read-only query on production Neon:
     ```sql
     SELECT
       COUNT(*) FILTER (WHERE token_hash IS NULL) AS legacy_null_hash_total,
       COUNT(*) FILTER (WHERE token_hash IS NULL AND token_revoked_at IS NULL AND (token_expires_at IS NULL OR token_expires_at > NOW())) AS legacy_active_unexpired
     FROM applicant_round_attempts;
     ```
  2. Re-issue links (via `generate_test_links(round_id=...)`) or expire/revoke any remaining active `token_hash IS NULL` rows rather than enabling the legacy flag in production.
  3. After confirming zero active legacy rows, remove the temporary compatibility branch entirely and redact legacy plaintext `access_token` values in DB after approval.
- **Owner / permission needed:** Backend Lead + Database Owner (read-only audit first; approved change for cleanup/backfill).
- **Safe verification procedure:** Confirm `legacy_active_unexpired = 0`, confirm `ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=false` (default) rejects `token_hash IS NULL` lookups with `401`, and confirm newly issued invitations always have `token_hash IS NOT NULL` and `access_token LIKE 'hashed:%'`.
- **Launch-blocking:** **NO** for immediate launch with the flag `false` (hashed rows never authenticate via `access_token`, and legacy rows fail closed); **YES** before removing the fallback code permanently or confirming zero disruption to any pre-Phase-3A unexpired links.

### Item 9 — Production Deployment & Smoke Test Plan (+ Migration `0042` / `0043` Backup & Rollback)
- **Current state:** Migrations `0042_phase1_recruitment_schema_and_templates` and `0043_phase2_candidate_pipeline` are verified locally/offline only. Live Neon backup, migration apply, production deploy, and end-to-end smoke tests have **not** been executed.
- **Why local verification is insufficient:** SQLite tests cannot validate PostgreSQL DDL locks, Neon PITR/branch recovery, Render build/start hooks, Gunicorn workers, live Zoho domain verification (SPF/DKIM/DMARC), or production frontend-to-backend CORS/TLS routing.
- **Exact manual action (execute only after explicit launch approval):**
  1. **Pre-migration backup (mandatory):**
     - In Neon Console → Branches, create backup branch `pre-migration-0042-0043-<YYYYMMDD>` from `main` and record the LSN/timestamp.
     - Run logical dump using the **direct** (non-pooler) URL outside git:
       ```bash
       pg_dump "$DATABASE_URL_DIRECT" --format=custom --file="backup_pre_0042_0043_$(date +%Y%m%d_%H%M).dump"
       pg_restore --list backup_pre_0042_0043_*.dump | head -n 40
       ```
     - Encrypt and store the `.dump` file off-server (never commit to git).
  2. **Pre-migration read-only checks:**
     - `python manage.py showmigrations api --skip-checks` (confirm `0001`–`0041` show `[X]`).
     - Run Item 1 duplicate-candidate audit SQL.
     - Inspect `python manage.py sqlmigrate api 0042_phase1_recruitment_schema_and_templates --skip-checks` and `0043_phase2_candidate_pipeline --skip-checks`.
  3. **Apply migrations sequentially during low-traffic window:**
     ```bash
     python manage.py migrate api 0042_phase1_recruitment_schema_and_templates --skip-checks
     python manage.py migrate api 0043_phase2_candidate_pipeline --skip-checks
     ```
     Confirm both show `[X]` in `showmigrations api`.
  4. **Deploy backend & frontend; execute smoke tests (Section 4).**
  5. **Rollback options (if defect detected):**
     - *Schema rollback (Phase 2 only, preserves `0042`):* `python manage.py migrate api 0042_phase1_recruitment_schema_and_templates --skip-checks`
     - *Full Phase 1+2 schema rollback:* `python manage.py migrate api 0041_populate_session_salaries --skip-checks` (removes only additive Phase 1/2 tables and columns).
     - *Data incident / PITR recovery:* Stop Render web/worker/cron services, restore Neon branch `pre-migration-0042-0043-<YYYYMMDD>` (or `pg_restore --clean --if-exists --no-owner` into a fresh branch), swap `DATABASE_URL`, and redeploy the previous known-good commit.
- **Owner / permission needed:** Release Manager + DevOps Admin + Database Owner (Render deploy, Neon branch/PITR, DNS/frontend deploy rights).
- **Safe verification procedure:** See Section 4 Smoke Test Checklist below.
- **Launch-blocking:** **YES**

---

## 4. Production Smoke Test Checklist (Post-Deploy)

- [ ] `GET /health` and `GET /healthz` return HTTP `200`.
- [ ] `showmigrations api --skip-checks` lists `0042` and `0043` as `[X]`.
- [ ] `DEBUG=false`, `ALLOW_DEMO_OTP=false`, and untrusted CORS `Origin` headers are rejected.
- [ ] Job Seeker login, job listing, and applications pages load cleanly.
- [ ] Recruiter login, sessions list, candidate list, and mock tests load cleanly.
- [ ] Admin login works; `GET /api/v1/admin/recruitment/templates` returns all 8 default templates.
- [ ] `GET /api/v1/admin/recruitment/storage-status` returns HTTP `200` (honestly reporting `not_configured` if R2 credentials are unset).
- [ ] One controlled `[TEST]` email via Admin Mail Studio (`POST /api/v1/admin/recruitment/mail/send-test`) delivers over Zoho CPaaS (`EMAIL_PROVIDER=zeptomail`), logs `provider_request_id`, and exposes zero secrets/tokens in server logs.
- [ ] Controlled end-to-end Phase 3B flow on an internal test account: unapproved `submitted` attempt hides score/feedback from candidate -> `mark_evaluated` -> `approve_result_release` reveals only approved fields -> `send-email` delivers once -> repeat returns `409`.
- [ ] `cleanup_expired_proctoring_data --dry-run` succeeds cleanly in Render Cron Job / Beat environment and reports expected counts.
- [ ] Rollback reference commit tag and Neon pre-migration branch LSN are recorded in release notes (no secrets).

---

## 5. Summary Launch-Blocker Matrix

| # | Blocker | Launch-Blocking? | Key Gate |
|---|---|---|---|
| 1 | Live Neon duplicate-candidate audit | **YES** | Run SQL audit before DB uniqueness / backfill |
| 2 | Neon pooled connection URL verification | **YES** | `-pooler` + `sslmode=require` + `CONN_MAX_AGE=0` |
| 3 | Render production env vars | **YES** | Set all prod vars; note `FRONTEND_URL` & `ALLOWED_HOSTS` code gaps |
| 4 | High-entropy `JWT_SECRET` provisioning | **YES** | CSPRNG >= 256-bit secret in Render only |
| 5 | Daily proctoring retention cleanup scheduling | **YES** | Enable Render Cron or unified Celery Beat after `--dry-run` |
| 6 | Zoho CPaaS v1.1 idempotency header verification | **NO** | Unverified externally; manual reconcile workflow active |
| 7 | Secure isolated coding sandbox provisioning | **YES** (auto-grading) / **NO** (manual only) | Dedicated isolated sandbox before `verified=True` |
| 8 | Legacy plaintext-token compatibility retirement | **NO** (flag default `false`) / **YES** (code removal & link-impact check) | Audit `token_hash IS NULL`, keep flag `false`, remove branch |
| 9 | Production deploy, migrations `0042`/`0043` & smoke tests | **YES** | Neon branch + `pg_dump` backup + rollback tested |

---

## Phase 3E Production Environment Variable Additions

The following environment variables are enforced when `DEBUG=false` (fail-closed) or opt-in:

| Variable | Default | Production Requirement | Purpose |
| :--- | :--- | :--- | :--- |
| `ALLOWED_HOSTS` | Dev only: `localhost,127.0.0.1,testserver` | **Required, non-empty, no `*`** (e.g. `apibackup1.between.indevs.in`) | Prevents Host-header injection; startup raises `ValueError` on missing or wildcard values |
| `JWT_SECRET` | None (fails closed) | **Required, >= 32 bytes** | Startup raises `ValueError` when `DEBUG=false` and UTF-8 length < 32 bytes |
| `FRONTEND_URL` | Module default `https://between.indevs.in` | Set explicitly (HTTPS origin) | Trusted origin for email CTAs and reset/launch links |
| `SECURE_SSL_REDIRECT` | `true` (when `DEBUG=false`) | Keep `true` behind HTTPS proxy | Forces HTTP to HTTPS redirect |
| `SECURE_HSTS_SECONDS` | `31536000` (when `DEBUG=false`) | `31536000` (1 year) | HTTP Strict Transport Security header |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | `true` (when `DEBUG=false`) | `true` | Apply HSTS to subdomains |
| `SECURE_HSTS_PRELOAD` | `false` (when `DEBUG=false`) | Optional after preload verification | HSTS preload flag |
| `ENABLE_EXTERNAL_CODE_EXECUTION` | **Disabled (opt-in)** | Keep unset/`false` until dedicated sandbox exists | Only `1`/`true`/`yes`/`on` enables third-party Piston/Wandbox preview execution |
| `ALLOW_DEMO_OTP` | **Disabled (`false`)** | Keep `false` | Never enable demo OTP outside local `DEBUG=true` |
| `ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` | **Disabled (`false`)** | Keep `false` once legacy rows are retired | Gates temporary `token_hash IS NULL` plaintext compatibility |
