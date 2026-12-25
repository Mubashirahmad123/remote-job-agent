"""PDF and Word downloads: what the reader sees must be what the draft says."""

import asyncio
import io
import logging
import re
import threading
import time
import unicodedata
import zipfile

import docx
import pdfplumber
import pytest

from api.routers import user_materials
from api.user_product import documents
from tests.test_user_product_jobs_materials_api import _app_and_clients, _csrf

RESUME = """# Zoë Müller-Gonçalves
zoe@example.test | +91 98 0000 0000

## Summary
Backend engineer with **6 years** of Python and C++ work.

EXPERIENCE
**Senior Engineer**, Łódź Søftware
- Cut costs by 30% – “measured”, not guessed
* Moved 5 * 3 services
  - Kept snake_case_names and __init__ files

1. First listed item
2. Second listed item

---
Education
B.Sc., Universität Zürich, 2016
"""
RESUME_LINES = [
    "Zoë Müller-Gonçalves",
    "zoe@example.test | +91 98 0000 0000",
    "Summary",
    "Backend engineer with 6 years of Python and C++ work.",
    "EXPERIENCE",
    "Senior Engineer, Łódź Søftware",
    "Cut costs by 30% – “measured”, not guessed",
    "Moved 5 * 3 services",
    "Kept snake_case_names and __init__ files",
    "1. First listed item",
    "2. Second listed item",
    "Education",
    "B.Sc., Universität Zürich, 2016",
]


def _render(content, fmt, kind="resume"):
    return documents.render(kind, content, fmt)


def _pdf_text(data):
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join(page.extract_text() for page in pdf.pages)


def _docx_text(data):
    return "\n".join(item.text for item in docx.Document(io.BytesIO(data)).paragraphs if item.text)


def _text(data, fmt):
    return _pdf_text(data) if fmt == "pdf" else _docx_text(data)


def _words(text):
    """Words in reading order; bullets are drawn in the PDF and a style in Word."""
    return unicodedata.normalize("NFC", text).replace("•", " ").split()


both = pytest.mark.parametrize("fmt", ["pdf", "docx"])


@both
def test_the_file_says_what_the_draft_says_in_the_same_order(fmt):
    assert _words(_text(_render(RESUME, fmt), fmt)) == _words("\n".join(RESUME_LINES))


@both
def test_long_text_is_complete_and_never_leaves_the_page(fmt):
    lines = [f"Paragraph {n} describes work number {n} in enough words to wrap over a line. " * 2 for n in range(150)]
    content = "\n\n".join(lines)[: documents.MAX_CHARS]
    data = _render(content, fmt)
    assert _words(_text(data, fmt)) == _words(content)
    if fmt == "pdf":
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            assert len(pdf.pages) > 5
            assert all(0 < c["x0"] and c["x1"] < p.width and c["bottom"] < p.height for p in pdf.pages for c in p.chars)


@pytest.mark.parametrize("offset", range(0, 60, 3))
def test_a_bold_word_at_the_edge_of_a_line_is_not_split(offset):
    content = "x" * offset + " " + "filler words before **Kubernetes**, (**Terraform**) and **Site Reliability** " * 4
    assert _words(_pdf_text(_render(content, "pdf"))) == _words(content.replace("**", ""))


def test_a_word_longer_than_the_line_is_kept():
    text = _pdf_text(_render("x" * 900 + " end", "pdf"))
    assert re.sub(r"\s", "", text) == "x" * 900 + "end"


@both
@pytest.mark.parametrize("content", ["x" * (documents.MAX_CHARS + 1), "a\n" * (documents.MAX_LINES + 1), "**a** b " * documents.MAX_RUNS], ids=["characters", "lines", "bold"])
def test_input_over_the_limit_is_refused(content, fmt):
    with pytest.raises(documents.DocumentError, match="too long"):
        _render(content, fmt)


@both
@pytest.mark.parametrize("content", [" \n\t\n", "```\n```", "\u200b\u202e"], ids=["blank", "fence", "invisible"])
def test_a_draft_without_text_is_refused(content, fmt):
    with pytest.raises(documents.DocumentError, match="no text"):
        _render(content, fmt)


@both
@pytest.mark.parametrize("name", [
    "Zoë Ångström", "Łukasz Żółć", "Đặng Thị Hồng Ngọc", "Şükrü Çağlayan", "Ștefan Țepeș",
    "Αλέξανδρος Παπαδόπουλος", "Сергій Їжак", "Jose\u0301 Nu\u0301n\u0303ez", "₹12,00,000 • €5 → “ok” … ½ ≥ ✓",
])
def test_names_and_common_symbols_survive(name, fmt):
    data = _render(f"# {name}\n\n{name} **{name}**\n- {name}", fmt)
    expected = _words(f"{name} {name} {name} {name}")
    assert _words(_text(data, fmt)) == expected


@pytest.mark.parametrize("name", ["आशा राव", "王小明", "محمد", "משה", "🚀"])
def test_letters_the_pdf_font_cannot_draw_are_reported_and_word_keeps_them(name):
    with pytest.raises(documents.DocumentError, match="Download Word"):
        _render(f"Dear {name}", "pdf")
    assert name in _docx_text(_render(f"Dear {name}", "docx"))


@both
def test_hidden_and_control_characters_are_removed(fmt):
    data = _render("pay\u202eexe\u200bcute\x00\x07\x1b and\ufeff go\ufffe\nnext\r\nline\u2028last", fmt)
    assert _words(_text(data, fmt)) == ["payexecute", "and", "go", "next", "line", "last"]


INJECTION = """<script>alert(1)</script> <b>bold</b> &amp; <img src="http://evil.test/x.png">
[Click me](javascript:alert(1)) [Portfolio](https://evil.test/login) ![logo](http://evil.test/p.png)
[https://same.test](https://same.test) {nb} </w:t></w:r><w:p/> ]]> %PDF (Tj) \\n
{ HYPERLINK "http://evil.test" } =cmd|' /C calc'!A0 http://plain.test"""


@both
def test_markup_and_links_are_only_text(fmt):
    data = _render(INJECTION, fmt, "cover_letter")
    text = " ".join(_words(_text(data, fmt)))
    for literal in ("<script>alert(1)</script>", "<b>bold</b>", "&amp;", "Portfolio (https://evil.test/login)",
                    "logo (http://evil.test/p.png)", "https://same.test {nb}", "</w:t></w:r><w:p/>", 'HYPERLINK "http://evil.test"'):
        assert literal in text
    if fmt == "pdf":
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            assert not pdf.annots and not pdf.hyperlinks and not pdf.images
        # fpdf2 always writes an /OpenAction, but only as "show page 1".
        for marker in (b"/URI", b"/JavaScript", b"/JS", b"/Launch", b"/EmbeddedFile"):
            assert marker not in data
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if name.endswith(".rels"):
                    assert b"External" not in archive.read(name)
            body = archive.read("word/document.xml")
        for marker in (b"<w:hyperlink", b"<w:fldSimple", b"<w:instrText", b"<w:drawing"):
            assert marker not in body


def test_word_uses_real_headings_and_lists():
    paragraphs = docx.Document(io.BytesIO(_render(RESUME, "docx"))).paragraphs
    styles = {item.text: item.style.name for item in paragraphs if item.text}
    assert styles["Zoë Müller-Gonçalves"] == "Heading 1"
    assert styles["Summary"] == styles["EXPERIENCE"] == styles["Education"] == "Heading 2"
    assert styles["Moved 5 * 3 services"] == "List Bullet"
    assert styles["1. First listed item"] == "Normal"
    assert not docx.Document(io.BytesIO(_render(RESUME, "docx"))).tables


@pytest.mark.parametrize(("line", "expected"), [
    ("### C#", "C#"), ("## Skills: Python, C#", "Skills: Python, C#"), ("## Skills ##", "Skills"),
])
def test_a_heading_keeps_c_sharp_and_drops_closing_marks(line, expected):
    assert [block.text for block in documents._parse("resume", line)] == [expected]


@pytest.mark.parametrize("line", [
    "```" + " " * 49_000 + "!", "# a" + " " * 49_000 + "!", "*a" + " " * 49_000, "[" * 49_000,
], ids=["fence", "heading", "italic", "link"])
def test_a_hostile_line_is_read_quickly(line):
    started = time.monotonic()
    documents._parse("resume", line)
    assert time.monotonic() - started < 5  # the quadratic version took far longer


def test_only_two_files_are_made_at_once(monkeypatch):
    lock, running, most = threading.Lock(), [], []

    def slow(*_):
        with lock:
            running.append(1)
            most.append(len(running))
        time.sleep(0.05)
        with lock:
            running.pop()
        return b""

    monkeypatch.setattr(documents, "render", slow)

    async def burst():
        await asyncio.gather(*(documents.render_off_loop("resume", "x", "pdf") for _ in range(8)))

    asyncio.run(burst())
    assert max(most) <= 2 and len(most) == 8


def test_a_letter_line_in_capitals_is_not_a_heading():
    document = docx.Document(io.BytesIO(_render("Dear team,\nIBM AND SAP\nBye", "docx", "cover_letter")))
    assert {item.style.name for item in document.paragraphs} == {"Normal"}


def test_the_files_name_no_author_and_no_tool_comment():
    properties = docx.Document(io.BytesIO(_render("Hello", "docx", "cover_letter"))).core_properties
    assert (properties.author, properties.comments, properties.title) == ("", "", "Cover letter")


def test_rendering_never_uses_the_network(monkeypatch):
    import socket

    def refuse(*_args, **_kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for fmt in ("pdf", "docx"):
        assert _render(INJECTION, fmt)


@pytest.mark.parametrize("title, expected", [
    ("Cover letter - Engineer at Acme", "cover-letter-Engineer-at-Acme.pdf"),
    ('../../etc/passwd"; filename="x.exe', "cover-letter-etc-passwd-filename-x-exe.pdf"),
    ("a\r\nSet-Cookie: x=1", "cover-letter-a-Set-Cookie-x-1.pdf"),
    ("CON", "cover-letter-CON.pdf"),
    ("Ingénieur à Zürich", "cover-letter-Ingenieur-a-Zurich.pdf"),
    ("王小明\u202e", "cover-letter.pdf"),
])
def test_file_names_are_plain_and_safe(title, expected):
    assert documents.file_name("cover_letter", title, "pdf") == expected
    assert len(documents.file_name("resume", "x" * 5000, "docx")) <= 100


# ---- endpoint

def _url(material_id, fmt):
    return f"/api/user/v1/materials/{material_id}/download?format={fmt}"


@pytest.fixture
def api(tmp_path):
    user_materials._download_limiter.reset()
    database, app, clients = _app_and_clients(tmp_path)

    def create(content=RESUME, title='Résumé "../x"\r\nX-Evil: 1', kind="resume"):
        response = clients["a"].post(
            "/api/user/v1/materials", json={"kind": kind, "title": title, "content": content},
            headers=_csrf(clients["a"], "a"),
        )
        assert response.status_code == 201
        return response.json()["data"]["id"]

    yield clients, create, app
    user_materials._download_limiter.reset()
    asyncio.run(database.engine.dispose())


@pytest.mark.parametrize("fmt, media", [
    ("pdf", "application/pdf"),
    ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
])
def test_download_returns_the_draft_as_an_attachment(api, fmt, media):
    clients, create, _app = api
    response = clients["a"].get(_url(create(), fmt))
    assert response.status_code == 200
    assert response.headers["content-type"] == media
    assert response.headers["content-disposition"] == f'attachment; filename="resume-x-X-Evil-1.{fmt}"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "x-evil" not in response.headers
    assert _words(_text(response.content, fmt)) == _words("\n".join(RESUME_LINES))


@both
def test_another_workspace_and_signed_out_visitors_get_nothing(api, fmt):
    clients, create, app = api
    material_id = create()
    other = clients["b"].get(_url(material_id, fmt))
    missing = clients["b"].get(_url("no-such-id", fmt))
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
    from fastapi.testclient import TestClient

    assert TestClient(app).get(_url(material_id, fmt)).status_code == 401


def test_only_known_formats_are_accepted(api):
    clients, create, _app = api
    material_id = create()
    assert clients["a"].get(_url(material_id, "html")).status_code == 422
    assert clients["a"].get(f"/api/user/v1/materials/{material_id}/download").status_code == 422


def test_unsupported_letters_are_explained(api):
    clients, create, _app = api
    response = clients["a"].get(_url(create("Dear 王小明"), "pdf"))
    assert response.status_code == 422
    assert "Download Word" in response.json()["detail"]


def test_downloads_are_limited_per_workspace(api, monkeypatch):
    clients, create, _app = api
    material_id = create("Short")
    monkeypatch.setattr(user_materials._download_limiter, "limit", 1)
    assert clients["a"].get(_url(material_id, "docx")).status_code == 200
    blocked = clients["a"].get(_url(material_id, "docx"))
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    assert clients["b"].get(_url(material_id, "docx")).status_code == 404


def test_a_failure_never_logs_the_draft(api, monkeypatch, caplog):
    clients, create, _app = api
    material_id = create("private words")

    def broken(_kind, content, _fmt):
        raise ValueError(content)

    monkeypatch.setattr(documents, "render", broken)
    with caplog.at_level(logging.DEBUG):
        response = clients["a"].get(_url(material_id, "pdf"))
    assert response.status_code == 500
    assert "private words" not in response.text + caplog.text
