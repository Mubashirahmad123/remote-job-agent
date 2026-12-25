# Feature ideas

What we added, what comparable projects have that we do not, and what to build
next. Researched on 2026-12-25 from project source code, official product pages
and review sites. Two products share this repository and are never merged:

- **User product** (`feat/users`): other people sign up and use their own AI keys.
- **Personal agent** (`main`): the owner's own search, with keys in `.env`.

## 1. Added to the user product so far

Sign-up, profile, CV upload, job search on public and company boards, country
eligibility, fit score, CV and cover-letter drafts, interview notes, tracker,
Auto-Apply on Greenhouse, Lever, Ashby and Workable, encrypted AI keys, data
download, and account deletion. Details: `USER_PRODUCT.md` §6.

## 2. User product: what others have and we do not

Size: S is under a day, M a few days, L weeks, for one developer.

| # | Feature | Seen in | What we have today | Size | State |
|---|---|---|---|---|---|
| 1 | Skill gap: matched and missing skills per job | career-ops, Resume-Matcher, Jobright, Jobscan | matched and missing skills on each evaluated job | M | done |
| 2 | Check that a draft adds nothing missing from the CV | ai-job-apply, ApplyPilot | each draft lists claims the CV does not show | M | done; not tried on real AI letters |
| 3 | Follow-up reminders | career-ops, Resume-Matcher, ai-job-apply | a reminder after 7 quiet days | S | done |
| 4 | Review before sending, and a record of what was sent | career-ops, Simplify, Huntr | opt-in review, and a record of each application | M | done |
| 5 | "Still open?", old and reposted job warnings | AIHawk, JobNavigator, career-ops | a daily check and the age of old jobs; no repost warning yet | M | mostly done |
| 6 | Email with new matches | JobNavigator, Jobright | an opt-in daily email with a stop link | M | done |
| 7 | Tailored CV as PDF, attached after approval | Resume-Matcher, ai-job-apply | drafts download as PDF or Word; the uploaded CV is sent | M | next |
| 8 | CV readability and keyword report | Resume-Matcher, Jobscan | none | M | next |
| 9 | Interview rounds, contacts, calendar file | jobsync, career-ops | one stage and notes | M | later |
| 10 | More company boards | JobNavigator | Teamtailor added. Recruitee needs a token from each company, and SmartRecruiters' rules forbid this use | S | done, search only |
| 11 | Response rate by source and role | career-ops | none | S | needs real applications |
| 12 | Browser extension | jobsync, JobNavigator, Simplify | none | L | not now |
| 13 | Status updates from the user's mailbox | JobNavigator, ai-job-search | none | L | not now: sensitive access |

An idea of our own, not found in the tools checked: **"Can I do this job from
India?"** with the quoted text, time-zone overlap and employment type.

Rules for building these:

- 1: a missing skill is a question for the user, never added to the CV.
- 2: compare numbers, dates, employers and skills with the CV. It lowers the
  risk of invented facts; it cannot prove a draft is true.
- 4: the owner decided that Auto-Apply may send by itself. Review is offered as
  a setting; making it the default needs the owner's decision.
- 5: a failed check means "unknown", never "closed".
- 6: opt-in, with a way to stop it. It needs working email delivery.
- 7: nothing AI-written is attached without the user's approval.

### To do next

1. Tailored CV attached after approval (7), CV readability report (8), and the
   repost warning missing from 5.
2. Before real users: user database and worker in Docker, a practised backup and
   restore, and the security gaps in `docs/USER_PRODUCT_THREAT_MODEL.md`.
3. Try for real: draft check on real AI letters, daily email through a mail
   server, one application with the owner's own details.

Small leftovers from the features above:

- An approved application never expires. Suggested: 14 days (owner to decide).
- Edits made in the review box are not checked again; the page says so.
- Skill gap reads "Java isn't required" as a missing skill, and does not treat
  JS and JavaScript as the same.
- Follow-up dates use UTC, so they can be a day off for some users.

## 3. Personal agent (`main`): ideas

It already has follow-up dates, freshness in the ranking, semantic matching,
one-page CV PDFs and a tracker. These would add the most. None is built, and
they belong on a branch from `main`.

| # | Feature | Why | Size |
|---|---|---|---|
| 1 | Telegram or email message with the day's best jobs | The scheduler finds jobs, but you must open the sheet or dashboard | S |
| 2 | Real missing-skills list | The job drawer has a place for it, but it is always empty | S |
| 3 | "Still open?" check before preparing documents | Saves AI quota on closed jobs | S |
| 4 | Fact check on generated CVs and letters | Only the AI instruction prevents invented facts today | M |
| 5 | Interview preparation from the job and your CV | The tracker knows about interviews but does not help with them | S |
| 6 | Reminder when a follow-up is due | Dates are stored but nothing tells you | S |
| 7 | Response rate by board, role and CV version | Shows which boards and which CV work | S |
| 8 | Repost and old-job warning | The same job posted again for months is often not real | S |
| 9 | Salary in one currency, with a minimum filter | Salaries are stored as free text | M |

Fix before any of these. Done on branch `fix/no-invented-cv-facts`, waiting for the
owner to merge it into `main`:

- If every AI service fails and the CV's history could not be read,
  `tools/resume_generator.py` writes an invented job ("Technology Company, 2022 -
  Present") and degree into the CV, and lists the job's skills as yours.
- The job drawer adds four made-up "Role Requirements" to every job description.

Suggested order: 1, 2, 3, 5, 4. Notes from planning:

- 1: Telegram rather than email. A leaked bot token exposes only the bot; an
  email app password can expose the mailbox. Send title, company, score and link
  only. The owner creates the bot and puts the token in `.env`.
- 2: "not known" for older jobs must look different from "nothing missing".
- 3: only a definite answer means closed; a timeout means unknown.
- 5: size M, because results must outlive the job and its sheet row.

## 4. Not to copy

- CAPTCHA solving, disguised browsers, proxies, or creating employer accounts.
- Automated applying on LinkedIn or Indeed: their terms forbid it, and the
  user's account is at risk.
- Mass applying. Tools that sell volume have the worst reviews: JobCopilot 1.6
  and LazyApply 2.1 on Trustpilot, against 4.7 for Jobright (not verified).
- Invented experience, guessed visa answers, or a promise of interviews.

Licences: career-ops, ai-job-search, jobsync, JobNavigator and AIHawk are MIT;
Resume-Matcher and ai-job-apply are Apache-2.0. Their code may be reused with
the notices kept. ApplyPilot is AGPL-3.0: do not copy its code. This is not
legal advice.

## 5. Sources

- [career-ops](https://github.com/career-ops-hq/career-ops),
  [ai-job-search](https://github.com/ai-job-search-dev/ai-job-search),
  [jobsync](https://github.com/Gsync/jobsync),
  [JobNavigator](https://github.com/vesaias/JobNavigator),
  [Resume-Matcher](https://github.com/srbhr/Resume-Matcher),
  [ai-job-apply](https://github.com/ajstars1/ai-job-apply),
  [ApplyPilot](https://github.com/Pickle-Pixel/ApplyPilot),
  [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent)
- [Jobright](https://jobright.ai/), [Huntr pricing](https://huntr.co/pricing),
  [Simplify features](https://help.simplify.jobs/articles/5623502-whats-included-in-simplify-features-and-pricing)
- [LinkedIn on automated tools](https://www.linkedin.com/help/linkedin/answer/a1341387),
  [Indeed terms, India](https://in.indeed.com/legal?hl=en)
- Trustpilot: [JobCopilot](https://uk.trustpilot.com/review/jobcopilot.com),
  [LazyApply](https://www.trustpilot.com/review/lazyapply.com),
  [Jobright](https://www.trustpilot.com/review/jobright.ai)
