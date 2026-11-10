# Inspector feedback — iteration 1

Verdict: **FAIL**

## Blocking issue

The Builder commit `d0959487992c32f7bef70eeed21d9969924747a6` is not
self-contained. It imports user-product foundation modules (including OCI
adapter modules) and adds migration `0005_workspace_jobs_runs_materials.py`,
which depends on migration `0004_lifecycle_email_outbox`; the required modules
and migrations `0001`–`0004` are present only as staged, uncommitted files.
A clean checkout at the Builder commit cannot import the app or resolve the
migration chain. Focused tests passed only because the current worktree supplied
those unstaged dependencies.

## Verification reported by independent review

- `python -m pytest tests/test_user_product_eligibility.py tests/test_user_product_jobs_materials_api.py tests/test_user_product_auth_api.py` — 11 passed.
- `python -m pytest tests/test_user_product_postgres.py tests/test_api_auth_hardening.py` — 32 passed, 1 skipped; PostgreSQL integration skipped because no test URL was configured.
- `git diff --check d0959487992c32f7bef70eeed21d9969924747a6^ d0959487992c32f7bef70eeed21d9969924747a6` — passed.

## Required follow-up

Commit the directly required foundation modules, migrations, and dependency
manifest changes as a separate iteration without including unrelated files or
secrets. Then verify app imports, migration history, focused tests, and CI
PostgreSQL test configuration from the resulting committed tree. Live
PostgreSQL RLS behavior remains unverified locally and must remain explicitly
reported as such.
