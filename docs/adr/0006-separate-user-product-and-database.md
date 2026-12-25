# ADR-0006: Keep the user product and its database separate from the personal agent

**Date**: 2026-12-25 (records a decision written on 2026-10-15)
**Status**: proposed — `USER_PRODUCT.md` §2 lists it as confirmed, but does not say the owner confirmed it, and the matching release gate in §5 is open
**Deciders**: not recorded; owner to confirm

## Context

`main` is the owner's personal job agent. It uses the owner's CV, Google Sheet,
API keys and developer-only filters. Another person's CV must not be judged by
those rules or touch that data (`USER_PRODUCT.md` §1).

## Decision

The user product is a separate product on `feat/users`, with its own PostgreSQL
database, login, cookies and `/api/user/v1/*` routes. It never falls back to the
owner's data, files or keys, and it is not merged into `main`.

In the code: `api/user_product/database.py:28-41` accepts only
`USER_DATABASE_URL` with PostgreSQL, and `api/user_product/llm.py:99-119` uses
only the user's own AI key.

## Alternatives Considered

### Add CV upload to the personal agent
- **Pros**: least work.
- **Cons**: other people's CVs would meet the owner's rules, data and keys.
- **Why not**: `USER_PRODUCT.md` §1 rejects it for that reason.

### One self-hosted copy per user
- **Pros**: strong separation between users.
- **Cons**: each user must run and update a server.
- **Why not**: §3 raises it as a question; §2 chooses a shared hosted service. No further reason is recorded.

## Consequences

### Positive
- A missing setting stops the user product instead of using the owner's data.
- The owner's agent can keep its personal rules.

### Negative
- Two logins, two data stores and some repeated features.

### Risks
- The separation is not complete: both run in one process and one web origin
  (`api/app.py:506-511`). See T37 in
  [the threat model](../USER_PRODUCT_THREAT_MODEL.md). Whether to deploy them
  apart is still open.
