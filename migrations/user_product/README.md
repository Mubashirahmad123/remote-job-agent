# User-product migrations

`feat/users` uses a PostgreSQL database that is separate from the personal
agent's SQLite files. Run `alembic -c alembic-user.ini upgrade head` with the
privileged migration role; the application role must not own tables or bypass
row-level security.

The first migration establishes the ownership root and enables RLS for the
first tenant-owned table. Request transactions set `app.workspace_id` with
PostgreSQL `SET LOCAL` through `api.user_product.database.UserDatabase`.

`user_sessions` and `account_tokens` record `workspace_id` for audit
attribution but intentionally do not have RLS policies: their token-hash lookup
must happen before the server can establish a workspace context. They have no
workspace-scoped query API and are accessed only by server code using an
unpredictable, SHA-256-hashed opaque capability.

The PostgreSQL integration test verifies row isolation for every tenant-owned
table currently carrying an RLS policy: `profile_versions`,
`workspace_integrations`, `lifecycle_email_outbox`, `job_observations`,
`evaluation_runs`, `match_evidence`, `material_records`,
`workspace_scrape_runs`, and `user_cvs`. The five job, run, match, and material tables use both
`ENABLE` and `FORCE ROW LEVEL SECURITY`. The test uses a temporary runtime role
that is neither a superuser, table owner, nor `BYPASSRLS` role; it exercises
cross-workspace reads, writes, and missing transaction-local workspace context.

CI runs the migrations and test against a disposable PostgreSQL service. To
run it locally, apply the migrations with `USER_DATABASE_URL`, then set
`USER_PRODUCT_TEST_ADMIN_URL` to a disposable asyncpg URL and run
`python -m pytest tests/test_user_product_postgres.py -q`. The test creates and
removes uniquely named fixture roles and account/workspace records. SQLite
unit/API tests are not evidence of PostgreSQL RLS behavior.

`job_observations` and `match_evidence` are immutable snapshots. An evaluation
run records its state and source profile version; each result references the
exact job observation and profile version. Material records are workspace
scoped and reviewable. The generation API requires an explicitly injected
adapter; without one it returns an unavailable response and never attempts to
load personal-agent credentials or invoke the legacy pipeline.

Lifecycle email requests are committed to the outbox in the same transaction
as account creation or reset initiation. The queue stores only account/workspace
references and delivery state; each delivery attempt mints a fresh raw token
in memory while PostgreSQL retains only its hash. Delivery is at-least-once:
the sender adapter must tolerate duplicate emails, and an expired worker lease
can cause a prior link to be superseded on retry.

`python deliver_outbox_worker.py --workspace <workspace-uuid> --max-messages 5`
delivers a bounded batch for one workspace using the same PostgreSQL runtime
role, RLS context, and OCI Email Delivery adapter as the API. Supply the
workspace UUID from trusted deployment orchestration; the command deliberately
does not enumerate tenants or bypass RLS. A scheduler must invoke it for each
workspace that needs retry delivery. The deployment must provide
`USER_DATABASE_URL`, the OCI email settings, and `USER_PRODUCT_PUBLIC_URL`;
these values are intentionally not populated in the repository.

This coverage proves database behavior for the current schema only. New
workspace-owned tables, worker access, caches, and storage still need their own
RLS and cross-workspace integration tests before those features are enabled.
