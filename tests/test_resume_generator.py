"""Resume generator grounding tests — isolated (never calls LLMs or PDFs)."""
import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools.resume_errors import InsufficientCVDataError
from tools.resume_generator import (
    _build_smart_prompt,
    _generate_fallback_resume,
    _strip_llm_footer,
    generate_resume_for_job,
)


JOB = {
    "job_title": "Full Stack Developer",
    "company": "TestCorp",
    "tech_stack": "React, Node.js, PostgreSQL",
    "summary": "We need a full stack developer to build our SaaS platform.",
    "apply_url": "https://example.com/job/123",
}

CV_PROFILE = {
    "name": "Mubashir Ahmad",
    "email": "me@example.com",
    "phone": "+10000000000",
    "location": "Remote",
    "skills": ["React", "Python", "FastAPI"],
    "frameworks": ["Next.js"],
    "databases": ["PostgreSQL"],
    "languages": ["JavaScript"],
    "experience": [
        {"title": "Software Engineer", "company": "RealCo",
         "duration": "2022 - Present", "description": "Built real things"},
    ],
    "education": [
        {"degree": "BSc Computer Science", "institution": "Real University",
         "year": "2022"},
    ],
}


class TestPromptGrounding:
    """CV projects must reach the LLM and be pinned as the only allowed source."""

    def test_prompt_contains_grounding_rules(self):
        prompt = _build_smart_prompt(JOB, CV_PROFILE, "Some CV text.")
        assert "GROUNDING RULES" in prompt
        assert "NEVER invent" in prompt

    def test_prompt_contains_projects_instruction(self):
        prompt = _build_smart_prompt(JOB, CV_PROFILE, "Some CV text.")
        assert "PROJECTS:" in prompt
        assert "## Projects" in prompt
        assert "ACTUAL" in prompt

    def test_long_cv_tail_survives_truncation(self):
        """Projects live at the end of a CV — head-only truncation erased them.

        6000 chars of filler + a PROJECTS section at the tail: the old
        base_text[:4500] cut dropped the projects entirely; head+tail keeps it.
        """
        filler = ("Did various things at various places. " * 150)  # ~6000 chars
        cv_text = filler + "\n\nPROJECTS\n- Built JobAgent: an autonomous job-application pipeline\n"
        prompt = _build_smart_prompt(JOB, CV_PROFILE, cv_text)
        assert "Built JobAgent" in prompt, (
            "PROJECTS section at the CV tail was truncated away — "
            "the LLM would invent its own projects."
        )
        assert "[...middle omitted...]" in prompt

    def test_short_cv_not_marked_truncated(self):
        cv_text = "Short CV. " * 10
        prompt = _build_smart_prompt(JOB, CV_PROFILE, cv_text)
        assert "[...middle omitted...]" not in prompt

    def test_skill_match_lists_matching_cv_skills(self):
        prompt = _build_smart_prompt(JOB, CV_PROFILE, "Some CV text.")
        assert "MATCHING SKILLS FROM YOUR CV" in prompt
        assert "React" in prompt


class TestLlmFooterStrip:
    """LLM-added footers must never reach the PDF or the preview markdown."""

    def test_strips_keywords_footer_after_education(self):
        text = (
            "# Mubashir Nazir\n\n## Education\n"
            "B.Tech, Mechanical Engineering - University of Kashmir | 2019 - 2023\n"
            "---\n"
            "Keywords: TypeScript, Node.js, React, AI automation.\n"
        )
        clean = _strip_llm_footer(text)
        assert "Keywords:" not in clean
        assert "---" not in clean
        assert clean.rstrip().endswith("2019 - 2023")

    def test_strips_bulleted_keywords_line(self):
        text = "# Name\n\n## Skills\n- x\n\n- Keywords: Python, FastAPI\n"
        clean = _strip_llm_footer(text)
        assert "Keywords" not in clean
        assert "- x" in clean

    def test_keeps_keyword_optimization_bullets(self):
        """A legit bullet mentioning keywords (no colon right after) survives."""
        text = "## Experience\n- Led keyword optimization for search ranking\n"
        assert _strip_llm_footer(text) == text.strip("\n")

    def test_strips_mid_document_separator(self):
        """A stray '---' renders as literal text in the PDF — removed anywhere."""
        text = "# Name\n\n---\n\n## Skills\n- x\n"
        clean = _strip_llm_footer(text)
        assert "---" not in clean

    def test_strips_other_hr_variants(self):
        text = "# Name\n\n***\n\n## Skills\n- x\n\n___\n"
        clean = _strip_llm_footer(text)
        assert "***" not in clean
        assert "___" not in clean

    def test_empty_text_passthrough(self):
        assert _strip_llm_footer("") == ""
        assert _strip_llm_footer(None) is None


class TestGenerateOutParam:
    """generate_resume_for_job must surface the resume text via ``out``.

    Both the import AND the call happen inside each test (the module-top
    `from ... import generate_resume_for_job` binds a function from whatever
    module object existed at collection time). If an earlier test detaches
    `tools.resume_generator` from sys.modules, the in-test import re-executes
    the file into a fresh module — patching and calling through that same
    object (`rg.generate_resume_for_job`) keeps both sides consistent, while
    calling the collection-time binding would hit the stale module and the
    monkeypatches would silently miss.
    """

    def test_out_receives_resume_text(self, monkeypatch, tmp_path):
        import tools.resume_generator as rg

        monkeypatch.setattr(rg, "generate_tailored_resume",
                            lambda job, cv_profile=None: "# Name\n\n## Skills\n- x\n")
        monkeypatch.setattr(rg, "save_resume_pdf",
                            lambda *a, **kw: str(tmp_path / "r.pdf"))
        produced = {}
        result = rg.generate_resume_for_job(dict(JOB), output_folder=str(tmp_path),
                                            skip_existing=False, out=produced)
        assert result == str(tmp_path / "r.pdf")
        assert produced["resume_text"].startswith("# Name")

    def test_out_present_even_on_empty_text(self, monkeypatch, tmp_path):
        import tools.resume_generator as rg

        monkeypatch.setattr(rg, "generate_tailored_resume",
                            lambda job, cv_profile=None: "")
        produced = {}
        result = rg.generate_resume_for_job(dict(JOB), output_folder=str(tmp_path),
                                            skip_existing=False, out=produced)
        assert result is None
        assert produced["resume_text"] == ""

    def test_backward_compatible_without_out(self, monkeypatch, tmp_path):
        import tools.resume_generator as rg

        monkeypatch.setattr(rg, "generate_tailored_resume",
                            lambda job, cv_profile=None: "# Name\n")
        monkeypatch.setattr(rg, "save_resume_pdf",
                            lambda *a, **kw: str(tmp_path / "r.pdf"))
        result = rg.generate_resume_for_job(dict(JOB), output_folder=str(tmp_path),
                                            skip_existing=False)
        assert result == str(tmp_path / "r.pdf")


# =============================================================================
# FALLBACK RESUME — nothing the CV does not say
# =============================================================================

# Text the old fallback made up, or used to plug a gap in the parsed CV.
INVENTED = (
    "Technology Company", "2022 - Present", "Software Developer", "Developer |",
    "| Company", "Bachelor", "University", "related field", "Results-driven",
    "Proficient in", "agile", "RESTful", "Candidate", "None",
)


def _profile(**fields):
    """A profile shaped like tools.cv_parser output: every key, all empty."""
    empty = {"name": "Test Person", "email": "", "phone": "", "location": "",
             "skills": [], "frameworks": [], "databases": [], "languages": [],
             "experience": [], "education": []}
    return {**empty, **fields}


def _assert_nothing_invented(text):
    found = [phrase for phrase in INVENTED if phrase in text]
    assert not found, f"invented text in fallback resume: {found}\n{text}"


class TestFallbackResumeIsGrounded:
    """When every LLM is down the resume may only repeat the parsed CV."""

    def test_full_profile_is_kept(self):
        text = _generate_fallback_resume(JOB, CV_PROFILE)
        assert text.startswith("# Mubashir Ahmad\n")
        assert "### Software Engineer | RealCo | 2022 - Present" in text
        assert "- Built real things" in text
        assert "BSc Computer Science" in text and "Real University" in text
        assert "React, Python, FastAPI, Next.js, PostgreSQL, JavaScript" in text
        for claim in ("Results-driven", "Proficient in"):
            assert claim not in text

    def test_no_experience_or_education_leaves_the_sections_out(self):
        text = _generate_fallback_resume(JOB, _profile(skills=["Python"]))
        _assert_nothing_invented(text)
        assert "Python" in text
        assert "## Experience" not in text
        assert "## Education" not in text

    def test_job_tech_stack_is_never_listed_as_a_skill(self):
        text = _generate_fallback_resume(JOB, _profile(experience=[
            {"title": "Data Analyst", "company": "RealCo", "duration": "2021"}]))
        _assert_nothing_invented(text)
        assert "## Technical Skills" not in text
        for tech in ("React", "Node.js", "PostgreSQL"):
            assert tech not in text

    @pytest.mark.parametrize("entry, heading", [
        ({"company": "RealCo", "duration": "2021"}, "### RealCo |  | 2021"),
        ({"title": "Data Analyst", "duration": "2021"}, "### Data Analyst |  | 2021"),
        ({"title": "Data Analyst", "company": "RealCo"}, "### Data Analyst | RealCo"),
        ({"title": None, "company": "RealCo", "duration": None}, "### RealCo"),
    ])
    def test_missing_job_fields_are_not_filled_in(self, entry, heading):
        """Dates stay in the third slot: save_resume_pdf reads by position."""
        text = _generate_fallback_resume(JOB, _profile(experience=[entry]))
        _assert_nothing_invented(text)
        assert heading in text.splitlines()

    @pytest.mark.parametrize("entry, line", [
        ({"degree": "BSc Physics"}, "- **BSc Physics**"),
        ({"institution": "Real College", "year": "2019"}, "- Real College (2019)"),
        ({"degree": "BSc Physics", "institution": None, "year": None}, "- **BSc Physics**"),
    ])
    def test_missing_education_fields_are_not_filled_in(self, entry, line):
        text = _generate_fallback_resume(
            JOB, _profile(skills=["Python"], education=[entry]))
        _assert_nothing_invented(text)
        assert line in text.splitlines()

    def test_blank_entries_do_not_leave_empty_sections(self):
        text = _generate_fallback_resume(JOB, _profile(
            skills=["Python", "", None], experience=[{"title": "", "company": " "}],
            education=[{"year": "2019"}]))
        _assert_nothing_invented(text)
        assert "## Experience" not in text
        assert "## Education" not in text

    def test_unknown_name_is_left_out(self):
        text = _generate_fallback_resume(JOB, _profile(name="", skills=["Python"]))
        _assert_nothing_invented(text)
        assert not text.startswith("# ")

    @pytest.mark.parametrize("profile", [
        None, {}, _profile(),
        _profile(skills=[" "], experience=[{"title": "", "duration": "2021"}]),
        _profile(education=[{"degree": "BSc Physics"}]),
    ])
    def test_refuses_without_real_experience_or_skills(self, profile):
        with pytest.raises(InsufficientCVDataError, match="experience or skills"):
            _generate_fallback_resume(JOB, profile)


class TestRefusalReachesTheCaller:
    """The refusal must escape the generator, and no PDF may be written."""

    def test_refuses_before_asking_an_llm_to_write_from_nothing(self, monkeypatch, tmp_path):
        import tools.resume_generator as rg

        prompts = []
        monkeypatch.setattr(rg, "_load_cv_profile", lambda path=None: None)
        monkeypatch.setattr(rg, "_get_base_resume_text", lambda profile, path=None: "")
        monkeypatch.setattr(rg, "generate_with_fallback",
                            lambda prompt, task="": prompts.append(prompt))
        with pytest.raises(InsufficientCVDataError):
            rg.generate_resume_for_job(dict(JOB), output_folder=str(tmp_path),
                                       skip_existing=False)
        assert prompts == []
        assert list(tmp_path.iterdir()) == []

    def test_refuses_when_llms_fail_and_the_cv_did_not_parse(self, monkeypatch, tmp_path):
        import tools.resume_generator as rg

        def all_down(prompt, task=""):
            raise Exception("All LLM providers failed")

        monkeypatch.setattr(rg, "_load_cv_profile", lambda path=None: None)
        monkeypatch.setattr(rg, "_get_base_resume_text", lambda profile, path=None: "CV text")
        monkeypatch.setattr(rg, "generate_with_fallback", all_down)
        with pytest.raises(InsufficientCVDataError):
            rg.generate_resume_for_job(dict(JOB), output_folder=str(tmp_path),
                                       skip_existing=False)
        assert list(tmp_path.iterdir()) == []

    def test_pdf_header_shows_no_placeholder_name_or_title(self, monkeypatch, tmp_path):
        import pdfplumber
        import tools.resume_generator as rg

        profile = _profile(name="", skills=["Python"])
        monkeypatch.setattr(rg, "_load_cv_profile", lambda path=None: dict(profile))
        monkeypatch.setattr(rg, "generate_tailored_resume",
                            lambda job, cv_profile=None: _generate_fallback_resume(job, profile))
        path = rg.generate_resume_for_job({"company": "TestCorp"},
                                          output_folder=str(tmp_path), skip_existing=False)
        with pdfplumber.open(path) as pdf:
            text = pdf.pages[0].extract_text()
        assert "Python" in text
        assert "CANDIDATE" not in text.upper()
        assert "Software Developer" not in text
