# Goal: Connect profile policy to isolated user work

## User Request

Complete profile policy and connect it to user-scoped jobs, runs, matching,
and materials.

The user selected a bounded first milestone: implement isolated user-owned
stored jobs/runs/matches/material records and profile-driven evaluation and
materials APIs without invoking the legacy scraper or live provider. For
materials, add an injectable generator seam that fails closed when no adapter
is configured.

## Refined Goal

Complete the user product's versioned profile policy and use it as the
authenticated, workspace-scoped input to stored job evaluation. Implement
workspace-owned persistence and API contracts for jobs, runs, match evidence,
and material records so user data cannot cross workspace boundaries. Keep
legacy personal-agent scraping, provider-backed live generation, CV upload,
and object storage outside this milestone; any absent generator must fail
closed rather than falling back to owner credentials or shared pipeline state.

## Acceptance Criteria

- [ ] Profile policy captures the documented user-confirmed eligibility and
      preference fields: profession/roles, experience and confirmed skills,
      residence and work rights, remote work countries, relocation and
      sponsorship, constraints/learnable gaps/avoided stacks, employer and
      industry preferences, timezone, and shortlist limit. It distinguishes
      eligibility requirements from preferences and never infers policy from
      CV facts.
- [ ] Profile API and onboarding UI validate, load, and save the complete
      policy as immutable workspace-scoped versions; old versions remain
      readable and failed saves never show success.
- [ ] User-owned job observations, run records, match decisions/evidence, and
      material records have PostgreSQL persistence, migrations, repositories,
      and authenticated APIs. Effective workspace identity is derived only
      from the user session, never a request-supplied workspace identifier.
- [ ] A user can evaluate only their own stored jobs against their current
      profile. Results preserve profile and job-observation provenance and
      expose eligibility as `pass`, `fail`, or `unknown` with reasons. Runs and
      results are persisted with truthful completion/error states.
- [ ] Material records are workspace-scoped and reviewable. Generation uses
      an injectable boundary; without a configured provider adapter it returns
      an explicit unavailable response and never uses personal-agent
      credentials, files, or pipeline.
- [ ] Tenant-owned tables enforce PostgreSQL RLS with `ENABLE` and `FORCE`;
      integration coverage proves a non-owner, non-superuser runtime role
      cannot read or modify another workspace's jobs, runs, matches, or
      materials, and missing workspace context fails closed.
- [ ] Focused unit/API tests cover profile validation/versioning, two-user
      isolation, eligibility provenance, run completion/failure, material
      ownership, and generator-unavailable behavior. Existing personal-agent
      tests remain unchanged and relevant regressions pass.
- [ ] Onboarding remains keyboard-accessible and responsive, with explicit
      load/save/error states and no false success messaging.

## Scope Boundaries

**In scope:**
- Complete profile policy schema, versioned persistence/API, and onboarding UI.
- Workspace-scoped stored job observations, evaluation runs, match evidence,
  and material records/API.
- Profile-driven evaluation using the existing pure eligibility seam and
  evidence-led decisions.
- PostgreSQL migrations, RLS, repositories, and focused two-workspace tests.
- Injectable material generator interface that fails closed when unavailable.

**Out of scope:**
- Legacy/shared scraper integration or starting live scraping.
- Live provider generation, Vault retrieval/validation, and OCI Email/Vault
  deployment adapters.
- CV upload/parsing, active CV selection, OCI Object Storage, and artifact
  downloads.
- Full cache/queue/budget/background-worker implementation beyond persisted
  run records for this milestone.
- Broad user-product release readiness; unrelated pre-existing worktree
  changes must be preserved and must not be reverted or included in this
  iteration's commit unless directly required by this goal.

## Applicable Project Conventions

**Quality gate command:**
- Focused user-product pytest files first, then `python -m pytest tests/` if
  targeted checks pass and runtime permits.
- `npm test --prefix tests/e2e` for existing dashboard behavior if frontend
  changes affect shared UI.
- PostgreSQL integration tests against migrated PostgreSQL; do not treat
  SQLite-only tests as proof of RLS.

**Commit convention:**
- Repository convention: concise lowercase summaries, area prefix when useful.
- Goal workflow marker: Builder `type(scope): [B] description`; Inspector
  `chore(scope): [I] description`.
- Include the repository-required `Co-authored-by: Copilot
  <223556219+Copilot@users.noreply.github.com>` trailer and the goal workflow's
  `Assisted-by:` trailer when committing. Do not amend existing commits.

**Guidelines:**
- `AGENTS.md`, `CONTRIBUTING.md`, `USER_PRODUCT.md`, and migration guidance in
  `migrations/user_product/README.md`.

**Rules:**
- Preserve the personal `main` workflow and all existing uncommitted changes.
- Keep user-product persistence PostgreSQL-only in production; derive workspace
  solely from authenticated identity and use transaction-local RLS context.
- Never fall back to owner data, credentials, or personal pipeline.
- Prefer focused tests; no new dependencies unless necessary.
