"""Drafts may only state facts about the candidate that the CV supports."""

import time

import pytest

from api.user_product.draft_check import unsupported_claims

CV = """Asha Rao
Backend engineer with 5 years of experience.
Acme Ltd, Engineer, Mar 2019 - 2023
- Built APIs in Python, Django and PostgreSQL on AWS for 1,240 customers
- Cut page load time by 20%
- Led a team of 5 engineers and a budget of $1.2M
BSc Computer Science, State University, 2010 - 2014
"""
JOB = {
    "title": "Kubernetes Engineer", "company": "Globex",
    "description": "We need 8+ years of experience with Kubernetes and Terraform. "
                   "Founded in 1998, we serve 40 countries.",
}


def check(draft, cv=CV, job=JOB, **extra):
    return unsupported_claims(draft, cv, job=job, today=2026, **extra)


def flagged(draft, **extra):
    return [item["type"] for item in check(draft, **extra)]


@pytest.mark.parametrize(("draft", "kind", "words"), [
    ("I have 8 years of experience.", "experience", "8 years"),
    ("I bring over a decade of engineering work.", "experience", "a decade"),
    ("I bring your team eight years of Python.", "experience", "eight years"),
    ("I cut costs by 35 %.", "number", "35 %"),
    ("Results included a 35% rise in sales.", "number", "35%"),
    ("I cut page load time by twenty-five percent.", "number", "twenty-five percent"),
    ("I managed a $3M budget.", "number", "$3M"),
    ("I managed a €1.2M budget.", "number", "€1.2M"),
    ("I led a team of twelve engineers.", "number", "twelve"),
    ("I supported 300 customers.", "number", "300"),
    ("I supported over 5,000 customers.", "number", "5,000"),
    ("I made releases 10x faster.", "number", "10x"),
    ("I doubled revenue at Acme.", "number", "doubled"),
    ("In 2017 I joined Acme.", "date", "2017"),
    ("I joined Acme in June 2019.", "date", "June 2019"),
    ("I have used Kubernetes in production.", "skill", "Kubernetes"),
    ("I've run k8s clusters.", "skill", "Kubernetes"),
    ("My experience includes Python, Terraform and AWS.", "skill", "Terraform"),
    ("Your platform runs on Kubernetes, which I have used daily.", "skill", "Kubernetes"),
    ("I am excited to bring Kubernetes expertise.", "skill", "Kubernetes"),
    ("I have used\nKubernetes in production.", "skill", "Kubernetes"),
    ("Skills\n- Python\n- Terraform", "skill", "Terraform"),
    ("Dear Globex,\nDeployed services with Terraform.", "skill", "Terraform"),
    ("I hold an MBA.", "skill", "MBA"),
    ("Dear Globex,\nWith strong Kubernetes skills, I can start at once.", "skill", "Kubernetes"),
    ("Dear Globex,\nHaving run Terraform, I fit well.", "skill", "Terraform"),
])
def test_unsupported_claims_are_reported(draft, kind, words):
    items = check(draft)
    assert [item["type"] for item in items] == [kind]
    assert words in items[0]["message"]
    assert items[0]["quote"] and items[0]["quote"] in " ".join(draft.split())


@pytest.mark.parametrize("draft", [
    "I have five years of experience.", "I have 5+ years of experience.",
    "I bring over 4 years of backend work.", "I spent four years at Acme.",
    "I cut page load time by 20 %.", "I cut page load time by twenty per cent.",
    "I led five engineers.", "I led a team of 5.", "I managed a budget of $1,200,000.",
    "I supported more than 1,200 customers.", "I supported about 1,250 customers.",
    "I joined Acme in March 2019.", "I graduated in 2014.",
    "I use Postgres and SQL every day.", "I use Amazon Web Services.",
    # about the job, not the candidate
    "Dear Globex,\nI am applying for the Kubernetes Engineer role at Globex.",
    "I can support your need for Kubernetes.",
    "Your posting asks for 8+ years of experience and Terraform.",
    "Globex serves 40 countries and was founded in 1998.",
    "I am excited to join a company that serves 40 countries.",
    "Dear team,\nKubernetes is central to this role.",
    # honest about a gap
    "I have not used Kubernetes, but I learn fast.", "I am eager to learn Kubernetes.",
    "I have used AWS but not Kubernetes.", "I have no direct experience with Terraform.",
    "Kubernetes is not something I have used.", "I use Python rather than Go.",
    # ordinary wording that only looks like a fact
    "I excel at teamwork and go the extra mile.", "I react quickly and give 100% every day.",
    "I offer three things: care, speed and calm.", "Could we have a 15-minute call?",
    "I have worked with Python 3.11 and on-call rotas 24/7.",
    "1. I write clear code.\n2. I test it.",
    "asha@example.test | +91 98765 43210 | https://example.test/2016/x",
    "December 25, 2026\nDear Globex,", "",
])
def test_supported_or_harmless_wording_is_not_reported(draft):
    assert check(draft) == []


SALES_CV = """Account executive, 2020 to present. 6 yrs in B2B sales.
Closed ₹50 lakh in new business; 115% of quota in 2022. Ran HubSpot and cold calls.
Search engine optimisation and GA4 reporting for 3 brands."""


@pytest.mark.parametrize("draft", [
    "I closed 50 lakh rupees of new business and reached 115 percent of quota in 2022.",
    "For six years I have sold to businesses, using cold calling and a CRM.",
    "I improved SEO and reported with Google Analytics for three brands.",
])
def test_sales_and_marketing_paraphrases_pass(draft):
    assert check(draft, cv=SALES_CV, job={"title": "Sales Lead", "company": "Initech"}) == []


@pytest.mark.parametrize(("draft", "kind"), [
    ("I closed ₹80 lakh in new business.", "number"),
    ("I reached 140% of quota.", "number"),
    ("I built the pipeline in Salesforce.", "skill"),
    ("I ran paid campaigns on Google Ads.", "skill"),
    ("I managed 25 accounts.", "number"),
])
def test_sales_and_marketing_inventions_are_reported(draft, kind):
    assert flagged(draft, cv=SALES_CV, job={"title": "Sales Lead", "company": "Initech"}) == [kind]


@pytest.mark.parametrize(("draft", "name"), [
    ("I worked for Initech and shipped APIs.", "Initech"),
    ("At Initech, I built APIs.", "Initech"),
    ("As a backend engineer at Hooli Labs, I built APIs.", "Hooli Labs"),
    ("During my time at Initech's Berlin office I built APIs.", "Initech"),
    ("I worked at Acme and Initech.", "Initech"),
    ("Dear Globex,\nWhile at Initech, I grew the platform.", "Initech"),
    ("I joined Initech as an engineer.", "Initech"),
    ("EXPERIENCE\nSenior Engineer, Initech, 2019 - 2023\n- Built APIs", "Initech"),
    ("Initech Pvt Ltd | Backend Engineer | Mar 2019 - 2023", "Initech Pvt Ltd"),
])
def test_an_employer_missing_from_the_cv_is_reported(draft, name):
    items = check(draft)
    assert [(item["type"], item["message"]) for item in items] == [
        ("employer", f'"{name}" is not in your CV.')]


@pytest.mark.parametrize("draft", [
    "At Acme, I built APIs.", "I worked at Acme Limited.", "As an engineer at Acme Payments, I built APIs.",
    "I worked at ASU.",
    "At Globex, I would build APIs.", "I am applying for the engineer role at Globex.",
    "At Hooli, I would like to build APIs.", "I admire your work at Hooli.",
    "I would love to work at Hooli.", "I have never worked at Hooli.",
    "I worked for European companies and at Senior level.", "I worked for Fortune 500 clients.",
    "At University, I studied computing.", "I spoke at PyCon and used Python at Home.",
    "Senior Engineer, Acme Ltd, 2019 - 2023", "Acme | Backend Engineer | 2019 - 2023",
    "Engineer, Backend Team, 2019 - 2023", "Payment Rewrite, 2019 - 2023",
    "BSc Computer Science, State University, 2010 - 2014", "Engineer (Full-time, Remote), 2019 - 2023",
])
def test_known_employers_and_other_names_are_not_reported(draft):
    assert check(draft, cv=CV + "Assistant, Arizona State University\n") == []


def test_a_company_may_be_shortened_to_its_initials():
    assert check("I worked at TCS.", cv="Tata Consultancy Services") == []
    assert check("I worked at Tata Consultancy Services.", cv="TCS, engineer") == []


def test_units_may_be_written_with_or_without_a_space():
    assert check("I cut latency from 800 ms to 250ms.", cv="Cut latency from 800ms to 250 ms") == []


def test_a_very_long_draft_is_checked_quickly():
    started = time.monotonic()
    for text in ("a" * 50_000, "1" * 50_000, "1 " * 25_000, "I grew 5% " * 5_000, "x@" * 25_000):
        check(text)
        check("I use Go.", cv=text)
    assert time.monotonic() - started < 60


def test_the_confirmed_profile_supports_skills_and_experience():
    profile = {"confirmed_skills": ["kubernetes"], "experience_years": 8}
    assert flagged("I have 8 years with Kubernetes.") == ["experience", "skill"]
    assert flagged("I have 8 years with Kubernetes.", profile=profile) == []


def test_interview_notes_report_claims_but_not_questions():
    notes = ("Likely questions\n- How would you use Kubernetes with 50 nodes?\n"
             "- Be ready to discuss Terraform.\n- Prepare 3 examples.\n- Say that you have used Kubernetes.")
    items = check(notes, kind="interview_notes")
    assert [item["quote"] for item in items] == ["Say that you have used Kubernetes."]


def test_repeats_are_reported_once_and_quotes_stay_short():
    items = check("I use Terraform. " * 5 + "I run Kubernetes " + "very " * 200 + "often.")
    assert [item["type"] for item in items] == ["skill", "skill"]
    assert all(len(item["quote"]) <= 160 for item in items)


def test_missing_job_details_do_not_break_the_check():
    assert flagged("I use Terraform.", job={"title": None, "company": None, "description": None}) == ["skill"]
