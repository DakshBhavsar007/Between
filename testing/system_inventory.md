# Between System Inventory & Verification Checklist

## 1. Third-Party Services & API Integrations

| Integration Type | Service / Provider | Package / Key Reference | Primary Usage |
| :--- | :--- | :--- | :--- |
| **Payment Gateway** | Razorpay | `razorpay==1.4.1`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Recruiter, Job Seeker, and Developer plan upgrades, order creation, signature verification |
| **Email & Communications** | Brevo (Sendinblue) / SMTP | `django-anymail[brevo]`, `BREVO_API_KEY`, `MAIL_FROM` | Transactional emails, account verification, password resets, status alerts |
| **SMS OTP Gateway** | 2Factor | `TWOFACTOR_API_KEY` | Phone OTP verification codes |
| **Primary LLM** | Google Gemini API | `google-generativeai==0.8.3`, `GEMINI_API_KEY`, `GEMINI_API_KEYS` | Resume parsing, ATS evaluation, candidate scoring, AI recruiter chat, JD & cover letter generation |
| **Fallback LLM** | Groq Cloud API | `GROQ_API_KEY`, `GROQ_MODEL`, DB `GroqApiKey` pool | Fast LLM inference fallback (`llama-3.3-70b-versatile`) |
| **Local LLM** | Ollama | `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Local offline LLM fallback |
| **Vector DB & Embeddings** | ChromaDB & SentenceTransformers | `chromadb>=0.5.0`, `sentence-transformers`, `HF_SPACE_EMBEDDING_URL` | Vector similarity search for resume matching and recommendations |
| **Code Execution Sandbox** | Piston API | `PISTON_API_URL`, `PISTON_API_KEY` | Sandboxed candidate code execution for coding rounds |
| **Sandbox Fallback** | Wandbox API | `WANDBOX_API_URL` | Fallback code sandbox execution (`nodejs-20.17.0`, Python, etc.) |
| **OAuth Providers** | Google OAuth 2.0 | `google-auth`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | Recruiter, Job Seeker, and Developer Google login |
| **OAuth Providers** | GitHub OAuth App | `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Developer, Recruiter, and Job Seeker GitHub social login |
| **Cloud Storage / Ingestion** | Google Drive, Gmail & Forms APIs | `google-api-python-client` | Async sync of candidate resumes from Drive folders, Gmail attachments, and Google Forms |
| **ATS Integrations** | Webhooks / ATS Adapter | `backend/api/services/ats_service.py` | ATS import sync |

---

## 2. Backend Modules & Components (`backend/`)

* **`api/models.py`**: Complete Django ORM relational schema definitions (**41 models**).
* **`api/urls.py` & `vishleshan_backend/urls.py`**: Health endpoints (`/health`, `/healthz`, `/api/v1/health`) plus centralized routing for Recruiter, Job Seeker, Developer, Admin, and Assessment APIs.
* **`api/middleware.py`**: Custom JWT authentication, rate limiting, request usage logging, and CORS helpers.
* **`api/decorators.py`**: Redis distributed rate limiting, JWT blacklisting checks, ban status caching, and API-key / JWT decorators.
* **`api/views/`**:
  * `recruiter_auth.py`: Recruiter registration, login, profile updates, logo upload, notifications, health check.
  * `seeker_auth.py`: Job Seeker registration, login, profile & avatar upload.
  * `companies.py`: Public/seeker company directory, profiles, follow management, `/api/v1/public/market-trends`, `/api/v1/health`.
  * `candidates.py`: Candidate management, bulk reject, skill clusters (`candidate_clusters`), AI matching actions, offer letter upload.
  * `sessions.py`: Hiring session creation, criteria config, AI JD generation (`generate_jd`), match triggers.
  * `round_views.py`: Session round setup, question paper parser, assessment entry/MCQ/Coding/AI Interview rounds, and seeker practice mock interviews.
  * `ingest.py`: Resume batch upload, ZIP extraction, Google Drive / Gmail / Form sync triggers, ingest job polling.
  * `parse.py`: Direct API-key resume parsing (`POST /api/v1/parse`), global matching (`POST /api/v1/match`), global chat (`POST /api/v1/chat`), and public resume auto-fill parsing (`POST /api/v1/public/parse-resume`).
  * `chat.py`: Session-scoped AI recruiter chat & history.
  * `export.py`: Recruiter CSV/PDF candidate & session report exports.
  * `jobs.py` / `seeker_jobs.py`: Public job listing/detail (`get_public_job`), seeker job listing, skills gap analysis, saved jobs, AI cover letter generator, job applications, offer acceptance, notifications.
  * `seeker_resume.py` / `seeker_resume_builder.py`: Resume parsing/upload, ATS compatibility check, drafts CRUD, version history/restore, AI optimize/enhance, template recommendation, and ReportLab PDF export.
  * `recruiter_billing.py` / `seeker_billing.py`: Razorpay plan subscription orders, payment verification, and cancellation.
  * `admin_views.py`: Superadmin dashboard metrics, company/user bans, key pools (`GeminiProject`, `GroqApiKey`), `AgentModelConfig`, audit logs, support tickets & appeals.
  * `github_auth.py` / `google_auth.py` / `password_reset.py` / `verification.py` / `apikey_auth.py` / `ml_views.py` / `reviews.py`: OAuth callbacks, password resets, email/SMS OTP, API key tokens, scikit-learn prediction endpoints, and public/portal reviews.
  * `developer/`: Developer Portal endpoints (`auth.py`, `keys.py`, `usage.py`, `billing.py`, `webhooks.py`, `embed.py`).
* **`agents/` (20 modules)**:
  * `parsing_agent.py`, `ats_parsing_agent.py`, `advanced_ats_parsing_agent.py`: Document text extraction and section parsing.
  * `ats_compatibility_agent.py`, `resume_quality_agent.py`, `resume_enhancer_agent.py`, `resume_pdf_renderer.py`: ATS compatibility evaluation, quality feedback, rewriting suggestions, and ReportLab PDF output.
  * `matching_agent.py`, `normalization_agent.py`, `embeddings.py`, `inference_agent.py`: Candidate scoring, skill taxonomy normalization, vector embeddings, and attribute inference.
  * `chatbot_agent.py`, `interview_agent.py`, `cover_letter_agent.py`, `jd_generator_agent.py`, `job_recommendation_agent.py`: Conversational search/interview and generative career/recruiting helpers.
  * `mcq_paper_parser_agent.py`, `round_recommendation_agent.py`, `salary_prediction_agent.py`: Assessment paper parsing, round recommendations, and salary predictions.
  * `llm.py`: `RotateLLMClient` rotating Gemini keys with circuit breaker and Groq/Ollama fallback.
* **`api/services/`**:
  * `piston_sandbox.py`, `email_service.py`, `brevo_service.py`, `twofactor_service.py`, `notification_service.py`, `ats_service.py`, `matching_service.py`, `linkedin_scraper.py`.

---

## 3. Frontend Routes & Architecture (`frontend/`)

### **Public & Indexable Pages (`index, follow` + Build-Time Static Prerendered)**
* `/` — Recruiter / AI Resume Analyzer & Screening Landing (`LandingPage.jsx`)
* `/resume-builder` — Public AI Resume Builder & ATS Resume Checker Landing (`ResumeBuilderLanding.jsx`)
* `/jobs` — Job Seeker Career Portal Home (`UserHome.jsx`)
* `/jobs/search` — Job Search & Pagination (`UserJobs.jsx`)
* `/jobs/companies` — Hiring Companies Directory (`UserCompanies.jsx`)
* `/jobs/trends` — Market Trends, Salary Benchmarks & Skill Demand (`JobsTrendsPage.jsx`)
* `/developer` — Developer Resume Intelligence API Hub (`DeveloperLandingPage.jsx`)
* `/about`, `/contact`, `/terms`, `/privacy`, `/refund-policy` — Company info, Support portal, Terms of Service, Privacy Policy, Refund & Cancellation Policy
* Dynamic public detail routes: `/jobs/:jobId` (`UserJobDetail.jsx`), `/jobs/companies/:companyId` (`UserCompanyDetail.jsx`)

### **Auth, Aliases, Public Profiles & Fallback (`noindex`)**
* `/login`, `/register`, `/jobs/login`, `/jobs/register`, `/developer/login`, `/developer/register`
* `/forgot-password`, `/reset-password`, `/seeker/forgot-password`, `/seeker/reset-password`, `/developer/forgot-password`, `/developer/reset-password`
* `/auth/verify`, `/auth/github/callback`, `/auth/google/callback`, `/auth/complete-profile`
* `/support` (`noindex, follow`, canonical `/contact`), `/careers` (redirects to `/jobs`)
* `/jobs/profile/:seekerId`, `/developer/profile/:devId` (`noindex, nofollow`)
* `*` (`NotFoundPage.jsx`, `noindex, nofollow`)

### **Protected Recruiter Dashboard (`/dashboard/*` via `ProtectedRoute`)**
* `/dashboard`, `/dashboard/sessions`, `/dashboard/sessions/new`, `/dashboard/sessions/:id`, `/dashboard/sessions/:id/results`, `/dashboard/smart-analyzer`, `/dashboard/ai-recruiter`, `/dashboard/settings`

### **Protected Job Seeker Workspace (`SeekerProtectedRoute`)**
* `/jobs/dashboard`, `/jobs/profile`, `/jobs/following`, `/jobs/upload-resume`, `/jobs/apply/:jobId`, `/jobs/applications`, `/jobs/resume`, `/jobs/notifications`, `/jobs/billing`, `/jobs/mock-interview`, `/resume-builder/edit/:resumeId`

### **Developer Portal (`/developer/portal/*`) & Embed Widget**
* `/developer/portal/dashboard`, `/developer/portal/keys`, `/developer/portal/usage`, `/developer/portal/billing`, `/developer/portal/webhooks`, `/developer/portal/embed`, `/developer/portal/docs`, `/developer/portal/settings`
* `/developer/portal/embed/widget`

### **Candidate Assessment Engine (`/test/*`) & Admin Panel (`/admin/*`)**
* `/test/entry`, `/test/mcq`, `/test/coding`, `/test/interview`
* `/admin/login`, `/admin/dashboard`

### **SEO & Build Pipeline (`frontend/`)**
* `src/seo/routeMeta.js` — Centralized metadata, canonicals, robots directives, OG/Twitter tags, and JSON-LD
* `src/components/RouteSEO.jsx` & `src/hooks/useDocumentTitle.js` — Client-side singleton `<head>` updates
* `src/entry-prerender.jsx` & `scripts/prerender.mjs` — Build-time Vite SSR prerendering (`dist/<route>.html`) plus neutral `dist/_spa.html` fallback
* `vercel.json` — Explicit prerender rewrites, `/_spa.html` catch-all fallback, and `X-Robots-Tag: noindex, nofollow` headers

---

## 4. Background Celery Tasks (`backend/workers/celery_worker.py`)

| Task Name | Registered Task ID | Trigger | Purpose |
| :--- | :--- | :--- | :--- |
| `process_resume_batch` | `process_resume_batch` | Bulk / ZIP resume upload | Extracts files (or Redis-backed bytes), parses resumes, normalizes skills, and saves candidate records |
| `enrich_candidates_llm` | `enrich_candidates_llm` | Async enrichment trigger | Runs multi-key LLM enrichment on parsed candidates |
| `sync_gmail_resumes` | `sync_gmail_resumes` | Recruiter Gmail sync | Queries connected Gmail inbox for PDF/DOCX resume attachments |
| `sync_gdrive_resumes` | `sync_gdrive_resumes` | Recruiter Google Drive sync | Imports PDF/DOCX files from connected Drive folders |
| `sync_google_form_resumes` | `sync_google_form_resumes` | Recruiter Google Forms sync | Pulls form response sheet rows and downloads linked Drive resumes |
| `match_all_candidates` | `match_all_candidates` | Criteria update / Match trigger | Recomputes match scores across a session's candidate pool |
| `release_round_results` | `release_round_results` | Round progression / Shortlist | Dispatches shortlist/rejection notifications and round progression emails |

---

## 5. Environment Variables Reference

* **App & Security:** `APP_NAME`, `DEBUG`, `SECRET_KEY`, `JWT_SECRET`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `ALLOWED_ORIGINS`, `FRONTEND_URL`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`
* **PostgreSQL Database:** `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL`
* **Redis & Celery:** `REDIS_URL`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`
* **Vector Search & ML:** `CHROMA_HOST`, `CHROMA_PORT`, `CHROMA_COLLECTION_RESUMES`, `CHROMA_COLLECTION_JOBS`, `CHROMA_PERSIST_DIR`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION`, `HF_SPACE_EMBEDDING_URL`
* **LLM Services:** `GEMINI_API_KEY`, `GEMINI_API_KEYS`, `GEMINI_MODEL`, `GROQ_API_KEY`, `GROQ_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_FALLBACK_MODEL`, `OLLAMA_TIMEOUT`
* **OAuth Authentication:** `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`
* **Integrations:** `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `BREVO_API_KEY`, `MAIL_FROM`, `TWOFACTOR_API_KEY`, `PISTON_API_URL`, `PISTON_API_KEY`, `WANDBOX_API_URL`
* **Rate Limits & Webhooks:** `RATE_LIMIT_FREE`, `RATE_LIMIT_PREMIUM`, `RATE_LIMIT_ENTERPRISE`, `WEBHOOK_SECRET`, `WEBHOOK_TIMEOUT`, `WEBHOOK_MAX_RETRIES`

---

## 6. Known Cleanup Notes

1. **Legacy Python Dependencies in `backend/requirements.txt`:**
   * `fastapi==0.111.0`, `uvicorn[standard]==0.29.0`, `sqlalchemy[asyncio]>=2.0.36`, `asyncpg>=0.29.0`, `alembic==1.13.1`, and `aioredis==2.0.1` remain in `requirements.txt` from an earlier FastAPI prototype while runtime runs on Django 5 (`vishleshan_backend`).
   * `openai==1.30.1` + `httpx==0.27.0` are pinned in `requirements.txt`; environments with newer `httpx` (`0.28+`) raise `Client.__init__() got an unexpected keyword argument 'proxies'` in `agents/interview_agent.py`.
2. **Legacy Orphan Frontend Files:**
   * Unrouted legacy pages (`ContactPage.jsx`, `JobsLandingPage.jsx`) and prototype static files (`frontend/public/flux_hero.html`, `frontend/public/stillwater_hero.html`) remain on disk; `robots.txt` and `vercel.json` (`X-Robots-Tag: noindex, nofollow`) prevent crawler indexing of the prototype HTML files.

---

## 7. Database Models Inventory (`backend/api/models.py` — 41 Models)

1. **`Company`**: Recruiter organization profile, credentials, tier, notification settings
2. **`APIKey`**: Recruiter API keys for direct integration
3. **`Session`**: Hiring session / job vacancy listing with requirements and candidate pools
4. **`Candidate`**: Applicant record with parsed resume details, skills, and match scores
5. **`SkillTaxonomy`**: Canonical skill dictionary and mappings
6. **`ChatHistory`**: AI Recruiter chat conversation history
7. **`IngestJob`**: Async batch / Google integration resume ingestion status tracker
8. **`DeveloperAccount`**: Developer Portal account
9. **`DeveloperAPIKey`**: Developer Portal secret (`vish_live_*` / `vish_test_*`) and public (`vish_pub_*`) keys
10. **`APIUsageLog`**: Per-request telemetry log per developer key
11. **`MonthlyUsageSummary`**: Aggregated monthly API quota usage
12. **`Webhook`**: Developer webhook endpoint configurations
13. **`WebhookDeliveryLog`**: HTTP webhook delivery logs
14. **`BillingSubscription`**: Developer billing subscription records
15. **`EmbedToken`**: Domain-restricted embed UI widget tokens (`vish_embed_*`)
16. **`JobSeekerAccount`**: Candidate / Job Seeker profile and tier metadata
17. **`JobApplication`**: Candidate application to hiring sessions
18. **`Notification`**: In-app user notifications
19. **`ResumeDraft`**: Interactive resume builder draft JSON and layout state
20. **`ResumeVersion`**: Saved version history snapshots for resume drafts
21. **`SavedJob`**: Candidate bookmarked jobs
22. **`CompanyBillingSubscription`**: Recruiter plan subscription state
23. **`SeekerBillingSubscription`**: Job Seeker Pro subscription state
24. **`SessionRound`**: Assessment round definition (`MCQ`, `Coding`, `Interview`) inside a session
25. **`MCQQuestion`**: Technical multiple-choice question bank
26. **`CodingProblem`**: Coding problem statement, test cases, and starter code
27. **`ApplicantRoundAttempt`**: Candidate test round attempt, token, answers, and score
28. **`SeekerMockAttempt`**: Seeker self-practice mock interview attempt
29. **`SubscriptionPlan`**: Master plan tiers and feature quotas
30. **`MarketRegionConfig`**: Geographical market trend and salary benchmark configs
31. **`SalaryTimelineConfig`**: Experience vs. salary trajectory config
32. **`GrowthSkillFallback`**: Fallback skill growth data
33. **`LocationLookup`**: Standardized Indian city/state lookup table
34. **`SupportTicket`**: Customer support and appeal tickets
35. **`Review`**: Public and company/session reviews
36. **`AdminBanLog`**: Moderation ban/unban audit log
37. **`GeminiProject`**: Google Gemini project grouping for quota management
38. **`GeminiApiKey`**: Rotation pool entries for Google Gemini API keys
39. **`AgentModelConfig`**: Per-agent dynamic LLM model configuration
40. **`GroqApiKey`**: Rotation pool entries for Groq Cloud API keys
41. **`AdminAuditLog`**: Superadmin operational audit trail
