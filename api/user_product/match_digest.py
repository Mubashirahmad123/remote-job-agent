"""Opt-in daily email with new matches, and the link that stops it.

Delivery is at-most-once: the claim is committed before sending, so a crash or
a timeout of ours can lose one email but not repeat it. A failure the sender
itself reports gives the matches back for the next day's email; if the mail
server took the message and only its answer was lost, that repeats it once.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.user_product.auth import STOP_MATCH_DIGEST, InvalidAccountToken, issue_account_token, token_hash
from api.user_product.database import UserDatabase, set_workspace
from api.user_product.email import LifecycleEmailSender
from api.user_product.models import (
    Account, AccountToken, JobCheck, JobObservation, MatchEvidence, ProfileVersion, Workspace,
    WorkspaceAutomation, utc_now,
)

logger = logging.getLogger(__name__)
MAX_JOBS = 10
_INTERVAL = timedelta(hours=24)
# Evaluations get their time before they are committed. Waiting this long keeps
# one that is still being saved from falling behind the "last email" mark.
_SETTLE = timedelta(minutes=5)
_SEND_TIMEOUT_SECONDS = 30
_STOP_LINK_HOURS = 24 * 90


@dataclass(frozen=True)
class _Claim:
    email: str
    raw_token: str
    jobs: list[dict[str, str]]
    total: int
    attempted_at: datetime
    since: datetime
    previous_since: datetime


def _clean(value: object, limit: int) -> str:
    """One short line of untrusted text without control or text-direction characters."""
    text = "".join(
        # The two joiners are needed to spell words in several scripts.
        " " if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} and char not in "\u200c\u200d"
        else char
        for char in str(value)
    )
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _reason(match: MatchEvidence) -> str:
    if match.eligibility == "unknown":
        reasons = json.loads(match.eligibility_reasons_json)
        return _clean("Eligibility unknown: " + (str(reasons[0]) if reasons else "check the posting."), 200)
    reasons = [str(reason) for reason in json.loads(match.fit_reasons_json)]
    skills = [reason for reason in reasons if reason.startswith("Confirmed user skills overlap")]
    return _clean((skills or reasons or [""])[0], 200)


async def _new_matches(
    session: AsyncSession, settings: WorkspaceAutomation, cutoff: datetime
) -> tuple[list[dict[str, str]], int]:
    """Return the best new matches and how many there are in total.

    A job is new when it first qualified after the last email. Its latest
    evaluation under the current profile must still qualify. Jobs known to be
    closed are left out.
    """
    space = settings.workspace_id
    allowed = ["pass", "unknown"] if settings.include_unknown else ["pass"]
    first = (
        select(MatchEvidence.job_id)
        .where(MatchEvidence.workspace_id == space, MatchEvidence.eligibility.in_(allowed))
        .group_by(MatchEvidence.job_id)
        .having(
            func.min(MatchEvidence.created_at) > settings.match_digest_since,
            func.min(MatchEvidence.created_at) <= cutoff,
        )
        .subquery()
    )
    profile = (
        select(ProfileVersion.id)
        .where(ProfileVersion.workspace_id == space)
        .order_by(ProfileVersion.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    other = aliased(MatchEvidence)
    latest = (
        select(other.id)
        .where(other.workspace_id == space, other.job_id == JobObservation.id,
               other.profile_version_id == profile)
        .order_by(other.created_at.desc(), other.id.desc())
        .limit(1)
        .correlate(JobObservation)
        .scalar_subquery()
    )
    rows = (await session.execute(
        select(JobObservation.title, JobObservation.company, MatchEvidence, func.count().over())
        .join(first, first.c.job_id == JobObservation.id)
        .join(MatchEvidence, MatchEvidence.job_id == JobObservation.id)
        .where(
            JobObservation.workspace_id == space,
            MatchEvidence.workspace_id == space,
            MatchEvidence.id == latest,
            MatchEvidence.eligibility.in_(allowed),
            JobObservation.id.not_in(
                select(JobCheck.job_id).where(JobCheck.workspace_id == space, JobCheck.state == "closed")
            ),
        )
        .order_by(MatchEvidence.fit_score.desc(), MatchEvidence.created_at.desc(), MatchEvidence.id)
        .limit(MAX_JOBS)
    )).all()
    jobs = [
        {"title": _clean(title, 120), "company": _clean(company, 80),
         "fit": str(match.fit_score), "reason": _reason(match)}
        for title, company, match, _ in rows
    ]
    return jobs, rows[0][3] if rows else 0


async def _claim(database: UserDatabase, workspace_id: str) -> _Claim | None:
    """Commit "sent" before sending, so no other turn can send the same email."""
    now = utc_now()
    due = (
        WorkspaceAutomation.workspace_id == workspace_id,
        WorkspaceAutomation.match_digest_enabled,
        func.coalesce(WorkspaceAutomation.match_digest_attempted_at <= now - _INTERVAL, True),
    )
    async with database.transaction(workspace_id) as session:
        if await session.scalar(select(WorkspaceAutomation.workspace_id).where(*due)) is None:
            return None
        # Account, workspace, settings: the order account deletion locks them in.
        account = await session.scalar(
            select(Account)
            .join(Workspace, Workspace.account_id == Account.id)
            .where(Workspace.id == workspace_id, Account.is_email_verified)
            .with_for_update(read=True, key_share=True, of=Account)
        )
        if account is None:
            return None
        await session.execute(
            select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(read=True, key_share=True)
        )
        settings = await session.scalar(
            select(WorkspaceAutomation).where(*due).with_for_update(skip_locked=True)
        )
        if settings is None or settings.match_digest_since is None:
            return None
        cutoff = now - _SETTLE
        jobs, total = await _new_matches(session, settings, cutoff)
        if not jobs:
            return None
        previous_since = settings.match_digest_since
        settings.match_digest_since, settings.match_digest_attempted_at = cutoff, now
        await session.execute(delete(AccountToken).where(
            AccountToken.account_id == account.id,
            AccountToken.purpose == STOP_MATCH_DIGEST,
            AccountToken.expires_at <= now,
        ))
        raw_token = await issue_account_token(
            session, account_id=account.id, workspace_id=workspace_id,
            purpose=STOP_MATCH_DIGEST, ttl_hours=_STOP_LINK_HOURS,
        )
        return _Claim(account.email, raw_token, jobs, total, now, cutoff, previous_since)


async def _give_back(database: UserDatabase, workspace_id: str, claim: _Claim) -> None:
    """Let the next email include these matches. The 24-hour wait stays."""
    async with database.transaction(workspace_id) as session:
        await session.execute(
            update(WorkspaceAutomation)
            .where(
                WorkspaceAutomation.workspace_id == workspace_id,
                WorkspaceAutomation.match_digest_attempted_at == claim.attempted_at,
                # Switching the email off and on meanwhile sets a newer mark.
                WorkspaceAutomation.match_digest_since == claim.since,
            )
            .values(match_digest_since=claim.previous_since)
        )


def render(claim: _Claim, public_url: str) -> dict[str, object]:
    """Build the message. Job text appears only in the body, and never as a link."""
    base = public_url.rstrip("/")
    token = quote(claim.raw_token, safe="")
    dashboard = f"{base}/user-dashboard.html"
    stop = f"{base}/user-stop-emails.html?token={token}"
    subject = "1 new job match" if claim.total == 1 else f"{claim.total} new job matches"
    more = claim.total - len(claim.jobs)
    more_text = f"{more} more in your dashboard." if more else ""
    footer = "You get this email, at most once a day, because you turned on new-match emails."

    lines = [subject, ""]
    items = []
    for job in claim.jobs:
        lines += [f"{job['title']} at {job['company']}", f"Fit score: {job['fit']} of 100", job["reason"], ""]
        safe = {name: html.escape(value) for name, value in job.items()}
        items.append(
            f"<li><p><strong>{safe['title']}</strong> at {safe['company']}<br>"
            f"Fit score: {safe['fit']} of 100<br>{safe['reason']}</p></li>"
        )
    if more_text:
        lines += [more_text, ""]
    lines += [f"See your matches: {dashboard}", "", footer, f"Stop these emails: {stop}", ""]
    body_html = (
        f"<h1>{subject}</h1><ol>{''.join(items)}</ol>"
        + (f"<p>{more_text}</p>" if more_text else "")
        + f'<p><a href="{html.escape(dashboard)}">See your matches</a></p>'
        + f'<p>{footer} <a href="{html.escape(stop)}">Stop these emails</a></p>'
    )
    return {
        "email": claim.email, "subject": subject, "text": "\n".join(lines), "html": body_html,
        "headers": {
            "List-Unsubscribe": f"<{base}/api/user/v1/match-digest/stop?token={token}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    }


async def deliver_match_digest(
    database: UserDatabase, sender: LifecycleEmailSender, *, workspace_id: str
) -> bool:
    """Send one workspace its email if one is due. Returns whether it was sent."""
    claim = await _claim(database, workspace_id)
    if claim is None:
        return False
    try:
        await asyncio.wait_for(
            sender.send_message(**render(claim, sender.public_url)), timeout=_SEND_TIMEOUT_SECONDS
        )
    except TimeoutError:
        # The sending thread may still finish, so this counts as sent.
        logger.warning("Match email timed out; it is not repeated")
        return False
    except Exception as exc:
        logger.warning("Match email failed (%s); its matches wait for the next one", type(exc).__name__)
        await _give_back(database, workspace_id, claim)
        return False
    return True


async def stop_match_digest(session: AsyncSession, *, raw_token: str) -> None:
    """Switch the email off for the token's owner. Safe to repeat.

    The workspace comes from the stored token, never from the request.
    """
    workspace_id = await session.scalar(
        select(AccountToken.workspace_id).where(
            AccountToken.token_hash == token_hash(raw_token),
            AccountToken.purpose == STOP_MATCH_DIGEST,
            AccountToken.expires_at > utc_now(),
        )
    )
    if workspace_id is None:
        raise InvalidAccountToken("Invalid stop link")
    await set_workspace(session, workspace_id)
    await session.execute(
        update(WorkspaceAutomation)
        .where(WorkspaceAutomation.workspace_id == workspace_id)
        .values(match_digest_enabled=False)
    )
