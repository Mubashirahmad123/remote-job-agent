# ADR-0007: Isolate users with PostgreSQL row-level security and a restricted role

**Date**: 2026-12-25 (records a decision in `USER_PRODUCT.md` §2)
**Status**: proposed — built and listed there as confirmed, but no owner confirmation is recorded
**Deciders**: not recorded; owner to confirm

## Context

All users share one database. One forgotten `WHERE workspace_id = ...` would
show one user's CV or jobs to another.

## Decision

Every query filters by the workspace taken from the session. PostgreSQL also
enforces it: tables with user content have row-level security, `ENABLE` and
`FORCE`, and return nothing when no workspace is set. The workspace is set for
one transaction only (`api/user_product/database.py:44-50`). The app uses a role
that is not a superuser, not the table owner and cannot bypass the rules
(`setup_user_db.py:86-94`). Migrations use a separate privileged role.

`user_accounts`, `workspaces`, `user_sessions` and `account_tokens` have no such
rules, because sign-in and email links read them before a workspace is known.

## Alternatives Considered

The documents do not record other options. These are listed for comparison.

### Filters in the application only
- **Pros**: simpler; also works on SQLite.
- **Cons**: one mistake exposes data.
- **Why not**: §2 requires the database to enforce the boundary as well.

### One database or schema per user
- **Pros**: stronger separation.
- **Cons**: migrations and connections grow with every user.
- **Why not**: §2 chooses shared tables with an immutable `workspace_id`.

## Consequences

### Positive
- A missing filter returns no rows instead of another user's rows.
- `tests/test_user_product_postgres.py` checks this with a restricted role in CI.

### Negative
- SQLite tests cannot prove isolation. Each new table needs its own policy and test.
- The worker must handle each workspace in its own context.

### Risks
- Nothing checks the role at start-up. A superuser URL turns the protection off silently (T3).
- The app role can set any workspace, so this does not stop SQL injection or a taken-over server (T4).
- The four tables above depend on correct queries alone.
