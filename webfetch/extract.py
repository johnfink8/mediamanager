"""Turn a fetched document into markdown: the main content and the whole page.

Runs in a worker process (see server.py): parsing hostile input can take
arbitrarily long, and only a process can be killed at the deadline.
"""

from __future__ import annotations

import io
import re
import traceback
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from bs4 import BeautifulSoup, Tag
from charset_normalizer import from_bytes
from markdownify import MarkdownConverter
from pypdf import PdfReader
from pypdf.errors import PyPdfError

MAX_TEXT = 1_000_000


class Unreadable(ValueError):
    """The document has no text this can extract, for the reason in the message."""


@dataclass
class Document:
    """``full`` is everything shown; ``main`` leaves out what surrounds the content
    (navigation, dialogs, overlays) and is None when nothing does."""

    full: str
    main: Optional[str] = None
    title: str = ""
    notes: List[str] = field(default_factory=list)


def run(work: Callable[[], Document]) -> Document:
    """``work``, with the traceback of any crash put in its message: the exception
    alone makes it back from the worker process."""
    try:
        return work()
    except Unreadable:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"extraction failed: {exc!r}\n{traceback.format_exc()}"
        ) from None


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t\u00a0]+\n", "\n", text.replace("\r\n", "\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _cap(document: Document) -> Document:
    for name in ("full", "main"):
        text = getattr(document, name)
        if text and len(text) > MAX_TEXT:
            setattr(document, name, text[:MAX_TEXT])
            document.notes.append(f"{name} text cut off at {MAX_TEXT} characters")
    return document


def _markdown(tag: Tag) -> str:
    return _tidy(MarkdownConverter(heading_style="ATX").convert_soup(tag))


def from_html(html: str) -> Document:
    """``html`` is a snapshot, with its parts marked as snapshot.js describes."""
    # html.parser keeps the nesting as written; lxml would re-nest the blocks that
    # flattened shadow trees leave inside paragraphs.
    soup = BeautifulSoup(html, "html.parser")
    full = _markdown(soup)
    declared = soup.select('[data-part="main"]')
    root: Tag = max(declared, key=lambda tag: len(tag.get_text()), default=soup)
    for chrome in root.select('[data-part="chrome"]'):
        chrome.decompose()
    main = _markdown(root)
    return _cap(Document(full=full, main=main if main != full else None))


def _pdf(body: bytes) -> Document:
    try:
        reader = PdfReader(io.BytesIO(body))
        pages = [page.extract_text() for page in reader.pages]
        title = str((reader.metadata and reader.metadata.title) or "")
    except PyPdfError as exc:
        raise Unreadable(f"the PDF could not be read: {exc}") from exc
    text = "\n\n".join(
        f"[page {number}]\n{page.strip()}" for number, page in enumerate(pages, 1)
    )
    if not any(page.strip() for page in pages):
        raise Unreadable(f"the PDF has no text layer ({len(pages)} scanned pages)")
    document = Document(full=_tidy(text), title=title)
    blank = [str(n) for n, page in enumerate(pages, 1) if not page.strip()]
    if blank:
        document.notes.append(
            f"{len(blank)} of the PDF's {len(pages)} pages have no text (scanned or "
            f"images only): {', '.join(blank[:20])}{'…' if len(blank) > 20 else ''}"
        )
    return document


def _is_text(kind: str) -> bool:
    return (
        kind.startswith("text/")
        or kind.endswith(("+json", "+xml"))
        or kind in ("application/json", "application/xml", "application/javascript")
    )


def from_body(body: bytes, content_type: str) -> Document:
    kind = content_type.split(";")[0].strip().lower()
    if kind == "application/pdf":
        return _cap(_pdf(body))
    if not _is_text(kind):
        raise Unreadable(f"{kind} is not a readable document type")
    charset = re.search(r"charset=\"?([\w-]+)", content_type, re.I)
    notes = []
    try:
        text = body.decode(charset.group(1) if charset else "utf-8")
    except (LookupError, UnicodeDecodeError):
        best = from_bytes(body).best()
        if best is None:
            raise Unreadable(f"{kind} in an unknown text encoding") from None
        text = str(best)
        notes.append(f"the text encoding was guessed ({best.encoding})")
    return _cap(Document(full=text.strip(), notes=notes))
