# Between AI — `hotfix/security-head` Deployment & Remediation Runbook (Phase 3H)

> **DO NOT EXECUTE** any database query, rotation command, push, or deploy step in this document without explicit written approval.
> All environment variables are listed **by name only** (never commit or paste secret values).

## 1. Environment Variables (Names Only)

### A. Required immediately for `hotfix/security-head`
| Service | Variable Name | Why Required |
| --- | --- | --- |
| Backend / Celery | `DATABASE_URL` | PostgreSQL connection string (Neon); **`settings.py` raises `ValueError` at startup if unset** |
| Backend / Celery | `JWT_SECRET` | Signing key & Django `SECRET_KEY` (`settings.py` sets `SECRET_KEY = os.getenv("JWT_SECRET")` and **raises `ValueError` at startup if unset**; must be random >= 32 bytes) |
| Backend | `GEMINI_API_KEY` or `GEMINI_API_KEYS` or `OPENAI_API_KEY` | **`settings.py` raises `ValueError` at startup unless at least one of these three is set** |
| Backend / Celery | `REDIS_URL` | Shared Redis for rate limiting, **email OTPs & signup email-verification proofs (fail-closed `503` if Redis unavailable)**, JWT blacklist, ban cache, and Celery broker |
| Backend | `RAZORPAY_KEY_ID` | Razorpay order creation |
| Backend | `RAZORPAY_KEY_SECRET` | **Fail-closed (`503`)** on billing verification if unset |
| Backend | `TWOFACTOR_API_KEY` | **Fail-closed (`503`)** on phone OTP if unset |
| Backend | `GOOGLE_OAUTH_CLIENT_ID` | Required for Google ID-token audience (`aud`) validation |
| Backend | `GOOGLE_OAUTH_CLIENT_SECRET` | Google OAuth flows |
| Backend | `GITHUB_CLIENT_ID` | GitHub OAuth code exchange |
| Backend | `GITHUB_CLIENT_SECRET` | GitHub OAuth code exchange |
| Backend | `ALLOWED_ORIGINS` | Explicit CORS origins (must include frontend origin for embed/API calls) |
| Backend | `FRONTEND_URL` | Base URL for email links and redirects |
| Backend / Celery | `EMAIL_PROVIDER` | `"zeptomail"` (Zoho CPaaS) or `"brevo"` (rollback) |
| Backend / Celery | `ZOHO_CPAAS_API_URL` | Zoho CPaaS HTTPS endpoint (`https://cpaas.zoho.in/v1.1/email`) |
| Backend / Celery | `ZOHO_CPAAS_API_KEY` | Zoho CPaaS authentication token |
| Backend / Celery | `ZOHO_CPAAS_TIMEOUT` | Optional HTTP timeout in seconds |
| Backend / Celery | `BREVO_API_KEY` | Brevo rollback email / CRM |
| Backend | `MAIL_FROM` | Verified sender address |
| Backend | `SERVER_EMAIL` | Django server error sender |

### B. Must be strong / non-default **before** hardening standalone fallbacks
| Service | Variable Name | Current Hotfix Status |
| --- | --- | --- |
| Backend / Celery | `JWT_SECRET` | Already required at Django startup (`settings.py`); dev fallback still exists only in standalone `decorators.py` and `auth/utils.py` — must be random >= 32 bytes |
| Backend | `JWT_ALGORITHM` | Typically `HS256` (keep consistent across services) |
| Backend | `ADMIN_EMAIL` | Non-default admin identity (`admin_views.py` fallback still present) |
| Backend | `ADMIN_PASSWORD` | Strong non-default password (`admin_views.py` fallback; `init_admin.py` skips if unset) |
| Backend | `ADMIN_USERNAME` | Optional Django superuser username for `init_admin.py` |
| Backend | `FERNET_SECRET_KEY` | Valid 32-byte urlsafe base64 Fernet key (`api/utils/security.py` has dev fallback; rotating requires re-encrypting `groq_api_keys`) |
| Backend | `DEBUG` | Must be `"false"` in production |

*(Notes: `settings.py` does **not** read a `SECRET_KEY` env var — it derives `SECRET_KEY` from `JWT_SECRET`. Also `settings.py` is unchanged on `hotfix/security-head`, so `ALLOWED_HOSTS` is still `["*"]` and Django `CACHES` defaults to per-process `LocMemCache` — email OTPs/proofs were moved to `redis_client` in Phase 3H, while `phone_otp`/`twofactor_session` still use Django `cache` until a follow-up `settings.py` Redis `CACHES` PR.)*

### C. Optional / Feature-Flag & Storage Variables
- **Code execution:** `ENABLE_EXTERNAL_CODE_EXECUTION` (**unset/invalid = disabled `503`**, coding submissions saved as `pending_verification`), `PISTON_API_URL`, `PISTON_API_KEY`
- **Additional LLM / model overrides:** `GROQ_API_KEY`, `GROQ_API_KEYS`, `GROK_API_KEY`, `GROK_API_KEYS`, `LLM_API_KEYS`, `GEMINI_MODEL`, `GROQ_MODEL`, `GROQ_INTERVIEW_MODEL`
- **Embeddings / HF:** `EMBED_API_KEY`, `ENABLE_LOCAL_EMBEDDINGS`, `HF_TOKEN`, `HF_SPACE_EMBEDDING_URL`, `HF_MODEL_REPO`
- **SMS / WhatsApp / CRM:** `BREVO_MA_KEY`, `BREVO_SMS_ENABLED`, `BREVO_SMS_SENDER`, `BREVO_WHATSAPP_SENDER`
- **Google Drive/Forms/Gmail ingest:** `GOOGLE_CLIENT_SECRETS_FILE`, `GOOGLE_REDIRECT_URI`
- **Storage / DB tuning:** `UPLOAD_DIR`, `PHOTO_DIR`, `DB_SSLMODE`, `CONN_MAX_AGE`

### D. Frontend Build Variables (Vercel / Static Build)
- `VITE_API_URL`
- `VITE_GOOGLE_CLIENT_ID`
- `VITE_GITHUB_CLIENT_ID`

---

## 2. Deploy Order

There are **zero database migrations** between `0d175a4` and `hotfix/security-head`.

1. **Snapshot & Pre-flight:**
   - Record current deployed commit SHA (`0d175a4` or actual Render/Vercel SHA).
   - Take a Neon database backup/branch snapshot before rotating keys or remediating accounts.
   - Verify all Section 1A environment variables are present on Render (names/presence only — never print values).
   - Confirm `REDIS_URL` is healthy and shared between Backend and Celery (required for OTP verification proofs, JWT blacklist, and ban cache).
   - Confirm any existing `embed_tokens` used for resume parsing include `"upload"` in `permissions`.
2. **Backend Web Service (Render):**
   - Deploy the approved `hotfix/security-head` commit.
   - Confirm `/health` returns `200` and no startup errors appear in logs.
3. **Celery Worker Service:**
   - Deploy the exact same commit and restart Celery workers immediately so silent `match_score` auto-rejection (`process_resume_batch`, `match_all_candidates`) stops in background jobs.
4. **Frontend Static Site (Vercel):**
   - Deploy the exact same commit (includes synced `frontend/package-lock.json`, `AuthPage.jsx` + `VerificationModal.jsx` email verification proof, `ApplicantResultsPage.jsx` `attempt_id`, `SupportPortalPage.jsx` email+ticket lookup/reply).
   - Build command: `npm ci && npm run build`.
5. **Post-Deploy Verification:**
   - Run the Phase 3G/3H smoke checklist against staging/production test accounts.
   - Begin read-only forensic review (Section 5) before any revocation.

---

## 3. Go / No-Go Checks

**Go only if ALL pass:**
- [ ] `RAZORPAY_KEY_SECRET`, `TWOFACTOR_API_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, `REDIS_URL`, `DATABASE_URL` verified set.
- [ ] Uninterrupted network-blocked backend test suite green (`compileall` exit 0, `makemigrations --check --dry-run` clean).
- [ ] `npm ci` and `npm run build` exit 0 with zero `package.json` changes.
- [ ] Independent read-only audit has no unresolved Critical/High blockers.
- [ ] Separate explicit approval received for push, PR/merge, and deploy.
- [ ] Note known HEAD limitation: `ApplicantResultsPage.jsx` displays `PENDING` / `—` / `Not graded` for `coding_score=None` submissions, with no code viewer or manual-score input form yet.
- [ ] Note known embed limitation: `validate_embed_token` checks the `fetch` request's `Origin`/`Referer` host (the Between iframe host when embedded via `embed.js`, not the customer's parent page URL).

**No-Go / Abort immediately if:**
- `REDIS_URL` is down (breaks signup email verification proofs, OTPs, logout blacklist, and ban cache).
- `RAZORPAY_KEY_SECRET` or `TWOFACTOR_API_KEY` is missing (will return `503` to real users).
- Health check fails, 5xx rate spikes, or legitimate login/signup fails.

---

## 4. Rollback Plan (Zero Schema Changes)

1. **Backend Web Service:** redeploy `0d175a4a3751fb5377de519420021e05a5757fa2` (previous production commit) on Render.
2. **Celery Worker:** redeploy `0d175a4a3751fb5377de519420021e05a5757fa2` and restart workers.
3. **Frontend:** roll back Vercel deployment to the prior production deployment.
4. **Database:** **no migration rollback required** (`0` schema changes in `hotfix/security-head`).
5. **Important caveat:** rolling back code does **not** undo key revocations or account bans (nor should it — keep compromised keys revoked). If `JWT_SECRET` was rotated, do not revert to a compromised secret.

---

## 5. Read-Only Forensic Queries (DO NOT EXECUTE YET)

Run against a read-only Neon replica/snapshot first, replacing `'<CUTOFF_TIMESTAMP>'` with the deploy timestamp of `hotfix/security-head`. Never print full `secret_key` values in tickets/logs — project only prefixes or IDs.

### A. Suspicious API Keys (Recruiter & Developer)
```sql
-- 1. Recently created or heavily used recruiter API keys (never select full secret_key)
SELECT id, company_id, key_name, LEFT(secret_key, 14) AS secret_prefix,
       LEFT(public_key, 14) AS public_prefix, environment, is_active,
       created_at, last_used_at
FROM api_keys
WHERE created_at < '<CUTOFF_TIMESTAMP>'
  AND (key_name <> 'Default Key' OR last_used_at IS NOT NULL)
ORDER BY created_at DESC
LIMIT 200;

-- 2. Companies with multiple active keys (possible abuse of unauthenticated /auth/generate-key)
SELECT company_id, COUNT(*) AS active_key_count, MIN(created_at) AS first_key, MAX(created_at) AS last_key
FROM api_keys
WHERE is_active = TRUE
GROUP BY company_id
HAVING COUNT(*) > 1
ORDER BY active_key_count DESC;

-- 3. Developer API keys with non-standard environments or suspicious usage
SELECT id, developer_id, key_name, LEFT(secret_key, 14) AS secret_prefix,
       environment, is_active, created_at, last_used_at
FROM developer_api_keys
WHERE environment NOT IN ('test', 'production')
   OR (is_active = TRUE AND created_at < '<CUTOFF_TIMESTAMP>' AND last_used_at IS NOT NULL)
ORDER BY last_used_at DESC NULLS LAST
LIMIT 200;
```

### B. Suspicious Paid Tiers & Mock / Missing Payments
```sql
-- 4. Paid Developer accounts vs billing_subscriptions (includes 'enterprise' review)
SELECT d.id, d.email, d.tier, d.is_verified, d.is_banned, d.created_at,
       s.plan, s.status, s.payment_id, s.created_at AS sub_created_at
FROM developer_accounts d
LEFT JOIN billing_subscriptions s ON s.developer_id = d.id
WHERE d.tier <> 'free'
   OR s.payment_id IS NULL
   OR s.payment_id LIKE 'order_mock_%'
   OR s.plan NOT IN ('free', 'starter', 'business')
ORDER BY d.created_at DESC;

-- 5. Paid Recruiter companies vs company_billing_subscriptions
SELECT c.id, c.email, c.name, c.tier, c.email_verified, c.is_banned, c.created_at,
       s.plan, s.status, s.payment_id, s.created_at AS sub_created_at
FROM companies c
LEFT JOIN company_billing_subscriptions s ON s.company_id = c.id
WHERE c.tier <> 'free'
   OR s.payment_id LIKE 'order_mock_%'
ORDER BY c.created_at DESC;

-- 6. Paid Job Seekers vs seeker_billing_subscriptions
SELECT j.id, j.email, j.tier, j.email_verified, j.is_banned, j.created_at,
       s.plan, s.status, s.payment_id, s.created_at AS sub_created_at
FROM job_seeker_accounts j
LEFT JOIN seeker_billing_subscriptions s ON s.seeker_id = j.id
WHERE j.tier <> 'free'
   OR s.payment_id LIKE 'order_mock_%'
ORDER BY j.created_at DESC;

-- 7. Replayed payment_ids across ANY subscription table
SELECT payment_id, COUNT(*) AS uses
FROM (
    SELECT payment_id FROM billing_subscriptions WHERE payment_id IS NOT NULL
    UNION ALL
    SELECT payment_id FROM company_billing_subscriptions WHERE payment_id IS NOT NULL
    UNION ALL
    SELECT payment_id FROM seeker_billing_subscriptions WHERE payment_id IS NOT NULL
) t
GROUP BY payment_id
HAVING COUNT(*) > 1;
```

### C. Suspicious Pre-Fix Accounts, Cross-Portal Collisions & Embed Tokens
```sql
-- 8. Email collisions across portals (cross_portal_login / dev-to-company shadow risk)
SELECT LOWER(c.email) AS email,
       c.id AS company_id, c.tier AS company_tier, c.email_verified AS company_verified,
       d.id AS dev_id, d.tier AS dev_tier, d.is_verified AS dev_verified,
       j.id AS seeker_id, j.email_verified AS seeker_verified
FROM companies c
LEFT JOIN developer_accounts d ON LOWER(d.email) = LOWER(c.email)
LEFT JOIN job_seeker_accounts j ON LOWER(j.email) = LOWER(c.email)
WHERE d.id IS NOT NULL OR j.id IS NOT NULL
ORDER BY c.created_at DESC;

-- 9. Seeker accounts with suspicious resume_file_path (LFR check)
SELECT id, email, resume_file_path, created_at, updated_at
FROM job_seeker_accounts
WHERE resume_file_path IS NOT NULL
  AND (resume_file_path LIKE '%..%'
       OR resume_file_path LIKE '/etc/%'
       OR resume_file_path LIKE '/proc/%'
       OR resume_file_path LIKE '%:%')
ORDER BY updated_at DESC;

-- 10. Active embed tokens with wildcard or broad domains
SELECT id, developer_id, allowed_domain, permissions, is_active, created_at, expires_at
FROM embed_tokens
WHERE is_active = TRUE
ORDER BY created_at DESC;

-- 11. Coding attempts submitted with pre-fix scores or client-supplied pass flags
SELECT id, candidate_id, round_id, status, coding_score, overall_score, submitted_at
FROM applicant_round_attempts
WHERE coding_score IS NOT NULL
  AND submitted_at < '<CUTOFF_TIMESTAMP>'
ORDER BY submitted_at DESC
LIMIT 200;

-- 12. Admin ban log sanity check
SELECT id, admin_email, target_type, target_id, action, timestamp
FROM admin_ban_logs
ORDER BY timestamp DESC
LIMIT 100;

-- 13. Admin audit log sanity check
SELECT id, admin_email, admin_role, action, target_type, target_id, details, ip_address, timestamp
FROM admin_audit_log
ORDER BY timestamp DESC
LIMIT 100;
```

Cross-check every non-null `payment_id` from queries 4–6 directly in the **Razorpay Dashboard** (captured amount must match the plan price and account email).

---

## 6. Revocation & Rotation Procedures (DO NOT EXECUTE YET)

1. **Suspicious Recruiter / Developer API Keys:**
   - Disable immediately in DB: set `is_active = FALSE` on targeted `api_keys` / `developer_api_keys` rows (or via portal/admin UI).
   - Notify legitimate owners to generate a fresh key after login.
   - Verify old keys are rejected with `401` on `/api/v1/sessions` and `/api/v1/parse`.
2. **Suspicious Embed Tokens:**
   - Set `is_active = FALSE` on `embed_tokens`. Because `hotfix/security-head` checks `EmbedToken.is_active` on every `/api/v1/parse` call, already-issued 1-hour embed JWTs are revoked immediately.
3. **Compromised / Fraudulent Paid Accounts:**
   - Ban via `POST /api/v1/admin/users/ban` with `super_admin` JWT and `action: "ban"` (clears/sets Redis ban cache and records `AdminBanLog`), or downgrade `tier` to `'free'` and cancel the subscription row after verifying in Razorpay Dashboard.
4. **Rotating `JWT_SECRET` (invalidates ALL active user & admin JWTs):**
   - Generate a new random secret (>= 32 bytes) offline and set `JWT_SECRET` on Render.
   - Restart Backend (and Celery if it reads JWTs).
   - All users and admins must sign in again; any pre-rotation leaked JWT stops working immediately.
5. **Rotating `ADMIN_EMAIL` / `ADMIN_PASSWORD`:**
   - Set new strong values on Render and restart Backend.
   - If using Django `/admin/`, change the Django superuser password explicitly (`manage.py changepassword`) — `hotfix/security-head` no longer resets existing superuser passwords on startup/migrate.
6. **Rotating `FERNET_SECRET_KEY`:**
   - **Do NOT overwrite `FERNET_SECRET_KEY` blindly** or stored rows in `groq_api_keys` will fail to decrypt.
   - Decrypt existing active rows with the old key, re-encrypt with the new key inside a single maintenance transaction, then update `FERNET_SECRET_KEY` on Render and restart Backend + Celery.
7. **Rotating External Provider Secrets:**
   - Regenerate `RAZORPAY_KEY_SECRET`, `TWOFACTOR_API_KEY`, `ZOHO_CPAAS_API_KEY`, `BREVO_API_KEY`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GITHUB_CLIENT_SECRET` in their respective dashboards, update Render env vars, and restart Backend + Celery.
8. **Clearing Individual Ban/Token Caches in Redis (when needed):**
   - Ban cache keys: `ban_status:recruiter:<company_id>`, `ban_status:seeker:<seeker_id>`, `ban_status:developer:<developer_id>`.
   - Blacklist keys: `blacklist:<jwt>`.
   - Email verification proof keys: `email_verified_proof:<role>:<email_lower>`.
