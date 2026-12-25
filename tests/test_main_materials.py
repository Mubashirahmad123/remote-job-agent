"""main.py reports a refused resume instead of shipping half a package.

main.py exits at import when no .env sits beside it, and prints the sheet id it
finds there. It is therefore executed from a temp folder with a dummy .env, so
the developer's real one is never read.
"""
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import agents.gemini_tools as gemini_tools
import tools.resume_generator as resume_generator
from tools.resume_errors import InsufficientCVDataError

REPO = Path(__file__).resolve().parent.parent
REFUSAL = "no work experience or skills could be read"


@pytest.fixture()
def main_module(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT", "dummy.json")
    monkeypatch.setenv("GOOGLE_SHEETS_ID", "dummy-sheet")
    (tmp_path / ".env").write_text("", encoding="utf-8")
    module = types.ModuleType("main_under_test")
    module.__file__ = str(tmp_path / "main.py")
    source = (REPO / "main.py").read_text(encoding="utf-8")
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


@pytest.fixture()
def refusing(monkeypatch):
    """Resume generation refuses; record every other generation attempt."""
    calls = {"resume": [], "letters": 0}

    def refuse(job, **kwargs):
        calls["resume"].append(job["job_title"])
        raise InsufficientCVDataError(REFUSAL)

    def letter(*args, **kwargs):
        calls["letters"] += 1
        return "Dear Hiring Manager, a letter."

    monkeypatch.setattr(resume_generator, "generate_resume_for_job", refuse)
    monkeypatch.setattr(gemini_tools, "generate_cover_letter", letter)
    monkeypatch.setattr(gemini_tools, "save_cover_letter_pdf", lambda *a, **k: "letter.pdf")
    monkeypatch.setattr(gemini_tools, "_load_cv_profile", lambda *a, **k: None)
    return calls


def _job(title):
    return {"job_title": title, "company": "Acme", "match_score": 90}


def test_single_job_materials_stop_at_the_refusal(main_module, refusing, capsys):
    main_module._generate_materials_for_job(_job("First"))
    out = capsys.readouterr().out
    assert REFUSAL in out
    assert refusing["letters"] == 0
    assert "✅" not in out


def test_resume_mode_reports_every_job(main_module, refusing, monkeypatch, capsys):
    monkeypatch.setattr(main_module, "_load_curated_jobs",
                        lambda: [_job("First"), _job("Second")])
    main_module.run_resume_generation()
    out = capsys.readouterr().out
    assert refusing["resume"] == ["First", "Second"]
    assert out.count(REFUSAL) == 2
    assert "✅" not in out


def test_test_mode_reports_and_carries_on(main_module, refusing, monkeypatch, capsys):
    import agents.scrapper as scrapper

    monkeypatch.setattr(main_module, "test_connection", lambda: True)
    monkeypatch.setattr(scrapper, "test_individual_scraper", lambda *a, **k: [_job("First")])
    main_module.run_test_tools()
    assert f"❌ Resume: {REFUSAL}" in capsys.readouterr().out
