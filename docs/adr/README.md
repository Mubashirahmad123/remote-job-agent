# Architecture Decision Records

Records 0001 to 0005 come from making the matching pipeline evidence-based.
Records 0006 onwards are about the multi-user product; its risks are in the
[threat model](../USER_PRODUCT_THREAT_MODEL.md). Numbered sequentially;
supersede rather than edit `accepted` records. `proposed` means the owner has not
confirmed it, even where the code already works that way.

| ADR | Title | Status | Date |
|-----|-------|--------|------|
| [0001](0001-append-only-pipeline-ledger.md) | Append-only SQLite per-job funnel ledger | accepted | 2026-10-31 |
| [0002](0002-board-status-taxonomy.md) | Board status taxonomy replaces ok/empty/error/skipped* | accepted | 2026-10-31 |
| [0003](0003-shadow-profile-wiring.md) | Shadow matcher profile wiring and health logging | accepted | 2026-10-31 |
| [0004](0004-senior-label-is-review-not-rejection.md) | "senior" is a REVIEW, not a hard rejection | accepted | 2026-11-02 |
| [0005](0005-jobicy-jobgeo-is-not-worker-permission.md) | Jobicy `jobGeo` is not worker permission — delete the dead branch | accepted | 2026-11-02 |
| [0006](0006-separate-user-product-and-database.md) | Separate user product and database from the personal agent | proposed | 2026-12-25 |
| [0007](0007-postgres-row-level-security-restricted-role.md) | PostgreSQL row-level security with a restricted role | proposed | 2026-12-25 |
| [0008](0008-user-ai-keys-encrypted-in-postgres.md) | Users' own AI keys encrypted in PostgreSQL | proposed | 2026-12-25 |
| [0009](0009-auto-apply-may-submit-with-consent.md) | Auto-Apply may submit by itself, with consent and limits | accepted | 2026-12-24 |
