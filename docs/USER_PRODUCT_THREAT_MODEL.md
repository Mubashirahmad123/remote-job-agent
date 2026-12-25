# Threat model: the multi-user product

Written 2026-12-25 from the code at commit `5d9ffe8da`. Line numbers refer to
that commit. This was a reading of code and tests. No test, server or attack was
run for it. The product is not deployed, and this file ticks no release gate.
`USER_PRODUCT.md` owns the scope.

**Covered:** `api/user_product/`, `api/routers/user_*.py`, `user_worker.py`,
`migrations/user_product/` and the `frontend/user-*` pages.
**Not covered:** the personal agent, except where it shares a process with the
product, and the security of OCI, the email provider, the AI providers and the
hiring sites.

Severity is the author's judgement for a public launch: **High** = fix before
other people use it; **Medium** = fix soon or accept in writing; **Low** =
hardening.

## 1. What is worth protecting

| Asset | Where it is | Form |
|---|---|---|
| CV files | local disk under `USER_CV_DIR` (`cv_files.py:80-86`) | not encrypted by the app |
| CV text | `user_cvs.extracted_text` (`models.py:388`) | plain text |
| Contact details, saved answers | `workspace_automation` (`models.py:412-413`) | plain text |
| Users' AI keys | `workspace_integrations.vault_secret_ref` | AES-256-GCM (`local_custody.py:34-37`) |
| Master key, database URL, mail password | server environment, `.env` | plain text |
| Passwords | `user_accounts.password_hash` | Argon2id (`auth.py:26-36`) |
| Session and email tokens | `user_sessions`, `account_tokens` | SHA-256 only (`auth.py:81-86`) |
| The user's name with employers | Auto-Apply | a sent application cannot be recalled |
| Jobs, matches, drafts, tracker | PostgreSQL | plain text |

## 2. Trust boundaries

1. **Browser to API.** Everything from the browser is untrusted. The workspace
   comes only from the session (`deps.py:30-39`).
2. **API and worker to PostgreSQL.** The app should use a role that obeys
   row-level security (RLS).
3. **Server to job boards and hiring sites.** Their text, links and pages are
   untrusted. Anyone can publish a job.
4. **Server to the user's AI provider.** CV text leaves the server. The answer
   that comes back is untrusted.
5. **Server to the mail provider.** Links in email act like short-lived passwords.
6. **Personal agent and user product.** They have separate databases and logins,
   but `api/app.py:506-511` serves both from **one process and one web origin**.
   This is not a hard boundary.
7. **Operator to everything.** The operator is fully trusted. See section 5.

## 3. Tables without row-level security

Twelve tables have RLS with `ENABLE` and `FORCE`. Four do not:

| Table | Why it has none | What protects it instead |
|---|---|---|
| `user_accounts` | Sign-in looks up an email before any workspace is known. The table has no `workspace_id`. | Lookups by exact email or account ID (`auth.py:47-56`) |
| `workspaces` | It is the ownership root. Sign-in reads it, and the worker must list every workspace (`user_worker.py:69-70`). | Holds only IDs and a date |
| `user_sessions` | The token must be found before the workspace is known (`auth.py:178-188`). | Random 256-bit token, stored hashed. The session list filters by account and workspace (`sessions.py:17-33`) |
| `account_tokens` | An email link arrives with no session (`auth.py:113-130`). | Random 256-bit token, stored hashed, with purpose and expiry |

The reason for the last two is recorded in `migrations/user_product/README.md`.
The reasons for the first two are read from the code.

**What this means:** for these tables the only guard is a correct query. One
wrong query, or SQL injection, could read every email address and password hash.
The app role can read and change all four (`setup_user_db.py:91-93`).

## 4. Threats

Tests are in `tests/`. "PG" is `test_user_product_postgres.py`, "auth" is
`test_user_product_auth_api.py`, "auto" is `test_user_product_automation_api.py`,
"browser" is `test_user_product_apply_browser.py`, "account" is
`test_user_product_account_api.py`, "cv" is `test_user_product_cv_api.py`.
Code paths are inside `api/user_product/` unless another folder is given.

### 4.1 One user reaching another user's data

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T1 | A user reads or changes another workspace's rows by guessing an ID | Workspace comes from the session (`deps.py:30-39`). Queries filter by it, for example `records.py:47-57`. RLS is the second layer (`migrations/.../0001:46-52`, `0005:25-32`, `0008:113-120`) | PG `test_postgres_enforces_workspace_rls_and_clears_transaction_context`; auto `test_other_workspace_cannot_see_queue_or_track`; cv `test_workspaces_cannot_see_or_delete_each_others_cvs` | None found by reading. The four tables in section 3 have one layer only |
| T2 | A pooled connection keeps the last user's workspace | The setting lasts one transaction (`database.py:44-50`, `67-83`) | PG, same test | None found |
| T3 | The app connects as a superuser or a role that skips RLS | `setup_user_db.py:86-94` creates a restricted role | PG `test_signup_and_worker_run_with_a_restricted_role` proves the app works with such a role | **High.** `database.py:28-41` checks only the URL's form. Nothing at start-up checks the role. With the wrong URL, RLS is off and nobody is told |
| T4 | SQL injection | SQLAlchemy binds values. No SQL built from strings was found in the product's request code | none specific | RLS would not stop it: the app role may set `app.workspace_id` itself, to any workspace |
| T5 | A row in one workspace points at another's job | Composite foreign keys, for example `models.py:429-434` | PG, same test | None found |

### 4.2 Accounts, sessions and email links

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T6 | Password guessing, or trying one password on many accounts | 8 sign-ins per 10 minutes (`api/routers/user_auth.py:32`) | none for this limit | **High.** The limit is keyed on IP address **and** email together (`user_auth.py:44-47`). One address can try unlimited accounts. Many addresses can try one account without limit. `USER_PRODUCT.md` section 2 asks for independent budgets |
| T7 | Sign-up used to send mail to strangers, or to fill the database | 4 per hour, same key (`user_auth.py:33`, `62`, `108`) | none for this limit | **High.** One address can sign up unlimited different emails, and each gets a message from our sender. There is no CAPTCHA and no total cap |
| T8 | Sign-in requests used to stall the API | none | none | **High.** Argon2 runs directly in async code (`user_auth.py:69`, `auth.py:65-68`, `148`), so each hash blocks every other request in that process. T6 leaves the number of requests open |
| T9 | Finding out who has an account | Same answer either way (`user_auth.py:85`, `128`). A dummy hash on sign-in (`auth.py:63-68`) | e2e `password reset request uses an anti-enumeration response` checks the page wording only | **Medium.** Sign-up and reset do extra work, and send the email before answering, only in one case (`user_auth.py:67-84`, `113-127`). Response time can reveal the account |
| T10 | A stolen or guessed email link | 256-bit token, hashed. 24 hours to verify, 1 hour to reset (`email_outbox.py:110-116`). A new link cancels older ones (`:99-109`). A reset ends all sessions (`auth.py:145-151`) | `test_user_product_foundation.py::test_verification_tokens_are_single_use_and_sessions_are_revocable`; auth `test_password_reset_revokes_existing_sessions`, `test_email_outbox_retries_without_persisting_raw_token` | **Low.** Single use is not atomic: `auth.py:120-130` reads and then marks without a lock, so two requests at the same moment could both succeed |
| T11 | An email link leaks through logs or referrers | Pages remove the token from the address bar and send no referrer (`frontend/js/user-verify-email.js:4-7`, `frontend/user-password-reset.html:7`) | `test_user_auth_frontend.py::test_user_auth_pages_only_call_the_versioned_user_api` checks the referrer rule | **Medium.** The token is in the query string (`smtp_email.py:33`), so the first request can put it in server or proxy access logs while it is still valid. A `#fragment` would never reach the server |
| T12 | Someone signs up first with another person's email | Sign-in needs a verified email (`user_auth.py:156-157`) | auth `test_signup_verify_login_and_csrf_logout_are_isolated` | **Medium.** There is no way to resend a verification email. A second sign-up sends nothing (`user_auth.py:66-67`), and a reset does not verify the address. After 24 hours the address is stuck. If the real owner clicks the unexpected link, the stranger's password works until it is reset |
| T13 | A stolen session cookie | `HttpOnly`, `SameSite=Lax` (`security.py:24-32`). Users can list and end sessions (`api/routers/user_settings.py:41-71`) | auth `test_signup_verify_login_and_csrf_logout_are_isolated` | **Medium.** No idle expiry: `last_seen_at` is written but never checked (`auth.py:178-195`). A session lasts 7 days, or up to 31 (`user_auth.py:36-41`). A thief can download everything and turn on Auto-Apply without the password. There is no change-password route for a signed-in user |
| T14 | Cross-site requests (CSRF) | Cookie and header must match (`security.py:40-44`) | auto `test_mutations_need_csrf_and_login`; cv `test_upload_and_delete_require_session_and_csrf` | **Low.** The value is not tied to the session. Someone able to set cookies for the site, for example from a sibling subdomain, could defeat it |
| T15 | The session cookie sent over plain HTTP | `Secure` is set when the request is HTTPS (`security.py:15-21`) | none | **Low.** Behind a proxy this depends on forwarded headers. Set `USER_SESSION_COOKIE_SECURE=true` in production |

### 4.3 AI keys and CV files

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T16 | A database copy exposes users' AI keys | AES-256-GCM, bound to workspace and provider (`local_custody.py:31-48`) | auto `test_key_is_encrypted_and_bound_to_its_workspace` | **Medium.** One master key in the environment covers everyone. There is no key ID and no rotation procedure. Losing it loses every key |
| T17 | A key leaks through an API, log, error or download | Only status is returned (`user_settings.py:26-28`). Safe errors (`llm.py:46-51`, `54`). Hidden from exports (`account_data.py:43-46`) | auto `test_provider_errors_never_leak_the_key`; account `test_download_holds_this_users_data_and_no_secrets` | None found |
| T18 | One user spends another's, or the owner's, AI budget | Only the workspace's own key is used (`llm.py:99-119`) | auto `test_material_uses_only_this_users_key_and_cv` | **Medium.** No budget per workspace. The 30-per-hour draft limit (`api/routers/user_materials.py:30`) does not cover letters the worker writes |
| T19 | A CV is read from the server's disk or a backup | IDs made by the server name the files (`cv_router.py:150-151`). Paths outside the folder are refused (`cv_files.py:80-86`). Never served as static files | cv `test_upload_filename_cannot_choose_the_storage_path` | **Medium.** Files and extracted text are not encrypted by the app. Object Storage is not built |
| T20 | A harmful CV file attacks the parser | Type, size, page and expansion limits (`cv_files.py:25-33`, `50-62`; `cv_router.py:51-61`, `131-138`). 20 files, 20 uploads an hour | cv `test_docx_that_expands_too_far_is_rejected`, `test_oversized_upload_is_rejected`, `test_rejected_uploads_leave_nothing_behind` | **Medium.** Parsing runs in the API process with no time limit (`cv_router.py:140`). There is no malware scan, and Auto-Apply passes the file to employers |
| T21 | CV text appears in error logs | Bound values are hidden (`database.py:58-61`). Parser errors log only their type (`cv_files.py:42-45`) | auto `test_database_errors_do_not_contain_cv_text` | None found |

### 4.4 Job text and web pages from strangers

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T22 | A job title or description runs script in the user's page (XSS) | HTML removed on fetch (`scraper_adapters.py:116-119`). Pages write text, not HTML (`frontend/js/user-dashboard.js:48-51`). Only `http(s)` links (`frontend/js/user-dashboard.js:202-206`, `frontend/js/user-workflows.js:118-122`). Script policy `'self'` (`api/app.py:189-200`) | e2e `user dashboard stores workspace jobs and evaluates with visible evidence`; `test_content_security_policy.py::test_no_html_file_contains_an_inline_script` | **Low.** `CSP_MODE=off` removes the policy. No test forbids `innerHTML` in the user pages; none is used today |
| T23 | A job posting gives orders to the AI, which changes a draft (prompt injection) | The prompt says to ignore instructions inside the CV or posting (`llm.py:132-138`). Text is cut to a limit. No tools are given to the AI | `test_user_product_search_quality.py::test_a_letter_with_a_blank_to_fill_in_is_refused` covers blanks only | **High with Auto-Apply.** When no letter exists, the worker writes one and sends it if the form has a cover-letter field, with nobody reading it first (`apply_service.py:367-383`, `398`; `apply_browser.py:217-218`). The prompt rule is a request, not a guarantee. No check compares the draft with the CV |
| T24 | A fake job collects CVs, phone numbers and saved answers | Exact host list (`ats.py:21-31`, `44-53`), a fit minimum, a daily limit | auto `test_platform_needs_the_exact_https_host` | **High with Auto-Apply.** A trusted host does not mean a trusted employer. Saved answers also fill **optional** fields whose label matches (`apply_browser.py:211-224`), so a form can ask for them by name |
| T25 | The server is made to call an internal address (SSRF) | Company boards use fixed hosts and a strict name (`ats.py:35-41`, `86-99`). No redirects on feeds (`scraper_adapters.py:91-101`). Auto-Apply checks each redirect and the resolved address (`apply_browser.py:301-312`, `360`) | browser `test_page_cannot_leave_the_hiring_site_before_the_click`, `test_redirect_to_an_internal_address_is_never_opened` | **Medium.** For requests made *by the page*, the guard checks the name but does not resolve it (`apply_browser.py:338-340`). Playwright also documents that a route handler sees only the first URL of a redirect. DNS rebinding is a known leftover (`tools/url_guard.py:252-256`). Block internal addresses at the network too |
| T26 | A hostile page breaks out of the server's browser | A new browser per attempt; service workers blocked (`apply_browser.py:349-354`) | none | **High.** Chromium starts without its own sandbox: Playwright's default is off and `apply_browser.py:349` does not turn it on. The worker process holds the master key and the database URL |

### 4.5 Auto-Apply sending wrongly

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T27 | An application is sent without permission | Server switch, off by default (`api/routers/user_auto_apply.py:31-33`). User switch, off by default, with a consent box and a stored time (`:89-102`). Both the claim and the last step before the click check the user's switch (`apply_service.py:259`, `311`) | auto `test_auto_apply_starts_off_and_needs_setup_and_consent`, `test_nothing_is_queued_or_sent_while_off`, `test_server_switch_stops_the_worker`, `test_switching_off_mid_attempt_prevents_the_click` | **Medium.** The consent text names the CV only, not an AI-written letter (`frontend/user-dashboard.html:330`). The accepted wording is not stored. The server switch is read once per turn (`user_worker.py:79`), so it does not stop an attempt already running |
| T28 | The same posting is sent twice | One attempt per job and per posting (`models.py:466-467`). The click is recorded first (`apply_service.py:303-325`). An interrupted click becomes `unconfirmed` and cannot be retried (`:233-252`; `user_auto_apply.py:195`) | auto `test_one_posting_saved_under_two_links_is_sent_once`, `test_crashed_worker_repeats_only_work_that_never_clicked`, `test_unconfirmed_application_cannot_be_retried`, `test_a_cancelled_and_retried_attempt_belongs_to_one_worker` | **Low.** History goes with the account, so a deleted and re-created account can apply again. So can two accounts of one person. Attempts older than migration `0009` hold a job ID instead of a posting key |
| T29 | Too many are sent | 1 to 25 a day, checked under a lock before each click (`models.py:400`; `apply_service.py:306-314`) | auto `test_daily_limit_counts_every_click` | The day is counted in UTC, not the user's time |
| T30 | A question is answered falsely, or a CAPTCHA is bypassed | Unknown required questions stop the attempt. Consent boxes are asked. A visible CAPTCHA stops it (`apply_browser.py:211-271`, `376-377`) | browser `test_unknown_required_question_is_asked_not_guessed`, `test_consent_is_always_asked_and_other_optional_boxes_stay_empty`, `test_visible_captcha_stops_before_the_click` | **Low.** A saved answer is reused wherever the label is the same, even if the meaning differs |

No real application has been submitted, so live confirmation pages are unproven
(`USER_PRODUCT.md` section 6).

### 4.6 Download, deletion and service limits

| # | Threat | Control today | Test | Remaining gap |
|---|---|---|---|---|
| T31 | Someone else downloads all of a user's data | Session and CSRF, 5 an hour, no caching (`api/routers/user_account.py:39-58`) | account `test_deletion_needs_the_password_csrf_and_a_session`, `test_downloads_are_not_left_on_disk` | **Medium.** No password is asked, unlike deletion. A stolen session is enough. The ZIP is briefly unencrypted in the server's temp folder |
| T32 | Deletion is forged, partial, or touches another user | Password, one transaction, locks, files set aside first (`user_account.py:61-118`; `account_data.py:129-158`) | account `test_deletion_removes_everything_of_one_user_and_nothing_of_another`, `test_files_come_back_when_the_last_database_step_fails`, `test_worker_settles_a_deletion_that_was_stopped` | Not removed: sent applications, delivered email, logs, backups, and a key held in OCI Vault |
| T33 | A new table is forgotten in download or deletion | Deletion walks every table with a `workspace_id` (`account_data.py:153-156`) | account `test_every_table_is_either_in_the_download_or_left_out_on_purpose` | None found |
| T34 | Data is kept longer than needed | none | none | **Medium.** No retention policy. No clean-up of expired sessions, used tokens or old mail records was found |
| T35 | Limits are avoided | In-memory limits per process (`api/ratelimit.py:20-25`). Compose runs one API process | account `test_password_guessing_is_limited` covers deletion only | **Medium.** A restart clears every limit. More than one process multiplies them. Over 4,096 active keys, the oldest are dropped (`ratelimit.py:101-116`), so a flood can clear limits early |
| T36 | One user fills the database or slows everyone | Limits on uploads, searches, drafts, checks, downloads | none | **Medium.** No limit on saved jobs, profile versions, saved drafts or evaluations. The worker serves workspaces one after another (`user_worker.py:92-100`) |
| T37 | A flaw in the product reaches the owner's personal agent, or the reverse | Separate cookies, routers and databases (`api/app.py:342-355`) | auth `test_user_auth_is_unavailable_without_postgres_or_email_configuration` | **High.** One process, one origin and one `.env` hold both sides' secrets. If no operator and no `API_TOKEN` exist, the personal API is open (`api/auth.py:837-847`). The start-up guard refuses that only for a non-local bind (`api/app.py:251-269`), so a host-level proxy to `127.0.0.1` would expose it |

## 5. Operator access

There is no technical barrier between the operator and user data. Anyone with
the server, `.env` or a database admin login can:

- read every CV, contact detail, answer, draft and email address;
- decrypt every user's AI key with `USER_SECRET_KEY`;
- set any workspace in PostgreSQL and act as that user.

`FORCE` RLS does not stop a PostgreSQL superuser. The product has no audit table,
so such access leaves no trace in it, although `USER_PRODUCT.md` section 2
expects audit events. Encryption of AI keys protects a stolen database copy. It
does not protect against the operator or a compromised server.

## 6. What is not protected

- CV files and CV text against anyone with disk, database or backup access.
- Anything at all, if the server process is taken over.
- CV text after it is sent to the user's AI provider, or a CV after it is sent to
  an employer.
- Users from fake jobs on real hiring sites.
- AI drafts from false claims or planted instructions.
- Accounts whose password is reused and leaked: there is no second factor and no
  check against leaked passwords.
- Accounts whose mailbox is taken over: a reset link is enough.
- Availability: there is no protection from floods beyond the limits above, and
  no tested backup and restore procedure.

## 7. Suggested order of work

1. Separate IP and account limits, a cap on sign-up email, and hashing off the
   main loop (T6, T7, T8).
2. Refuse to start with a database role that is a superuser or skips RLS (T3).
3. Do not send an AI-written letter the user has not approved, or say so clearly
   in the consent (T23, T27).
4. Turn on the browser sandbox. Run the worker's browser away from the secrets
   and with internal addresses blocked (T25, T26).
5. Deploy the user product without the personal agent in the same process (T37).
6. Limit which saved answers may go into optional fields (T24).
7. Verification resend, idle expiry, a password check before download, and
   tokens out of query strings (T11, T12, T13, T31).
8. Retention, backups, master-key rotation and an audit record (T16, T34,
   section 5).

Review this file when a table, an outside service, a secret or a sending path is
added, and before any release gate is considered.
