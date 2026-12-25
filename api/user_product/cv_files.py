"""CV text extraction and private file storage for the user product.

Extraction is local only. The shared pipeline parser is deliberately not used:
it sends CV text to an LLM with the operator's keys and caches the result in
the operator's files.

Files live under ``USER_CV_DIR`` (default ``data/user_cvs``), never the personal
agent's ``CV_DIR``. Storage keys are built only from server-generated IDs. OCI
Object Storage is meant to replace the store/delete functions later.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# extension -> (magic bytes, content type)
CV_TYPES = {
    ".pdf": (b"%PDF-", "application/pdf"),
    ".docx": (
        b"PK\x03\x04",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
}
MAX_PDF_PAGES = 50
MAX_DOCX_EXPANDED_BYTES = 50 * 1024 * 1024

_ASIDE = ".deleted-"


def extract_text(body: bytes, extension: str) -> str:
    """Return the CV's text, or an empty string when none can be read."""
    try:
        text = _pdf_text(body) if extension == ".pdf" else _docx_text(body)
    except Exception as exc:  # malformed input reaches third-party parsers
        # Type only: parser messages can quote document content.
        print(f"[user-cv] extraction failed: {type(exc).__name__}", flush=True)
        return ""
    # PostgreSQL text columns reject NUL characters.
    return text.replace("\x00", "").strip()


def _pdf_text(body: bytes) -> str:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(body)) as pdf:
        if len(pdf.pages) > MAX_PDF_PAGES:
            raise ValueError("too many pages")
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def _docx_text(body: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_DOCX_EXPANDED_BYTES:
            raise ValueError("expanded document is too large")

    import docx
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(body))
    # Walk every paragraph so CVs laid out in tables are read too.
    return "\n".join(
        Paragraph(element, document).text for element in document.element.body.iter(qn("w:p"))
    )


def path_for(key: str) -> Path:
    """Return the on-disk path of a stored CV, for server-side use only."""
    return _path(key)


def _path(key: str) -> Path:
    root = Path((os.getenv("USER_CV_DIR") or "").strip() or "data/user_cvs")
    root = (PROJECT_ROOT / root).resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise ValueError("CV storage key is outside the storage root")
    return path


def store(key: str, body: bytes) -> None:
    """Write atomically, so a partial CV never exists under its final key."""
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(body)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def delete(key: str) -> None:
    _path(key).unlink(missing_ok=True)


def set_aside(workspace_id: str) -> Path | None:
    """Move one workspace's CV folder out of use in a single step, so it can be undone."""
    folder = _path(workspace_id)
    if folder.parent != _path("."):  # never the storage root or a nested path
        raise ValueError("not a workspace folder")
    if not folder.exists():
        return None
    return folder.rename(folder.with_name(f"{_ASIDE}{int(time.time())}-{workspace_id}"))


def restore(aside: Path) -> None:
    aside.rename(aside.with_name(aside.name.split("-", 2)[2]))


def purge(aside: Path) -> None:
    shutil.rmtree(aside)


def interrupted_deletions(older_than_seconds: int = 3600) -> list[tuple[str, Path]]:
    """Folders a stopped process left set aside, as (workspace id, folder)."""
    found = []
    root = _path(".")
    for folder in root.glob(f"{_ASIDE}*") if root.exists() else ():
        _, since, workspace_id = folder.name.split("-", 2)
        if time.time() - int(since) > older_than_seconds:
            found.append((workspace_id, folder))
    return found
