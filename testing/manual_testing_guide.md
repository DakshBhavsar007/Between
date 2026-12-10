# Between Platform — Comprehensive Manual QA Verification Guide

This guide provides a step-by-step checklist to verify every feature of the **Between** platform (`http://localhost:5173` locally or `https://between.indevs.in` in production).

---

## SECTION 1: Environment & Infra Sanity

### **Step 1: Backend API Health Check**
* **Tool:** Browser, `curl`, or Postman
* **URL / Endpoint:** `GET http://127.0.0.1:8000/health` or `GET http://127.0.0.1:8000/api/v1/health`
* **Steps:**
  1. Ensure the Django server is running (`python manage.py runserver 8000`).
  2. Request `/health` or `/api/v1/health`.
* **Expected Result:** HTTP `200 OK` returning JSON: `{"status": "healthy", "service": "Between AI Engine API", "timestamp": "..."}`.
* **Common Failure Signs:** `ERR_CONNECTION_REFUSED` (server not running), HTTP `500` (ORM or config error).

---

### **Step 2: Frontend Web App Load**
* **Tool:** Browser (Chrome / Edge / Firefox)
* **URL:** `http://localhost:5173`
* **Expected Result:** Landing page renders cleanly with hero section, logo cloud, features showcase, and footer. **DevTools Console shows 0 unhandled React/JS errors**.

---

### **Step 3: Database & Redis Connectivity**
* **Tool:** Terminal inside `backend/`
* **Steps:**
  1. Test PostgreSQL: `python manage.py shell -c "from django.db import connection; cursor = connection.cursor(); cursor.execute('SELECT 1'); print('DB OK:', cursor.fetchone())"`
  2. Test Redis: `python manage.py shell -c "from api.decorators import redis_client; print('Redis PING:', redis_client.ping())"`
* **Expected Result:** `DB OK: (1,)` and `Redis PING: True`.

---

## SECTION 2: Authentication (All Roles & Methods)

### **Step 4: Recruiter Registration & Email Login**
* **URL:** `http://localhost:5173/register` & `http://localhost:5173/login`
* **Test Data:** Company `TechCorp Solutions`, Email `recruiter_test@techcorp.com`, Password `TestPassword123!`
* **Expected Result:** Redirects to `/dashboard`. `localStorage.getItem('vish_jwt')` contains a valid JWT.

### **Step 5: Recruiter Google & GitHub OAuth Login**
* **URL:** `http://localhost:5173/login`
* **Expected Result:** OAuth flow returns to `/auth/google/callback` or `/auth/github/callback` and signs into `/dashboard`.

### **Step 6: Job Seeker Registration & Login**
* **URL:** `http://localhost:5173/jobs/register` & `http://localhost:5173/jobs/login`
* **Test Data:** Full Name `Alice Candidate`, Email `alice_seeker@example.com`, Password `SeekerPass123!`
* **Expected Result:** Signs into the Job Seeker portal (`/jobs/dashboard` or `/jobs`). `localStorage.getItem('vish_seeker_token')` contains the seeker JWT.

### **Step 7: Job Seeker Social Login**
* **URL:** `http://localhost:5173/jobs/login`
* **Expected Result:** Google or GitHub OAuth completes authentication and updates `vish_seeker_token`.

### **Step 8: Developer Portal Login (Email / Google / GitHub)**
* **URL:** `http://localhost:5173/developer/login`
* **Expected Result:** Redirects to `/developer/portal/dashboard` with `portal_jwt` populated in `localStorage`.

### **Step 9: Superadmin Login**
* **URL:** `http://localhost:5173/admin/login`
* **Expected Result:** Valid `ADMIN_EMAIL` / `ADMIN_PASSWORD` redirects to `/admin/dashboard` with short-lived (20 min) `admin_jwt`.

### **Step 10: Phone & Email OTP Verification Flow**
* **Endpoints:**
  * `POST http://127.0.0.1:8000/api/v1/auth/verification/send-email-otp` & `verify-email-otp`
  * `POST http://127.0.0.1:8000/api/v1/auth/verification/send-phone-otp` & `verify-phone-otp`
* **Expected Result:** Valid OTP returns `{"success": true, ...}` via Brevo / 2Factor verification handlers.

### **Step 11: Unauthenticated Route Guards**
* **Steps:** Clear tokens (`localStorage.clear()`), visit `/dashboard` and `/jobs/dashboard`.
* **Expected Result:** `ProtectedRoute` redirects `/dashboard` to `/login`; `SeekerProtectedRoute` redirects `/jobs/dashboard` to `/jobs/login?redirect=%2Fjobs%2Fdashboard`.

---

## SECTION 3: Recruiter Dashboard (`/dashboard/*`)

### **Step 12: Create a Hiring Session**
* **URL:** `http://localhost:5173/dashboard/sessions/new`
* **Steps:** Enter job title, optionally click **Generate with AI** to generate a JD (`POST /api/v1/sessions/generate-jd`), configure skill weights & rounds (MCQ / Coding / Interview), and submit.
* **Expected Result:** Redirects to `/dashboard/sessions/:id`.

### **Step 13: Single Resume Upload & Parsing**
* **URL:** `http://localhost:5173/dashboard/sessions/:id` (**Upload Resumes**)
* **Expected Result:** Candidate PDF/DOCX parses cleanly (`<= 10MB`), appears under **Candidates**, and displays computed AI match score.

### **Step 14: Bulk ZIP Resume Archive Ingestion**
* **URL:** `http://localhost:5173/dashboard/sessions/:id`
* **Expected Result:** Celery task `process_resume_batch` processes resumes asynchronously and populates candidate cards.

### **Step 15: Google Drive, Gmail & Google Forms Sync**
* **URL:** `http://localhost:5173/dashboard/sessions/:id`
* **Expected Result:** OAuth consent connects Drive/Gmail/Forms and imports attached PDF/DOCX resumes (`sync_gmail_resumes`, `sync_gdrive_resumes`, `sync_google_form_resumes`). See [`google_integrations_testing.md`](./google_integrations_testing.md).

### **Step 16: Candidate Pipeline, Skills Clusters & Offer Upload**
* **URL:** `http://localhost:5173/dashboard/sessions/:id`
* **Expected Result:** Match score breakdowns, Hiring Funnel analytics, K-Means **Clusters** tab, and offer letter upload (`<= 10MB` PDF) all operate cleanly.

### **Step 17: Smart Analyzer & AI Recruiter Chat**
* **URL:** `http://localhost:5173/dashboard/smart-analyzer` & `/dashboard/ai-recruiter`
* **Expected Result:** Candidate comparisons and natural language candidate search (`POST /api/v1/sessions/:session_id/chat`) return structured responses.

### **Step 18: Recruiter Settings & Razorpay Billing Upgrade**
* **URL:** `http://localhost:5173/dashboard/settings`
* **Expected Result:** Displays `Starter Plan` (`free`), `Business Plan` (₹1,499), and `Enterprise Plan` (₹3,999), Razorpay modal test verification, and company logo upload (`<= 5MB`).

---

## SECTION 4: Candidate Assessment Engine (`/test/*`)

### **Step 19: Candidate Test Entry with Access Token**
* **URL:** `http://localhost:5173/test/entry?token=<token>`
* **Expected Result:** Validates token via `POST /api/v1/test/validate-token` and routes into assigned rounds.

### **Step 20: MCQ Technical Test Round**
* **URL:** `http://localhost:5173/test/mcq?token=<token>`
* **Expected Result:** Shuffles options, records selections, and submits answers to `/api/v1/test/submit-mcq`.

### **Step 21: Sandboxed Coding Round (Python / JavaScript)**
* **URL:** `http://localhost:5173/test/coding?token=<token>`
* **Steps:** Select Python or JavaScript, enter solution for `two_sum`, click **Run Code** (`/api/v1/test/run-code`), then **Submit** (`/api/v1/test/submit-coding`).
* **Expected Result:** Piston / Wandbox sandbox returns test-case results cleanly.

### **Step 22: AI Interview Round & Session Results**
* **URL:** `http://localhost:5173/test/interview?token=<token>` and `/dashboard/sessions/:id/results`
* **Expected Result:** Candidate answers voice/text questions and finalizes assessment; scores appear in recruiter results view.

---

## SECTION 5: Job Seeker Portal (`/jobs/*` & `/resume-builder`)

### **Step 23: Public Discovery Pages (`/jobs`, `/jobs/search`, `/jobs/companies`, `/jobs/trends`)**
* **Expected Result:** All pages load publicly without login, paginate real jobs (`GET /api/v1/public/jobs`), render company logos via Hunter.io fallback, and plot salary/skill market trends (`GET /api/v1/public/market-trends`).

### **Step 24: Job Detail Skills Gap Analysis & AI Cover Letter**
* **URL:** `/jobs/:jobId` and `/jobs/apply/:jobId` (while signed in)
* **Expected Result:** Job detail shows matched vs. missing skills; apply step generates tailored cover letters via **Write with AI**.

### **Step 25: Public AI Resume Builder Landing, Editor & ReportLab PDF Export**
* **URL:** `http://localhost:5173/resume-builder`
* **Steps:**
  1. Open `/resume-builder` logged out — confirm full landing page & 7 templates display with NO redirect to `/jobs/login`.
  2. Click **Build from scratch** or **Scan current profile resume** while logged out — confirm clean prompt/redirect to `/jobs/login?redirect=/resume-builder`.
  3. Sign in, open `/resume-builder/edit/:resumeId`, run ATS check, test version history, and export PDF.
* **Expected Result:** Downloaded PDF is multi-page, clean, and has selectable text.

### **Step 26: Bookmarks, Practice Mock Interview & Seeker Billing**
* **URL:** `/jobs/search`, `/jobs/mock-interview`, `/jobs/billing`, `/jobs/applications`
* **Expected Result:** Private routes require valid `vish_seeker_token`, saved jobs toggle cleanly, mock interviews score responses, and Seeker Pro upgrades sync Zustand tier state.

---

## SECTION 6: Developer Portal (`/developer/portal/*`)

### **Step 27: Generate API Keys (`vish_live_*` / `vish_test_*`)**
* **URL:** `/developer/portal/keys`
* **Expected Result:** Generates environment-scoped API keys (`vish_test_...` for test, `vish_live_...` for production) plus `vish_pub_...` public identifiers.

### **Step 28: API Call via `X-API-Key` & Usage Telemetry**
* **Endpoint:** `POST http://127.0.0.1:8000/api/v1/parse` (multipart `file=@resume.pdf`) or `POST http://127.0.0.1:8000/api/v1/match` with header `X-API-Key: vish_test_...` (or `vish_live_...`)
* **Expected Result:** Returns HTTP `200 OK` JSON response (with test watermark when using `vish_test_*`), and increments metrics on `/developer/portal/usage`.

### **Step 29: Webhook Endpoint Registration & Test Delivery**
* **URL:** `/developer/portal/webhooks`
* **Steps:**
  1. Copy a temporary URL from `https://webhook.site`.
  2. Create a webhook selecting events (e.g., `candidate.parsed`, `match.completed`, `session.created`).
  3. Click **Test Delivery** and open **View Logs**.
* **Expected Result:** Target receives HTTP POST JSON payload `{"event": "test", "timestamp": "...", "data": {"message": "This is a test webhook delivery from Between", "webhook_id": "..."}}`, and `WebhookDeliveryLog` records HTTP `200`.

### **Step 30: Embed Widget Token (`vish_embed_*`) & `embed.js` SDK**
* **URL:** `/developer/portal/embed` (and `testing/embed.html`)
* **Steps:**
  1. Generate an embed token (`vish_embed_...`) scoped to `localhost` or `*`.
  2. Mount `<script src="https://api.between.indevs.in/embed.js"></script>` with `Between.init({ token, container: "#between-panel" })`.
  3. Confirm `GET /api/v1/developer/embed/validate?token=...` returns `200 OK` (`valid: true`) and console prints `[Between Embed] Widget initialized successfully.`.
  4. Revoke the token and reload — confirm `401 Invalid or revoked embed token`.

### **Step 31: Developer Plans & Quota Limits**
* **URL:** `/developer/portal/billing`
* **Expected Result:** Displays `Free` (`100` parses/mo), `Starter` (₹2,999, `1,000` parses/mo), and `Business` (₹9,999, `10,000` parses/mo).

---

## SECTION 7: Superadmin Panel (`/admin/*`)

### **Step 32: Moderation, Bans & LLM Key Rotation Status**
* **URL:** `/admin/dashboard`
* **Steps:** Review platform counts, test banning/unbanning a test company (confirm banned user login fails immediately via fail-closed Redis/DB check and unban restores access), inspect Gemini/Groq key pool status, and review `AdminBanLog` / `AdminAuditLog`.

---

## SECTION 8: Support & Reviews

### **Step 33: Support Tickets (`/contact` & `/support`) & Company Reviews**
* **Steps:** Submit a ticket at `/support` or `/contact`, check live lookup (`/api/v1/support/lookup`), and post a company review on `/jobs/companies/:companyId`.

---

## SECTION 9: Edge Cases & Fallbacks

### **Step 34: Pagination, Rate Limits & LLM Fallback**
* Verify `page`/`per_page` pagination on `/jobs/search`, `429` throttling when exceeding rate-limit buckets, and automatic Gemini -> Groq -> Ollama failover in `RotateLLMClient`.

---

## SECTION 10: Technical SEO, Static Prerendering & Crawler Checks

### **Step 35: Verify Built / Live Static Prerendering**
* **URLs:** `/`, `/resume-builder`, `/jobs`, `/jobs/search`, `/jobs/companies`, `/jobs/trends`, `/developer`, `/about`, `/contact`, `/terms`, `/privacy`, `/refund-policy`
* **Steps:** Inspect raw HTTP response (`curl -s https://between.indevs.in/<route>` without executing JavaScript).
* **Expected Result:**
  * Every route returns HTTP `200` with full semantic HTML inside `<div id="root">` (zero `"Loading Between..."` suspense placeholder), unique `<title>`, unique `<meta name="description">`, `<meta name="robots" content="index, follow">`, unique `<h1>`, and self-referencing `<link rel="canonical" href="https://between.indevs.in/<route>" />`.
  * `/terms` renders `<h1>Terms of Service</h1>` while `/privacy` renders `<h1>Privacy Policy</h1>`.

### **Step 36: Verify `sitemap.xml`, `robots.txt` & Verification File**
* **Expected Result:**
  * `GET /sitemap.xml` returns HTTP `200` (`application/xml`) with the 12 canonical indexable URLs (no `/careers`, no `/hiring-safety`).
  * `GET /robots.txt` returns HTTP `200` (`text/plain`), allows `/assets/`, disallows `/_spa.html`, `/flux_hero.html`, and `/stillwater_hero.html`, and lists `Sitemap: https://between.indevs.in/sitemap.xml`.
  * `GET /googleb416c6dd0268a2b6.html` returns HTTP `200` directly without a `308` redirect.

### **Step 37: Verify Private Routes & Soft-404 Isolation**
* **Steps:** Check HTTP headers on `/login`, `/jobs/login`, `/jobs/dashboard`, `/dashboard`, `/developer/portal/keys`, plus client DOM on `/nonexistent-test-404-page`.
* **Expected Result:**
  * Auth/dashboard routes return HTTP `200` with `X-Robots-Tag: noindex, nofollow` header (serving neutral `_spa.html` with zero conflicting `/` canonical).
  * `/nonexistent-test-404-page` renders `<NotFoundPage />` (`<h1>404</h1>`), sets `<meta name="robots" content="noindex, nofollow">`, and omits `<link rel="canonical">`.
