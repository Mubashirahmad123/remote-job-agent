# ADR-0009: Auto-Apply may submit by itself, with consent and limits

**Date**: 2026-12-24
**Status**: accepted — "owner decision, 2026-12-24" in `USER_PRODUCT.md` §5 and `SKILLS.md` §2
**Deciders**: owner

## Context

The personal agent never submits: its kill switch stays and a person reviews
each application. Users of the product want matching jobs applied to for them. A
sent application cannot be recalled.

## Decision

The user product may submit an application without a review of each one, only for
a user who turned it on and consented, and within that user's daily limit. It
never passes a CAPTCHA or a question the user has not answered. It must never
send one posting twice. The personal agent's rule does not change.

The code adds a server switch, `USER_AUTO_APPLY_ENABLED`, which is off unless set
to `true`; a limit of 1 to 25 a day, 5 by default; a list of allowed hiring
sites; and a minimum fit score. Unknown eligibility is included only if the user
chooses it.

## Alternatives Considered

### Review every application first
- **Pros**: nothing goes out unseen.
- **Cons**: slower; the user must be present.
- **Why not the default**: the owner decided Auto-Apply may send by itself.
  `FEATURE_IDEAS.md` §2 plans review as a setting; making it the default needs a
  new owner decision.

### Fill the form only, as the personal agent does
- **Pros**: the safest choice.
- **Cons**: the user still sends each one.
- **Why not**: it does not meet the decision above.

## Consequences

### Positive
- Suitable jobs are applied to without daily work by the user.
- Unclear cases stop and ask instead of guessing.

### Negative
- A mistake reaches a real employer in the user's name.

### Risks
- An AI-written cover letter can be sent unread
  (`api/user_product/apply_service.py:367-383`). The consent text mentions only
  the CV. This record does **not** claim the owner approved that; it is an open
  question (T23, T27).
- A fake job can collect a CV and saved answers (T24).
- No real application has been sent, so live behaviour is unproven.

Controls, tests and gaps: [threat model](../USER_PRODUCT_THREAT_MODEL.md) §4.5.
