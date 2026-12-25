"""Pure, evidence-led eligibility decisions for user-product job matching.

This deliberately does not import ``agents.scrapper`` or the legacy curator.
Those modules retain the owner's developer-only filters until a later migration;
the user product needs a policy-driven seam with explicit unknown outcomes first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from api.user_product.places import WORLDWIDE, country_name

Eligibility = Literal["pass", "fail", "unknown"]


@dataclass(frozen=True)
class JobEligibilityFacts:
    """Only evidence extracted from one job observation; absent facts stay None."""

    is_remote: bool | None
    work_country: str | None = None
    remote_work_countries: tuple[str, ...] | None = None
    sponsorship_available: bool | None = None
    seniority: str | None = None


@dataclass(frozen=True)
class EligibilityDecision:
    outcome: Eligibility
    reasons: tuple[str, ...]


def _countries(policy: dict, name: str) -> set[str]:
    return {_fold(str(item)) for item in policy.get(name, []) if str(item).strip()}


def _fold(name: str) -> str:
    return (country_name(name) or name.strip()).casefold()


def _decision(outcomes: list[Eligibility], reasons: list[str]) -> EligibilityDecision:
    if "fail" in outcomes:
        return EligibilityDecision("fail", tuple(reasons))
    if "unknown" in outcomes:
        return EligibilityDecision("unknown", tuple(reasons))
    return EligibilityDecision("pass", tuple(reasons))


def evaluate_eligibility(policy: dict, facts: JobEligibilityFacts) -> EligibilityDecision:
    """Evaluate hard work-rights requirements without hidden assumptions.

    A country present in a posting is not proof that a user may work there, and
    a remote label is not proof of worldwide permission. Any missing evidence
    that would change eligibility returns ``unknown`` for human review.
    Seniority and other preferences are deliberately excluded from this
    decision and belong in fit evidence instead.
    """
    outcomes: list[Eligibility] = []
    reasons: list[str] = []
    rights = _countries(policy, "work_authorized_countries")
    remote_from = _countries(policy, "remote_work_countries")
    relocation = _countries(policy, "relocation_countries")

    if facts.is_remote is None:
        outcomes.append("unknown")
        reasons.append("The job's remote or on-site arrangement is not established.")
    elif facts.is_remote:
        allowed = {_fold(country) for country in facts.remote_work_countries or ()}
        unclear = sorted(c for c in facts.remote_work_countries or () if country_name(c) is None)
        if not facts.remote_work_countries:
            outcomes.append("unknown")
            reasons.append("The job is remote, but its allowed work countries are not established.")
        elif remote_from & allowed:
            outcomes.append("pass")
            reasons.append("The job explicitly permits a country selected for remote work.")
        elif unclear:
            outcomes.append("unknown")
            reasons.append(
                "Check that the job's location includes your country: " + ", ".join(unclear)[:200] + "."
            )
        elif WORLDWIDE.casefold() in allowed:
            outcomes.append("pass")
            reasons.append("The job says it can be done from anywhere in the world.")
        else:
            outcomes.append("fail")
            reasons.append("The job's remote-work countries do not include a selected country.")
    elif not facts.work_country:
        outcomes.append("unknown")
        reasons.append("The job's work country is not established.")
    else:
        country = _fold(facts.work_country)
        if country in rights:
            outcomes.append("pass")
            reasons.append("The user declared authorization in the job's work country.")
        elif country in relocation:
            if facts.sponsorship_available is True:
                outcomes.append("pass")
                reasons.append("The job offers sponsorship for a selected relocation country.")
            elif facts.sponsorship_available is False:
                if policy.get("sponsorship_required", True):
                    outcomes.append("fail")
                    reasons.append("The job does not offer sponsorship required for relocation.")
                else:
                    outcomes.append("unknown")
                    reasons.append(
                        "The user does not require sponsorship, but alternative work authorization is unverified."
                    )
            else:
                outcomes.append("unknown")
                reasons.append("Relocation is selected, but sponsorship evidence is missing.")
        else:
            outcomes.append("fail")
            reasons.append("The job country is not in declared work-rights or relocation countries.")

    return _decision(outcomes, reasons)
