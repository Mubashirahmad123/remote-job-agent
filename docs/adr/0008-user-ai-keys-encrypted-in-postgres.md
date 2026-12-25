# ADR-0008: Store users' own AI keys encrypted in PostgreSQL

**Date**: 2026-12-25 (records what the code does since 2026-12-25, commit `1e0f41169`)
**Status**: proposed — it differs from the plan in `USER_PRODUCT.md` §2, and no owner confirmation is recorded
**Deciders**: not recorded; owner to confirm

## Context

Each user brings their own AI key, so nobody spends the owner's quota.
`USER_PRODUCT.md` §2 plans to keep these keys in OCI Vault, with only a reference
in PostgreSQL. The Vault adapter can write a key but cannot read one back
(`api/user_product/oci_vault.py:188-189`), so drafts cannot use it. §6 describes
encrypted storage in PostgreSQL instead.

## Decision

Keys are encrypted with AES-256-GCM and stored in `workspace_integrations`. The
master key is `USER_SECRET_KEY` in the server environment. Each value is bound
to its workspace and provider (`api/user_product/local_custody.py:31-48`). The API never returns a key.
When `USER_SECRET_KEY` is unset, the Vault adapter is tried. With neither, saving
a key answers `503`.

## Alternatives Considered

### OCI Vault, as planned in §2
- **Pros**: the master key stays out of the app server; the service can audit use.
- **Cons**: reading back is not built, and it ties the product to OCI.
- **Why not**: it cannot support drafting today. It remains the written plan.

### The operator's own AI key for everyone
- **Pros**: easier for users.
- **Cons**: users would spend the owner's quota.
- **Why not**: §2 and §3 forbid it.

## Consequences

### Positive
- Drafting works without a cloud vault.
- A copied database does not reveal keys, and a value copied to another workspace does not decrypt.

### Negative
- The operator can decrypt every key.
- Losing `USER_SECRET_KEY` makes every key unreadable.

### Risks
- One key protects everyone, with no key ID or rotation procedure (T16).
- §2 and §6 of `USER_PRODUCT.md` now disagree. The owner must choose: accept this,
  or treat it as a step towards OCI Vault.
