"""Public request and response models for the versioned user-product APIs."""

from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator


class SignUpRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1 or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("email must be valid")
        return normalized


class LoginRequest(SignUpRequest):
    pass


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=32, max_length=256)


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return SignUpRequest.valid_email(value)


class PasswordResetConfirmRequest(VerifyEmailRequest):
    password: str = Field(min_length=12, max_length=128)


def _clean_list(value: object) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("must be a list")
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in value:
        text = str(entry).strip()[:100]
        folded = text.casefold()
        if text and folded not in seen:
            cleaned.append(text)
            seen.add(folded)
    return cleaned


class EligibilityRequirements(BaseModel):
    """User-confirmed hard eligibility requirements; missing facts stay unknown."""

    model_config = ConfigDict(extra="forbid")

    residence_country: str = Field(min_length=2, max_length=100)
    work_authorized_countries: list[str] = Field(default_factory=list, max_length=30)
    remote_work_countries: list[str] = Field(default_factory=list, max_length=30)
    relocation_countries: list[str] = Field(default_factory=list, max_length=30)
    sponsorship_required: bool = False

    @field_validator(
        "work_authorized_countries", "remote_work_countries", "relocation_countries",
        mode="before",
    )
    @classmethod
    def normalize_countries(cls, value: object) -> list[str]:
        return _clean_list(value)

    @field_validator("residence_country")
    @classmethod
    def normalize_residence(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("residence_country cannot be blank")
        return normalized


class ProfilePreferences(BaseModel):
    """Soft fit preferences; they never change the eligibility outcome."""

    model_config = ConfigDict(extra="forbid")

    seniority: str = Field(pattern="^(entry|mid|senior|lead|executive)$")
    constraints: list[str] = Field(default_factory=list, max_length=30)
    learnable_gaps: list[str] = Field(default_factory=list, max_length=30)
    avoided_stacks: list[str] = Field(default_factory=list, max_length=30)
    preferred_employers: list[str] = Field(default_factory=list, max_length=30)
    avoided_employers: list[str] = Field(default_factory=list, max_length=30)
    preferred_industries: list[str] = Field(default_factory=list, max_length=30)
    avoided_industries: list[str] = Field(default_factory=list, max_length=30)
    preferred_timezones: list[str] = Field(default_factory=list, max_length=12)
    daily_shortlist_limit: int = Field(default=10, ge=1, le=50)

    @field_validator(
        "constraints", "learnable_gaps", "avoided_stacks", "preferred_employers",
        "avoided_employers", "preferred_industries", "avoided_industries",
        "preferred_timezones", mode="before",
    )
    @classmethod
    def normalize_preferences(cls, value: object) -> list[str]:
        return _clean_list(value)


class ProfilePolicyRequest(BaseModel):
    """Complete user-confirmed policy. CV facts are never accepted as policy."""

    model_config = ConfigDict(extra="forbid")

    profession: str = Field(pattern="^(software_it|marketing|sales)$")
    target_roles: list[str] = Field(min_length=1, max_length=10)
    experience_years: float = Field(ge=0, le=70, allow_inf_nan=False)
    confirmed_skills: list[str] = Field(default_factory=list, max_length=100)
    eligibility_requirements: EligibilityRequirements
    preferences: ProfilePreferences

    @field_validator("target_roles", "confirmed_skills", mode="before")
    @classmethod
    def normalize_user_confirmed_lists(cls, value: object) -> list[str]:
        cleaned = _clean_list(value)
        return cleaned


class JobFactsRequest(BaseModel):
    """Facts explicitly observed from a stored posting; None means unknown."""

    model_config = ConfigDict(extra="forbid")

    is_remote: bool | None = None
    work_country: str | None = Field(default=None, max_length=100)
    remote_work_countries: list[str] | None = Field(default=None, max_length=30)
    sponsorship_available: bool | None = None
    seniority: str | None = Field(default=None, max_length=40)
    skills: list[str] = Field(default_factory=list, max_length=100)
    industry: str | None = Field(default=None, max_length=100)
    timezone: str | None = Field(default=None, max_length=100)

    @field_validator("remote_work_countries", "skills", mode="before")
    @classmethod
    def normalize_job_lists(cls, value: object) -> object:
        return None if value is None else _clean_list(value)


class StoredJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    company: str = Field(min_length=1, max_length=200)
    url: str | None = Field(default=None, max_length=2048)
    description: str | None = Field(default=None, max_length=30000)
    facts: JobFactsRequest


class EvaluateJobsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: list[str] | None = Field(default=None, max_length=100)


class ScrapeSourceResult(BaseModel):
    source: str
    status: str
    fetched_jobs: int
    saved_jobs: int
    error_code: str | None = None


class ScrapeRunEvent(BaseModel):
    timestamp: datetime
    type: str
    source: str | None = None
    level: str
    message: str


class ScrapeRunResponse(BaseModel):
    id: str
    profile_version_id: str
    evaluation_run_id: str | None
    status: str
    source_results: list[ScrapeSourceResult]
    events: list[ScrapeRunEvent]
    fetched_jobs: int
    saved_jobs: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class ScrapeRunListResponse(BaseModel):
    data: list[ScrapeRunResponse]


class MaterialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(pattern="^(cover_letter|resume|interview_notes)$")
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=50000)
    match_id: str | None = Field(default=None, max_length=36)


class GenerateMaterialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(pattern="^(cover_letter|resume|interview_notes)$")
    match_id: str = Field(min_length=1, max_length=36)


class ProviderSecretRequest(BaseModel):
    secret: str = Field(min_length=8, max_length=1024)


class ApplicantDetails(BaseModel):
    """What the user wants written on application forms."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    first_name: str = Field(default="", max_length=100)
    last_name: str = Field(default="", max_length=100)
    email: str = Field(default="", max_length=320)
    phone: str = Field(default="", max_length=40)
    location: str = Field(default="", max_length=120)
    country: str = Field(default="", max_length=100)
    linkedin: str = Field(default="", max_length=300)
    github: str = Field(default="", max_length=300)
    website: str = Field(default="", max_length=300)


class AutomationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_apply_enabled: bool
    daily_scrape_enabled: bool
    include_unknown: bool = False
    # None (an older page) keeps the saved choice, so it is never switched off by accident.
    review_before_send: bool | None = None
    # Left out means unchanged, so an open tab cannot undo a "stop these emails" link.
    match_digest_enabled: bool | None = None
    daily_limit: int = Field(default=5, ge=1, le=25)
    min_fit_score: int = Field(default=70, ge=0, le=100)
    applicant: ApplicantDetails
    company_boards: list[str] = Field(default_factory=list, max_length=20)
    # Required to switch Auto-Apply on: it sends real applications.
    authorize_submission: bool = False

    @field_validator("company_boards")
    @classmethod
    def normalize_boards(cls, value: list[str]) -> list[str]:
        from api.user_product.ats import parse_company_board

        return list(dict.fromkeys(parse_company_board(item) for item in value if item.strip()))


class ApplyAnswersRequest(BaseModel):
    """Answers keyed by the question label shown to the user."""

    model_config = ConfigDict(extra="forbid")

    answers: dict[str, str] = Field(max_length=300)

    @field_validator("answers")
    @classmethod
    def bounded(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not key.strip() or len(key) > 300 or len(text) > 5000 for key, text in value.items()):
            raise ValueError("each answer needs a question and at most 5000 characters")
        return value


class ApproveApplicationRequest(ApplyAnswersRequest):
    """Everything the user saw and approved for one application."""

    cv_id: str = Field(min_length=1, max_length=36)
    cover_letter: str = Field(default="", max_length=50000)
    applicant: ApplicantDetails


class DeleteAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=1024)


class TrackerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str = Field(pattern="^(saved|applied|interview|offer|rejected|withdrawn)$")
    # None leaves existing notes alone when only the stage changes.
    notes: str | None = Field(default=None, max_length=5000)


class CvUploadOut(BaseModel):
    """POST /api/user/v1/cv/upload response — exactly what the server did with the file."""

    model_config = ConfigDict(extra="forbid")

    id: str
    filename: str
    size_bytes: int
    tags: list[str]
    status: str  # "parsed" | "failed"
    parse_error: str | None = None


class UserCVOut(BaseModel):
    """User CV metadata for listing."""

    model_config = ConfigDict(extra="forbid")

    id: str
    filename: str
    size_bytes: int
    tags: list[str]
    status: str
    parse_error: str | None
    is_active: bool
    created_at: str
