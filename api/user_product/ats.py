"""Hiring platforms whose public forms Auto-Apply can submit, and company job feeds.

Teamtailor is searched only: it is not in ``_HOSTS``, so Auto-Apply refuses it.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

from lxml import etree

from api.user_product.places import country_name
from api.user_product.scraper_adapters import (
    MAX_JOBS_PER_SOURCE,
    ScrapeSourceError,
    _clean_text,
    _job_url,
    _read_json,
    _read_response,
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
# Documented at https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide
_TEAMTAILOR_FEED = "https://{slug}.teamtailor.com/jobs.rss?per_page={size}&offset={offset}"
_TEAMTAILOR_PAGE = 100
_TEAMTAILOR_MAX_PAGES = 10
_TEAMTAILOR_NS = "{https://teamtailor.com/locations}"
# The name becomes part of the host, so it is one DNS label, plus the US server's ".na".
_TEAMTAILOR_SLUG = re.compile(
    r"(?!(?:www|app|api|docs|ext|na|partner|support)(?:\.na)?$)"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.na)?"
)


def _https_host(url: str | None) -> str | None:
    try:
        parsed = urlsplit(url or "")
        port = parsed.port
    except ValueError:  # a scraped link can carry a nonsense port or host
        return None
    if parsed.scheme != "https" or parsed.username or port not in (None, 443):
        return None
    return (parsed.hostname or "").lower()


def detect_platform(url: str | None) -> str | None:
    """Match the exact https host; a lookalike domain is never supported."""
    return _HOSTS.get(_https_host(url) or "")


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
        host = _https_host(text) or ""
        if host.endswith(".teamtailor.com"):
            platform, slug = "teamtailor", host.removesuffix(".teamtailor.com")
    if platform == "teamtailor":
        slug = slug.lower()
        valid = _TEAMTAILOR_SLUG.fullmatch(slug)
    else:
        valid = platform in _FEEDS and _SLUG.match(slug) and slug != "j"
    if not valid:
        raise ValueError(
            "Use a company careers link from Greenhouse, Lever, Ashby, Workable or Teamtailor"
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


def _whole_country(country: str, *details: str) -> str | None:
    """Name the country, unless another part of the place narrows it to a city or state."""
    name = country_name(country)
    for detail in details:
        rest = re.sub(r"(?i)\bremote\b", "", detail).strip(" -,()/|")
        if rest and country_name(rest) != name:
            return None
    return name


def _teamtailor_posting(item: Any, company: str) -> dict[str, Any]:
    places, countries = [], []
    for location in item.iter(f"{_TEAMTAILOR_NS}location"):
        name, city, country = (
            _clean_text(location.findtext(f"{_TEAMTAILOR_NS}{tag}"), 100)
            for tag in ("name", "city", "country")
        )
        places.append(", ".join(dict.fromkeys(part for part in (name, city, country) if part)))
        countries.append(_whole_country(country, name, city))
    return {
        "title": item.findtext("title"), "url": item.findtext("link"), "company": company,
        "place": " / ".join(filter(None, places)), "description": item.findtext("description"),
        # "none", "hybrid" and "temporary" do not say whether the job can be done remotely.
        "remote": {"fully": True, "onsite": False}.get(item.findtext("remoteStatus")),
        "countries": list(dict.fromkeys(countries)) if countries and all(countries) else None,
    }


def _teamtailor_postings(slug: str, found: list[Any]) -> Iterator[dict[str, Any]]:
    """Read the feed page by page. A later page that fails keeps what was ``found``."""
    if not _TEAMTAILOR_SLUG.fullmatch(slug):
        raise ScrapeSourceError("invalid_source_response")
    seen: set[str | None] = set()
    for page in range(_TEAMTAILOR_MAX_PAGES):
        try:
            payload = _read_response(
                _TEAMTAILOR_FEED.format(
                    slug=slug, size=_TEAMTAILOR_PAGE, offset=page * _TEAMTAILOR_PAGE
                ),
                "application/rss+xml", max_bytes=_MAX_FEED_BYTES,
            )
            try:
                root = etree.fromstring(payload, etree.XMLParser(
                    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
                ))
            except (etree.XMLSyntaxError, ValueError) as exc:
                raise ScrapeSourceError("invalid_source_response") from exc
            channel = root.find("channel") if root.tag == "rss" else None
            if channel is None:
                raise ScrapeSourceError("invalid_source_response")
        except ScrapeSourceError:
            if found:
                return
            raise
        company = channel.findtext("title") or ""
        items = channel.findall("item")
        rows = [_teamtailor_posting(item, company) for item in items]
        links = {row["url"] for row in rows if row["url"]}
        if page == 0 and links and not any(_is_posting("teamtailor", slug, link) for link in links):
            raise ScrapeSourceError("custom_domain")
        yield from rows
        if len(items) < _TEAMTAILOR_PAGE or links <= seen or len(found) >= MAX_JOBS_PER_SOURCE:
            return
        seen |= links


def _is_posting(platform: str, slug: str, url: str | None) -> bool:
    if platform == "teamtailor":
        return _https_host(url) == f"{slug}.teamtailor.com"
    return detect_platform(url) == platform


def _postings(platform: str, slug: str, found: list[Any]) -> Iterator[dict[str, Any]]:
    if platform == "teamtailor":
        yield from _teamtailor_postings(slug, found)
        return
    for row in _rows(platform, _read_json(
        _FEEDS[platform].format(slug=slug), max_bytes=_MAX_FEED_BYTES
    )):
        yield _posting(platform, slug, row)


def fetch_company_board(board: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Return this company's relevant postings, up to the per-source cap.

    Cleaning HTML is the slow part, so postings that cannot match are skipped
    first: one large employer must not hold up everyone else's work.
    """
    platform, slug = board.split(":", 1)
    skills_wanted = [skill for skill in profile.get("confirmed_skills", []) if skill.strip()]
    jobs: list[dict[str, Any]] = []
    for item in _postings(platform, slug, jobs):
        if len(jobs) >= MAX_JOBS_PER_SOURCE:
            break
        title = _clean_text(item["title"], 300)
        url = _job_url(item["url"], "https://invalid.example/")
        if not title or not _is_posting(platform, slug, url):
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
        countries = item["countries"] if "countries" in item else _remote_countries(place)
        is_remote = remote if remote is not None else ("remote" in place.casefold() or None)
        job = {
            "title": title,
            "company": _clean_text(item["company"], 200) or slug,
            "url": url,
            "source": platform,
            "description": (f"Location: {place}\n" if place else "") + description,
            "facts": {
                "is_remote": is_remote,
                "remote_work_countries": countries if is_remote else None,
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
