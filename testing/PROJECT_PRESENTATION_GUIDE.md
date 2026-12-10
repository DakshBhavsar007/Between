# Between — Faculty & Industry Presentation Guide

This guide highlights the core engineering components, machine learning demos, AI agent pipelines, and technical architecture implemented in **Between**.

---

## 1. Core System Architecture & Key Highlights

**Between** is a multi-agent AI recruiting and career intelligence platform (`https://between.indevs.in/`) connecting recruiters, job seekers, developers, and platform admins.

### Features to Showcase
1. **Multi-Agent Resume Parsing & ATS Optimizer:** Converts PDF/DOCX/TXT resumes into normalized JSON (`parsing_agent.py`, `normalization_agent.py`) and runs section-level ATS scoring (`ats_compatibility_agent.py`, `advanced_ats_parsing_agent.py`).
2. **Semantic Candidate Matching & Skill Clustering:** Uses TF-IDF / vector similarity matching (`matching_agent.py`, `embeddings.py`) and K-Means unsupervised skill pool clustering (`/api/v1/sessions/:session_id/candidate-clusters`).
3. **AI Resume Builder & Career Suite (`/resume-builder`, `/jobs`):** 7 ATS-ready templates with version history, live 1/2-column editing, selectable-text ReportLab PDF generation (`resume_pdf_renderer.py`), Skills Gap Analysis, AI Cover Letters, and Practice Mock Interviews.
4. **Candidate Assessment Engine (`/test/*`):** Proctored/timed MCQ, Sandboxed Coding (`piston_sandbox.py` with Wandbox fallback), and conversational AI Technical Interview rounds.
5. **Developer SaaS API & Embed Widget (`/developer`):** Public API keys (`vish_live_*` / `vish_test_*`), Razorpay subscription plans (`Free`, `Starter`, `Business`), webhooks, usage charts, and `embed.js` iframe widgets.
6. **Build-Time Static Prerendering & Technical SEO:** Vite SSR prerendering (`scripts/prerender.mjs`) generating full indexable HTML for all 12 public routes plus `vercel.json` `_spa.html` fallback and `X-Robots-Tag` isolation.

---

## 2. Running the Standalone ML Demo Suite

To run the local scikit-learn algorithm demonstration in a terminal:

```bash
python testing/run_demo_suite.py
```

What `run_demo_suite.py` demonstrates locally:
- **Semantic Matching:** Ranks sample candidate skill profiles against a backend JD using TF-IDF cosine similarity.
- **Unsupervised Clustering:** Groups candidates into semantic pools via K-Means clustering (`n_clusters=2`).
- **Keystroke Anomaly Benchmark:** Demonstrates a standalone `IsolationForest` outlier detection simulation on synthetic timing arrays *(note: the separate web Fraud/Hiring Safety scanner UI & `/api/v1/protection/*` routes were retired in commits `cdbd239` / `8b143c7`; this standalone ML demo showcases anomaly detection mechanics)*.

---

## 3. Step-by-Step UI Demonstration Flow

### Step 1: Start Local Backend & Frontend
- Backend (`backend/`): `python manage.py runserver 8000`
- Celery (`backend/`): `celery -A workers.celery_worker worker --loglevel=info --pool=threads --concurrency=4`
- Frontend (`frontend/`): `npm run dev` (`http://localhost:5173`)

### Step 2: Public Landing, AI Resume Builder & SEO Check
- Open `http://localhost:5173/` and `/resume-builder` (visible cleanly without login; shows all 7 ATS templates).
- Point out Skills Gap Analysis on `/jobs/:jobId` and AI Cover Letter generation on `/jobs/apply/:jobId`.

### Step 3: Showcase Recruiter Candidate Clustering & Funnel Analytics
- Sign in at `/login` and open a workspace session (`/dashboard/sessions/:id`).
- Show candidate match scores, semantic **Clusters** (`/api/v1/sessions/:session_id/candidate-clusters`), Hiring Funnel chart, and AI Recruiter Chat.

### Step 4: Developer API & System Health Check
- Navigate to `/developer` or `/developer/portal/docs` after signing in to inspect dynamic pricing plans (`Free`, `Starter`, `Business`), API key management, webhooks, and embed snippets.
- Open `http://127.0.0.1:8000/health` (or `https://api.between.indevs.in/health`) to display `{"status": "healthy", "service": "Between AI Engine API", ...}`.
