# Security Policy — Between

**Between** is a Multi-Agent AI Recruiting and Resume Intelligence Platform that processes sensitive personal data (resumes, contact details, employment history, assessment submissions, and recruiter workspaces). We take security and user privacy seriously and appreciate responsible disclosure from the community.

---

## Supported Versions

The following versions of Between are actively maintained and receive security updates:

| Version | Supported | Notes |
| ------- | --------- | ----- |
| `1.x` | Supported | Current `main` branch — actively patched |
| `< 1.0` | Unsupported | Pre-release / legacy builds |

---

## Scope

In-scope components for security reports:

| Component | Description |
|-----------|-------------|
| **Django REST Backend** | All API endpoints under `/api/v1/` and `/api/developer/` |
| **Authentication** | JWT flows (recruiter, seeker, developer, admin), API Key auth (`X-API-Key`), Google OAuth, GitHub OAuth |
| **Admin Moderation Deck** | Dedicated `/admin/login`, user ban/unban controls, LLM key pool operations, support tickets |
| **Multi-Agent Pipeline** | Resume parsing, ATS evaluation, candidate matching, chatbot, cover letter, and interview agents |
| **Developer Portal APIs** | API key lifecycle, Razorpay billing, quota rate limiting, webhooks, embed tokens |
| **Sandboxed Code Execution** | Piston / Wandbox candidate coding assessment execution pipeline |
| **OTP & Verification** | SMS OTP (`2Factor`) and transactional email (`Brevo`) |
| **LLM Router** | Multi-provider API key rotation and circuit-breaker logic (`RotateLLMClient`) |
| **File Upload Handling** | PDF/DOCX/DOC/TXT/ZIP ingestion and offer letter uploads via Django + Celery |
| **Redis Layer** | Rate limiting, JWT blacklisting, distributed locks, ban status caching |

Out of scope:
- Third-party hosted services themselves (Neon, Vercel, Render, Razorpay, Google Gemini, Groq, 2Factor, Brevo, Piston/Wandbox)
- Social engineering attacks against maintainers
- Volumetric DoS attacks against staging/development hosts

---

## Sensitive Data Handled

- **PII** — Candidate names, emails, phone numbers, LinkedIn/GitHub profiles
- **Resume Contents** — Employment history, education records, projects, uploaded PDFs/DOCX files
- **Developer & Recruiter Credentials** — `vish_live_*`, `vish_test_*`, `vish_pub_*`, and `vish_embed_*` tokens
- **JWT Session Tokens** — Recruiter (`vish_jwt`), seeker (`vish_seeker_token`), developer (`portal_jwt`), and admin (`admin_jwt`) tokens
- **Admin Credentials** — Configured exclusively via environment variables (`ADMIN_EMAIL`, `ADMIN_PASSWORD`)
- **Payment Metadata** — Razorpay order and subscription IDs (no raw card numbers stored)
- **LLM & OAuth Secrets** — Gemini/Groq keys and Google/GitHub OAuth credentials stored in environment variables

---

## Reporting a Vulnerability

If you discover a security vulnerability in Between, **please do not open a public GitHub Issue**. Report it privately via:

### Option 1 — GitHub Private Security Advisory (Preferred)
Use GitHub's [Private Vulnerability Reporting](https://github.com/DakshBhavsar007/Between/security/advisories/new) to send a confidential report directly to the maintainers.

### Option 2 — Direct Maintainer Contact
Send a detailed report with:
```text
Subject: [SECURITY] Between — <brief description>

- Component affected (e.g., "Admin login endpoint", "API Key auth", "Route guard")
- Steps to reproduce the vulnerability
- Potential impact (PII exposure, privilege escalation, IDOR, etc.)
- Proof of concept (minimal curl / repro steps)
- Suggested fix (optional)
```

---

## Coordinated Disclosure Timeline

| Timeline | Action |
|----------|--------|
| **Within 48 hours** | Acknowledgement of your report |
| **Within 7 days** | Initial triage and confirmation |
| **Within 30 days** | Patch released for confirmed issues (critical issues prioritized) |
| **After patch release** | Coordinated public disclosure |

---

## Vulnerability Severity Classification

| Severity | Examples |
|----------|---------|
| **Critical** | Unauthenticated access to candidate PII, API key leakage, RCE via uploads/code runner, admin credential exposure |
| **High** | Broken authentication, cross-tenant IDOR on sessions/candidates, JWT forgery, ban bypass |
| **Medium** | Rate limit bypass, unintended search indexing of private profiles, SSRF in webhooks, stale cache windows |
| **Low** | Minor header improvements, verbose non-sensitive messages |

---

## Security Best Practices for Self-Hosting

1. **Environment & Secrets:**
   - Never commit `backend/.env` or `frontend/.env.local`. Use `backend/.env.example` and `frontend/.env.local.example`.
   - Wrap values containing `#` in double quotes in `.env` files.
   - Set a strong random `SECRET_KEY` and `JWT_SECRET` in production and run with `DEBUG=false`.
2. **Database & Redis:**
   - Restrict PostgreSQL and Redis access to private/TLS-authenticated connections.
   - Ensure Redis connection errors fail closed rather than bypassing auth or ban checks.
3. **File Uploads & Assessments:**
   - Validate uploaded extensions and sizes (`<= 10MB`), and keep `uploads/` isolated from unauthenticated directory listing.
   - Execute untrusted coding submissions exclusively inside remote sandboxes (`piston_sandbox.py`).

---

## Implemented Security & Privacy Controls

| Feature | Implementation |
|---------|----------------|
| **IDOR Protection** | Company/seeker/developer ownership verified across candidate views, sessions, drafts, and API keys |
| **Frontend Route Protection** | `ProtectedRoute.jsx` (recruiter dashboards) and `SeekerProtectedRoute.jsx` (seeker dashboards/builder editor/applications) enforce token checks before rendering |
| **Search Privacy (`noindex` + `X-Robots-Tag`)** | `vercel.json` HTTP `X-Robots-Tag: noindex, nofollow` and `RouteSEO.jsx` `<meta name="robots" content="noindex, nofollow">` protect auth routes, dashboards, admin views, tests, and user/developer profiles |
| **JWT Blacklisting** | Redis token blacklist revokes tokens on logout |
| **Redis Ban Cache & Atomic Clear** | Ban status cached with DB fallback and invalidated via `transaction.on_commit()` |
| **Rate Limiting** | IP + email combined rate limiting on sensitive endpoints (`admin_login`, support tickets) and monthly quota throttling on API keys |
| **Admin Moderation & Auditing** | 20-minute admin JWT expiry, self-ban prevention against `ADMIN_EMAIL`, and persistent `AdminBanLog` / `AdminAuditLog` records |
| **HTML & PDF Escaping** | Email templates escaped with `django.utils.html.escape` and ReportLab PDF text inputs sanitized against XML parser injection |
| **LLM Key Rotation** | `RotateLLMClient` balances load and handles failures across Gemini keys + Groq/Ollama fallback |
| **Production Error Sanitization** | Production JSON responses mask tracebacks and internal connection strings |

---

*Built as a Sem-IV Project at DAIICT — Between Multi-Agent Recruitment Intelligence Platform*
