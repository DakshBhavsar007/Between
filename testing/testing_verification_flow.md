# Complete Project Verification & Testing Flow (Production Hosted)

Use this walkthrough to verify core workflows across the hosted **Between** environment:

* **Frontend:** `https://between.indevs.in`
* **Backend API:** `https://api.between.indevs.in`
* **Sample Resume PDF:** [`sample_peter_parker_resume.pdf`](./sample_peter_parker_resume.pdf)
* **Sample Offer Letter PDF:** [`stark_enterprises_offer_letter.pdf`](./stark_enterprises_offer_letter.pdf)
* **Sample Company Logo:** [`stark_logo.png`](./stark_logo.png)
* **Sample Seeker Avatar:** [`seeker_avatar.png`](./seeker_avatar.png)

---

## Flow 1: Recruiter & ATS Verification

### Step 1.1: Recruiter Signup & Login
1. Navigate to `https://between.indevs.in/register`.
2. Register a company account (e.g., `Stark Enterprises`, `hr@starkenterprises.com`, password `StarkSecure2026!`, HQ `New York, NY`).
3. Log in at `https://between.indevs.in/login`.
4. Open `/dashboard/settings` and upload [`stark_logo.png`](./stark_logo.png).

### Step 1.2: Create a Hiring Session (with AI JD Generator)
1. Go to **Sessions** -> **New Session** (`/dashboard/sessions/new`).
2. Enter **Job Title** (`Senior Python Backend Engineer`), optionally click **Generate with AI** (or paste the Python/Django/Celery/PostgreSQL/Redis/PyMuPDF description), configure inferred skill weights, and select assessment rounds (MCQ, Coding, Interview).
3. Submit to create the hiring session.

---

## Flow 2: Job Seeker Verification

### Step 2.1: Seeker Registration & Profile Upload
1. Navigate to `https://between.indevs.in/jobs/register`.
2. Register a seeker account (e.g., `Peter Parker`, `peter.parker@dailybugle.com`) and sign in at `/jobs/login`.
3. Upload [`seeker_avatar.png`](./seeker_avatar.png) in `/jobs/profile`.
4. Navigate to `/jobs/upload-resume` or `/jobs/resume` and upload [`sample_peter_parker_resume.pdf`](./sample_peter_parker_resume.pdf).

### Step 2.2: Public Resume Builder & ATS Compatibility Check
1. Open `https://between.indevs.in/resume-builder` (loads publicly without forced login redirect).
2. Browse the 7 templates; while signed in as a seeker, test creating/editing a draft (`/resume-builder/edit/:resumeId`), version history, or ATS scan & PDF export.

### Step 2.3: Job Search, Skills Gap Analysis & AI Cover Letter Application
1. Navigate to `https://between.indevs.in/jobs/search` and search for `Python` / `Senior Python Backend Engineer`.
2. Open the job detail page (`/jobs/:jobId`) and verify **Skills Gap Analysis** shows matched vs. missing skills cleanly.
3. Click **Apply**, verify seeker details & active resume, click **Write with AI** on `/jobs/apply/:jobId` to generate a tailored cover letter, and submit.

---

## Flow 3: Recruiter Pipeline, AI Chat & Analytics

### Step 3.1: Candidate Match & Skills Clusters
1. Log back in at `https://between.indevs.in/login` and open the `Senior Python Backend Engineer` session (`/dashboard/sessions/:id`).
2. Confirm **Peter Parker** appears with an AI match score and normalized skills, and inspect the **Hiring Funnel** visualization and **Clusters** view.

### Step 3.2: AI Recruiter Chatbot
1. Open `/dashboard/ai-recruiter` (or the session chat panel) and query:
   `Find candidates who know Django and have backend experience.`
2. Verify the chatbot agent responds referencing matching session candidates.

---

## Flow 4: Candidate Round Progression & Offer Flow

### Step 4.1: Advance to Assessment Round
1. On Peter Parker's candidate card, click **Forward** to advance to the next configured assessment round.
2. Log in as Peter Parker at `https://between.indevs.in/jobs/applications` and locate the generated assessment round link (**Start Test ->**).

### Step 4.2: Complete Assessment Rounds (`/test/*`)
1. Complete the round via `/test/entry?token=...` (MCQ `/test/mcq`, Coding `/test/coding`, Interview `/test/interview`) or developer mock controls if enabled in staging.
2. Confirm scores appear on `/dashboard/sessions/:id/results`.

### Step 4.3: Hire & Upload Offer Letter
1. On the final round in the Recruiter Dashboard, click **Hire** and upload [`stark_enterprises_offer_letter.pdf`](./stark_enterprises_offer_letter.pdf) (`<= 10MB`).
2. In Peter Parker's `/jobs/applications`, verify status updates to **Hired**, download the offer letter PDF, and click **Accept Offer**.

---

## Flow 5: Developer SaaS API Verification

### Step 5.1: Developer Signup & Login
1. Open `https://between.indevs.in/developer` (public API landing page), then register at `https://between.indevs.in/developer/register` and sign in at `/developer/login`.

### Step 5.2: Keys, Billing, Webhooks & Embed
1. In `/developer/portal/keys`, create a `production` or `test` key (`vish_live_...` / `vish_test_...`).
2. In `/developer/portal/billing`, inspect available plans (**Free**, **Starter**, **Business**).
3. In `/developer/portal/webhooks`, register a webhook endpoint (`candidate.parsed`, etc.) and trigger **Test Delivery**.
4. In `/developer/portal/embed`, generate an embed token (`vish_embed_...`) and verify snippet rendering.
