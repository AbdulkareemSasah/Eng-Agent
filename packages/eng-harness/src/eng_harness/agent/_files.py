"""PDF readers for the conversation's levels, over the optional `files` extra (ADR-0011); spreadsheets: `_xlsx`.

Purpose: a PDF's summary is its page count, its headings (the document outline, else the first line of each page) and
the pages with no text layer; its parts are page ranges. A page without text (a scan) is said to be unreadable as
text, never guessed. A spreadsheet's summary is its sheet names, dimensions and header rows; its parts are one sheet,
a cell range or a row range. Both libraries load only when such a file is read; without the extra, the read is
refused in one sentence.
Units: none. Errors: `ReadRefusedError` from `_readers`.
"""

import re
from importlib import import_module
from pathlib import Path
from typing import Any

from eng_harness.agent._errors import ReadRefusedError

_EXTRA = "this reader needs the harness's optional 'files' extra (uv sync --extra files)"
_HEADINGS = 40


def _library(name: str) -> Any:
    try:
        return import_module(name)
    except ImportError:
        raise ReadRefusedError(_EXTRA) from None


def _pages(path: Path) -> list[str]:
    reader = _library("pypdf").PdfReader(str(path))
    return [(page.extract_text() or "").strip() for page in reader.pages]


def pdf_summary(path: Path) -> str:
    pypdf = _library("pypdf")
    reader = pypdf.PdfReader(str(path))
    texts = [(page.extract_text() or "").strip() for page in reader.pages]
    titles = [str(getattr(item, "title", "")) for item in _flat(reader.outline) if getattr(item, "title", "")]
    if not titles:
        titles = [f"p{n}: {text.splitlines()[0][:80]}" for n, text in enumerate(texts, 1) if text]
    blank = [str(n) for n, text in enumerate(texts, 1) if not text]
    scanned = f" Pages with no text layer (unreadable as text): {', '.join(blank)}." if blank else ""
    return f"{len(texts)} pages.{scanned} Headings: " + " | ".join(titles[:_HEADINGS])


def _flat(outline: Any) -> list[Any]:
    items: list[Any] = []
    for item in outline or []:
        items.extend(_flat(item) if isinstance(item, list) else [item])
    return items


def pdf_part(path: Path, part: str) -> str:
    match = re.fullmatch(r"\s*pages?\s+(\d+)\s*(?:-\s*(\d+))?\s*", part)
    if match is None:
        raise ReadRefusedError("name the part as 'pages A-B' or 'page N'")
    texts = _pages(path)
    start, end = int(match[1]), int(match[2] or match[1])
    if not 1 <= start <= end <= len(texts):
        raise ReadRefusedError(f"the file has pages 1 to {len(texts)}")
    return "\n\n".join(_page(n, texts[n - 1]) for n in range(start, end + 1))


def pdf_full(path: Path) -> str:
    return "\n\n".join(_page(n, text) for n, text in enumerate(_pages(path), 1))


def _page(number: int, text: str) -> str:
    return f"[page {number}]\n{text}" if text else f"[page {number}: no text layer; not read as text]"
