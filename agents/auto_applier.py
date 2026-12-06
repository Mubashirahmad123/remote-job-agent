"""Compatibility shim for agents.auto_applier.

This module re-exports the auto_applier from the core package and provides
missing classes/constants for backward compatibility with existing imports.
"""

import sys
from pathlib import Path

# Add core package source to path
CORE_SRC = Path(__file__).resolve().parents[1] / "packages" / "core" / "src"
sys.path.insert(0, str(CORE_SRC))

from remote_job_core.apply.auto_applier import (
    classify_tier,
    detect_ats_platform,
    generate_apply_package,
    _fill_greenhouse_form,
    _fill_lever_form,
)

# Define missing enums/classes for backward compatibility
class ATSPlatform:
    """ATS platform identifiers."""
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    WORKDAY = "workday"
    ASHBY = "ashby"
    BREEZY = "breezy"
    ICIMs = "icims"
    GENERIC = "generic"


class ApplyTier:
    """Application tier classifications."""
    DREAM = "dream"
    GOOD_FIT = "good_fit"
    BATCH = "batch"


class AutoApplier:
    """Compatibility wrapper for auto-applier functionality."""

    def __init__(self):
        pass

    @staticmethod
    def classify_tier(job: dict) -> str:
        from remote_job_core.apply.auto_applier import classify_tier
        return classify_tier(job)

    @staticmethod
    def detect_ats_platform(url: str) -> str:
        from remote_job_core.apply.auto_applier import detect_ats_platform
        return detect_ats_platform(url)

    @staticmethod
    def generate_apply_package(job: dict, resume_path: str, cover_letter: str, output_dir: str = "apply_packages") -> dict:
        from remote_job_core.apply.auto_applier import generate_apply_package
        return generate_apply_package(job, resume_path, cover_letter, output_dir)

    @staticmethod
    def detect_ats_platform(url: str) -> str:
        from remote_job_core.apply.auto_applier import detect_ats_platform
        return detect_ats_platform(url)

    @staticmethod
    def fill_greenhouse(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        from remote_job_core.apply.auto_applier import _fill_greenhouse_form
        return _fill_greenhouse_form(page, job_url, resume_path, cover_letter_path, cover_letter_text, headless)

    @staticmethod
    def fill_lever(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        from remote_job_core.apply.auto_applier import _fill_lever_form
        return _fill_lever_form(page, job_url, resume_path, cover_letter_path, cover_letter_text, headless)

    @staticmethod
    def fill_workday(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        raise NotImplementedError("fill_workday not implemented in core")

    @staticmethod
    def fill_ashby(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        raise NotImplementedError("fill_ashby not implemented in core")

    @staticmethod
    def fill_breezy(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        raise NotImplementedError("fill_breezy not implemented in core")

    @staticmethod
    def fill_icims(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        raise NotImplementedError("fill_icims not implemented in core")

    @staticmethod
    def fill_generic(page, job_url: str, resume_path: str = None, cover_letter_path: str = None, cover_letter_text: str = None, headless: bool = True):
        raise NotImplementedError("fill_generic not implemented in core")


# Module-level functions for backward compatibility
def _review_readback_reasons(platform, fill_result, review_resume, review_cover):
    """Compatibility shim for _review_readback_reasons - smart stub implementation.
    
    Returns a list of reasons why human review is needed, or empty list if no review needed.
    The actual implementation analyzes the fill_result to determine if human review is needed.
    """
    if not fill_result:
        return ["No fill result"]
    
    # If the fill result is already "needs_review", no need to check further
    if fill_result.get("status") == "needs_review":
        return ["Fill result indicates review needed"]
    
    # If status is not "filled_ready", no additional review needed
    if fill_result.get("status") != "filled_ready":
        return []
    
    # Check for missing required fields
    field_verification = fill_result.get("field_verification")
    if field_verification == "missing_required":
        return ["Required applicant fields"]
    
    # Check for cover letter issues
    cover_verify = fill_result.get("cover_letter_verify")
    if cover_verify == "mismatch":
        return ["Cover letter"]
    if cover_verify == "missing":
        return ["Cover letter missing"]
    
    # Check resume attachment
    resume_verify = fill_result.get("resume_verify")
    if resume_verify in ("missing", "mismatch"):
        return ["Resume"]
    
    # Check cover letter attachment
    cover_pasted = fill_result.get("cover_letter_pasted")
    if cover_pasted is False:
        return ["Cover letter not attached"]
    
    # Check profile fields
    profile_verified = fill_result.get("profile_fields_verified", [])
    if not profile_verified:
        return ["Profile fields not verified"]
    
    # All checks passed - no review needed
    return []


def _get_playwright():
    """Compatibility shim for _get_playwright - stub implementation."""
    # This is a stub - the actual implementation is in the core package but not exposed
    raise NotImplementedError("_get_playwright not implemented in compatibility shim")


def _is_container() -> bool:
    """Compatibility shim for _is_container."""
    from remote_job_core.apply.auto_applier import _is_container
    return _is_container()


# Module-level constants for backward compatibility
APPLICANT_EMAIL = "test@example.com"
APPLICANT_LINKEDIN = "https://linkedin.com/in/test"
APPLICANT_NAME = "Test User"
APPLICANT_PHONE = "+1-555-123-4567"
APPLICANT_PORTFOLIO = "https://portfolio.example.com"


# Re-export core functions
from remote_job_core.apply.auto_applier import (
    classify_tier,
    detect_ats_platform,
    generate_apply_package,
)

# Define missing constants
class ATSPlatform:
    """ATS platform identifiers."""
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    WORKDAY = "workday"
    ASHBY = "ashby"
    BREEZY = "breezy"
    ICIMs = "icims"
    GENERIC = "generic"


class ApplyTier:
    """Application tier classifications."""
    DREAM = "dream"
    GOOD_FIT = "good_fit"
    BATCH = "batch"


# Re-export core functions
classify_tier = classify_tier
detect_ats_platform = detect_ats_platform
generate_apply_package = generate_apply_package

# Alias for backward compatibility
generate_apply_package_for_job = generate_apply_package