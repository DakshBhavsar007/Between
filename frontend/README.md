# Between Frontend (`React 18 + Vite 8`)

Web frontend for the **Between** AI recruiting, resume builder, career discovery, developer API, and admin moderation platform (`https://between.indevs.in/`).

## Setup & Scripts

```bash
cd frontend
npm install
cp .env.local.example .env.local
# Configure:
# NEXT_PUBLIC_API_URL=http://127.0.0.1:8000/api/v1
# VITE_GOOGLE_CLIENT_ID=...
# VITE_GITHUB_CLIENT_ID=...
# VITE_GITHUB_REDIRECT_URI=http://localhost:5173/auth/github/callback
npm run dev
```

Available scripts in `frontend/package.json`:
- `npm run dev` — Starts Vite dev server (`http://localhost:5173`)
- `npm run build` — Runs `vite build`, compiles the SSR bundle (`src/entry-prerender.jsx`), and executes `scripts/prerender.mjs` to emit prerendered static HTML + `dist/_spa.html`
- `npm run build:client` — Client-only Vite build without prerendering
- `npm run lint` — Runs ESLint across the frontend codebase
- `npm run preview` — Serves `dist/` locally for testing

## Directory Overview

- `src/App.jsx` — Main React Router v7 configuration (`AppShell` supports `BrowserRouter` in the browser and `StaticRouter` during build-time prerendering)
- `src/seo/routeMeta.js` — Single source of truth for route titles, meta descriptions, self-referencing HTTPS canonicals, robots directives, OG/Twitter tags, and JSON-LD schema
- `src/components/RouteSEO.jsx` & `src/hooks/useDocumentTitle.js` — Head synchronization on client navigation without duplicate meta tags
- `src/components/ProtectedRoute.jsx` & `src/components/SeekerProtectedRoute.jsx` — Token guards for recruiter (`/dashboard/*`) and private seeker (`/jobs/dashboard`, `/jobs/profile`, `/resume-builder/edit/*`, etc.) routes
- `src/pages/` — Portal pages (`public/`, `user/`, `seeker/`, `developer/`, `admin/`, `test/`, and recruiter workspace pages)
- `src/stores/` — Zustand auth & application stores (`authStore`, `seekerAuthStore`, `portalAuthStore`, `adminAuthStore`, `candidateStore`)
- `src/lib/` — `api.js` (public, recruiter, seeker, test clients), `portalApi.js`, `plans.js`, and helpers
- `scripts/prerender.mjs` — Generates static HTML for the 12 public indexable routes and writes `dist/_spa.html` for non-prerendered routes
- `vercel.json` — Explicit rewrites mapping public routes to prerendered `.html` files, fallback to `/_spa.html`, and `X-Robots-Tag: noindex, nofollow` headers on private/auth routes

## Portal & Route Overview

- **Public Marketing, Legal & Discovery Pages (`index, follow`):** `/`, `/resume-builder`, `/jobs`, `/jobs/search`, `/jobs/companies`, `/jobs/trends`, `/developer`, `/about`, `/contact`, `/terms`, `/privacy`, `/refund-policy` (plus dynamic `/jobs/:jobId` and `/jobs/companies/:companyId`)
- **Recruiter Dashboard (`/dashboard/*`):** Sessions, candidate screening & clusters, Smart Analyzer, AI Recruiter chat, settings/billing
- **Job Seeker Private Workspace:** `/jobs/dashboard`, `/jobs/profile`, `/jobs/following`, `/jobs/upload-resume`, `/jobs/apply/:jobId`, `/jobs/applications`, `/jobs/resume`, `/jobs/notifications`, `/jobs/billing`, `/jobs/mock-interview`, `/resume-builder/edit/:resumeId`
- **Developer Portal (`/developer/portal/*`):** Overview, API keys, usage analytics, billing, webhooks, embed widget setup & docs
- **Assessment Engine (`/test/*`):** `/test/entry`, `/test/mcq`, `/test/coding`, `/test/interview`
- **Admin Moderation (`/admin/*`):** `/admin/login`, `/admin/dashboard`
