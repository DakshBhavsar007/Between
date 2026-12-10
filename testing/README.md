# Between Testing & Verification Suite

This directory contains end-to-end verification guides, system architecture inventories, integration walkthroughs, and sample fixtures for the **Between** platform (`https://between.indevs.in/`).

---

## Documentation & Guides

| File | Purpose |
|------|---------|
| [`system_inventory.md`](./system_inventory.md) | Complete module, ORM model (41 models), Celery task, frontend route, and environment variable inventory |
| [`application_flow.md`](./application_flow.md) | Architecture and Mermaid sequence/flow diagrams for Seeker, Recruiter, Developer, SEO/Prerender, Auth, and Interview journeys |
| [`manual_testing_guide.md`](./manual_testing_guide.md) | Step-by-step QA checklist covering local setup, all 4 portals, assessments, billing, webhooks, embed widget, and SEO verification |
| [`testing_verification_flow.md`](./testing_verification_flow.md) | End-to-end production walkthrough script using the sample candidate/company assets in this folder |
| [`google_integrations_testing.md`](./google_integrations_testing.md) | Demonstration & test instructions for Gmail, Google Drive, and Google Forms resume sync |
| [`PROJECT_PRESENTATION_GUIDE.md`](./PROJECT_PRESENTATION_GUIDE.md) | Faculty / industry presentation guide and demo runner (`python testing/run_demo_suite.py`) |

---

## Fixtures & Sample Data

- `sample_mcq_question_paper.txt` — 5 CS/aptitude MCQs for testing Step 3 question extraction on `/dashboard/sessions/new`
- `sample_coding_question_paper.txt` — 2 DSA coding problems (*Two Sum Target*, *Reverse Words in a String*) for coding round upload testing
- `sample_candidates.csv`, `sample_candidates.xlsx`, `sample_candidates.json` — Structured candidate import fixtures
- `sample_peter_parker_resume.pdf`, `stark_enterprises_offer_letter.pdf`, `stark_logo.png`, `seeker_avatar.png` — E2E flow media & PDF assets
- `embed.html` — Local host page fixture for testing the Developer Embed SDK
- `run_demo_suite.py` — Standalone scikit-learn ML benchmark (TF-IDF matching, K-Means clustering, Isolation Forest keystroke demo)
