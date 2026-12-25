"""Bounded public-board adapters for user-owned scrape runs.

These adapters intentionally do not import the personal scraper, its global
developer filters, Sheets writers, caches, or pipeline state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import requests
from bs4 import BeautifulSoup

from api.user_product.places import stated_countries


REMOTEOK_URL = "https://remoteok.com/api"
REMOTIVE_URL = "https://remotive.com/api/remote-jobs"
ARBEITNOW_URL = "https://www.arbeitnow.com/api/job-board-api"
HIMALAYAS_URL = "https://himalayas.app/jobs/api/search"
JOBICY_URL = "https://jobicy.com/api/v2/remote-jobs"
WORKINGNOMADS_URL = "https://www.workingnomads.com/api/exposed_jobs/"
WEWORKREMOTELY_RSS_URL = (
    "https://weworkremotely.com/categories/remote-programming-jobs.rss"
)
WEWORKREMOTELY_SALES_RSS_URL = (
    "https://weworkremotely.com/categories/remote-sales-and-marketing-jobs.rss"
)
REMOTETECH_RSS_URL = (
    "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss"
)
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_JOBS_PER_SOURCE = 100
REQUEST_TIMEOUT = (3, 8)
_GENERIC_ROLE_TERMS = {
    "associate",
    "developer",
    "director",
    "engineer",
    "executive",
    "head",
    "lead",
    "manager",
    "officer",
    "principal",
    "senior",
    "specialist",
    "staff",
}
# "Business Development" is a role, but each word alone matches unrelated jobs.
_WEAK_ROLE_TERMS = {"business", "development"}
_TITLE_SENIORITY = (
    ("executive", r"vp|vice president|rvp|svp|evp|director|head|chief"),
    ("lead", r"lead(?! gen)|principal|staff"),
    ("senior", r"senior|sr"),
    ("entry", r"intern|internship|junior|jr|trainee|graduate|entry[- ]level"),
)


class ScrapeSourceError(RuntimeError):
    """A provider failure with a safe, non-sensitive code for run history."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status  # the provider's HTTP status, when it answered


def _read_json(
    url: str, *, params: dict[str, str] | None = None, max_bytes: int = MAX_RESPONSE_BYTES
) -> Any:
    payload = _read_response(url, "application/json", params=params, max_bytes=max_bytes)
    try:
        return json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ScrapeSourceError("invalid_source_response") from exc


def _read_response(
    url: str,
    accept: str,
    *,
    params: dict[str, str] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> bytes:
    try:
        with requests.get(
            url,
            params=params,
            headers={
                "Accept": accept,
                "User-Agent": "RemoteJobAgent-UserWorkspace/1.0",
            },
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
            stream=True,
        ) as response:
            response.raise_for_status()
            if response.status_code != 200:  # a redirect is not followed, nor is it an answer
                raise ScrapeSourceError("source_unavailable", response.status_code)
            payload = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > max_bytes:
                    raise ScrapeSourceError("response_too_large")
    except ScrapeSourceError:
        raise
    except requests.RequestException as exc:
        status = exc.response.status_code if exc.response is not None else None
        raise ScrapeSourceError("source_unavailable", status) from exc

    return bytes(payload)


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return BeautifulSoup(value, "html.parser").get_text(" ", strip=True)[:limit].strip()


def _strings(value: Any, limit: int = 30) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text[:100] for item in value if (text := _clean_text(item, 100))][:limit]


def _job_url(value: Any, base_url: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        candidate = urljoin(base_url, value.strip())
        parsed = urlsplit(candidate)
        parsed.port  # raises on a nonsense port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return candidate[:2048]


def title_seniority(title: str) -> str | None:
    """Return the level a title states in plain words; most titles state none."""
    for level, words in _TITLE_SENIORITY:
        if re.search(rf"\b(?:{words})\b", title, re.IGNORECASE):
            return level
    return None


def _normalize_job(
    source: str,
    item: Any,
    *,
    title_key: str,
    company_key: str,
    description_key: str,
    url_key: str,
    tags_key: str,
    industry_key: str | None = None,
    location_key: str | None = None,
    base_url: str,
    is_remote: bool | None = True,
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    title = _clean_text(item.get(title_key), 300)
    company = _clean_text(item.get(company_key), 200)
    url = _job_url(item.get(url_key), base_url)
    if not title or not company or not url:
        return None
    industry = (
        _clean_text(item.get(industry_key), 100)
        if industry_key is not None
        else ""
    )
    return {
        "title": title,
        "company": company,
        "url": url,
        "source": source,
        "description": _clean_text(item.get(description_key), 30000),
        "facts": {
            "is_remote": is_remote,
            "remote_work_countries": (
                stated_countries(item.get(location_key)) if location_key else None
            ),
            "skills": _strings(item.get(tags_key)),
            "industry": industry or None,
            "seniority": title_seniority(title),
        },
    }


def fetch_remoteok_jobs(_profile: dict[str, Any]) -> list[dict[str, Any]]:
    payload = _read_json(REMOTEOK_URL)
    if not isinstance(payload, list):
        raise ScrapeSourceError("invalid_source_response")
    jobs = [
        job
        for item in payload
        if (
            job := _normalize_job(
                "remoteok",
                item,
                title_key="position",
                company_key="company",
                description_key="description",
                url_key="url",
                tags_key="tags",
                location_key="location",
                base_url="https://remoteok.com/",
            )
        )
    ]
    return jobs[:MAX_JOBS_PER_SOURCE]


def fetch_remotive_jobs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    search = _role_search(profile)
    if not search:
        raise ScrapeSourceError("profile_roles_missing")
    payload = _read_json(REMOTIVE_URL, params={"search": search})
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ScrapeSourceError("invalid_source_response")
    jobs = [
        job
        for item in payload["jobs"]
        if (
            job := _normalize_job(
                "remotive",
                item,
                title_key="title",
                company_key="company_name",
                description_key="description",
                url_key="url",
                tags_key="tags",
                industry_key="category",
                location_key="candidate_required_location",
                base_url="https://remotive.com/",
            )
        )
    ]
    return jobs[:MAX_JOBS_PER_SOURCE]


def _role_search(profile: dict[str, Any]) -> str:
    return " ".join(_roles(profile))


def _roles(profile: dict[str, Any]) -> list[str]:
    roles = profile.get("target_roles", [])
    if not isinstance(roles, list):
        return []
    return [role.strip()[:100] for role in roles[:3] if isinstance(role, str) and role.strip()]


def fetch_arbeitnow_jobs(_profile: dict[str, Any]) -> list[dict[str, Any]]:
    payload = _read_json(ARBEITNOW_URL)
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ScrapeSourceError("invalid_source_response")
    jobs = []
    for item in items:
        if not isinstance(item, dict) or item.get("remote") is False:
            continue
        job = _normalize_job(
            "arbeitnow",
            item,
            title_key="title",
            company_key="company_name",
            description_key="description",
            url_key="url",
            tags_key="tags",
            base_url="https://www.arbeitnow.com/",
            is_remote=item.get("remote") if isinstance(item.get("remote"), bool) else None,
        )
        if job:
            jobs.append(job)
    return jobs[:MAX_JOBS_PER_SOURCE]


def fetch_himalayas_jobs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Search once per role; the browse feed only lists the newest jobs of any kind."""
    roles = _roles(profile)
    if not roles:
        raise ScrapeSourceError("profile_roles_missing")
    jobs: dict[str, dict[str, Any]] = {}
    for role in roles:
        try:
            payload = _read_json(HIMALAYAS_URL, params={"q": role})
            items = payload.get("jobs") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                raise ScrapeSourceError("invalid_source_response")
        except ScrapeSourceError:
            if jobs:  # keep what earlier roles found
                break
            raise
        for item in items:
            if not isinstance(item, dict):
                continue
            job = _normalize_job(
                "himalayas",
                {
                    **item,
                    "company": item.get("companyName"),
                    "url": item.get("applicationLink") or item.get("url"),
                    "tags": item.get("categories"),
                },
                title_key="title",
                company_key="company",
                description_key="description",
                url_key="url",
                tags_key="tags",
                location_key="locationRestrictions",
                base_url="https://himalayas.app/",
            )
            if job:
                jobs.setdefault(job["url"], job)
    return list(jobs.values())[:MAX_JOBS_PER_SOURCE]


def fetch_jobicy_jobs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    params = {"count": str(MAX_JOBS_PER_SOURCE)}
    search = _role_search(profile)
    if search:
        params["tag"] = search[:100]
    payload = _read_json(JOBICY_URL, params=params)
    items = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ScrapeSourceError("invalid_source_response")
    jobs = []
    for item in items:
        if not isinstance(item, dict):
            continue
        industry = item.get("jobIndustry")
        if isinstance(industry, str):
            industry = [industry]
        job = _normalize_job(
            "jobicy",
            {
                **item,
                "title": item.get("jobTitle") or item.get("title"),
                "company": item.get("companyName"),
                "description": item.get("jobDescription") or item.get("jobExcerpt"),
                "tags": industry,
                "industry": industry,
            },
            title_key="title",
            company_key="company",
            description_key="description",
            url_key="url",
            tags_key="tags",
            industry_key="industry",
            location_key="jobGeo",
            base_url="https://jobicy.com/",
        )
        if job:
            jobs.append(job)
    return jobs[:MAX_JOBS_PER_SOURCE]


def fetch_workingnomads_jobs(_profile: dict[str, Any]) -> list[dict[str, Any]]:
    payload = _read_json(WORKINGNOMADS_URL)
    if not isinstance(payload, list):
        raise ScrapeSourceError("invalid_source_response")
    jobs = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
        normalized = {
            **item,
            "title": (
                item.get("position")
                or item.get("job_title")
                or item.get("title")
                or item.get("position_title")
            ),
            "company": item.get("company_name") or item.get("company"),
            "tags": tags,
        }
        job = _normalize_job(
            "workingnomads",
            normalized,
            title_key="title",
            company_key="company",
            description_key="description",
            url_key="url",
            tags_key="tags",
            location_key="location",
            base_url="https://www.workingnomads.com/",
        )
        if job:
            jobs.append(job)
    return jobs[:MAX_JOBS_PER_SOURCE]


def _is_technical(profile: dict[str, Any]) -> bool:
    return profile.get("profession") not in {"sales", "marketing"}


def fetch_weworkremotely_jobs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    url = WEWORKREMOTELY_RSS_URL if _is_technical(profile) else WEWORKREMOTELY_SALES_RSS_URL
    return _fetch_weworkremotely_feed(url, "weworkremotely", profile)


def fetch_remotetech_jobs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    if not _is_technical(profile):  # this feed only lists DevOps jobs
        return []
    return _fetch_weworkremotely_feed(REMOTETECH_RSS_URL, "remotetech", profile)


def _fetch_weworkremotely_feed(
    url: str, source: str, profile: dict[str, Any]
) -> list[dict[str, Any]]:
    payload = _read_response(url, "application/rss+xml, application/xml, text/xml")
    feed = feedparser.parse(payload)
    if feed.bozo and not feed.entries:
        raise ScrapeSourceError("invalid_source_response")
    jobs = []
    for entry in feed.entries:
        title_and_company = _clean_text(entry.get("title"), 500)
        if ":" in title_and_company:
            company, title = (part.strip() for part in title_and_company.split(":", 1))
        else:
            company, title = "Not specified", title_and_company
        job = _normalize_job(
            source,
            {
                "title": title,
                "company": company,
                "description": entry.get("summary", ""),
                "url": entry.get("link"),
                "tags": [],
                "region": entry.get("region"),
            },
            title_key="title",
            company_key="company",
            description_key="description",
            url_key="url",
            tags_key="tags",
            location_key="region",
            base_url="https://weworkremotely.com/",
        )
        if job:
            jobs.append(job)
    # The feed is longer than the cap, so matching postings go first.
    jobs.sort(key=lambda job: not is_profile_relevant(profile, job))
    return jobs[:MAX_JOBS_PER_SOURCE]


PUBLIC_BOARD_ADAPTERS: dict[str, Callable[[dict[str, Any]], list[dict[str, Any]]]] = {
    "remoteok": fetch_remoteok_jobs,
    "remotive": fetch_remotive_jobs,
    "arbeitnow": fetch_arbeitnow_jobs,
    "himalayas": fetch_himalayas_jobs,
    "jobicy": fetch_jobicy_jobs,
    "workingnomads": fetch_workingnomads_jobs,
    "weworkremotely": fetch_weworkremotely_jobs,
    "remotetech": fetch_remotetech_jobs,
}


def is_profile_relevant(profile: dict[str, Any], job: dict[str, Any]) -> bool:
    """Require a target-role title signal or a confirmed-skill signal."""
    title = str(job.get("title") or "").casefold()
    title_terms = set(re.findall(r"[a-z0-9+#.]+", title))
    for role in profile.get("target_roles", []):
        if not isinstance(role, str):
            continue
        role_text = role.casefold().strip()
        role_terms = set(re.findall(r"[a-z0-9+#.]+", role_text)) - _GENERIC_ROLE_TERMS
        if role_text and role_text in title:
            return True
        if (role_terms - _WEAK_ROLE_TERMS) & title_terms:
            return True
        if role_terms and role_terms <= _WEAK_ROLE_TERMS and role_terms <= title_terms:
            return True
    profile_skills = {
        skill.casefold().strip()
        for skill in profile.get("confirmed_skills", [])
        if isinstance(skill, str) and skill.strip()
    }
    job_skills = {
        skill.casefold().strip()
        for skill in job.get("facts", {}).get("skills", [])
        if isinstance(skill, str) and skill.strip()
    }
    return bool(profile_skills & job_skills)
