<div align="center">
  <img src="./assets/hero_banner.png" alt="Between Platform Banner" width="100%" />

  <h1 align="center">Between — Multi-Agent AI Recruiting &amp; Resume Intelligence Platform</h1>

  <p align="center">
    <strong>A multi-agent AI platform for semantic resume parsing, ATS compatibility analysis, AI resume building, candidate matching, and developer recruiting APIs.</strong>
  </p>

  <p align="center">
    <a href="https://between.indevs.in/">Live Site</a> •
    <a href="#architecture">Architecture</a> •
    <a href="#multi-agent-system">Agents</a> •
    <a href="#features">Features</a> •
    <a href="#quick-start">Quick Start</a> •
    <a href="#seo--static-prerendering">SEO &amp; Prerendering</a> •
    <a href="#api-reference">API Reference</a> •
    <a href="#security">Security</a> •
    <a href="#license--attributions">License</a>
  </p>

  <p align="center">
    <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
    <img src="https://img.shields.io/badge/Django-5.0+-092E20?style=flat-square&logo=django&logoColor=white" alt="Django" />
    <img src="https://img.shields.io/badge/React-18-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React" />
    <img src="https://img.shields.io/badge/Vite-8-646CFF?style=flat-square&logo=vite&logoColor=white" alt="Vite" />
    <img src="https://img.shields.io/badge/Tailwind_CSS-3-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" alt="Tailwind CSS" />
    <img src="https://img.shields.io/badge/Redis-5+-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis" />
    <img src="https://img.shields.io/badge/PostgreSQL-Neon-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL" />
    <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License" />
  </p>
</div>

---

## Overview

**Between** (`https://between.indevs.in/`) is a full-stack, multi-agent AI recruitment and career intelligence platform built with **Django 5** on the backend and **React 18 + Vite 8** on the frontend. It automates resume ingestion, skill normalization, ATS scoring, candidate ranking, AI assessments, resume drafting, and developer API integrations across **four portals**:

- **Recruiters** (`/dashboard/*`) — Applicant Tracking System (ATS) with batch resume ingestion, AI matching, natural language candidate chat, hiring funnel analytics, and multi-round assessments.
- **Job Seekers** (`/jobs/*` & `/resume-builder`) — Public job discovery portal, company directory, market trends, AI Resume Builder with ATS optimization & PDF export, Skills Gap Analysis, Cover Letter generation, and AI mock interviews.
- **Developers** (`/developer` & `/developer/portal/*`) — SaaS API portal with API key management, Razorpay subscription billing, Redis-backed rate limiting, webhook delivery logs, interactive API docs, and embeddable UI widgets.
- **Administrators** (`/admin/*`) — Dedicated moderation deck with user ban/unban controls, audit logging, LLM key rotation status, and support ticket management.

---

## Multi-Agent System

Between's core intelligence is powered by **20 specialized AI and ML modules** inside [`backend/agents/`](./backend/agents):

| Module | File | Responsibility |
|-------|------|---------------|
| **Resume Parsing Agent** | `agents/parsing_agent.py` | Extracts structured fields (skills, experience, education, projects) from PDF/DOCX/DOC/TXT files using LLMs with regex fallback |
| **ATS Parsing Agent** | `agents/ats_parsing_agent.py` | Parses resumes for ATS structure evaluation and extraction pipelines |
| **Advanced ATS Parsing Agent** | `agents/advanced_ats_parsing_agent.py` | Deep ATS compatibility parsing with section-by-section scoring |
| **ATS Compatibility Agent** | `agents/ats_compatibility_agent.py` | Scores resume formatting, readability, keywords, and section health |
| **Skill Normalization Agent** | `agents/normalization_agent.py` | Maps extracted skills to a canonical taxonomy with synonym normalization |
| **Matching Agent** | `agents/matching_agent.py` | Computes candidate-to-job match scores across skills, experience, and criteria weights |
| **Embeddings Helper** | `agents/embeddings.py` | Generates vector embeddings for ChromaDB / semantic similarity pipelines |
| **Inference Agent** | `agents/inference_agent.py` | Infers missing candidate attributes, seniority levels, and role categories |
| **AI Chatbot Agent** | `agents/chatbot_agent.py` | Powers natural language candidate search across hiring sessions |
| **Interview Agent** | `agents/interview_agent.py` | Runs conversational technical & mock interviews with dynamic follow-up questions and scoring |
| **Resume Enhancer Agent** | `agents/resume_enhancer_agent.py` | Suggests tailored resume bullet improvements, summaries, and keyword optimization |
| **Resume Quality Agent** | `agents/resume_quality_agent.py` | Evaluates overall resume impact and generates actionable recommendations |
| **Resume PDF Renderer** | `agents/resume_pdf_renderer.py` | Exports selectable-text, multi-page 1- and 2-column PDFs using ReportLab |
| **Salary Prediction Agent** | `agents/salary_prediction_agent.py` | Estimates compensation benchmarks using ML models and market configurations |
| **Cover Letter Agent** | `agents/cover_letter_agent.py` | Generates role-tailored cover letters from seeker resumes and job descriptions |
| **JD Generator Agent** | `agents/jd_generator_agent.py` | Drafts structured job descriptions from recruiter title and criteria inputs |
| **Job Recommendation Agent** | `agents/job_recommendation_agent.py` | Matches seekers with relevant open roles based on profile and preferences |
| **MCQ Paper Parser Agent** | `agents/mcq_paper_parser_agent.py` | Parses uploaded MCQ and coding papers or generates session round questions |
| **Round Recommendation Agent** | `agents/round_recommendation_agent.py` | Recommends assessment round stages tailored to job roles |
| **LLM Router (`RotateLLMClient`)** | `agents/llm.py` | Rotates across Google Gemini keys, fails over to Groq / Ollama, and enforces a circuit breaker |

---

## Features

### Recruiter Dashboard (ATS)
- **Batch Resume Ingestion** — Drag-and-drop single PDF/DOCX/TXT uploads or ZIP archives processed asynchronously via Celery (`process_resume_batch`).
- **Google Workspace Sync** — Import resumes directly from Gmail attachments, Google Drive folders, and Google Form responses (`sync_gmail_resumes`, `sync_gdrive_resumes`, `sync_google_form_resumes`).
- **Semantic Candidate Matching & Clustering** — AI scoring against weighted session criteria plus unsupervised skill clustering (`candidate_clusters`).
- **AI Job Description Generator** — Generate structured job descriptions on `/dashboard/sessions/new`.
- **AI Recruiter Chat & Smart Analyzer** — Query candidate pools in natural language and inspect hiring funnel conversions.
- **Company Branding & Billing** — Logo uploads, notification inbox, and Razorpay recruiter tier subscriptions.

### Job Seeker Portal & AI Resume Builder
- **AI Resume Builder & ATS Checker (`/resume-builder`)** — Public landing page with 7 templates (`Modern`, `Classic`, `Minimal`, `Executive`, `Creative`, `Compact`, `ATS Optimized`), 1/2-column layouts, version history, profile auto-sync, ATS compatibility checks, and ReportLab PDF export.
- **Job Search & Company Discovery (`/jobs`, `/jobs/search`, `/jobs/companies`, `/jobs/trends`)** — Real database-backed pagination, city-to-state Indian autocomplete suggestions, live company logos, salary benchmarks, and market trend charts.
- **Skills Gap Analysis & AI Cover Letters** — Matched vs. missing skill analysis on `/jobs/:jobId` and tailored AI cover letter drafting on `/jobs/apply/:jobId`.
- **Practice Mock Interviews & Applications Pipeline** — Track round progression, attempt AI practice interviews (`/jobs/mock-interview`), download offer letters, and manage saved jobs.
- **OAuth & Verification** — Google and GitHub OAuth sign-in across portals, plus Email (Brevo) and SMS OTP verification (`2Factor`).

### Developer Portal (SaaS API)
- **REST API Endpoints** — Programmatic `/api/v1/parse`, `/api/v1/match`, and `/api/v1/chat` endpoints authenticated via `X-API-Key`.
- **API Key Management** — Issue, rotate, and revoke `vish_test_*` and `vish_live_*` keys (`vish_pub_*` public identifiers).
- **Subscription Billing** — Razorpay-integrated plans (`Free`, `Starter`, `Business`) managed in [`frontend/src/lib/plans.js`](./frontend/src/lib/plans.js) and [`backend/api/views/developer/billing.py`](./backend/api/views/developer/billing.py).
- **Webhooks & Usage Telemetry** — Endpoint configuration, HTTP delivery logs (`test`, async events), and endpoint analytics.
- **Drop-In Embed Widget** — Domain-validated embed tokens (`vish_embed_*`) mounting the Between UI via `https://api.between.indevs.in/embed.js`.

### Admin Dashboard
- **Dedicated Admin Login (`/admin/login`)** — Combined IP + Email rate limiting and short 20-minute admin JWT expiry.
- **User Moderation & Self-Ban Guard** — Ban/unban companies, seekers, and developers with `transaction.on_commit()` Redis cache invalidation and `AdminBanLog` / `AdminAuditLog` records.
- **LLM & Platform Operations** — Monitor Gemini/Groq key rotation pools, configure per-agent LLM models, and resolve support tickets.

### Candidate Assessment Rounds
- **MCQ Round (`/test/mcq`)** — Dynamic question shuffling and auto-grading.
- **Coding Round (`/test/coding`)** — In-browser code editor executed via Piston / Wandbox sandboxes (`backend/api/services/piston_sandbox.py`).
- **AI Interview Round (`/test/interview`)** — Multi-turn voice/text interview diagnostics and scoring.

---

## Architecture

### `backend/` — Django 5 API & Celery Workers
- **Framework**: Django 5+ (`backend/vishleshan_backend/`, 41 ORM models in [`backend/api/models.py`](./backend/api/models.py))
- **Database**: PostgreSQL (Neon serverless in production; `DATABASE_URL`)
- **Cache & Rate Limiting**: Redis (JWT blacklisting, ban cache, rate limits, distributed Piston tokens, Celery broker)
- **Vector Store**: ChromaDB + embeddings helpers
- **Task Queue**: Celery (`backend/workers/celery_worker.py`)
- **LLM Providers**: Google Gemini (`RotateLLMClient`) with failover to Groq Cloud and local Ollama
- **Notifications & Payments**: Brevo (transactional email), 2Factor (SMS OTP), Razorpay (billing)

### `frontend/` — React 18 + Vite 8 Application
- **Framework**: React 18, Vite 8, React Router v7 (`68` page files across portals, `118` component files)
- **Styling & UI**: Tailwind CSS 3, Framer Motion, GSAP, Recharts, Radix UI primitives, Lucide React
- **State & Data**: Zustand stores + TanStack React Query
- **Portal Routes**:
  - Public indexable pages: `/`, `/resume-builder`, `/jobs`, `/jobs/search`, `/jobs/companies`, `/jobs/trends`, `/developer`, `/about`, `/contact`, `/terms`, `/privacy`, `/refund-policy`
  - Protected & application portals: `/dashboard/*` (Recruiter via `ProtectedRoute`), `/jobs/dashboard`, `/jobs/profile`, `/jobs/applications`, `/jobs/resume`, `/jobs/upload-resume`, `/jobs/apply/*`, `/jobs/notifications`, `/jobs/following`, `/jobs/billing`, `/jobs/mock-interview`, `/resume-builder/edit/*` (Seeker via `SeekerProtectedRoute`), `/developer/portal/*`, `/admin/*`, `/test/*`

---

## SEO & Static Prerendering

To ensure search engines can crawl and index public pages without depending on client-side JS execution alone:

- **Build-Time Static Prerendering**: `npm run build` in `frontend/` runs `vite build`, builds an SSR bundle via `vite build --ssr src/entry-prerender.jsx`, and executes `frontend/scripts/prerender.mjs` to emit static HTML files (`dist/index.html`, `dist/about.html`, `dist/resume-builder.html`, `dist/jobs.html`, `dist/jobs/search.html`, `dist/jobs/companies.html`, `dist/jobs/trends.html`, `dist/developer.html`, `dist/contact.html`, `dist/terms.html`, `dist/privacy.html`, `dist/refund-policy.html`) containing full semantic HTML, `<h1>` headings, and unique head metadata.
- **Neutral SPA Fallback (`dist/_spa.html`)**: Un-prerendered dynamic, auth, dashboard, and 404 routes fall back to `_spa.html` via explicit rewrites in [`frontend/vercel.json`](./frontend/vercel.json) so they never inherit homepage body HTML or a conflicting homepage canonical tag.
- **Centralized Metadata & Robots**: [`frontend/src/seo/routeMeta.js`](./frontend/src/seo/routeMeta.js), [`frontend/src/components/RouteSEO.jsx`](./frontend/src/components/RouteSEO.jsx), and `useDocumentTitle` synchronize self-referencing HTTPS canonicals, `<meta name="robots">`, Open Graph, Twitter cards, and JSON-LD without duplicates.
- **HTTP `X-Robots-Tag`**: Configured in `frontend/vercel.json` to emit `X-Robots-Tag: noindex, nofollow` on auth, dashboard, admin, profile, assessment, and prototype HTML routes, paired with [`frontend/public/sitemap.xml`](./frontend/public/sitemap.xml) (`12` canonical public URLs) and [`frontend/public/robots.txt`](./frontend/public/robots.txt).

---

## Quick Start

### One-Click Development Start (Windows)

```cmd
run.bat
```

Launches Redis (if local), Django backend (`:8000`), Vite frontend (`:5173`), and Celery worker (`--pool=threads --concurrency=4`).

---

### Manual Setup

#### 1. Prerequisites
- Node.js `v20+` (CI uses Node `22`; `frontend/scripts/prerender.mjs` uses `import.meta.dirname`)
- Python `v3.10+`
- PostgreSQL, Redis (local or managed)

#### 2. Backend Setup
```bash
cd backend
cp .env.example .env

# Install Python dependencies
pip install -r requirements.txt

# Run database migrations
python manage.py migrate

# Optional initial data seeds & admin setup
python manage.py seed_skills
python manage.py seed_config_data
python manage.py seed_mcq_questions
python manage.py seed_coding_problems
python manage.py init_admin

# Start Django server
python manage.py runserver 8000

# Start Celery worker
celery -A workers.celery_worker worker --loglevel=info --pool=threads --concurrency=4
```

#### 3. Frontend Setup
```bash
cd frontend
npm install
cp .env.local.example .env.local
# Configure NEXT_PUBLIC_API_URL, VITE_GOOGLE_CLIENT_ID, VITE_GITHUB_CLIENT_ID, VITE_GITHUB_REDIRECT_URI
npm run dev
```

For production frontend builds (client bundle + SSR build + static prerendering):
```bash
cd frontend
npm run build
```

---

## API Reference

> Base URL: `https://api.between.indevs.in` (or `http://127.0.0.1:8000` locally)

### Resume Parsing (`POST /api/v1/parse`)
```bash
curl -X POST "https://api.between.indevs.in/api/v1/parse" \
  -H "X-API-Key: vish_live_xxxxxxxxxxx" \
  -F "file=@resume.pdf"
```
```json
{
  "success": true,
  "data": {
    "candidate_id": "cnd_9248239a",
    "status": "completed",
    "name": "John Doe",
    "skills": ["Distributed Systems", "Go", "Python"],
    "raw_parsed_data": { ... }
  },
  "error": null
}
```

### Candidate Pool Matching (`POST /api/v1/match`)
```bash
curl -X POST "https://api.between.indevs.in/api/v1/match" \
  -H "X-API-Key: vish_live_xxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{
    "job_title": "Senior Backend Engineer",
    "job_description": "Looking for Python, Django, PostgreSQL, and Redis experience.",
    "top_k": 5
  }'
```
```json
{
  "success": true,
  "data": {
    "matches": [
      {
        "candidate_id": "cnd_12345",
        "name": "Jane Doe",
        "match_score": 94.2,
        "matched_skills": ["Python", "Django", "PostgreSQL"]
      }
    ]
  },
  "error": null
}
```

### Developer API Plans

| Tier | Monthly Price | Parses/mo | Matches/mo | Chat Queries/mo | API Keys |
|------|---------------|-----------|------------|-----------------|----------|
| Free | ₹0 | 100 | 50 | 20 | 2 |
| Starter | ₹2,999 | 1,000 | 500 | 200 | 5 |
| Business | ₹9,999 | 10,000 | Unlimited | Unlimited | Unlimited |

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Frontend | React 18, Vite 8, Tailwind CSS 3, React Router v7, Zustand, TanStack React Query, Recharts, Framer Motion, GSAP, Radix UI |
| Backend | Django 5+, Celery, PostgreSQL (Neon), Redis, ChromaDB, ReportLab |
| AI / ML | Google Gemini, Groq Cloud, Ollama fallback, scikit-learn, spaCy, SentenceTransformers |
| Payments | Razorpay |
| Messaging & OAuth | Brevo (Email), 2Factor (SMS OTP), Google OAuth, GitHub OAuth |
| Code Sandbox | Piston API with Wandbox fallback |
| Deployment | Vercel (Frontend + Prerendered Static HTML), Render (Backend), Neon (Database) |

---

## Project Structure

```text
.
├── backend/
│   ├── agents/                    # 20 AI/ML & rendering modules + RotateLLMClient
│   ├── api/
│   │   ├── models.py              # 41 Django ORM models
│   │   ├── views/                 # Domain API views & developer/ SaaS APIs
│   │   ├── services/              # Email, SMS OTP, ATS, Piston sandbox, notifications
│   │   ├── management/commands/   # init_admin, seed_skills, seed_* commands
│   │   ├── decorators.py          # Auth guards, API keys, rate limits, ban checks
│   │   ├── middleware.py          # Request handling, usage logging, CORS helpers
│   │   └── urls.py                # Centralized API URL routing
│   ├── workers/                   # Celery async tasks (batch ingest, Drive/Gmail/Forms, match)
│   ├── tests/                     # Django & ML unit/integration tests
│   └── requirements.txt
├── frontend/
│   ├── public/                    # sitemap.xml, robots.txt, GSC verification, static images
│   ├── scripts/prerender.mjs      # Build-time SSR HTML generator + _spa.html fallback
│   ├── src/
│   │   ├── seo/routeMeta.js       # Canonical, meta, OG, Twitter & JSON-LD definitions
│   │   ├── components/            # 118 component files (incl. RouteSEO, SeekerProtectedRoute)
│   │   ├── pages/                 # 68 page files (admin, developer, seeker, user, test, public)
│   │   ├── stores/                # Zustand auth & candidate stores
│   │   ├── hooks/                 # useDocumentTitle, keyboard & voice interview hooks
│   │   ├── lib/                   # API clients, plans config, utils
│   │   └── entry-prerender.jsx    # StaticRouter SSR entry point
│   └── vercel.json                # Prerender rewrites & X-Robots-Tag security headers
├── assets/                        # Documentation & README screenshots
├── testing/                       # QA checklists, system inventory, flows, & sample data
├── SECURITY.md                    # Security policy & controls
├── CONTRIBUTING.md                # Contributor guide
└── README.md
```

---

## Security & Privacy Controls

- **IDOR Protection** — Ownership verification across sessions, candidate pools, seeker drafts, and developer keys.
- **JWT Blacklisting & Short Admin Expiry** — Redis-backed logout blacklisting and 20-minute admin JWT expiry.
- **Redis Ban Cache & Atomic Invalidation** — Fail-closed DB fallback and `transaction.on_commit()` cache clearing on ban/unban actions (`AdminBanLog`).
- **Rate Limiting & Error Sanitization** — Combined IP + email throttling on admin login/support endpoints with sanitized responses.
- **Crawler & Search Isolation** — Protected seeker/recruiter route guards plus `X-Robots-Tag: noindex, nofollow` and `<meta name="robots" content="noindex, nofollow">` on private dashboards, auth flows, user profiles, and 404 responses.

For vulnerability reporting and full controls, see [SECURITY.md](./SECURITY.md).

---

## License & Attributions

This project is licensed under the **MIT License** — see the [LICENSE](./LICENSE) file for details.

### Academic Context
**Built as a Sem-IV Project at DAIICT** | *Between — Multi-Agent Recruitment Intelligence Platform*
