# Skills — what the user product needs, and where

Written 2026-12-24 for branch `feat/users`, from [USER_PRODUCT.md](USER_PRODUCT.md)
(the scope) and the code on this branch (the current state).

A skill is an instruction file the coding agent loads before a certain kind of
work. This file says which skill to load for which part of the project. If this
file and `USER_PRODUCT.md` disagree about scope, `USER_PRODUCT.md` wins.

**How to use it:** find your task in §2, load the "Load first" skills, do the
work, then load the §1 skills that apply before calling it done. Load only what
the row names.

Every skill named in §1–§4 is installed on the owner's machine, not stored in
this repo. Another machine or CI will not have them. §5 lists skills that do not
exist yet.

## 1. Skills for every task

| Skill | When |
|---|---|
| `token-efficiency` | Whole session: targeted reads and searches instead of whole files. Never shorten a failing test's output to save tokens |
| `ponytail` | Whole session: the smallest change that fully solves the task. Never a reason to skip RLS, CSRF, validation or tests |
| `karpathy-guidelines` | Before editing: state assumptions, touch only what the task needs |
| `tdd-workflow` | New behaviour or a bug fix: failing test first |
| `security-review` | Any diff touching auth, tenancy, uploads, secrets or cookies |
| `code-review` | Before merging any diff |
| `verification-before-completion` | Before saying something works |
| `conventional-commit-review` | Checking a commit message; keep this repo's short lowercase style from `AGENTS.md` |

### Planning, architecture and team

| Skill | When |
|---|---|
| `dev-team` | Before a new feature: PM, Architect, Developer and QA views in one session. Runs four subagents, so use it for features, not small fixes |
| `architecture` | Comparing options or evaluating a design, such as which queue runs scraping |
| `architecture-patterns` | Structuring the code: adapters, services, repositories |
| `architecture-decision-records` | Recording the decision in `docs/adr/` |
| `improve-codebase-architecture` | Finding refactors, mainly in `packages/core/`. You must start it yourself; the agent cannot |

### Postgres

| Skill | When |
|---|---|
| `supabase-postgres-best-practices` | Before any table, migration, RLS policy or query change |
| `postgres-patterns` | Index choice, slow queries, schema design |

### Testing

| Skill | When |
|---|---|
| `testing-strategy` | Deciding what to test for a feature |
| `tdd-workflow` | Writing the failing test, then the code |
| `ai-regression-testing` | After fixing a bug in agent-written code, so it cannot return |
| `e2e-testing` | Playwright browser tests; the existing suite in `tests/e2e/` runs on Node and jsdom |
| `webapp-testing` | Driving the local app with Python Playwright and taking screenshots |
| `browser-qa` | Checking a staging deployment before release |
| `verification-loop` | Full build, test, security and diff check before a PR |

### ECC

ECC is the skill pack several skills here come from, including `tdd-workflow`,
`postgres-patterns`, `fastapi-patterns`, `error-handling`, `e2e-testing`,
`ai-regression-testing` and `verification-loop`. Two more help you use it:

| Skill | When |
|---|---|
| `ecc-guide` | Asking what ECC includes or which part fits a task |
| `ecc-recipes` | Asking which ECC commands to run, and in what order |

## 2. Skills by work item

Status is what the code shows today: **done**, **partial** or **missing**.

### Backend, data and security

| Work item (USER_PRODUCT.md) | Status | Where | Load first |
|---|---|---|---|
| Workspace isolation, RLS, migrations (§2, §3) | partial: covers today's tables | `migrations/user_product/`, `api/user_product/database.py`, `models.py`, `records.py` | `supabase-postgres-best-practices`, `postgres-patterns` |
| Sessions, CSRF, email verification, reset (§2) | done, email not live | `api/user_product/auth.py`, `sessions.py`, `security.py`, `api/routers/user_auth.py` | `secure-coding`, `fastapi-patterns` |
| Rate limits per IP, account and workspace (§2) | partial: auth routes only | `api/ratelimit.py`, `api/routers/user_*.py` | `rate-limiting` |
| CORS allowlist (§2) | partial | `api/app.py` | `cors-configuration` |
| New `/api/user/v1/*` endpoints | ongoing | `api/routers/user_*.py`, `api/user_product/schemas.py` | `fastapi-patterns`, `api-and-interface-design` |
| CV upload and parsing (§3) | partial: upload works, no structured parsing or active CV | `api/user_product/cv_router.py`, `cv_files.py` | `secure-coding`, `fastapi-patterns`, `tdd-workflow`, `ai-regression-testing` |
| Private file storage (§2) | missing: CVs go to local disk | `api/user_product/cv_files.py` | `secure-coding`, `architecture-patterns`, gap: `oci-services` |
| User API keys in OCI Vault (§2) | partial: wired at startup, OCI settings not configured | `api/user_product/oci_vault.py`, `integrations.py`, `secrets.py` | `secure-coding`, `error-handling`, gap: `oci-services` |
| Email delivery and its scheduler (§6) | partial: worker exists, nothing runs it | `deliver_outbox_worker.py`, `api/user_product/email_outbox.py`, `oci_email.py` | `error-handling`, gap: `oci-services` |
| Durable, scheduled scraping (§6) | missing: runs inside the API process | `api/routers/user_scrapes.py`, `api/user_product/scrape_service.py` | `dev-team`, `architecture`, `architecture-patterns`, `error-handling` |
| More job boards (§6) | partial | `api/user_product/scraper_adapters.py` | `error-handling`, `tdd-workflow` |
| Quotas and LLM budgets per workspace (§2) | missing | new, with `api/user_product/` | `rate-limiting`, `supabase-postgres-best-practices` |

### Matching and materials

| Work item | Status | Where | Load first |
|---|---|---|---|
| Matching for software, marketing and sales (§2, §3) | partial | `api/user_product/eligibility.py`, `job_matching.py`, `tools/matching_*.py` | `tdd-workflow`, `testing-strategy`, gap: `matching-evidence-contract` |
| Resume and cover-letter generation (§3) | partial: no adapter configured | `api/routers/user_materials.py`, new adapter | `architecture-patterns`, `error-handling`, gap: `matching-evidence-contract` |
| Moving code into the shared package | ongoing | `packages/core/` | `architecture-patterns`, `ai-regression-testing` |

### Frontend

The frontend is vanilla JS with no build step. Follow [DESIGN.md](DESIGN.md).

| Work item | Status | Where | Load first |
|---|---|---|---|
| Onboarding, settings, account pages (§3) | partial | `frontend/user-*.html`, `frontend/js/user-*.js` | `frontend-design:frontend-design`, `design:ux-copy` |
| CV & Resume Studio, Auto-Apply, Tracker for users (§6) | missing | `frontend/user-dashboard.html`, `frontend/js/user-dashboard.js` | `dev-team`, `api-and-interface-design`, then `frontend-design:frontend-design` |
| Consistent tokens and components (§2) | ongoing | `frontend/css/user-*.css` | `design:design-system` |
| Keyboard, focus, contrast, mobile (§2, §5) | not verified | all `frontend/user-*` pages | `design:accessibility-review` |

Auto-Apply for users must keep the submit kill-switch and human review
(`api/safety.py`). No skill overrides that.

### Testing, release and documents

| Work item | Status | Where | Load first |
|---|---|---|---|
| Two-workspace isolation tests (§5) | partial: no cache, queue or Object Storage tests | `tests/test_user_product_postgres.py` | `testing-strategy`, gap: `tenant-isolation` |
| Full browser flow for two users (§5) | partial | `tests/e2e/user-lifecycle.test.mjs` | `e2e-testing`, `webapp-testing` |
| Docker and OCI deployment (§4) | missing for the user product | `docker-compose.yml`, `Dockerfile`, `deploy/` | `docker-compose-patterns`, gap: `oci-services` |
| Go / no-go before opening to users (§5) | missing | whole branch | `production-audit`, `security-review`, `browser-qa` |
| Decisions, threat model, retention, restore (§4 step 1) | missing for the user product | `docs/adr/`, `deploy/` | `architecture-decision-records` |

## 3. CV upload: fixed 2026-12-24

The upload route no longer uses the operator's AI keys or CV cache, builds
storage paths only from server IDs, and has a migration with RLS and tests in
`tests/test_user_product_cv_api.py`. Files are on local disk (`USER_CV_DIR`)
until Object Storage exists.

Still to do: an upload rate limit and storage quota (`rate-limiting`), and
structured parsing with active-CV selection (`secure-coding`, `tdd-workflow`).

## 4. Order of work

Follows `USER_PRODUCT.md` §4.

| Step | Work | Main skills |
|---|---|---|
| 1 | CV upload fix (done, §3 above); its rate limit and storage quota remain | `secure-coding`, `supabase-postgres-best-practices`, `tdd-workflow` |
| 2 | ADRs, threat model, retention and restore documents | `architecture`, `architecture-decision-records` |
| 3 | Object storage, Vault, email, durable worker, quotas | `dev-team`, `architecture-patterns`, `error-handling`, `rate-limiting` |
| 4 | Matching and materials for marketing and sales | `testing-strategy`, `tdd-workflow` |
| 5 | Onboarding, then CV Studio, Tracker, Auto-Apply | `frontend-design:frontend-design`, `design:accessibility-review` |
| 6 | Isolation proof and release audit | `e2e-testing`, `security-review`, `production-audit` |

## 5. Skills that are missing

No installed skill covers these. They are proposals, so do not try to load them.
Each would live in `.claude/skills/<name>/SKILL.md`.

| Proposed skill | What it would hold | Needed for |
|---|---|---|
| `tenant-isolation` | Checklist for a new tenant table: `workspace_id`, migration, `ENABLE` + `FORCE` RLS, context from the session only, two-workspace test | Every new table, cache, queue or file path |
| `matching-evidence-contract` | `pass`/`fail`/`unknown` rules, version provenance, legacy/shadow labels, never infer work rights | Matching, materials, match UI |
| `oci-services` | Vault, Object Storage and Email Delivery setup, required variables, fail-closed `503` behaviour | Storage, secrets, email, deployment |

Build `tenant-isolation` first, because most of the remaining work adds tables
or files.

## 6. Installed skills that do not fit

- `tanstack-query`, `redux-toolkit`, `shadcn-ui`, `react-vite-dashboard`: the
  frontend has no React and no build step.
- `nodejs-backend-patterns`, `prisma-postgres`: the backend is Python with
  SQLAlchemy and Alembic.
- Supabase-only advice inside `supabase-postgres-best-practices` (`auth.uid()`,
  the `anon` role): this project sets `app.workspace_id` per transaction.
