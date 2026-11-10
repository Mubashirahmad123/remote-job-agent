"""Workspace isolation and lifecycle tests for user-triggered public scrapes."""

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import user_jobs, user_profile, user_runs, user_scrapes
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import issue_session
from api.user_product.database import UserDatabase
from api.user_product.models import Base
from api.user_product.scraper_adapters import ScrapeSourceError


def _policy(role, skill):
    return {
        "profession": "software_it",
        "target_roles": [role],
        "experience_years": 5,
        "confirmed_skills": [skill],
        "eligibility_requirements": {
            "residence_country": "India",
            "work_authorized_countries": ["India"],
            "remote_work_countries": ["India"],
            "relocation_countries": [],
            "sponsorship_required": False,
        },
        "preferences": {
            "seniority": "mid",
            "constraints": [],
            "learnable_gaps": [],
            "avoided_stacks": [],
            "preferred_employers": [],
            "avoided_employers": [],
            "preferred_industries": [],
            "avoided_industries": [],
            "preferred_timezones": [],
            "daily_shortlist_limit": 10,
        },
    }


def _clients(tmp_path, adapters):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'scrapes.db'}")
    app = FastAPI()
    app.state.user_product_database = database
    app.state.user_scrape_adapters = adapters
    for module in (user_profile, user_jobs, user_runs, user_scrapes):
        app.include_router(module.router)

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        credentials = {}
        async with database.transaction() as session:
            for label in ("a", "b"):
                account, workspace = await create_account_workspace(
                    session,
                    email=f"{label}@scrape.example.test",
                    password_hash="test-password-hash",
                )
                raw_session, _identity = await issue_session(
                    session, account=account, workspace=workspace
                )
                credentials[label] = raw_session
        return credentials

    credentials = asyncio.run(setup())
    clients = {}
    for label, raw_session in credentials.items():
        client = TestClient(app)
        client.cookies.set("rja_user_session", raw_session)
        client.cookies.set("rja_user_csrf", f"csrf-{label}")
        clients[label] = client
    return database, app, clients


def _save_profile(client, label, role, skill):
    return client.put(
        "/api/user/v1/profile",
        json=_policy(role, skill),
        headers={"X-CSRF-Token": f"csrf-{label}"},
    )


def _job(title, skill, url):
    return {
        "title": title,
        "company": "Workspace Search Co",
        "url": url,
        "description": "A remote role with evidence supplied by the board.",
        "facts": {
            "is_remote": True,
            "remote_work_countries": ["India"],
            "skills": [skill],
        },
    }


def test_scrape_runs_are_profile_driven_persisted_and_workspace_scoped(tmp_path):
    def remoteok(profile):
        role = profile["target_roles"][0]
        skill = profile["confirmed_skills"][0]
        title = role if "Backend" in role else "Sales Manager"
        return [_job(title, skill, f"https://remoteok.com/{role.replace(' ', '-')}")]

    def remotive(profile):
        role = profile["target_roles"][0]
        skill = profile["confirmed_skills"][0]
        title = role if "Backend" in role else "Sales Manager"
        return [_job(title, skill, f"https://remoteok.com/{role.replace(' ', '-')}")]

    database, _app, clients = _clients(
        tmp_path, {"remoteok": remoteok, "remotive": remotive}
    )
    a, b = clients["a"], clients["b"]
    try:
        assert _save_profile(a, "a", "Backend Engineer", "Python").status_code == 200
        assert _save_profile(b, "b", "Sales Manager", "Salesforce").status_code == 200

        started_a = a.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        )
        assert started_a.status_code == 202
        scrape_a = a.get(f"/api/user/v1/scrapes/{started_a.json()['id']}").json()
        assert scrape_a["status"] == "completed"
        assert scrape_a["saved_jobs"] == 1
        assert scrape_a["evaluation_run_id"]
        assert all(item["status"] == "completed" for item in scrape_a["source_results"])
        assert scrape_a["events"][0]["message"].startswith("Manual scrape started")
        assert any(event["source"] == "remoteok" for event in scrape_a["events"])
        assert scrape_a["events"][-1]["message"].startswith("Scrape finished")

        started_b = b.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-b"}
        )
        assert started_b.status_code == 202
        scrape_b = b.get(f"/api/user/v1/scrapes/{started_b.json()['id']}").json()
        assert scrape_b["status"] == "completed"
        assert scrape_b["saved_jobs"] == 1

        jobs_a = a.get("/api/user/v1/jobs").json()["data"]
        jobs_b = b.get("/api/user/v1/jobs").json()["data"]
        assert len(jobs_a) == len(jobs_b) == 1
        assert jobs_a[0]["title"] == "Backend Engineer"
        assert jobs_b[0]["title"] == "Sales Manager"
        assert jobs_a[0]["source"] == "remoteok"
        assert b.get(f"/api/user/v1/scrapes/{scrape_a['id']}").status_code == 404
        assert a.get(f"/api/user/v1/scrapes/{scrape_b['id']}").status_code == 404

        matches = a.get(
            f"/api/user/v1/runs/{scrape_a['evaluation_run_id']}/matches"
        ).json()["data"]
        assert len(matches) == 1
        assert matches[0]["job_title"] == "Backend Engineer"
        assert matches[0]["profile_version_id"] == scrape_a["profile_version_id"]

        duplicate = a.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        )
        assert duplicate.status_code == 202
        duplicate_run = a.get(
            f"/api/user/v1/scrapes/{duplicate.json()['id']}"
        ).json()
        assert duplicate_run["fetched_jobs"] == 2
        assert duplicate_run["saved_jobs"] == 0
        assert len(a.get("/api/user/v1/jobs").json()["data"]) == 1
        assert _save_profile(a, "a", "API Developer", "Python").status_code == 200
        historical_scrape = a.get(
            f"/api/user/v1/scrapes/{scrape_a['id']}"
        ).json()
        assert historical_scrape["profile_version_id"] == scrape_a["profile_version_id"]
    finally:
        for client in clients.values():
            client.close()
        asyncio.run(database.dispose())


def test_scrape_requires_profile_and_csrf_and_rejects_an_active_run(tmp_path):
    database, _app, clients = _clients(tmp_path, {"remoteok": lambda _profile: []})
    client = clients["a"]
    try:
        assert client.post("/api/user/v1/scrapes").status_code == 403
        assert client.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        ).status_code == 409
        assert _save_profile(
            client, "a", "Backend Engineer", "Python"
        ).status_code == 200

        from api.user_product.models import ProfileVersion, WorkspaceScrapeRun

        profile_id = client.get("/api/user/v1/profile").json()["data"]["id"]

        async def insert_pending():
            async with database.transaction() as session:
                profile = await session.get(ProfileVersion, profile_id)
                session.add(
                    WorkspaceScrapeRun(
                        workspace_id=profile.workspace_id,
                        profile_version_id=profile_id,
                        status="pending",
                        source_results_json=json.dumps(
                            [
                                {
                                    "source": "remoteok",
                                    "status": "pending",
                                    "fetched_jobs": 0,
                                    "saved_jobs": 0,
                                    "error_code": None,
                                }
                            ]
                        ),
                    )
                )

        asyncio.run(insert_pending())
        conflict = client.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        )
        assert conflict.status_code == 409
        assert "already running" in conflict.json()["detail"]
    finally:
        for current in clients.values():
            current.close()
        asyncio.run(database.dispose())


def test_all_source_failures_are_reported_without_provider_details(tmp_path):
    def fail(_profile):
        raise ScrapeSourceError("source_unavailable")

    database, _app, clients = _clients(tmp_path, {"remoteok": fail, "remotive": fail})
    client = clients["a"]
    try:
        assert _save_profile(
            client, "a", "Backend Engineer", "Python"
        ).status_code == 200
        response = client.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        )
        assert response.status_code == 202
        result = client.get(f"/api/user/v1/scrapes/{response.json()['id']}").json()
        assert result["status"] == "failed"
        assert result["error_code"] == "all_sources_failed"
        assert all(
            item["status"] == "failed"
            and item["error_code"] == "source_unavailable"
            for item in result["source_results"]
        )
    finally:
        for current in clients.values():
            current.close()
        asyncio.run(database.dispose())


def test_one_source_failure_preserves_successful_results_as_partial(tmp_path):
    def fail(_profile):
        raise ScrapeSourceError("source_unavailable")

    database, _app, clients = _clients(
        tmp_path,
        {
            "remoteok": lambda _profile: [
                _job("Backend Engineer", "Python", "https://remoteok.com/partial")
            ],
            "remotive": fail,
        },
    )
    client = clients["a"]
    try:
        assert _save_profile(
            client, "a", "Backend Engineer", "Python"
        ).status_code == 200
        response = client.post(
            "/api/user/v1/scrapes", headers={"X-CSRF-Token": "csrf-a"}
        )
        result = client.get(f"/api/user/v1/scrapes/{response.json()['id']}").json()
        assert result["status"] == "partial"
        assert result["saved_jobs"] == 1
        assert result["evaluation_run_id"]
        assert [item["status"] for item in result["source_results"]] == [
            "completed",
            "failed",
        ]
    finally:
        for current in clients.values():
            current.close()
        asyncio.run(database.dispose())


def test_public_adapters_validate_payloads_and_only_send_role_search(monkeypatch):
    from api.user_product import scraper_adapters

    requests_seen = []

    class Response:
        def __init__(self, value):
            self.value = json.dumps(value).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            assert chunk_size == 65536
            yield self.value

    def fake_get(url, **kwargs):
        requests_seen.append((url, kwargs))
        if url == scraper_adapters.REMOTIVE_URL:
            return Response(
                {
                    "jobs": [
                        {
                            "title": "Backend Engineer",
                            "company_name": "Remote Company",
                            "url": "https://jobs.example.test/1",
                            "description": "<p>Build APIs</p>",
                            "tags": ["Python"],
                            "category": "Software",
                        },
                        {
                            "title": "Unsafe URL",
                            "company_name": "Bad Source",
                            "url": "javascript:alert(1)",
                        },
                    ]
                }
            )
        return Response(
            [
                {"position": "Backend Engineer", "company": "RemoteOK Co",
                 "url": "/remote-jobs/backend", "description": "<p>Remote work</p>",
                 "tags": ["Python"]},
                {"position": "", "company": "Missing title", "url": "https://remoteok.com/x"},
            ]
        )

    monkeypatch.setattr(scraper_adapters.requests, "get", fake_get)
    profile = {
        "target_roles": ["Backend Engineer", "API Developer"],
        "confirmed_skills": ["Python"],
        "eligibility_requirements": {"residence_country": "Private Country"},
    }
    remotive_jobs = scraper_adapters.fetch_remotive_jobs(profile)
    remoteok_jobs = scraper_adapters.fetch_remoteok_jobs(profile)
    assert len(remotive_jobs) == len(remoteok_jobs) == 1
    assert remotive_jobs[0]["description"] == "Build APIs"
    assert remoteok_jobs[0]["url"] == "https://remoteok.com/remote-jobs/backend"
    assert requests_seen[0][1]["params"] == {"search": "Backend Engineer API Developer"}
    assert requests_seen[0][1]["allow_redirects"] is False
    assert "Private Country" not in str(requests_seen[0][1])


def test_public_api_adapters_normalize_supported_boards_and_keep_profile_private(
    monkeypatch,
):
    from api.user_product import scraper_adapters

    responses = {
        scraper_adapters.ARBEITNOW_URL: {
            "data": [
                {
                    "title": "Backend Engineer",
                    "company_name": "Arbeit Company",
                    "url": "https://arbeit.example.test/jobs/1",
                    "description": "<p>Build APIs</p>",
                    "tags": ["Python"],
                    "remote": True,
                },
                {
                    "title": "Office Engineer",
                    "company_name": "Local Company",
                    "url": "https://arbeit.example.test/jobs/2",
                    "remote": False,
                },
            ]
        },
        scraper_adapters.HIMALAYAS_URL: {
            "jobs": [
                {
                    "title": "Backend Engineer",
                    "companyName": "Himalayas Company",
                    "applicationLink": "/jobs/1",
                    "description": "Build APIs",
                    "categories": ["Python"],
                }
            ]
        },
        scraper_adapters.JOBICY_URL: {
            "jobs": [
                {
                    "jobTitle": "Backend Engineer",
                    "companyName": "Jobicy Company",
                    "url": "/jobs/1",
                    "jobDescription": "Build APIs",
                    "jobIndustry": ["Software"],
                }
            ]
        },
        scraper_adapters.THEMUSE_URL: {
            "results": [
                {
                    "name": "Backend Engineer",
                    "company": {"name": "Muse Company"},
                    "refs": {"landing_page": "/jobs/1"},
                    "contents": "<p>Build APIs</p>",
                    "categories": [{"name": "Software Engineering"}],
                }
            ]
        },
        scraper_adapters.WORKINGNOMADS_URL: [
            {
                "position": "Backend Engineer",
                "company_name": "Working Nomads Company",
                "url": "https://workingnomads.example.test/jobs/1",
                "description": "Build APIs",
                "tags": ["Python"],
            }
        ],
    }
    calls = []

    def fake_read_json(url, *, params=None):
        calls.append((url, params))
        return responses[url]

    monkeypatch.setattr(scraper_adapters, "_read_json", fake_read_json)
    profile = {
        "profession": "software_it",
        "target_roles": ["Backend Engineer", "API Developer"],
        "confirmed_skills": ["Python"],
        "eligibility_requirements": {"residence_country": "Private Country"},
    }

    arbeitnow = scraper_adapters.fetch_arbeitnow_jobs(profile)
    himalayas = scraper_adapters.fetch_himalayas_jobs(profile)
    jobicy = scraper_adapters.fetch_jobicy_jobs(profile)
    muse = scraper_adapters.fetch_themuse_jobs(profile)
    workingnomads = scraper_adapters.fetch_workingnomads_jobs(profile)

    assert len(arbeitnow) == len(himalayas) == len(jobicy) == len(muse) == 1
    assert len(workingnomads) == 1
    assert arbeitnow[0]["facts"]["is_remote"] is True
    assert himalayas[0]["url"] == "https://himalayas.app/jobs/1"
    assert jobicy[0]["company"] == "Jobicy Company"
    assert muse[0]["facts"]["is_remote"] is None
    assert workingnomads[0]["title"] == "Backend Engineer"
    assert dict(calls)[scraper_adapters.JOBICY_URL] == {
        "count": str(scraper_adapters.MAX_JOBS_PER_SOURCE),
        "tag": "Backend Engineer API Developer",
    }
    assert dict(calls)[scraper_adapters.THEMUSE_URL] == {
        "category": "Software Engineering",
        "page": "1",
    }
    assert "Private Country" not in str(calls)
    assert "Python" not in str(calls)
    try:
        scraper_adapters.fetch_themuse_jobs({**profile, "profession": "marketing"})
    except scraper_adapters.ScrapeSourceError as exc:
        assert exc.code == "profile_not_supported"
    else:
        raise AssertionError("The Muse must not search an unverified profession")


def test_public_rss_adapters_parse_entries_with_bounded_fetch(monkeypatch):
    from api.user_product import scraper_adapters

    rss = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel><item>
      <title>Example Co: Backend Engineer</title>
      <link>/remote-jobs/backend-engineer</link>
      <description>&lt;p&gt;Build APIs&lt;/p&gt;</description>
    </item></channel></rss>"""
    requests_seen = []

    def fake_read_response(url, accept, *, params=None):
        requests_seen.append((url, accept, params))
        return rss

    monkeypatch.setattr(scraper_adapters, "_read_response", fake_read_response)
    profile = {"target_roles": ["Backend Engineer"]}
    weworkremotely = scraper_adapters.fetch_weworkremotely_jobs(profile)
    remotetech = scraper_adapters.fetch_remotetech_jobs(profile)

    assert weworkremotely[0]["title"] == "Backend Engineer"
    assert weworkremotely[0]["company"] == "Example Co"
    assert weworkremotely[0]["url"] == (
        "https://weworkremotely.com/remote-jobs/backend-engineer"
    )
    assert remotetech[0]["source"] == "remotetech"
    assert requests_seen == [
        (scraper_adapters.WEWORKREMOTELY_RSS_URL,
         "application/rss+xml, application/xml, text/xml", None),
        (scraper_adapters.REMOTETECH_RSS_URL,
         "application/rss+xml, application/xml, text/xml", None),
    ]
