"""Search results must carry enough evidence to be matched. Data shapes are from the live boards."""

import asyncio
import types

import pytest

from api.user_product import ats, llm, scraper_adapters as boards
from api.user_product.job_matching import evaluate_job

SALES = {
    "profession": "sales",
    "target_roles": ["Sales Executive", "Business Development Executive"],
    "confirmed_skills": ["Lead Generation", "CRM", "Negotiation", "Upselling",
                         "Market Research", "Microsoft Excel"],
    "eligibility_requirements": {"remote_work_countries": ["India"],
                                 "work_authorized_countries": ["India"]},
    "preferences": {"seniority": "entry"},
}


def job(title="Sales Executive", countries=None, description="", **facts):
    return {"title": title, "company": "Acme", "description": description,
            "facts": {"is_remote": True, "remote_work_countries": countries, "skills": [], **facts}}


@pytest.mark.parametrize(("text", "outcome"), [
    ("Worldwide", "pass"), ("Anywhere in the World", "pass"), ("USA, India", "pass"),
    ("US Only", "fail"), ("USA", "fail"), ("Canada,  USA", "fail"), (["United States"], "fail"),
    ("Trinidad and Tobago", "fail"),
    ("Asia", "unknown"), ("USA, Europe, APAC", "unknown"), ("Memphis", "unknown"),
    ("Worldwide, except India", "unknown"), ("Latin America (excluding Costa Rica)", "unknown"),
    ("", "unknown"), (None, "unknown"),
])
def test_stated_location_decides_eligibility_and_unclear_ones_stay_unknown(text, outcome):
    countries = boards.stated_countries(text)
    assert evaluate_job(SALES, job(countries=countries))["eligibility"] == outcome


def test_country_aliases_match_what_the_user_typed():
    policy = {**SALES, "eligibility_requirements": {"remote_work_countries": ["USA"]}}
    assert evaluate_job(policy, job(countries=["United States"]))["eligibility"] == "pass"


def test_a_clear_match_can_reach_the_default_auto_apply_minimum():
    good = job(countries=["Worldwide"], description=(
        "Own lead generation, negotiation and upselling. Keep the CRM and Microsoft Excel reports."))
    assert evaluate_job(SALES, good)["fit_score"] >= 70
    assert evaluate_job(SALES, job("Accountant", ["Worldwide"], "Bookkeeping"))["fit_score"] < 20
    # A skill inside another word is not evidence.
    assert evaluate_job(SALES, job(description="CRMs-like upsellings"))["fit_score"] == 50


def test_senior_titles_rank_lower_for_an_entry_level_user():
    def score(title):
        return evaluate_job(SALES, job(title, **{"seniority": boards.title_seniority(title)}))["fit_score"]
    assert score("Senior Sales Executive") < score("Sales Executive")


@pytest.mark.parametrize(("title", "level"), [
    ("VP, Sales", "executive"), ("Sales Executive", None), ("Lead Generation Specialist", None),
    ("Lead Engineer", "lead"), ("Sr. Sales Analyst", "senior"), ("Junior Developer", "entry"),
    ("Regional Sales Director - West", "executive"), ("Internal Auditor", None),
])
def test_seniority_comes_only_from_plain_title_words(title, level):
    assert boards.title_seniority(title) == level


@pytest.mark.parametrize(("title", "relevant"), [
    ("Business Development Manager", True), ("Inside Sales Representative", True),
    ("Network Development Engineer", False), ("Software Development Engineer", False),
    ("Business Finance Manager", False),
])
def test_business_development_does_not_match_every_development_job(title, relevant):
    assert boards.is_profile_relevant(SALES, {"title": title, "facts": {}}) is relevant


def test_boards_report_where_people_may_work(monkeypatch):
    row = {"url": "/1", "title": "Sales Executive", "description": "x", "company_name": "A"}
    data = {
        boards.REMOTEOK_URL: [{**row, "position": "Sales Executive", "company": "A", "location": "US Only"}],
        boards.REMOTIVE_URL: {"jobs": [{**row, "candidate_required_location": "Worldwide"}]},
        boards.HIMALAYAS_URL: {"jobs": [{**row, "companyName": "A", "applicationLink": "/1",
                                         "locationRestrictions": ["India", "Germany"]}]},
        boards.JOBICY_URL: {"jobs": [{**row, "companyName": "A", "jobGeo": "Canada,  USA"}]},
        boards.WORKINGNOMADS_URL: [{**row, "location": "Europe"}],
    }
    calls = []
    monkeypatch.setattr(boards, "_read_json",
                        lambda url, params=None: calls.append((url, params)) or data[url])

    def countries(fetch):
        return fetch(SALES)[0]["facts"]["remote_work_countries"]

    assert countries(boards.fetch_remoteok_jobs) == ["United States"]
    assert countries(boards.fetch_remotive_jobs) == ["Worldwide"]
    assert countries(boards.fetch_himalayas_jobs) == ["India", "Germany"]
    assert countries(boards.fetch_jobicy_jobs) == ["Canada", "United States"]
    assert countries(boards.fetch_workingnomads_jobs) == ["Europe"]
    # Himalayas searches once per role; one posting found twice is kept once.
    assert [p for u, p in calls if u == boards.HIMALAYAS_URL] == [
        {"q": "Sales Executive"}, {"q": "Business Development Executive"}]
    assert len(boards.fetch_himalayas_jobs(SALES)) == 1
    assert "India" not in str(calls)  # the user's own eligibility is never sent


def test_himalayas_keeps_what_it_found_when_a_later_role_fails(monkeypatch):
    def read(url, params=None):
        if params["q"] != "Sales Executive":
            raise boards.ScrapeSourceError("source_unavailable")
        return {"jobs": [{"title": "Sales Executive", "companyName": "A", "applicationLink": "/1"}]}
    monkeypatch.setattr(boards, "_read_json", read)
    assert len(boards.fetch_himalayas_jobs(SALES)) == 1


def test_weworkremotely_uses_the_feed_for_the_profession(monkeypatch):
    items = "".join(f"<item><title>Co: Designer {n}</title><link>/d{n}</link></item>" for n in range(150))
    rss = (f"<rss version='2.0'><channel>{items}<item><title>Co: Sales Executive</title><link>/s</link>"
           "<region>USA Only</region></item></channel></rss>").encode()
    urls = []
    monkeypatch.setattr(boards, "_read_response", lambda url, *_a, **_k: urls.append(url) or rss)
    jobs = boards.fetch_weworkremotely_jobs(SALES)
    # The match is the 151st entry, so matches must be picked before the cap.
    assert len(jobs) == 100 and jobs[0]["title"] == "Sales Executive"
    assert jobs[0]["facts"]["remote_work_countries"] == ["United States"]
    assert boards.fetch_remotetech_jobs(SALES) == []
    boards.fetch_weworkremotely_jobs({**SALES, "profession": "software_it"})
    assert [url.rsplit("/", 1)[1] for url in urls] == [
        "remote-sales-and-marketing-jobs.rss", "remote-programming-jobs.rss"]


@pytest.mark.parametrize(("place", "countries"), [
    ("Remote - US", ["United States"]), ("India (Remote)", ["India"]), ("Remote", None),
    ("San Francisco, CA", None), ("Remote, Bengaluru, India", None),
])
def test_company_board_place_counts_only_when_it_is_just_countries(monkeypatch, place, countries):
    rows = [{"text": "Sales Executive", "hostedUrl": "https://jobs.lever.co/acme/1", "description": "x",
             "workplaceType": "remote", "categories": {"location": place}}]
    monkeypatch.setattr(ats, "_read_json", lambda url, **_: rows)
    assert ats.fetch_company_board("lever:acme", SALES)[0]["facts"]["remote_work_countries"] == countries


# ---- documents ------------------------------------------------------------

def _write(monkeypatch, text, kind="cover_letter"):
    client = llm.ProviderClient("groq", "SECRET")
    monkeypatch.setattr(llm.ProviderClient, "_post", lambda self, system, user: text)
    return asyncio.run(llm.MaterialGenerator(client, "CV").generate_material(
        kind=kind, profile={}, job={"title": "Seller", "company": "Acme"}, match={}))


def test_a_letter_with_a_blank_to_fill_in_is_refused(monkeypatch):
    # Auto-Apply sends letters without a person reading them first.
    with pytest.raises(llm.ProviderError):
        _write(monkeypatch, "Acme\n[Company Address]\n\nDear team,")
    assert _write(monkeypatch, "Dear team, I sell.")["content"] == "Dear team, I sell."
    assert _write(monkeypatch, "[Portfolio](https://a.test)", "resume")["content"]


def test_an_unpaid_provider_account_is_explained(monkeypatch):
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: types.SimpleNamespace(status_code=402))
    with pytest.raises(llm.ProviderError, match="billing") as error:
        llm.ProviderClient("mistral", "SECRET")._post("s", "u")
    assert error.value.status_code == 409 and "SECRET" not in str(error.value)
