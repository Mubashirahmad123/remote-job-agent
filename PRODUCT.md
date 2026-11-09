# Product

<!-- impeccable:product-schema 1 -->

## Platform
web

## Users
Remote job seekers managing their own search profile, saved job postings, and
evaluation results in a private workspace.

## Product Purpose
Help each user organize a remote job search around their own confirmed roles,
experience, work eligibility, and preferences.

## Positioning
The product keeps user-confirmed policy separate from CV and job evidence.
Eligibility is reported as pass, fail, or unknown, and each evaluation retains
the profile version it used instead of silently rewriting prior results.

## Operating Context
Users verify an account, define a profile, manage their own saved job postings,
and deliberately evaluate those postings against the latest profile. The
current user-product API accepts manually stored postings; live scraping,
CV upload/parsing, and production OCI wiring are not implemented or verified.
The user dashboard currently provides Command Deck and Curated Jobs, with
unsupported workflows kept unavailable until their user-scoped APIs exist.
Account and dashboard pages support a browser-local light/dark theme preference;
it does not configure or change production services.

## Capabilities and Constraints
- User-product data is workspace-scoped and separate from the personal agent.
- Profile saves create immutable versions; they do not automatically rematch
  jobs.
- The light/dark theme preference is stored in the browser only and is not
  workspace or production configuration.
- The initial supported professions are software/IT, marketing, and sales.
- Existing user APIs support saved jobs, evaluation runs, and evidence-bearing
  results. The first dashboard slice covers manual job entry, saved-job review,
  explicit evaluation, and result inspection.
- The long-term user dashboard should provide user-scoped counterparts to the
  personal dashboard's Command Deck, Scrape Monitor, Curated Jobs, CV & Resume
  Studio, Auto-Apply, and Pipeline Tracker. Build these separately; keep any
  section unavailable until its user-owned API and workflow exist.
- Do not use owner CVs, credentials, Sheets, files, or personal-agent state as
  user-product fallbacks.
- Production deployment, live email delivery, CV storage/parsing, and scraping
  remain deferred.

## Evidence on Hand
The product specification is maintained in [USER_PRODUCT.md](./USER_PRODUCT.md).
Workspace-scoped profile, jobs, runs, match evidence, authentication, and
settings APIs exist in this branch. Production integrations and live user
workflows have not been verified.

## Product Principles
- Keep each user's data and resources private to their workspace.
- Make evaluation evidence and uncertainty visible.
- Preserve historical evaluation provenance.
- Never infer eligibility or preferences from missing evidence.
- Represent only capabilities that are implemented and available.

## Accessibility & Inclusion
The web experience must support keyboard navigation, visible focus, accessible
labels and errors, responsive layouts, and honest loading, empty, and recovery
states.
