"""Hiring platforms whose public forms Auto-Apply can submit, and their job feeds."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from api.user_product.places import country_name
from api.user_product.scraper_adapters import (
    MAX_JOBS_PER_SOURCE,
    ScrapeSourceError,
    _clean_text,
    _job_url,
    _read_json,
    is_profile_relevant,
    title_seniority,
)

_HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse",
    "job-boards.eu.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.eu.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
}
APPLY_HOSTS = frozenset(_HOSTS)
# Feeds carry every full description, so big employers exceed the board default.
_MAX_FEED_BYTES = 25 * 1024 * 1024
_MAX_DESCRIPTION_HTML = 200_000
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true",
}


def detect_platform(url: str | None) -> str | None:
    """Match the exact https host; a lookalike domain is never supported."""
    try:
        parsed = urlsplit(url or "")
        port = parsed.port
    except ValueError:  # a scraped link can carry a nonsense port or host
        return None
    if parsed.scheme != "https" or parsed.username or port not in (None, 443):
        return None
    return _HOSTS.get((parsed.hostname or "").lower())


def posting_key(url: str) -> str:
    """Name one posting the same way for every link that leads to it."""
    platform = detect_platform(url)
    parsed = urlsplit(url)
    parts = [part.casefold() for part in parsed.path.split("/") if part]
    query = parse_qs(parsed.query)
    if platform == "greenhouse" and query.get("for") and query.get("token"):
        parts = [query["for"][0].casefold(), query["token"][0].casefold()]
    elif platform == "greenhouse" and len(parts) >= 3 and parts[1] == "jobs":
        parts = [parts[0], parts[2]]
    elif platform == "workable" and "j" in parts[:-1]:
        parts = [parts[parts.index("j") + 1]]
    elif platform in ("lever", "ashby"):
        parts = parts[:2]
    return ":".join([platform or parsed.netloc.casefold(), *parts])[:300]


def application_url(url: str) -> str:
    """Return the page that holds the form for a supported posting."""
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/")
    suffix = {"lever": "/apply", "ashby": "/application", "workable": "/apply"}.get(
        detect_platform(url) or "", ""
    )
    if suffix and not path.endswith(suffix):
        path += suffix
    query = f"?{parsed.query}" if parsed.query else ""
    return f"https://{parsed.netloc}{path}{query}"


def parse_company_board(value: str) -> str:
    """Turn a careers-page link into ``platform:slug``, or raise ValueError."""
    text = value.strip()
    if ":" in text and "/" not in text:
        platform, slug = text.split(":", 1)
    else:
        platform = detect_platform(text) or ""
        parts = [part for part in urlsplit(text).path.split("/") if part]
        slug = parts[0] if parts else ""
    if platform not in _FEEDS or not _SLUG.match(slug) or slug == "j":
        raise ValueError(
            "Use a company careers link from Greenhouse, Lever, Ashby or Workable"
        )
    return f"{platform}:{slug}"


def _rows(platform: str, payload: Any) -> list[dict[str, Any]]:
    rows = payload if platform == "lever" else (
        payload.get("jobs") if isinstance(payload, dict) else None
    )
    if not isinstance(rows, list):
        raise ScrapeSourceError("invalid_source_response")
    return [row for row in rows if isinstance(row, dict)]


def _posting(platform: str, slug: str, row: dict[str, Any]) -> dict[str, Any]:
    """Return title, url, description, location and stated remote flag."""
    location = row.get("location")
    if platform == "greenhouse":
        place = location.get("name") if isinstance(location, dict) else ""
        return {"title": row.get("title"), "url": row.get("absolute_url"),
                "company": row.get("company_name"), "place": place, "remote": None,
                "description": html.unescape(str(row.get("content") or ""))}
    if platform == "lever":
        categories = row.get("categories")
        place = categories.get("location") if isinstance(categories, dict) else ""
        workplace = row.get("workplaceType")
        return {"title": row.get("text"), "url": row.get("hostedUrl"), "company": slug,
                "place": place, "description": row.get("description"),
                "remote": {"remote": True, "onsite": False, "on-site": False}.get(workplace)}
    if platform == "ashby":
        return {"title": row.get("title"), "url": row.get("jobUrl"), "company": slug,
                "place": location, "description": row.get("descriptionHtml"),
                "remote": row.get("isRemote")}
    return {"title": row.get("title"), "url": row.get("url"), "company": slug,
            "place": row.get("country"), "description": row.get("description"),
            "remote": row.get("telecommuting")}


def _remote_countries(place: str) -> list[str] | None:
    """Read countries from a remote job's place, only when it names nothing else."""
    parts = [
        part for part in re.split(r"[,;/|()]|\s-\s", re.sub(r"(?i)\bremote\b", "", place))
        if part.strip(" -")
    ]
    names = [country_name(part.strip(" -")) for part in parts]
    return [name for name in names if name] if names and all(names) else None


def fetch_company_board(board: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Return this company's relevant postings, up to the per-source cap.

    Cleaning HTML is the slow part, so postings that cannot match are skipped
    first: one large employer must not hold up everyone else's work.
    """
    platform, slug = board.split(":", 1)
    skills_wanted = [skill for skill in profile.get("confirmed_skills", []) if skill.strip()]
    jobs: list[dict[str, Any]] = []
    for row in _rows(platform, _read_json(
        _FEEDS[platform].format(slug=slug), max_bytes=_MAX_FEED_BYTES
    )):
        item = _posting(platform, slug, row)
        if len(jobs) >= MAX_JOBS_PER_SOURCE:
            break
        title = _clean_text(item["title"], 300)
        url = _job_url(item["url"], "https://invalid.example/")
        if not title or detect_platform(url) != platform:
            continue
        raw = str(item["description"] or "")[:_MAX_DESCRIPTION_HTML]
        lowered = raw.casefold()
        if not is_profile_relevant(profile, {"title": title}) and not any(
            skill.casefold() in lowered for skill in skills_wanted
        ):
            continue
        description = _clean_text(raw, 30000)
        place = _clean_text(item["place"], 100)
        words = description.casefold()
        # Only skills the user confirmed and the posting actually names.
        skills = [
            skill for skill in skills_wanted
            if re.search(rf"(?<!\w){re.escape(skill.casefold())}(?!\w)", words)
        ]
        remote = item["remote"] if isinstance(item["remote"], bool) else None
        is_remote = remote if remote is not None else ("remote" in place.casefold() or None)
        job = {
            "title": title,
            "company": _clean_text(item["company"], 200) or slug,
            "url": url,
            "source": platform,
            "description": (f"Location: {place}\n" if place else "") + description,
            "facts": {
                "is_remote": is_remote,
                "remote_work_countries": _remote_countries(place) if is_remote else None,
                "skills": skills,
                "industry": None,
                "seniority": title_seniority(title),
            },
        }
        if is_profile_relevant(profile, job):
            jobs.append(job)
    return jobs


def company_board_adapters(boards: list[str]) -> dict[str, Any]:
    """One scrape source per company, so each failure is visible in the run."""

    def adapter(board: str):
        return lambda profile: fetch_company_board(board, profile)

    return {board: adapter(board) for board in boards}
