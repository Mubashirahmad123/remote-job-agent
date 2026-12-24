"""Offline API coverage for workspace-owned CV upload, listing, and deletion."""

import asyncio
import io
import sys
import types
import zipfile

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fpdf import FPDF
from sqlalchemy import select

from api.user_product import cv_router
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import issue_session
from api.user_product.database import UserDatabase
from api.user_product.models import Base, UserCV

UPLOAD = "/api/user/v1/cv/upload"
LIST = "/api/user/v1/cv"


def _pdf(text="Marketing manager with lifecycle campaign experience"):
    pdf = FPDF()
    pdf.add_page()
    if text:
        pdf.set_font("Helvetica", size=12)
        pdf.cell(text=text)
    return bytes(pdf.output())


def _docx(paragraph="Sales lead", cell="Closed enterprise renewals"):
    document = docx.Document()
    document.add_paragraph(paragraph)
    document.add_table(rows=1, cols=1).cell(0, 0).text = cell
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def cv_app(tmp_path, monkeypatch):
    root = tmp_path / "user_cvs"
    monkeypatch.setenv("USER_CV_DIR", str(root))
    # The operator's library location must never be used by the user product.
    monkeypatch.setenv("CV_DIR", str(tmp_path / "owner_cvs"))
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'cv.db'}")
    app = FastAPI()
    app.state.user_product_database = database
    app.include_router(cv_router.router)

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = {}
        async with database.transaction() as session:
            for label in ("a", "b"):
                account, workspace = await create_account_workspace(
                    session, email=f"{label}@example.test", password_hash="test-hash"
                )
                raw, _identity = await issue_session(
                    session, account=account, workspace=workspace
                )
                sessions[label] = raw
        return sessions

    clients = {}
    for label, raw in asyncio.run(setup()).items():
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies.set("rja_user_session", raw)
        client.cookies.set("rja_user_csrf", f"csrf-{label}")
        client.headers["X-CSRF-Token"] = f"csrf-{label}"
        clients[label] = client
    yield types.SimpleNamespace(
        app=app, database=database, clients=clients, root=root, tmp_path=tmp_path
    )
    asyncio.run(database.dispose())


def _records(database):
    async def read():
        async with database.transaction() as session:
            return list(await session.scalars(select(UserCV)))

    return asyncio.run(read())


def _files(path):
    return [item for item in path.rglob("*") if item.is_file()] if path.exists() else []


def _upload(client, body, filename="cv.pdf"):
    return client.post(UPLOAD, params={"filename": filename}, content=body)


@pytest.mark.parametrize(
    ("body", "filename", "content_type", "expected"),
    [
        (_pdf(), "marketing.pdf", "application/pdf", ["lifecycle campaign"]),
        (
            _docx(),
            "Sales.DOCX",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ["Sales lead", "Closed enterprise renewals"],
        ),
    ],
    ids=["pdf", "docx"],
)
def test_upload_extracts_and_stores_a_readable_cv(cv_app, body, filename, content_type, expected):
    response = _upload(cv_app.clients["a"], body, filename)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "parsed"
    assert data["parse_error"] is None
    assert data["filename"] == filename
    (record,) = _records(cv_app.database)
    assert record.content_type == content_type
    assert all(text in record.extracted_text for text in expected)
    (stored,) = _files(cv_app.root)
    assert stored.read_bytes() == body
    assert stored == cv_app.root / record.object_storage_key
    assert _files(cv_app.tmp_path / "owner_cvs") == []


def test_upload_never_calls_the_operator_cv_parser(cv_app, monkeypatch):
    """The shared parser spends the operator's LLM keys and shared cache."""
    calls = []
    parser = types.ModuleType("remote_job_core.materials.cv_parser")
    parser.parse_cv = lambda *args, **kwargs: calls.append(args) or {"text": "owner"}
    parser.extract_cv_text = lambda *args, **kwargs: calls.append(args) or "owner"
    library = types.ModuleType("remote_job_core.materials.cv_library")
    library.CVLibrary = object
    for name, module in {
        "remote_job_core": types.ModuleType("remote_job_core"),
        "remote_job_core.materials": types.ModuleType("remote_job_core.materials"),
        "remote_job_core.materials.cv_parser": parser,
        "remote_job_core.materials.cv_library": library,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    assert _upload(cv_app.clients["a"], _pdf()).status_code == 200
    assert calls == []


@pytest.mark.parametrize(
    "filename",
    ["../../../escaped.pdf", "..\\..\\..\\escaped.pdf", "/escaped.pdf", "C:\\escaped.pdf"],
)
def test_upload_filename_cannot_choose_the_storage_path(cv_app, filename):
    response = _upload(cv_app.clients["a"], _pdf(), filename)

    assert response.status_code == 200, response.text
    assert response.json()["filename"] == "escaped.pdf"
    (stored,) = _files(cv_app.root)
    assert "escaped" not in str(stored.relative_to(cv_app.root))
    assert list(cv_app.tmp_path.rglob("escaped*")) == []


@pytest.mark.parametrize(
    ("body", "filename", "status"),
    [
        (b"", "cv.pdf", 415),
        (b"plain text", "cv.pdf", 415),
        (_pdf(), "cv.docx", 415),
        (_pdf(), "cv.exe", 415),
        (_pdf(text=""), "scan.pdf", 422),
        (b"%PDF-1.7 not really a pdf", "broken.pdf", 422),
        (b"PK\x03\x04 not really a zip", "broken.docx", 422),
    ],
    ids=["empty", "text", "mismatch", "extension", "no-text", "bad-pdf", "bad-docx"],
)
def test_rejected_uploads_leave_nothing_behind(cv_app, body, filename, status):
    response = _upload(cv_app.clients["a"], body, filename)

    assert response.status_code == status, response.text
    assert _records(cv_app.database) == []
    assert _files(cv_app.root) == []
    assert str(cv_app.tmp_path) not in response.text


def test_oversized_upload_is_rejected(cv_app, monkeypatch):
    monkeypatch.setenv("CV_UPLOAD_MAX_MB", "1")

    assert _upload(cv_app.clients["a"], b"%PDF-" + b"0" * (1024 * 1024)).status_code == 413
    assert _files(cv_app.root) == []


def test_oversized_chunked_upload_is_rejected_without_a_content_length(cv_app, monkeypatch):
    monkeypatch.setenv("CV_UPLOAD_MAX_MB", "1")
    sent = []

    def chunks():
        for _ in range(40):
            sent.append(1)
            yield b"%PDF-" + b"0" * (64 * 1024)

    response = cv_app.clients["a"].post(UPLOAD, params={"filename": "cv.pdf"}, content=chunks())
    assert response.status_code == 413
    assert _files(cv_app.root) == []


def test_docx_that_expands_too_far_is_rejected(cv_app):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * (60 * 1024 * 1024))

    assert _upload(cv_app.clients["a"], buffer.getvalue(), "bomb.docx").status_code == 422
    assert _files(cv_app.root) == []


def test_file_is_removed_when_the_record_cannot_be_saved(cv_app):
    async def drop():
        async with cv_app.database.engine.begin() as connection:
            await connection.run_sync(UserCV.__table__.drop)

    asyncio.run(drop())

    assert _upload(cv_app.clients["a"], _pdf()).status_code == 500
    assert _files(cv_app.root) == []


def test_upload_and_delete_require_session_and_csrf(cv_app):
    anonymous = TestClient(cv_app.app)
    assert _upload(anonymous, _pdf()).status_code == 401
    assert anonymous.get(LIST).status_code == 401

    client = cv_app.clients["a"]
    cv_id = _upload(client, _pdf()).json()["id"]
    del client.headers["X-CSRF-Token"]
    assert _upload(client, _pdf()).status_code == 403
    assert client.delete(f"{LIST}/{cv_id}").status_code == 403
    assert len(_records(cv_app.database)) == 1


def test_workspaces_cannot_see_or_delete_each_others_cvs(cv_app):
    a, b = cv_app.clients["a"], cv_app.clients["b"]
    cv_id = _upload(a, _pdf()).json()["id"]

    assert b.get(LIST).json() == []
    assert b.delete(f"{LIST}/{cv_id}").status_code == 404
    assert [item["id"] for item in a.get(LIST).json()] == [cv_id]
    assert len(_files(cv_app.root)) == 1

    assert a.delete(f"{LIST}/{cv_id}").status_code == 200
    assert a.get(LIST).json() == []
    assert _files(cv_app.root) == []
