"""Offline API coverage for the user-owned jobs, evaluations, and materials."""

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import user_jobs, user_materials, user_profile, user_runs
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import issue_session
from api.user_product.database import UserDatabase
from api.user_product.models import Base


def _policy(**updates):
    profile = {
        "profession": "software_it",
        "target_roles": ["Backend Engineer"],
        "experience_years": 6,
        "confirmed_skills": ["Python", "PostgreSQL"],
        "eligibility_requirements": {
            "residence_country": "India",
            "work_authorized_countries": ["India"],
            "remote_work_countries": ["India"],
            "relocation_countries": [],
            "sponsorship_required": False,
        },
        "preferences": {
            "seniority": "senior",
            "constraints": ["No on-call rotation"],
            "learnable_gaps": ["Kubernetes"],
            "avoided_stacks": ["PHP"],
            "preferred_employers": ["Example Corp"],
            "avoided_employers": [],
            "preferred_industries": ["SaaS"],
            "avoided_industries": ["Gambling"],
            "preferred_timezones": ["IST"],
            "daily_shortlist_limit": 8,
        },
    }
    profile.update(updates)
    return profile


def _app_and_clients(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'jobs-materials.db'}")
    app = FastAPI()
    app.state.user_product_database = database
    app.include_router(user_profile.router)
    app.include_router(user_jobs.router)
    app.include_router(user_runs.router)
    app.include_router(user_materials.router)

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        credentials = {}
        async with database.transaction() as session:
            for label in ("a", "b"):
                account, workspace = await create_account_workspace(
                    session,
                    email=f"{label}@example.test",
                    password_hash="test-password-hash",
                )
                raw_session, _identity = await issue_session(
                    session, account=account, workspace=workspace
                )
                credentials[label] = (raw_session, workspace.id)
        return credentials

    credentials = asyncio.run(setup())
    clients = {}
    for label, (raw_session, _workspace_id) in credentials.items():
        client = TestClient(app)
        client.cookies.set("rja_user_session", raw_session)
        client.cookies.set("rja_user_csrf", f"csrf-{label}")
        clients[label] = client
    return database, app, clients


def _csrf(client, label):
    return {"X-CSRF-Token": f"csrf-{label}"}


def _save_profile(client, label):
    response = client.put(
        "/api/user/v1/profile",
        json=_policy(),
        headers=_csrf(client, label),
    )
    assert response.status_code == 200
    return response.json()["data"]


def test_profile_versions_validate_policy_sections_and_remain_readable(tmp_path):
    database, _app, clients = _app_and_clients(tmp_path)
    try:
        client = clients["a"]
        first = _save_profile(client, "a")
        changed = _policy()
        changed["confirmed_skills"] = ["Python", "TypeScript"]
        second_response = client.put(
            "/api/user/v1/profile", json=changed, headers=_csrf(client, "a")
        )
        assert second_response.status_code == 200
        assert second_response.json()["data"]["version"] == 2
        old = client.get("/api/user/v1/profile/versions/1")
        assert old.status_code == 200
        assert old.json()["data"]["policy"]["confirmed_skills"] == ["Python", "PostgreSQL"]
        assert client.get("/api/user/v1/profile/versions").json()["data"][0]["version"] == 2
        assert clients["b"].get("/api/user/v1/profile/versions/1").status_code == 404

        invalid = client.put(
            "/api/user/v1/profile",
            json={**_policy(), "experience_years": -1},
            headers=_csrf(client, "a"),
        )
        assert invalid.status_code == 422
        assert client.get("/api/user/v1/profile").json()["data"]["version"] == 2
        assert first["policy"]["preferences"]["daily_shortlist_limit"] == 8
    finally:
        for client in clients.values():
            client.close()
        asyncio.run(database.dispose())


def test_jobs_runs_evidence_and_materials_are_workspace_scoped(tmp_path, monkeypatch):
    database, app, clients = _app_and_clients(tmp_path)
    a = clients["a"]
    b = clients["b"]
    try:
        profile_a = _save_profile(a, "a")
        _save_profile(b, "b")
        forged_workspace = a.post(
            "/api/user/v1/jobs",
            headers=_csrf(a, "a"),
            json={
                "workspace_id": "caller-selected-workspace",
                "title": "Should not be accepted",
                "company": "Untrusted",
                "facts": {},
            },
        )
        assert forged_workspace.status_code == 422
        job_response = a.post(
            "/api/user/v1/jobs",
            headers=_csrf(a, "a"),
            json={
                "title": "Senior Backend Engineer",
                "company": "Example Corp",
                "url": "https://jobs.example.test/1",
                "description": "Build APIs",
                "facts": {
                    "is_remote": True,
                    "remote_work_countries": ["India"],
                    "seniority": "senior",
                    "skills": ["Python", "PostgreSQL"],
                    "industry": "SaaS",
                    "timezone": "IST",
                },
            },
        )
        assert job_response.status_code == 201
        job_id = job_response.json()["data"]["id"]
        unknown_job_id = a.post(
            "/api/user/v1/jobs",
            headers=_csrf(a, "a"),
            json={
                "title": "Backend Engineer",
                "company": "Unknown Corp",
                "facts": {
                    "is_remote": True,
                    "remote_work_countries": None,
                    "seniority": "senior",
                },
            },
        ).json()["data"]["id"]
        failed_job_id = a.post(
            "/api/user/v1/jobs",
            headers=_csrf(a, "a"),
            json={
                "title": "Backend Engineer",
                "company": "Other Corp",
                "facts": {
                    "is_remote": False,
                    "work_country": "United States",
                    "seniority": "executive",
                },
            },
        ).json()["data"]["id"]
        assert b.get("/api/user/v1/jobs").json()["data"] == []

        evaluated = a.post(
            "/api/user/v1/runs/evaluate",
            headers=_csrf(a, "a"),
            json={"job_ids": [job_id, unknown_job_id, failed_job_id]},
        )
        assert evaluated.status_code == 201
        run = evaluated.json()["data"]
        assert run["status"] == "completed"
        assert run["evaluated_jobs"] == 3
        assert run["profile_version_id"] == profile_a["id"]
        matches_response = a.get(f"/api/user/v1/runs/{run['id']}/matches")
        assert matches_response.status_code == 200
        matches = matches_response.json()["data"]
        match_by_job = {record["job_observation_id"]: record for record in matches}
        match = match_by_job[job_id]
        assert match["job_observation_id"] == job_id
        assert match["profile_version_id"] == profile_a["id"]
        assert match["eligibility"] == "pass"
        assert match["eligibility_reasons"]
        assert match["fit_score"] > 0
        assert any("overlap" in reason for reason in match["fit_reasons"])
        assert match_by_job[unknown_job_id]["eligibility"] == "unknown"
        assert match_by_job[unknown_job_id]["eligibility_reasons"]
        assert match_by_job[failed_job_id]["eligibility"] == "fail"
        assert match_by_job[failed_job_id]["eligibility_reasons"]
        assert b.get(f"/api/user/v1/runs/{run['id']}/matches").status_code == 404
        assert b.post(
            "/api/user/v1/runs/evaluate",
            headers=_csrf(b, "b"),
            json={"job_ids": [job_id]},
        ).status_code == 404

        inaccessible = b.get("/api/user/v1/materials")
        assert inaccessible.status_code == 200
        assert inaccessible.json()["data"] == []
        assert b.get(f"/api/user/v1/runs/{run['id']}/matches").status_code == 404

        unavailable = a.post(
            "/api/user/v1/materials/generate",
            headers=_csrf(a, "a"),
            json={"kind": "cover_letter", "match_id": match["id"]},
        )
        assert unavailable.status_code == 503
        assert "no provider adapter" in unavailable.json()["detail"]
        assert a.get("/api/user/v1/materials").json()["data"] == []

        class FixtureMaterialGenerator:
            async def generate_material(self, **context):
                assert context["kind"] == "cover_letter"
                assert context["match"]["id"] == match["id"]
                return {
                    "title": "Generated review draft",
                    "content": "Adapter-produced content for review.",
                }

        app.state.user_product_material_generator = FixtureMaterialGenerator()
        generated = a.post(
            "/api/user/v1/materials/generate",
            headers=_csrf(a, "a"),
            json={"kind": "cover_letter", "match_id": match["id"]},
        )
        assert generated.status_code == 201
        assert generated.json()["data"]["title"] == "Generated review draft"
        assert a.get("/api/user/v1/materials").json()["data"][0]["id"] == generated.json()["data"]["id"]
        assert b.get(
            f"/api/user/v1/materials/{generated.json()['data']['id']}"
        ).status_code == 404

        authored = a.post(
            "/api/user/v1/materials",
            headers=_csrf(a, "a"),
            json={
                "kind": "cover_letter",
                "title": "My review draft",
                "content": "User-authored review material",
                "match_id": match["id"],
            },
        )
        assert authored.status_code == 201
        material_id = authored.json()["data"]["id"]
        assert a.get(f"/api/user/v1/materials/{material_id}").status_code == 200
        assert b.get(f"/api/user/v1/materials/{material_id}").status_code == 404

        import api.routers.user_runs as runs_module

        def fail_evaluation(_policy, _job):
            raise RuntimeError("sensitive exception details are not returned")

        monkeypatch.setattr(runs_module, "evaluate_job", fail_evaluation)
        failed = a.post(
            "/api/user/v1/runs/evaluate",
            headers=_csrf(a, "a"),
            json={"job_ids": [job_id]},
        )
        assert failed.status_code == 500
        assert "sensitive" not in failed.text
        failed_run = a.get("/api/user/v1/runs").json()["data"][0]
        assert failed_run["status"] == "failed"
        assert failed_run["error_code"] == "RuntimeError"
    finally:
        for client in clients.values():
            client.close()
        asyncio.run(database.dispose())


def test_profile_save_failure_is_not_reported_as_success():
    from pathlib import Path

    frontend = Path(__file__).resolve().parents[1] / "frontend"
    script = (frontend / "js" / "user-onboarding.js").read_text(encoding="utf-8")
    assert "Your profile was not saved" in script
    assert "Loading your saved profile" in script
    assert "eligibility_requirements" in script
    assert "preferred_timezones" in script
    assert "localStorage" not in script


def test_manual_evaluation_reads_the_job_description(tmp_path):
    database, _app, clients = _app_and_clients(tmp_path)
    try:
        client = clients["a"]
        _save_profile(client, "a")
        scores = []
        for description in ("Friendly team.", "You will write Python every day."):
            job = client.post("/api/user/v1/jobs", headers=_csrf(client, "a"), json={
                "title": "Engineer", "company": "Acme", "description": description, "facts": {}})
            run = client.post("/api/user/v1/runs/evaluate", headers=_csrf(client, "a"),
                              json={"job_ids": [job.json()["data"]["id"]]}).json()["data"]
            match = client.get(f"/api/user/v1/runs/{run['id']}/matches").json()["data"][0]
            scores.append(match["fit_score"])
        assert scores[1] > scores[0]
    finally:
        asyncio.run(database.dispose())
