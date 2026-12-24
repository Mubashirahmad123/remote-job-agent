from api.user_product.eligibility import JobEligibilityFacts, evaluate_eligibility


def _policy(**overrides):
    base = {
        "seniority": "senior",
        "work_authorized_countries": ["India"],
        "remote_work_countries": ["India"],
        "relocation_countries": ["United Arab Emirates"],
    }
    base.update(overrides)
    return base


def test_remote_country_match_passes_with_explicit_evidence():
    decision = evaluate_eligibility(
        _policy(), JobEligibilityFacts(True, remote_work_countries=("India", "Germany"), seniority="senior")
    )
    assert decision.outcome == "pass"


def test_remote_without_country_evidence_requires_review():
    decision = evaluate_eligibility(_policy(), JobEligibilityFacts(True, seniority="mid"))
    assert decision.outcome == "unknown"
    assert "not established" in " ".join(decision.reasons)


def test_relocation_without_sponsorship_evidence_requires_review():
    decision = evaluate_eligibility(
        _policy(), JobEligibilityFacts(False, work_country="United Arab Emirates", sponsorship_available=None, seniority="senior")
    )
    assert decision.outcome == "unknown"


def test_location_fails_but_seniority_stays_a_preference():
    location = evaluate_eligibility(
        _policy(), JobEligibilityFacts(False, work_country="United States", sponsorship_available=True, seniority="senior")
    )
    seniority_mismatch = evaluate_eligibility(
        _policy(), JobEligibilityFacts(True, remote_work_countries=("India",), seniority="executive")
    )
    assert location.outcome == "fail"
    assert seniority_mismatch.outcome == "pass"
