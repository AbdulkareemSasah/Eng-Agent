"""Project files read by need, in levels, cheapest first (lane 22, decided for v1, owner may change).

Purpose: the conversation reaches a project's files only through these readers. Level 1 is the index (name, type,
size, date), always available and read without opening any file. Level 2 is a short summary or outline made by code,
never by a model, and cached in `<project>/.eng/summaries` under the file's SHA-256, so an unchanged file is never
summarised twice. Level 3 is a targeted part (some lines, rows, one DXF layer, one sheet). Level 4 is the whole file.
Readers are a registry by file type; a type without a reader is listed, never read, and the reason is said.
Units: sizes in bytes, text lengths in characters. Errors: `ReadRefusedError` with a plain sentence.
"""

import csv
import hashlib
import io
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from eng_harness.agent._errors import ReadRefusedError
from eng_harness.agent._files import pdf_full, pdf_part, pdf_summary
from eng_harness.agent._xlsx import xlsx_full, xlsx_part, xlsx_summary

type Level = Literal["index", "summary", "part", "full"]

ENG_DIR = ".eng"
_SKIP = frozenset({ENG_DIR, "runs", ".git", ".venv", "__pycache__", "node_modules"})
_MAX_ENTRIES = 500
_MAX_DEPTH = 4
_SUMMARY_VERSION = 1
_SUMMARY_LINES = 40


@dataclass(frozen=True)
class FileEntry:
    """One file of the index: its path relative to the project folder, its type, size and last change."""

    path: str
    kind: str
    size: int
    modified: str


@dataclass(frozen=True)
class _Reader:
    kind: str
    summary: Callable[[Path], str]
    part: Callable[[Path, str], str]
    full: Callable[[Path], str]


def _unreadable(why: str) -> _Reader:
    def refuse(*_: object) -> str:
        raise ReadRefusedError(why)

    return _Reader("listed", refuse, refuse, refuse)


def _text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1256", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _lines_part(path: Path, part: str) -> str:
    """`lines A-B` (1-based, inclusive) of a text file."""
    match = re.fullmatch(r"\s*lines?\s+(\d+)\s*-\s*(\d+)\s*", part)
    if match is None:
        raise ReadRefusedError("name the part as 'lines A-B'")
    lines = _text(path).splitlines()
    start, end = int(match[1]), int(match[2])
    return "\n".join(f"{n}: {line}" for n, line in enumerate(lines[start - 1 : end], start))


def _text_summary(path: Path) -> str:
    lines = _text(path).splitlines()
    headings = [line for line in lines if line.lstrip().startswith("#")][:_SUMMARY_LINES]
    shown = headings or lines[: _SUMMARY_LINES // 4]
    return f"{len(lines)} lines. " + ("Headings: " if headings else "Starts: ") + " | ".join(s.strip() for s in shown)


def _csv_rows(path: Path) -> list[list[str]]:
    return list(csv.reader(io.StringIO(_text(path))))


def _csv_summary(path: Path) -> str:
    rows = _csv_rows(path)
    head = rows[0] if rows else []
    return f"{max(len(rows) - 1, 0)} rows; columns: {', '.join(head)}"


def _csv_part(path: Path, part: str) -> str:
    match = re.fullmatch(r"\s*rows?\s+(\d+)\s*-\s*(\d+)\s*", part)
    if match is None:
        raise ReadRefusedError("name the part as 'rows A-B' (row 1 is the first data row)")
    rows = _csv_rows(path)
    head, body = (rows[0], rows[1:]) if rows else ([], [])
    start, end = int(match[1]), int(match[2])
    return "\n".join([",".join(head), *(",".join(row) for row in body[start - 1 : end])])


def _dxf_pairs(path: Path) -> Iterator[tuple[str, str]]:
    lines = _text(path).splitlines()
    for index in range(0, len(lines) - 1, 2):
        yield lines[index].strip(), lines[index + 1].strip()


def _dxf_entities(path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The header extents and every entity of the ENTITIES section as its group codes (first value of each code)."""
    header: dict[str, str] = {}
    entities: list[dict[str, str]] = []
    section, variable, current = "", "", None
    for code, value in _dxf_pairs(path):
        if code == "0" and value == "SECTION":
            section = ""
            continue
        if code == "2" and not section:
            section = value
            continue
        if section == "HEADER":
            if code == "9":
                variable = value
            elif variable in ("$EXTMIN", "$EXTMAX") and code in ("10", "20"):
                header[f"{variable}{code}"] = value
        elif section == "ENTITIES":
            if code == "0":
                if current is not None:
                    entities.append(current)
                current = None if value == "ENDSEC" else {"type": value}
            elif current is not None:
                current.setdefault(code, value)
    if current is not None:
        entities.append(current)
    return header, entities


def _dxf_summary(path: Path) -> str:
    header, entities = _dxf_entities(path)
    by_layer = Counter(e.get("8", "0") for e in entities)
    by_type = Counter(e["type"] for e in entities)
    extents = ""
    if {"$EXTMIN10", "$EXTMIN20", "$EXTMAX10", "$EXTMAX20"} <= header.keys():
        low, high = (header["$EXTMIN10"], header["$EXTMIN20"]), (header["$EXTMAX10"], header["$EXTMAX20"])
        extents = f"; extents ({low[0]}, {low[1]}) to ({high[0]}, {high[1]})"
    layers = ", ".join(f"{name} {count}" for name, count in sorted(by_layer.items()))
    types = ", ".join(f"{name} {count}" for name, count in sorted(by_type.items()))
    return f"{len(entities)} entities{extents}. Layers: {layers}. Types: {types}"


def _dxf_part(path: Path, part: str) -> str:
    match = re.fullmatch(r"\s*layer\s+(.+?)\s*", part)
    if match is None:
        raise ReadRefusedError("name the part as 'layer NAME'")
    _, entities = _dxf_entities(path)
    shown = [e for e in entities if e.get("8", "0") == match[1]]
    if not shown:
        raise ReadRefusedError(f"there is no entity on layer {match[1]}")
    return "\n".join(_dxf_line(e) for e in shown)


def _dxf_line(entity: Mapping[str, str]) -> str:
    point = f" at ({entity.get('10', '')}, {entity.get('20', '')})" if "10" in entity else ""
    text = f" '{entity['1']}'" if "1" in entity else ""
    return f"{entity['type']}{point}{text}"


def _dxf_full(path: Path) -> str:
    _, entities = _dxf_entities(path)
    return "\n".join(f"{e.get('8', '0')}: {_dxf_line(e)}" for e in entities)


_TEXT = _Reader("text", _text_summary, _lines_part, _text)
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
MODEL_SUFFIXES = (".edb", ".fdb", ".sdb", ".rvt", ".ideacon")
READERS: Mapping[str, _Reader] = {
    **dict.fromkeys((".txt", ".md", ".json", ".log", ".ini", ".toml", ".yaml", ".yml"), _TEXT),
    ".csv": _Reader("table", _csv_summary, _csv_part, _text),
    ".dxf": _Reader("drawing", _dxf_summary, _dxf_part, _dxf_full),
    **dict.fromkeys((".xlsx", ".xlsm"), _Reader("spreadsheet", xlsx_summary, xlsx_part, xlsx_full)),
    ".pdf": _Reader("pdf", pdf_summary, pdf_part, pdf_full),
    **dict.fromkeys(
        MODEL_SUFFIXES,
        _unreadable("a model file is read through its program (read_model), not as a file"),
    ),
    **dict.fromkeys(
        (*IMAGE_SUFFIXES, ".bmp", ".tif", ".tiff"),
        _unreadable("an image is not read as text; it is shown to the model only through view_image"),
    ),
}
"""The readers by lower-case suffix; any other type is listed and not read."""

_KINDS = dict.fromkeys(MODEL_SUFFIXES, "model") | dict.fromkeys(IMAGE_SUFFIXES, "image")


def kind_of(path: Path) -> str:
    """The file's type as the index shows it."""
    suffix = path.suffix.lower()
    if suffix in _KINDS:
        return _KINDS[suffix]
    reader = READERS.get(suffix)
    if reader is None:
        return "other"
    return "image" if reader.kind == "listed" else reader.kind


def index(folder: Path) -> list[FileEntry]:
    """Level 1: every file under the project folder (four levels deep, `.eng` and run folders left out), newest first.
    Nothing is opened."""
    found: list[tuple[float, FileEntry]] = []
    depth0 = len(folder.parts)
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP and len(Path(root).parts) - depth0 < _MAX_DEPTH)
        for name in files:
            path = Path(root) / name
            stat = path.stat()
            when = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
            entry = FileEntry(path.relative_to(folder).as_posix(), kind_of(path), stat.st_size, when)
            found.append((stat.st_mtime, entry))
    return [entry for _, entry in sorted(found, key=lambda pair: (-pair[0], pair[1].path))[:_MAX_ENTRIES]]


def resolve(folder: Path, relative: str) -> Path:
    """A project file by its index path; never a path outside the project folder.

    Raises:
        ReadRefusedError: the path leaves the project folder or names no file.
    """
    path = (folder / relative).resolve()
    if not path.is_relative_to(folder.resolve()) or ENG_DIR in path.relative_to(folder.resolve()).parts:
        raise ReadRefusedError(f"{relative} is not a file of this project")
    if not path.is_file():
        raise ReadRefusedError(f"there is no file {relative} in this project")
    return path


def _reader(path: Path) -> _Reader:
    reader = READERS.get(path.suffix.lower())
    if reader is None:
        raise ReadRefusedError(f"there is no reader for {path.suffix or 'files without a type'}; it is listed only")
    return reader


def summary(folder: Path, relative: str) -> tuple[str, bool]:
    """Level 2: the file's summary made by code, and whether it came from the cache (the file's hash unchanged).

    Raises:
        ReadRefusedError: no reader, or the file cannot be read.
    """
    path = resolve(folder, relative)
    reader = _reader(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    cache = folder / ENG_DIR / "summaries" / f"{digest}.json"
    if cache.is_file():
        stored = json.loads(cache.read_text(encoding="utf-8"))
        if stored.get("version") == _SUMMARY_VERSION:
            return str(stored["summary"]), True
    try:
        made = reader.summary(path)
    except (OSError, ValueError, KeyError) as error:
        raise ReadRefusedError(f"{relative} could not be read: {type(error).__name__}") from None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"version": _SUMMARY_VERSION, "file": relative, "summary": made}), encoding="utf-8")
    return made, False


def part(folder: Path, relative: str, which: str) -> str:
    """Level 3: one part of the file, as its reader names parts.

    Raises:
        ReadRefusedError: no reader, a part the reader does not know, or the file cannot be read.
    """
    path = resolve(folder, relative)
    try:
        return _reader(path).part(path, which)
    except (OSError, ValueError, KeyError) as error:
        raise ReadRefusedError(f"{relative} could not be read: {type(error).__name__}") from None


def full(folder: Path, relative: str) -> str:
    """Level 4: the whole file.

    Raises:
        ReadRefusedError: no reader, or the file cannot be read.
    """
    path = resolve(folder, relative)
    try:
        return _reader(path).full(path)
    except (OSError, ValueError, KeyError) as error:
        raise ReadRefusedError(f"{relative} could not be read: {type(error).__name__}") from None


IMAGE_BYTES = 5_000_000
_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


@dataclass(frozen=True)
class ImageFile:
    """An image's bytes and media type; the provider turns them into content its model sees."""

    data: bytes
    media_type: str


def image(folder: Path, relative: str) -> ImageFile:
    """An image file a model can be shown (png, jpeg, gif, webp, at most `IMAGE_BYTES`); only the provider module
    imports the model library, so the reader returns plain bytes.

    Raises:
        ReadRefusedError: not an image type a model takes, or too large.
    """
    path = resolve(folder, relative)
    media = _MEDIA.get(path.suffix.lower())
    if media is None:
        raise ReadRefusedError(f"{path.suffix} is not an image type a model takes (png, jpeg, gif, webp)")
    data = path.read_bytes()
    if len(data) > IMAGE_BYTES:
        raise ReadRefusedError(f"the image is {len(data)} bytes; at most {IMAGE_BYTES} are shown")
    return ImageFile(data=data, media_type=media)
