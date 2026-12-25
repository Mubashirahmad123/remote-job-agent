"""Teamtailor career pages: searched for jobs, never applied to automatically. No network."""

import asyncio
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from api.user_product import apply_browser, apply_service, ats, scraper_adapters
from api.user_product.models import JobObservation, WorkspaceScrapeRun
from api.user_product.scrape_service import (
    create_scrape_run, execute_user_scrape, latest_profile, workspace_adapters,
)
from api.user_product.scraper_adapters import ScrapeSourceError
from tests.test_user_product_automation_api import AUTO, world  # noqa: F401 (fixture)

FEED = (Path(__file__).parent / "fixtures" / "teamtailor_jobs.rss").read_bytes()
BOARD = "teamtailor:acme"
JOB_URL = "https://acme.teamtailor.com/jobs/101-python-engineer"
PROFILE = {"target_roles": ["Python Developer"], "confirmed_skills": ["Python", "Rust"]}


def rss(items="", root="rss"):
    return (
        f'<{root} xmlns:tt="https://teamtailor.com/locations"><channel><title>Acme</title>'
        f"{items}</channel></{root}>"
    ).encode()


def item(number, *, link=None, remote="fully", places=(("", "", "Sweden"),)):
    where = "".join(
        f"<tt:location><tt:name>{name}</tt:name><tt:city>{city}</tt:city>"
        f"<tt:country>{country}</tt:country></tt:location>" for name, city, country in places
    )
    link = link or f"https://acme.teamtailor.com/jobs/{number}"
    return (
        f"<item><title>Python Engineer {number}</title><description>Python</description><link>{link}</link>"
        f"<remoteStatus>{remote}</remoteStatus><tt:locations>{where}</tt:locations></item>"
    )


@pytest.fixture
def http(monkeypatch):
    """Fake the network under the real HTTP helper. ``answer`` maps a URL to (status, body)."""
    seen = []

    def install(answer):
        def get(url, **kwargs):
            seen.append((url, kwargs))
            status, body = answer(url)
            response = requests.Response()
            response.status_code, response.url = status, url
            response.iter_content = lambda chunk_size: iter([body])
            response.close = lambda: None
            return response
        monkeypatch.setattr(scraper_adapters.requests, "get", get)
        return seen
    return install


# ---- reading the feed -------------------------------------------------------

def test_feed_becomes_jobs(http):
    seen = http(lambda url: (200, FEED))
    engineer, analyst = ats.fetch_company_board(BOARD, PROFILE)
    assert engineer == {
        "title": "Python Engineer", "company": "Acme Labs", "url": JOB_URL, "source": "teamtailor",
        "description": "Location: Sweden\nBuild with Python & Go.",
        "facts": {"is_remote": True, "remote_work_countries": ["Sweden"], "skills": ["Python"],
                  "industry": None, "seniority": None},
    }
    assert analyst["description"].startswith("Location: Stockholm, Sweden\n")
    assert analyst["facts"]["is_remote"] is None and analyst["facts"]["remote_work_countries"] is None
    assert "Example Street" not in str(analyst)
    [(url, options)] = seen
    assert urlsplit(url).netloc == "acme.teamtailor.com" and urlsplit(url).path == "/jobs.rss"
    assert options["allow_redirects"] is False and options["timeout"]
    assert "Python" not in url and "Rust" not in url


def test_company_without_openings_is_empty(http):
    http(lambda url: (200, rss()))
    assert ats.fetch_company_board(BOARD, PROFILE) == []


@pytest.mark.parametrize("body", [
    b"", b"not xml", b"<html><body>Moved</body></html>", b"<rss></rss>", rss("<item>"), rss(root="feed"),
])
def test_unreadable_feed_is_an_error_not_an_empty_board(http, body):
    http(lambda url: (200, body))
    with pytest.raises(ScrapeSourceError) as error:
        ats.fetch_company_board(BOARD, PROFILE)
    assert error.value.code == "invalid_source_response"


def test_items_with_missing_parts_are_skipped(http):
    http(lambda url: (200, rss("<item/><item><title>Python</title></item>" + item(1))))
    assert [job["title"] for job in ats.fetch_company_board(BOARD, PROFILE)] == ["Python Engineer 1"]


def test_xml_entities_never_read_files_or_grow(http, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    body = (f'<!DOCTYPE rss [<!ENTITY x SYSTEM "{secret.as_uri()}"><!ENTITY y "BOOM">]>'.encode()
            + rss(item(1).replace("<description>Python", "<description>Python &x; &y;")))
    http(lambda url: (200, body))
    text = str(ats.fetch_company_board(BOARD, PROFILE))
    assert "TOPSECRET" not in text and "BOOM" not in text


@pytest.mark.parametrize(("places", "remote", "is_remote", "countries"), [
    ([("Sweden", "", "Sweden"), ("Remote", "", "Norway")], "fully", True, ["Sweden", "Norway"]),
    ([("Stockholm", "Stockholm", "Sweden")], "fully", True, None),
    ([("Georgia", "", "United States")], "fully", True, None),  # the state, not the country
    ([("Sweden", "", "Sweden"), ("Oslo", "Oslo", "Norway")], "fully", True, None),
    ([("Nordics", "", "")], "fully", True, None),
    ([], "fully", True, None),
    ([("Sweden", "", "Sweden")], "onsite", False, None),
    ([("Sweden", "", "Sweden")], "none", None, None),
    ([("Sweden", "", "Sweden")], "temporary", None, None),
    ([("Sweden", "", "Sweden")], "something-new", None, None),
])
def test_only_a_clearly_stated_country_counts(http, places, remote, is_remote, countries):
    http(lambda url: (200, rss(item(1, remote=remote, places=places))))
    [job] = ats.fetch_company_board(BOARD, PROFILE)
    assert (job["facts"]["is_remote"], job["facts"]["remote_work_countries"]) == (is_remote, countries)


# ---- paging -----------------------------------------------------------------

def paged(total, title="Python"):
    def answer(url):
        query = parse_qs(urlsplit(url).query)
        start, size = int(query["offset"][0]), int(query["per_page"][0])
        rows = "".join(item(n) for n in range(start, min(total, start + size)))
        return 200, rss(rows.replace("Python", title))
    return answer


def test_later_pages_are_read_until_a_short_one(http):
    seen = http(lambda url: (200, rss("".join(
        item(n).replace("Python", "Python" if n == 150 else "Chef") for n in
        (range(100) if "offset=0" in url else range(100, 151))))))
    assert [job["title"] for job in ats.fetch_company_board(BOARD, PROFILE)] == ["Python Engineer 150"]
    assert len(seen) == 2


def test_paging_and_results_are_bounded(http):
    seen = http(paged(10_000, title="Chef"))
    assert ats.fetch_company_board(BOARD, PROFILE) == []
    assert len(seen) == 10
    seen.clear()
    http(paged(10_000))
    assert len(ats.fetch_company_board(BOARD, PROFILE)) == ats.MAX_JOBS_PER_SOURCE
    assert len(seen) == 1


def test_server_that_ignores_paging_is_not_asked_again(http):
    seen = http(lambda url: (200, rss("".join(item(n) for n in range(100)).replace("Python", "Chef"))))
    assert ats.fetch_company_board(BOARD, PROFILE) == []
    assert len(seen) == 2


def test_failed_later_page_keeps_what_was_found(http):
    first = "".join(item(n).replace("Python", "Chef" if n else "Python") for n in range(100))
    http(lambda url: (200, rss(first)) if "offset=0" in url else (500, b""))
    assert len(ats.fetch_company_board(BOARD, PROFILE)) == 1
    http(lambda url: (200, rss(first.replace("Python", "Chef"))) if "offset=0" in url else (500, b""))
    with pytest.raises(ScrapeSourceError):
        ats.fetch_company_board(BOARD, PROFILE)


# ---- hosts and names --------------------------------------------------------

def test_teamtailor_links_become_boards():
    for link in ("https://acme.teamtailor.com", "https://ACME.teamtailor.com/jobs/1-x?a=b", "teamtailor:Acme"):
        assert ats.parse_company_board(link) == BOARD
    assert ats.parse_company_board("https://acme.na.teamtailor.com/jobs") == "teamtailor:acme.na"


@pytest.mark.parametrize("bad", [
    "http://acme.teamtailor.com", "https://teamtailor.com/acme", "https://www.teamtailor.com/jobs",
    "https://app.teamtailor.com/x", "https://acme.teamtailor.com.evil.test/", "https://evilteamtailor.com/",
    "https://evil.test@acme.teamtailor.com/", "https://acme.teamtailor.com:8443/", "https://a.b.teamtailor.com/",
    "https://careers.acme.test/jobs", "teamtailor:evil.test#", "teamtailor:evil.test", "teamtailor:127.0.0.1",
    "teamtailor:a@b", "teamtailor:a?b", "teamtailor:-a", "teamtailor:a-", "teamtailor:", "teamtailor:na",
    "teamtailor:a\\b", "teamtailor:%61", "teamtailor:а", "teamtailor:" + "a" * 64,
])
def test_hostile_company_names_are_refused(bad):
    with pytest.raises(ValueError, match="Teamtailor"):
        ats.parse_company_board(bad)


def test_a_bad_stored_name_is_never_fetched(http):
    seen = http(lambda url: (200, FEED))
    with pytest.raises(ScrapeSourceError):
        ats.fetch_company_board("teamtailor:evil.test/#", PROFILE)
    assert seen == []


def test_links_to_other_sites_are_dropped(http):
    trap = "".join(item(n, link=link) for n, link in enumerate((
        "https://evil.test/1", "https://other.teamtailor.com/jobs/1", "http://acme.teamtailor.com/jobs/1",
        "javascript:alert(1)")))
    http(lambda url: (200, rss(trap + item(9))))
    assert [job["title"] for job in ats.fetch_company_board(BOARD, PROFILE)] == ["Python Engineer 9"]


def test_company_on_its_own_domain_is_named_as_the_reason(http):
    http(lambda url: (200, rss(item(1, link="https://careers.acme.test/jobs/1"))))
    with pytest.raises(ScrapeSourceError) as error:
        ats.fetch_company_board(BOARD, PROFILE)
    assert error.value.code == "custom_domain"


# ---- runs and workspaces ----------------------------------------------------

def run_search(world, label, base):
    async def go():
        space = world.spaces[label]
        async with world.database.transaction(space) as session:
            adapters = await workspace_adapters(session, space, base)
            profile = await latest_profile(session, space)
            run = await create_scrape_run(session, space, profile.id, adapters)
            run_id = run.id
        await execute_user_scrape(world.database, space, run_id, adapters)
        async with world.database.transaction(space) as session:
            run = await session.get(WorkspaceScrapeRun, run_id)
            jobs = await ats_jobs(session, space)
            return run.status, {r["source"]: r for r in json.loads(run.source_results_json)}, jobs
    return asyncio.run(go())


async def ats_jobs(session, space):
    from sqlalchemy import select
    rows = await session.scalars(select(JobObservation).where(JobObservation.workspace_id == space))
    return [(row.url, row.source) for row in rows]


def test_one_failing_company_does_not_stop_the_others(world, http):
    long_name = "teamtailor:" + "a" * 60
    boards = ["teamtailor:broken", BOARD, long_name]
    assert world.enable(company_boards=boards).status_code == 200

    def answer(url):
        host = urlsplit(url).netloc
        if host.startswith("broken"):
            return 503, b""
        return 200, FEED.replace(b"acme.teamtailor.com", host.encode())
    http(answer)
    status, sources, jobs = run_search(world, "a", {})
    assert status == "partial"
    assert sources["teamtailor:broken"]["error_code"] == "source_unavailable"
    assert sources[BOARD]["saved_jobs"] == 1 and sources[long_name]["saved_jobs"] == 1
    assert all(len(source) <= 32 for _, source in jobs)  # the column's limit in PostgreSQL


def test_boards_belong_to_one_workspace(world, http):
    http(lambda url: (200, FEED))
    assert world.enable("a", company_boards=["https://acme.teamtailor.com/jobs"]).status_code == 200
    assert world.clients["a"].get(AUTO).json()["data"]["company_boards"] == [BOARD]
    assert world.clients["b"].get(AUTO).json()["data"]["company_boards"] == []
    run_search(world, "a", {})
    _, sources, jobs = run_search(world, "b", {"public": lambda profile: []})
    assert set(sources) == {"public"} and jobs == []


# ---- discovery only ---------------------------------------------------------

def test_auto_apply_refuses_teamtailor(world, monkeypatch):
    assert ats.detect_platform(JOB_URL) is None
    assert not any("teamtailor" in host for host in ats.APPLY_HOSTS)
    job_id, _ = world.add_job(url=JOB_URL)
    assert world.enable(include_unknown=True, min_fit_score=0).status_code == 200
    refused = world.clients["a"].post(f"{AUTO}/jobs/{job_id}")
    assert refused.status_code == 409 and "cannot be automated" in refused.json()["detail"]
    assert world.work() == (None, [])  # the worker finds nothing to send
    assert world.clients["a"].get(AUTO).json()["data"]["attempts"] == []

    def no_network(*args, **kwargs):
        raise AssertionError("nothing may be opened")
    monkeypatch.setattr(apply_browser.requests, "get", no_network)
    result = apply_browser.submit_application(
        JOB_URL, applicant={}, answers={}, cv_path=Path("x"), cover_letter="", before_click=no_network)
    assert (result.status, result.reason) == ("needs_user", "manual_site")
    assert apply_service.detect_platform is ats.detect_platform
