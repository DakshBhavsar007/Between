# Between — Application Flow & Architecture Document

> **Version:** 1.1.0
> **Updated:** 2026-12-10
> **Status:** Active — Aligned with Production Codebase (`https://between.indevs.in/`)
> **Parent Documents:**
> - [`README.md`](../README.md) — Platform overview, setup, agents, API reference
> - [`SECURITY.md`](../SECURITY.md) — Security policy & privacy controls
> **Audience:** Engineering, QA, Product — anyone building, testing, or reviewing the platform

---

## 1. Document Purpose

This document maps every core user journey and backend pipeline in **Between** using Mermaid diagrams.

---

## 2. Platform Overview — System Context

```mermaid
flowchart TD
    S([Job Seeker]) --> FE[React 18 + Vite 8 Frontend\nVercel Static Prerender + SPA]
    R([Recruiter]) --> FE
    D([Developer]) --> FE

    FE -->|REST JSON over HTTPS| DJ[Django 5 Backend\napi.between.indevs.in]

    DJ -->|ORM queries| PG[(Neon PostgreSQL\n41 Models)]
    DJ -->|Semantic embeddings| VDB[(ChromaDB / Embeddings)]
    DJ -->|Rate limits, bans, JWT blacklist| RD[(Redis Cache & Broker)]
    DJ -->|Async tasks| CEL[Celery Workers\nprocess_resume_batch · Google Sync]
    DJ -->|Subscriptions| RP[Razorpay Gateway]
    DJ -->|Transactional Emails & OTP| COM[Brevo Email + 2Factor SMS]

    CEL -->|Multi-Agent Pipeline| AG[Between AI Agents\nParser · Matcher · ATS · Enhancer · Interview]
    AG -->|API key rotation + failover| ROT[RotateLLMClient]
    ROT -->|Primary| GEM[Google Gemini API]
    ROT -->|Fallback| GRQ[Groq / Ollama]
```

---

## 3. Job Seeker Journey (`/jobs/*` & `/resume-builder`)

```mermaid
flowchart TD
    START([New Seeker\nVisits Between]) --> BROWSE

    BROWSE{Public Entry?} -->|Resume Builder| RB[/resume-builder\nPublic SEO Landing + 7 Templates/]
    BROWSE -->|Jobs Portal| JB[/jobs · /jobs/search · /jobs/companies/]
    BROWSE -->|Register / Login| REG[/jobs/register or Google/GitHub OAuth/]

    REG --> PROF[Complete Profile & Upload Resume PDF/DOCX]
    PROF --> PARSE[ResumeParsingAgent + SkillNormalizationAgent\nAuto-syncs Skills & Experience]

    PARSE --> GAP[Open Job Detail /jobs/:jobId\nView Skills Gap Analysis]
    RB -->|Sign in on action| EDITOR[/resume-builder/edit/:resumeId\nDrafts · Versions · ATS Check · ReportLab PDF/]

    GAP --> APPLY[/jobs/apply/:jobId\nWrite Cover Letter with AI + Submit/]
    APPLY --> TRACK[/jobs/applications\nTrack Status Pipeline/]

    TRACK --> ROUND{Recruiter Advances Round?}
    ROUND -->|MCQ / Coding / Interview| TEST[/test/entry -> MCQ -> Coding -> AI Interview/]
    ROUND -->|Hired| OFFER[Download & Accept Offer Letter]
```

---

## 4. Recruiter Journey (`/dashboard/*`)

```mermaid
flowchart TD
    START([Recruiter Visits Between]) --> AUTH[/login or Google/GitHub OAuth/]
    AUTH --> DASH[/dashboard\nProtectedRoute Verified/]

    DASH --> SESS[/dashboard/sessions/new\nCreate Session + AI JD Generator + Rounds Config/]
    SESS --> INGEST{Ingestion Mode}
    INGEST -->|Single / ZIP| UP[POST /api/v1/ingest/upload or /zip]
    INGEST -->|Google Workspace| GSYNC[Sync Gmail · Drive Folder · Google Form]

    UP & GSYNC --> CEL[Celery Worker: process_resume_batch\nParses + Normalizes + Matches]
    CEL --> REVIEW[/dashboard/sessions/:id\nCandidate Pipeline · Match Score · Clusters/]

    REVIEW --> CHAT[/dashboard/ai-recruiter\nNatural Language Pool Search/]
    REVIEW --> ACT{Candidate Decision}
    ACT -->|Forward| RND[Send Assessment Round Test Token]
    ACT -->|Hire| HIR[Upload Offer Letter up to 10MB + Notify Seeker]
```

---

## 5. Resume Upload, ATS Evaluation & Builder Export Flow

```mermaid
flowchart TD
    A([Candidate uploads PDF/DOCX/TXT]) --> B{Client & Server\nValidation <= 10MB}
    B -->|Invalid| C[400 Error Returned]
    B -->|Valid| D[POST /api/v1/seeker/resume/upload\nor /drafts/import-file]

    D --> E[ResumeParsingAgent extracts sections\nSkillNormalizationAgent maps canonical taxonomy]
    E --> F[ATSCompatibilityAgent computes\nFormatting, Structure & Keyword Score]
    F --> G[Sync to ResumeDraft / Seeker Profile]
    G --> H[Export selectable multi-page PDF via ReportLab\nresume_pdf_renderer.py]
```

---

## 6. Candidate Assessment Round Flow (`/test/*`)

```mermaid
sequenceDiagram
    actor Candidate
    participant FE as React Frontend (/test/*)
    participant DJ as Django Backend
    participant SB as Piston / Wandbox Sandbox
    participant AG as Interview Agent

    Candidate->>FE: Open /test/entry?token=...
    FE->>DJ: POST /api/v1/test/validate-token
    DJ-->>FE: Context & Assigned Rounds

    alt MCQ Round (/test/mcq)
        FE->>DJ: GET /api/v1/test/mcq-questions
        Candidate->>FE: Submit answers
        FE->>DJ: POST /api/v1/test/submit-mcq
    else Coding Round (/test/coding)
        FE->>DJ: GET /api/v1/test/coding-problems
        Candidate->>FE: Run code against test cases
        FE->>DJ: POST /api/v1/test/run-code
        DJ->>SB: Execute inside remote sandbox
        SB-->>DJ: stdout / stderr / test pass count
        FE->>DJ: POST /api/v1/test/submit-coding
    else AI Interview Round (/test/interview)
        FE->>DJ: GET /api/v1/test/interview-questions
        loop Conversational Turns
            Candidate->>FE: Audio STT / text response
            FE->>DJ: POST /api/v1/test/submit-interview-answer
        end
        FE->>DJ: POST /api/v1/test/finalize-interview
        DJ->>AG: Compute evaluation scorecard
        AG-->>DJ: Scorecard & feedback saved
    end
```

---

## 7. Authentication, Route Protection & Crawler Isolation Flow

```mermaid
flowchart TD
    REQ([Incoming Request]) --> VERCEL{Vercel Edge Routing}

    VERCEL -->|Static public route\ne.g. / /about /resume-builder /jobs| PREREND[Serve Prerendered .html\nindex, follow + self-canonical + full H1/DOM]
    VERCEL -->|Private / Auth prefix| HDR[Add HTTP X-Robots-Tag: noindex, nofollow\nRewrite internally to /_spa.html]
    VERCEL -->|Dynamic / 404 route| SPA[Rewrite to neutral /_spa.html\nNo conflicting homepage canonical]

    HDR & SPA --> CLIENT{Client Route Guard}
    CLIENT -->|Recruiter /dashboard/* without valid vish_jwt| RLOG[Redirect to /login]
    CLIENT -->|Seeker private route without valid vish_seeker_token| SLOG[Redirect to /jobs/login]
    CLIENT -->|Logout / Ban Event| BLK[Redis Token Blacklist / AdminBanLog\nAtomic transaction.on_commit cache clear]
```

---

## 8. Related Documents

| Document | Purpose |
|----------|---------|
| [`README.md`](../README.md) | Platform overview, architecture, agents, Quick Start |
| [`SECURITY.md`](../SECURITY.md) | Vulnerability disclosure policy & implemented controls |
| [`testing/system_inventory.md`](./system_inventory.md) | Complete module, ORM model, Celery task, and route inventory |
| [`testing/manual_testing_guide.md`](./manual_testing_guide.md) | Step-by-step QA verification guide |
