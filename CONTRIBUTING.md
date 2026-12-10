# Contributing to Between

Thank you for your interest in contributing to **Between — Multi-Agent AI Recruiting & Resume Intelligence Platform**! We welcome contributions from developers, designers, recruiters, and AI engineers.

---

## Code of Conduct

By participating in this project, you agree to abide by our Code of Conduct:
- Be respectful, constructive, and inclusive.
- Keep discussions professional and focused on technical quality.
- Report inappropriate behavior to the project maintainers.

---

## How Can I Contribute?

### 1. Reporting Bugs
- Search existing [GitHub Issues](https://github.com/DakshBhavsar007/Between/issues) before opening a new one.
- Include details about your environment (OS, Python/Node versions), reproduction steps, and error logs.

### 2. Reporting Security Vulnerabilities
- **Do NOT open a public GitHub Issue** for security vulnerabilities.
- Follow the responsible disclosure process in [SECURITY.md](./SECURITY.md).

### 3. Suggesting Enhancements
- Explain the behavior you want to add or improve and why it helps users.
- Provide screenshots or reproduction notes for UI/UX suggestions.

### 4. Submitting Code Changes
- Fork the repository and create a branch from `main`.
- Use clear branch naming conventions:
  - `feature/your-feature-name` for new features
  - `bugfix/issue-description` for bug fixes
  - `docs/update-info` for documentation changes
  - `security/fix-description` for security patches
- Write conventional commit messages (`feat:`, `fix:`, `docs:`, `security:`, `refactor:`, `test:`).
- Fill out the PR template ([`.github/pull_request_template.md`](./.github/pull_request_template.md)) completely.

---

## Development Setup

See [README.md](./README.md) for detailed instructions.

### Prerequisites
- **Python 3.10+** (Backend)
- **Node.js 20+** (Frontend & SSR build prerendering; CI uses Node 22)
- **Redis** & **PostgreSQL** (local or managed)
- **ChromaDB** (optional for non-vector workflows)

### Quick Start (Windows)
```cmd
run.bat
```
Boots Redis (if available locally), Django Backend (`:8000`), Vite Frontend (`:5173`), and the Celery worker.

---

## Backend Guidelines

- Follow PEP 8 and avoid circular imports across Django modules.
- Place new API views under `backend/api/views/` (or `backend/api/views/developer/`) and register routes in `backend/api/urls.py`.
- Add new AI/ML agents in `backend/agents/` using `RotateLLMClient` in `backend/agents/llm.py`.
- Use `@csrf_exempt` strictly on stateless API endpoints, never on Django admin views.
- Normalize email comparisons with `.strip().lower()`.
- Keep Redis checks fail-closed with clean DB fallbacks inside `try/except` blocks.
- Add tests under `backend/tests/` and verify syntax with:
  ```bash
  python -m compileall backend/
  python manage.py test tests
  ```

### Environment Variables
- **Never commit secrets or `.env` files.**
- Wrap `.env` values containing `#` in double quotes (e.g., `ADMIN_PASSWORD="Pass#word"`).
- Update `backend/.env.example` or `frontend/.env.local.example` when introducing new variables.

---

## Frontend Guidelines

- Use React functional components and hooks.
- Style with Tailwind CSS utility classes matching existing light/dark theme tokens.
- Keep global auth/app state in `frontend/src/stores/` (`zustand`) and async API data fetching via TanStack React Query.
- Organize pages by portal under `frontend/src/pages/`:
  - `pages/admin/` — Admin moderation panel
  - `pages/developer/` — Developer portal pages
  - `pages/seeker/` — Seeker account, billing, notifications
  - `pages/user/` — Job search, company explorer, resume builder & editor
  - `pages/test/` — Candidate assessment rounds (MCQ, Coding, Interview)
  - `pages/public/` — Public marketing and legal pages (About, Terms, Contact, Refund)
- When adding or modifying public routes:
  - Update `frontend/src/seo/routeMeta.js` (`INDEXABLE_PUBLIC_ROUTES` or `NOINDEX_PREFIXES`).
  - Keep `frontend/public/sitemap.xml` and `frontend/vercel.json` aligned (indexable public routes vs. `X-Robots-Tag: noindex, nofollow` headers).
  - Verify static SSR prerendering and ESLint before pushing:
    ```bash
    cd frontend
    npm run build
    npm run lint
    ```

---

## Pull Request Checklist

- [ ] Code follows project style guidelines
- [ ] Frontend build + SSR prerendering passes (`cd frontend && npm run build`)
- [ ] Backend syntax check (`python -m compileall backend/`) and relevant tests pass
- [ ] New public/private routes include proper SEO metadata, canonicals, or `noindex` guards
- [ ] Documentation and `.env.example` / `.env.local.example` updated when needed
- [ ] No secrets, API keys, or credentials committed

---

## Project Architecture Reference

| Directory | Purpose |
|-----------|---------|
| `backend/agents/` | 20 AI/ML & PDF rendering modules (`parsing`, `matching`, `ats_*`, `chatbot`, `interview`, `llm`) |
| `backend/api/views/` | REST API endpoints grouped by domain + `developer/` portal views |
| `backend/api/services/` | Email (Brevo), SMS (2Factor), ATS import, Piston code sandbox, notifications |
| `backend/api/decorators.py` | JWT auth, API key auth, rate limiting, ban checks |
| `backend/workers/` | Celery async tasks (`process_resume_batch`, Google syncs, match recalculation) |
| `backend/tests/` | Django & ML tests (`test_admin.py`, `test_dynamic_configs.py`, `test_ml_accuracy.py`, `test_twofactor.py`) |
| `frontend/src/pages/` | 68 page files organized across portals |
| `frontend/src/components/` | 118 reusable components (`RouteSEO`, `ProtectedRoute`, `SeekerProtectedRoute`, etc.) |
| `frontend/src/seo/` & `frontend/scripts/` | Centralized SEO metadata registry & Vite SSR prerender pipeline |
| `frontend/src/stores/` | Zustand state management |

---

*Thank you for contributing to Between!*
