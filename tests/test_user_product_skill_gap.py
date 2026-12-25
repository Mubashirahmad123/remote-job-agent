"""Skill gap per job: what the user confirmed, and what the posting asks for beyond it."""

import asyncio

import pytest
from sqlalchemy import event

from api.user_product.job_matching import evaluate_job, skill_gap
from tests.test_user_product_jobs_materials_api import (
    _app_and_clients,
    _csrf,
    _policy,
    _save_profile,
)


def policy(*skills, profession="software_it"):
    return {"profession": profession, "target_roles": ["Engineer"], "confirmed_skills": list(skills)}


def job(description="", title="Engineer", company="Acme", source=None, skills=()):
    return {"title": title, "company": company, "description": description, "source": source,
            "facts": {"skills": list(skills)}}


def missing(description, *skills, profession="software_it", **fields):
    return skill_gap(policy(*skills, profession=profession), job(description, **fields))["missing"]


# ---- matched --------------------------------------------------------------

def test_matched_keeps_the_users_wording_and_order():
    gap = skill_gap(policy("PostgreSQL", "Python", "Redis"), job("Python daily.", skills=["postgresql"]))
    assert gap == {"matched": ["PostgreSQL", "Python"], "missing": []}


@pytest.mark.parametrize(("description", "tags"), [
    ("Python and Docker.", []), ("", ["python", "Kafka"]), ("Pythonic dockers", []), ("", []),
    ("JavaScript only", ["Docker"]),
])
def test_matched_is_the_same_overlap_the_fit_score_uses(description, tags):
    profile, posting = policy("Python", "Docker", "JS"), job(description, skills=tags)
    prefix = "Confirmed user skills overlap with posting evidence: "
    scored = [reason[len(prefix):-1].split(", ") for reason in evaluate_job(profile, posting)["fit_reasons"]
              if reason.startswith(prefix)]
    assert sorted(s.casefold() for s in skill_gap(profile, posting)["matched"]) == (scored[0] if scored else [])


def test_a_title_alone_is_not_scored_so_it_is_not_shown_as_matched():
    posting = job(title="Python Developer")
    assert any("Skill fit is unknown" in r for r in evaluate_job(policy("Python"), posting)["fit_reasons"])
    assert skill_gap(policy("Python"), posting) == {"matched": [], "missing": []}


# ---- missing --------------------------------------------------------------

def test_missing_lists_observed_skills_first_then_text_in_reading_order():
    assert missing("We use Docker, then Kafka and docker again.", "Python",
                   title="Django Engineer", skills=["Temporal", "Python"]) == [
        "Temporal", "Django", "Docker", "Kafka"]


@pytest.mark.parametrize(("have", "asked"), [
    ("JS", "JavaScript"), ("JavaScript", "javascript"), ("Postgres", "PostgreSQL"),
    ("PostgreSQL", "postgres"), ("K8s", "Kubernetes"), ("Golang", "golang"), ("Go", "golang"),
    ("NodeJS", "Node.js"), ("Amazon Web Services", "AWS"), ("TS", "TypeScript"),
    ("Python (Django)", "Django"), ("Docker/Kubernetes", "Kubernetes"),
])
def test_another_spelling_of_a_confirmed_skill_is_never_missing(have, asked):
    assert missing(f"Must know {asked}.", have) == []
    assert missing("", have, skills=[asked]) == []


@pytest.mark.parametrize("text", [
    "Go above and beyond, and go to customers.", "Grade R or A, B or C.", "Excel in your role.",
    "React quickly to incidents. React to alerts.", "Responsibilities React quickly to change",
    "How users react, and why.", "A swift response and a spark of joy.", "Express yourself in spring.",
    "Rest well: unlimited time off.", "Your next step.", "Dockerized Javanese pythons",
    "No Java. Python not required.", "Read https://docker.com/python or mail java@redis.io",
])
def test_ambiguous_or_negated_words_are_not_skills(text):
    assert missing(text) == []


def test_a_skill_that_is_ruled_out_once_but_asked_for_elsewhere_is_listed():
    assert missing("No Java for this team, but Java is used by partners.") == ["Java"]


@pytest.mark.parametrize(("text", "expected"), [
    ("Strong React and TypeScript.", ["React", "TypeScript"]), ("React Native apps", ["React Native"]),
    ("C++, C# or .NET", ["C++", "C#", ".NET"]), ("Next.js, Node.js", ["Next.js", "Node.js"]),
    ("Java, not JavaScript", ["Java"]), ("Postgres/Redis", ["PostgreSQL", "Redis"]),
])
def test_clear_software_skills_are_found(text, expected):
    assert missing(text) == expected


def test_react_in_a_title_is_a_skill():
    assert missing("", title="React Developer") == ["React"]


def test_marketing_posting():
    text = ("Own search engine optimisation, Google Ads and email marketing. Report in GA4. "
            "Drive GTM plans with Python teams.")
    assert missing(text, "SEO", "Email Marketing", profession="marketing") == ["Google Ads", "Google Analytics"]


def test_sales_posting():
    text = "Lead generation, cold calls and CRM hygiene in Salesforce. Excel under pressure; MS Excel too."
    gap = skill_gap(policy("Lead Generation", "Excel", profession="sales"), job(text))
    assert gap["missing"] == ["Cold calling", "CRM", "Salesforce"]
    assert missing("This is an inbound role with no cold calling.", profession="sales") == []


def test_the_employers_own_name_is_not_a_requirement():
    assert missing("HubSpot is hiring. HubSpot sells software. Use Salesforce.",
                   profession="sales", company="HubSpot, Inc.") == ["Salesforce"]


def test_scraped_tags_count_only_when_they_are_known_skills():
    tags = ["digital nomad", "senior", "Kubernetes", "exec"]
    assert missing("", skills=tags, source="remoteok") == ["Kubernetes"]
    assert missing("", skills=["Temporal"]) == ["Temporal"]  # typed in by the user


def test_lists_are_short_stable_and_without_duplicates():
    skills = [f"Skill {n}" for n in range(15)]
    first = skill_gap(policy(), job("Skill", skills=[*skills, "skill 0"]))
    assert first["missing"] == skills[:10]
    assert first == skill_gap(policy(), job("Skill", skills=[*skills, "skill 0"]))
    assert skill_gap(policy(*skills), job(skills=skills))["matched"] == skills[:10]


@pytest.mark.parametrize("posting", [
    {}, {"title": "x", "description": None, "facts": {}}, {"facts": {"skills": None}},
])
def test_incomplete_records_give_empty_lists(posting):
    assert skill_gap({}, posting) == {"matched": [], "missing": []}


# ---- API ------------------------------------------------------------------

def _evaluate(client, count):
    ids = [client.post("/api/user/v1/jobs", headers=_csrf(client, "a"), json={
        "title": "Backend Engineer", "company": "Acme", "description": "Python, Docker and Kafka.",
        "facts": {}}).json()["data"]["id"] for _ in range(count)]
    run = client.post("/api/user/v1/runs/evaluate", headers=_csrf(client, "a"), json={"job_ids": ids})
    return f"/api/user/v1/runs/{run.json()['data']['id']}/matches"


def test_matches_carry_the_gap_of_their_own_profile_version(tmp_path):
    database, _app, clients = _app_and_clients(tmp_path)
    a, b = clients["a"], clients["b"]
    try:
        _save_profile(a, "a")
        _save_profile(b, "b")
        url = _evaluate(a, 1)
        expected = {"matched": ["Python"], "missing": ["Docker", "Kafka"]}
        assert a.get(url).json()["data"][0]["skill_gap"] == expected
        newer = a.put("/api/user/v1/profile", headers=_csrf(a, "a"),
                      json=_policy(confirmed_skills=["Docker"]))
        assert newer.json()["data"]["version"] == 2
        assert a.get(url).json()["data"][0]["skill_gap"] == expected
        refused = b.get(url)
        assert refused.status_code == 404
        assert "Kafka" not in refused.text and "skill_gap" not in refused.text
    finally:
        for client in clients.values():
            client.close()
        asyncio.run(database.dispose())


def test_the_gap_adds_no_query_per_job(tmp_path):
    database, _app, clients = _app_and_clients(tmp_path)
    a = clients["a"]
    try:
        _save_profile(a, "a")
        urls = [_evaluate(a, 1), _evaluate(a, 4)]
        statements = []
        event.listen(database.engine.sync_engine, "before_cursor_execute",
                     lambda _c, _cur, statement, *_: statements.append(statement))
        counts = []
        for url, jobs in zip(urls, (1, 4)):
            statements.clear()
            data = a.get(url).json()["data"]
            assert len(data) == jobs and all(match["skill_gap"]["missing"] for match in data)
            counts.append(len(statements))
        assert counts[0] == counts[1] > 0
    finally:
        for client in clients.values():
            client.close()
        asyncio.run(database.dispose())
