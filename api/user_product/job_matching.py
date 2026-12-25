"""Deterministic, evidence-led scoring for user-owned stored observations."""

from __future__ import annotations

import json
import re
from typing import Any

from api.user_product.ats import detect_platform
from api.user_product.eligibility import JobEligibilityFacts, evaluate_eligibility
from api.user_product.skill_vocabulary import known_skills, skill_label


def _fold(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _items(*values: Any) -> set[str]:
    result: set[str] = set()
    for value in values:
        if isinstance(value, list):
            result.update(_fold(str(item)) for item in value if str(item).strip())
    return result


def _named_in(text: str, skills: set[str]) -> set[str]:
    """Return the skills written in the text as whole words."""
    return {
        skill for skill in skills
        if skill in text and re.search(rf"(?<!\w){re.escape(skill)}(?!\w)", text)
    }


def _skill_overlap(policy: dict[str, Any], job: dict[str, Any]) -> set[str]:
    """Return the confirmed skills, folded, that the posting shows.

    A title alone is too little evidence, so it gives no overlap.
    """
    profile_skills = _items(policy.get("confirmed_skills", []))
    job_skills = _items(job.get("facts", {}).get("skills", []))
    if not job_skills and not job.get("description"):
        return set()
    posting_text = f"{_fold(job.get('title', ''))} {_fold(job.get('description') or '')}"
    return (profile_skills & job_skills) | _named_in(posting_text, profile_skills)


def evaluate_job(policy: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """Return separate hard eligibility and soft preference evidence."""
    eligibility_requirements = policy.get("eligibility_requirements", {})
    preferences = policy.get("preferences", {})
    facts = job.get("facts", {})
    decision = evaluate_eligibility(
        eligibility_requirements,
        JobEligibilityFacts(
            is_remote=facts.get("is_remote"),
            work_country=facts.get("work_country"),
            remote_work_countries=(
                tuple(facts["remote_work_countries"])
                if facts.get("remote_work_countries") is not None
                else None
            ),
            sponsorship_available=facts.get("sponsorship_available"),
            seniority=facts.get("seniority"),
        ),
    )

    title = _fold(job.get("title", ""))
    company = _fold(job.get("company", ""))
    roles = [_fold(role) for role in policy.get("target_roles", []) if _fold(role)]
    profile_skills = _items(policy.get("confirmed_skills", []))
    job_skills = _items(facts.get("skills", []))
    score = 0.0
    fit_reasons: list[str] = []

    matched_roles = [role for role in roles if role in title]
    if matched_roles:
        score += 50
        fit_reasons.append("The posting title includes a user-selected target role.")
    elif roles and title:
        title_terms = set(re.findall(r"[a-z0-9+#.]+", title))
        role_terms = [set(re.findall(r"[a-z0-9+#.]+", role)) for role in roles]
        overlap = max((len(title_terms & terms) / max(len(terms), 1) for terms in role_terms))
        partial = round(30 * overlap)
        score += partial
        fit_reasons.append(
            "The posting title has partial target-role wording overlap."
            if overlap
            else "No selected target role is established by the posting title."
        )
    else:
        fit_reasons.append("Role fit is unknown because role evidence is incomplete.")

    if profile_skills and (job_skills or job.get("description")):
        overlap = _skill_overlap(policy, job)
        # No posting names every skill a person has; five is a full match.
        score += 50 * min(1, len(overlap) / min(5, len(profile_skills)))
        if overlap:
            fit_reasons.append(
                "Confirmed user skills overlap with posting evidence: "
                + ", ".join(sorted(overlap))
                + "."
            )
        else:
            fit_reasons.append("No confirmed user skill overlap appears in posting evidence.")
    else:
        fit_reasons.append("Skill fit is unknown because profile or posting skill evidence is missing.")

    preferred_employers = _items(preferences.get("preferred_employers", []))
    avoided_employers = _items(preferences.get("avoided_employers", []))
    if preferred_employers:
        if company in preferred_employers:
            score += 10
            fit_reasons.append("The employer matches a stated preference.")
        else:
            fit_reasons.append("The employer does not match a stated preference.")
    preferred_industries = _items(preferences.get("preferred_industries", []))
    avoided_industries = _items(preferences.get("avoided_industries", []))
    industry = _fold(str(facts.get("industry") or ""))
    if preferred_industries:
        if industry and industry in preferred_industries:
            score += 10
            fit_reasons.append("The industry matches a stated preference.")
        else:
            fit_reasons.append("Industry preference fit is unknown or not matched.")
    if industry and industry in avoided_industries:
        score -= 20
        fit_reasons.append("The posting industry is in the user's avoid list.")
    if company and company in avoided_employers:
        score -= 25
        fit_reasons.append("The employer is in the user's avoid list.")

    avoided_stacks = _items(preferences.get("avoided_stacks", []))
    avoided = job_skills & avoided_stacks
    if avoided:
        score -= min(25, 10 * len(avoided))
        fit_reasons.append("Posting evidence includes avoided stack items: " + ", ".join(sorted(avoided)) + ".")

    preferred_timezones = _items(preferences.get("preferred_timezones", []))
    timezone = _fold(str(facts.get("timezone") or ""))
    if preferred_timezones:
        if timezone and timezone in preferred_timezones:
            score += 5
            fit_reasons.append("The posting timezone matches a stated preference.")
        else:
            fit_reasons.append("Timezone preference fit is unknown or not matched.")

    if preferences.get("constraints") or preferences.get("learnable_gaps"):
        fit_reasons.append(
            "User-defined constraints and learnable gaps are retained as soft review context."
        )

    seniority_ranks = {
        "entry": 1,
        "mid": 2,
        "senior": 3,
        "lead": 4,
        "executive": 5,
    }
    preferred_seniority = seniority_ranks.get(
        _fold(str(preferences.get("seniority") or ""))
    )
    observed_seniority = seniority_ranks.get(
        _fold(str(facts.get("seniority") or ""))
    )
    if preferred_seniority is None or observed_seniority is None:
        fit_reasons.append("Seniority preference fit is unknown because evidence is incomplete.")
    elif observed_seniority > preferred_seniority + 1:
        score -= 15
        fit_reasons.append("The stated seniority is above the user's soft preference.")
    else:
        fit_reasons.append("The stated seniority is compatible with the user's soft preference.")

    return {
        "eligibility": decision.outcome,
        "eligibility_reasons": list(decision.reasons),
        "fit_score": max(0, min(100, round(score))),
        "fit_reasons": fit_reasons,
    }


def skill_gap(
    policy: dict[str, Any], job: dict[str, Any], limit: int = 10
) -> dict[str, list[str]]:
    """List confirmed skills the posting shows, and skills it asks for beyond them.

    "matched" is the fit score's own overlap. "missing" is a question for the
    user, never a claim that they lack the skill, so unclear words are left out.
    """
    profession = policy.get("profession", "")
    confirmed = policy.get("confirmed_skills", [])
    overlap = _skill_overlap(policy, job)
    matched = {_fold(skill): skill for skill in confirmed if _fold(skill) in overlap}

    profile_text = " | ".join(confirmed)
    have = {skill_label(skill, profession) for skill in confirmed}
    have.update(known_skills(profile_text, profession, aliases=True))

    observed = [skill for skill in job.get("facts", {}).get("skills") or [] if skill.strip()]
    if job.get("source"):
        # Board tags also hold levels, industries and perks. Keep known skills.
        observed = [skill for skill in observed
                    if skill_label(skill, profession) != _fold(skill)]
    # An employer that sells a tool names it without asking for it.
    own_products = set(known_skills(job.get("company", ""), profession))
    text = f"{job.get('title', '')} . {job.get('description') or ''}"
    asked = [*observed, *(label for label in known_skills(text, profession)
                          if label not in own_products)]

    missing: dict[str, str] = {}
    for skill in asked:
        label = skill_label(skill, profession)
        if label not in have and not _named_in(_fold(profile_text), {_fold(skill)}):
            missing.setdefault(label, label if label != _fold(skill) else skill)
    return {"matched": list(matched.values())[:limit], "missing": list(missing.values())[:limit]}


def stored_job_payload(record: Any) -> dict[str, Any]:
    return {
        "id": record.id,
        "title": record.title,
        "company": record.company,
        "url": record.url,
        "source": record.source,
        "apply_platform": detect_platform(record.url),
        "description": record.description,
        "facts": json.loads(record.facts_json),
        "observed_at": record.observed_at,
    }
