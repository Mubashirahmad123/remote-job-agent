"""Turn a stored draft into a PDF or Word file.

The draft was written by an AI, so it is untrusted text. Only a little Markdown is
understood (headings, bullets, bold); everything else, including HTML and links, is
printed as plain text. Nothing is fetched, and no HTML engine is involved.
"""

from __future__ import annotations

import asyncio
import io
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone

import docx
from docx.shared import Mm, Pt, RGBColor
from fpdf import FPDF

import tools  # noqa: F401 - makes remote_job_core importable
from remote_job_core.paths import PROJECT_ROOT

MAX_CHARS = 50_000  # same as MaterialRequest.content
MAX_LINES = 1_500
MAX_RUNS = 4_000  # pieces of plain or bold text; each one costs time
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_TOO_LONG = "This draft is too long to download. Copy the text instead."
_LABELS = {"cover_letter": "Cover letter", "resume": "Resume", "interview_notes": "Interview notes"}
# Shipped with the repository, so nothing is looked up or downloaded.
_FONTS = PROJECT_ROOT / "tools" / "fonts"
_HEADING_SIZES = {1: 16, 2: 12, 3: 10.5}
_BODY_SIZE = 10
_BULLET_INDENT = 5  # mm

# One optional word after the fence, written so that a long run of spaces stays cheap.
_FENCE = re.compile(r"\s*(?:```|~~~)\s*(?:\w+\s*)?")
_RULE = re.compile(r"\s*(?:-{3,}|\*{3,}|_{3,}|={3,})\s*")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(.*)")
_BULLET = re.compile(r"\s*[-*+•‣▪◦]\s+(.*)")
_LINK = re.compile(r"!?\[([^\]\[\n]*)\]\(([^()\s]*)\)")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC = re.compile(r"(?<![\w*])\*([^*\s](?:[^*\n]*[^*\s])?)\*(?![\w*])")
_CODE = re.compile(r"`([^`\n]+)`")
_SECTIONS = frozenset({
    "summary", "professional summary", "profile", "objective", "experience", "work experience",
    "professional experience", "employment history", "skills", "technical skills", "key skills",
    "education", "projects", "certifications", "achievements", "awards", "languages",
    "publications", "volunteering", "interests", "references",
})


# Rendering is slow CPU work. Two at a time leave room for everyone's other requests.
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="user-document")


class DocumentError(ValueError):
    """The draft cannot become this kind of file; the message is for the user."""


@dataclass
class _Block:
    kind: str  # "heading", "bullet" or "text"
    runs: list[tuple[str, bool]]  # (text, bold)
    level: int = 0
    gap: bool = False  # a blank line came before

    @property
    def text(self) -> str:
        return "".join(text for text, _ in self.runs)


def _clean(content: str) -> str:
    """Drop control, invisible and direction-changing characters."""
    text = unicodedata.normalize("NFC", content.replace("\r\n", "\n"))
    text = re.sub(r"[\r\v\f\x85\u2028\u2029]", "\n", text).replace("\t", " ")
    return "".join(
        char for char in text
        # Joiners shape letters in several scripts, so they stay.
        if char in "\n\u200c\u200d"
        or (unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Co") and char not in "\ufffe\uffff")
    )


def _link_text(match: re.Match) -> str:
    """Show where a link goes instead of hiding it behind its label."""
    label, target = match[1].strip(), match[2]
    if not label or not target or label in (target, target.removeprefix("mailto:")):
        return label or target
    return f"{label} ({target})"


def _runs(line: str) -> list[tuple[str, bool]]:
    line = _LINK.sub(_link_text, line.strip())
    runs = []
    for index, part in enumerate(_BOLD.split(line)):
        part = _CODE.sub(r"\1", _ITALIC.sub(r"\1", part))
        if part:
            runs.append((part, index % 2 == 1))
    return runs


def _heading_text(text: str) -> str:
    """Drop Markdown's closing hashes, which follow a space, but keep "C#"."""
    text = text.rstrip()
    rest = text.rstrip("#")
    return rest.rstrip() if not rest or rest[-1].isspace() else text


def _is_section(text: str) -> bool:
    name = text.strip().rstrip(":").strip()
    if name.casefold() in _SECTIONS:
        return True
    letters = sum(char.isalpha() for char in name)
    return name.isupper() and 4 <= letters and len(name) <= 60 and not re.search(r"[\d,.@|]", name)


def _parse(kind: str, content: str) -> list[_Block]:
    if len(content) > MAX_CHARS or content.count("\n") > MAX_LINES:
        raise DocumentError(_TOO_LONG)
    # In a letter, a short line in capitals is a name or a company, not a heading.
    sections = kind != "cover_letter"
    blocks: list[_Block] = []
    gap = False
    for line in _clean(content).split("\n"):
        if _FENCE.fullmatch(line):
            continue
        if _RULE.fullmatch(line):
            if sections and not gap and blocks and blocks[-1].kind == "text" and len(blocks[-1].text) <= 60:
                blocks[-1].kind, blocks[-1].level = "heading", 2  # an underlined title
            gap = True
            continue
        if heading := _HEADING.fullmatch(line):
            block = _Block("heading", _runs(_heading_text(heading[2])), min(len(heading[1]), 3))
        elif bullet := _BULLET.fullmatch(line):
            block = _Block("bullet", _runs(bullet[1]))
        else:
            block = _Block("text", _runs(line))
            if sections and _is_section(block.text):
                block.kind, block.level = "heading", 2 if blocks else 1
        if not block.text.strip("\u200c\u200d "):
            gap = True
            continue
        block.gap = gap
        gap = False
        blocks.append(block)
    if sum(len(block.runs) for block in blocks) > MAX_RUNS:
        raise DocumentError(_TOO_LONG)
    if not blocks:
        raise DocumentError("This draft has no text to download.")
    return blocks


def _write_wrapped(pdf: FPDF, runs: list[tuple[str, bool]], size: float, height: float) -> None:
    """Print runs from the current position, breaking only between words.

    FPDF.write wraps each run by itself, so it would split a word that starts a
    bold run near the edge ("bol" / "d"), and CV software would read two words.
    """
    words: list[list[tuple[str, bool]]] = [[]]
    for text, bold in runs:
        for index, part in enumerate(text.split(" ")):
            if index:
                words.append([])
            if part:
                words[-1].append((part, bold))

    def width(text: str, bold: bool) -> float:
        pdf.set_font("body", "B" if bold else "", size)
        return pdf.get_string_width(text)

    def flush() -> None:
        for text, bold in line:
            pdf.set_font("body", "B" if bold else "", size)
            pdf.cell(None, height, text)
        line.clear()

    line: list[tuple[str, bool]] = []
    space = width(" ", False)
    limit = pdf.w - pdf.r_margin
    x = pdf.x
    for word in filter(None, words):
        length = sum(width(text, bold) for text, bold in word)
        if x > pdf.l_margin and x + space + length > limit:
            flush()
            pdf.ln(height)
            x = pdf.x
        if x > pdf.l_margin:
            line.append((" ", False))
            x += space
        if x + length > limit:  # longer than a whole line, such as a very long link
            flush()
            for text, bold in word:
                pdf.set_font("body", "B" if bold else "", size)
                pdf.write(height, text)
            x = pdf.x
            continue
        for text, bold in word:
            if line and line[-1][1] == bold:
                line[-1] = (line[-1][0] + text, bold)
            else:
                line.append((text, bold))
        x += length
    flush()


def _pdf(label: str, blocks: list[_Block]) -> bytes:
    pdf = FPDF(format="A4")
    pdf.alias_nb_pages(None)  # otherwise "{nb}" in a draft becomes a page count
    pdf.set_title(label)
    pdf.add_font("body", "", _FONTS / "DejaVuSansCondensed.ttf")
    pdf.add_font("body", "B", _FONTS / "DejaVuSansCondensed-Bold.ttf")
    margin = 18
    pdf.set_margins(margin, margin)
    pdf.c_margin = 0
    pdf.set_auto_page_break(True, margin)

    for block in blocks:
        block.runs = [(re.sub("[\u200c\u200d\ufe0e\ufe0f]", "", text), bold) for text, bold in block.runs]
    # Letters that are missing, or that need right-to-left or joined shaping, would
    # come out wrong. Say so rather than hand over a damaged CV.
    known = pdf.fonts["body"].cmap.keys() & pdf.fonts["bodyB"].cmap.keys()
    unsupported = sorted({
        char for block in blocks for char in block.text
        if ord(char) not in known or unicodedata.bidirectional(char) in ("R", "AL", "AN")
    })
    if unsupported:
        raise DocumentError(
            f"The PDF font cannot show these characters: {' '.join(unsupported[:5])}. "
            "Use Download Word instead."
        )

    pdf.add_page()
    first = True
    for block in blocks:
        heading = block.kind == "heading"
        size = _HEADING_SIZES[block.level] if heading else _BODY_SIZE
        height = size * 0.5  # mm, about 1.4 lines
        if not first:
            pdf.ln(3 if heading else 2 if block.gap else 0.5)
        if heading and pdf.will_page_break(height + 12):
            pdf.add_page()  # keep a heading with the text under it
        first = False
        if block.kind == "bullet":
            pdf.set_font("body", "", size)
            pdf.cell(_BULLET_INDENT, height, "•")
            pdf.set_left_margin(margin + _BULLET_INDENT)
        runs = [(block.text, True)] if heading else block.runs
        _write_wrapped(pdf, runs, size, height)
        pdf.set_left_margin(margin)
        pdf.ln(height)
    return bytes(pdf.output())


def _docx(label: str, blocks: list[_Block]) -> bytes:
    document = docx.Document()
    properties = document.core_properties
    properties.title, properties.author, properties.comments = label, "", ""
    properties.created = properties.modified = datetime.now(timezone.utc).replace(tzinfo=None)
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Mm(18)
    sizes = {"Normal": _BODY_SIZE, **{f"Heading {level}": size for level, size in _HEADING_SIZES.items()}}
    for name, size in sizes.items():
        style = document.styles[name]
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.paragraph_format.space_before = Pt(10 if name != "Normal" else 0)
        style.paragraph_format.space_after = Pt(2)
    names = {"heading": "Heading {}", "bullet": "List Bullet", "text": "Normal"}
    ids = {name: document.styles[name].style_id for name in (*sizes, "List Bullet")}
    for block in blocks:
        paragraph = document.add_paragraph()
        name = names[block.kind].format(block.level)
        if name != "Normal":  # by id: python-docx's own lookup is slow for long drafts
            paragraph._p.style = ids[name]
        if block.gap and block.kind != "heading":
            paragraph.paragraph_format.space_before = Pt(6)
        for text, bold in block.runs:
            run = paragraph.add_run(text)
            if bold:
                run.bold = True
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def render(kind: str, content: str, file_format: str) -> bytes:
    """Return the file's bytes, or raise DocumentError with a reason for the user.

    This is CPU work: call it from a thread, not from the event loop.
    """
    writer = {"pdf": _pdf, "docx": _docx}[file_format]
    return writer(_LABELS[kind], _parse(kind, content))


async def render_off_loop(kind: str, content: str, file_format: str) -> bytes:
    """Run ``render`` in the small pool, so a burst of downloads waits its turn."""
    return await asyncio.get_running_loop().run_in_executor(
        _workers, render, kind, content, file_format
    )


def file_name(kind: str, title: str, file_format: str) -> str:
    """A plain ASCII name: no path, quote, control character or reserved name."""
    prefix = _LABELS[kind].lower().replace(" ", "-")
    ascii_title = unicodedata.normalize("NFKD", title[:400]).encode("ascii", "ignore").decode()
    slug = "-".join(re.findall(r"[A-Za-z0-9]+", ascii_title))
    if slug.lower() == prefix or slug.lower().startswith(prefix + "-"):
        slug = slug[len(prefix) + 1:]
    return f"{prefix}-{slug}"[:80].rstrip("-") + f".{file_format}"
