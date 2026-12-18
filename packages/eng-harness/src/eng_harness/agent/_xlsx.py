"""Spreadsheet (XLSX, XLSM) reader on the standard library only (lane 22, decided for v1, owner may change).

Purpose: the conversation reads a workbook by need without any extra package. Summary: each sheet's name, used range,
row and column counts and header row. Parts: one sheet ('sheet NAME'), a cell range ('sheet NAME range A1:D20') or a
row range ('sheet NAME rows A-B'), as text rows. Shared and inline strings are read; a formula cell shows its cached
value with the formula beside it ('12.5 (=B2*C2)'). Safety: a workbook is a zip of XML parts from outside, so a part
that declares a DOCTYPE or an entity is refused, each part's uncompressed size is capped, and a read stops at a cell
cap and says so; nothing is executed.
Units: none. Errors: `ReadRefusedError`.
"""

import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree.ElementTree import Element, XMLPullParser

from eng_harness.agent._errors import ReadRefusedError

PART_BYTES = 30_000_000  # the most one XML part may hold, uncompressed
CELLS = 20_000  # the most cells one read returns
_HEADER_CELLS = 30
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CELL = re.compile(r"([A-Z]{1,3})(\d+)")


@dataclass
class _Sheet:
    name: str
    part: str
    dimension: str = ""
    rows: dict[int, dict[int, str]] = field(default_factory=dict)


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _part(book: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = book.getinfo(name)
    except KeyError:
        raise ReadRefusedError(f"the workbook has no part {name}") from None
    if info.file_size > PART_BYTES:
        raise ReadRefusedError(f"the part {name} is {info.file_size} bytes; at most {PART_BYTES} are read")
    data = book.read(info)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ReadRefusedError(f"the part {name} declares a document type or an entity; it is not read")
    return data


def _elements(data: bytes) -> Iterator[Element]:
    """Each element of an XML part as it closes (a pull parser over checked bytes)."""
    parser: XMLPullParser[Element] = XMLPullParser(events=("end",))
    parser.feed(data)
    parser.close()
    for event in parser.read_events():
        element = event[-1] if isinstance(event, tuple) else None
        if isinstance(element, Element):
            yield element


def _text(element: Element) -> str:
    return "".join(t.text or "" for t in element.iter() if _local(t.tag) == "t")


def _column(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def _letters(column: int) -> str:
    out = ""
    while column:
        column, rest = divmod(column - 1, 26)
        out = chr(ord("A") + rest) + out
    return out


def _book(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ReadRefusedError("the file is not a readable XLSX workbook") from None


def _sheets(book: zipfile.ZipFile) -> list[_Sheet]:
    targets = {
        e.get("Id", ""): e.get("Target", "")
        for e in _elements(_part(book, "xl/_rels/workbook.xml.rels"))
        if _local(e.tag) == "Relationship"
    }
    sheets = []
    for e in _elements(_part(book, "xl/workbook.xml")):
        if _local(e.tag) == "sheet":
            target = targets.get(e.get(_REL, ""), "").lstrip("/")
            sheets.append(_Sheet(e.get("name", ""), target if target.startswith("xl/") else f"xl/{target}"))
    return sheets


def _shared(book: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in book.namelist():
        return []
    return [_text(e) for e in _elements(_part(book, "xl/sharedStrings.xml")) if _local(e.tag) == "si"]


def _load(book: zipfile.ZipFile, sheet: _Sheet, shared: list[str], first: int, last: int, cap: int) -> int:
    """Fill `sheet.rows` with the cells of rows `first` to `last`; returns how many cells were left out by `cap`."""
    left_out = 0
    taken = 0
    for e in _elements(_part(book, sheet.part)):
        tag = _local(e.tag)
        if tag == "dimension":
            sheet.dimension = e.get("ref", "")
        if tag != "c":
            continue
        match = _CELL.fullmatch(e.get("r", ""))
        if match is None:
            continue
        row = int(match[2])
        if not first <= row <= last:
            continue
        if taken >= cap:
            left_out += 1
            continue
        value = _value(e, shared)
        if value:
            sheet.rows.setdefault(row, {})[_column(match[1])] = value
            taken += 1
    return left_out


def _value(cell: Element, shared: list[str]) -> str:
    kind = cell.get("t", "n")
    formula = next((c.text or "" for c in cell if _local(c.tag) == "f"), "")
    raw = next((c.text or "" for c in cell if _local(c.tag) == "v"), "")
    if kind == "s" and raw.isdigit():
        value = shared[int(raw)] if int(raw) < len(shared) else ""
    elif kind == "inlineStr":
        value = next((_text(c) for c in cell if _local(c.tag) == "is"), "")
    elif kind == "b":
        value = "TRUE" if raw == "1" else "FALSE"
    else:
        value = raw
    return f"{value} (={formula})" if formula else value


def _used(sheet: _Sheet) -> tuple[str, int, int]:
    if not sheet.rows:
        return sheet.dimension or "empty", 0, 0
    rows = sorted(sheet.rows)
    columns = sorted({c for cells in sheet.rows.values() for c in cells})
    used = f"{_letters(columns[0])}{rows[0]}:{_letters(columns[-1])}{rows[-1]}"
    return sheet.dimension or used, len(rows), columns[-1] - columns[0] + 1


def xlsx_summary(path: Path) -> str:
    with _book(path) as book:
        shared = _shared(book)
        parts = []
        for sheet in _sheets(book):
            left_out = _load(book, sheet, shared, 1, 10**9, CELLS)
            used, rows, columns = _used(sheet)
            first = sheet.rows.get(min(sheet.rows), {}) if sheet.rows else {}
            header = ", ".join(first[c] for c in sorted(first)[:_HEADER_CELLS])
            more = f", more than {CELLS} cells" if left_out else ""
            parts.append(f"{sheet.name} [{used}; {rows} rows, {columns} columns{more}] header: {header}")
    return "Sheets: " + "; ".join(parts)


def xlsx_part(path: Path, part: str) -> str:
    match = re.fullmatch(
        r"\s*sheet\s+(.+?)(?:\s+(?:range\s+([A-Z]+\d+:[A-Z]+\d+)|rows?\s+(\d+)\s*-\s*(\d+)))?\s*", part
    )
    if match is None:
        raise ReadRefusedError("name the part as 'sheet NAME', 'sheet NAME range A1:D20' or 'sheet NAME rows A-B'")
    with _book(path) as book:
        sheets = {s.name: s for s in _sheets(book)}
        sheet = sheets.get(match[1])
        if sheet is None:
            raise ReadRefusedError(f"there is no sheet {match[1]}; sheets: {', '.join(sheets)}")
        columns: tuple[int, int] = (1, 16384)
        if match[2]:
            start, end = (_CELL.fullmatch(c) for c in match[2].split(":"))
            if start is None or end is None:
                raise ReadRefusedError("name the range as A1:D20")
            first, last = int(start[2]), int(end[2])
            columns = (_column(start[1]), _column(end[1]))
        elif match[3]:
            first, last = int(match[3]), int(match[4])
        else:
            first, last = 1, 10**9
        left_out = _load(book, sheet, _shared(book), first, last, CELLS)
    lines = []
    for row in sorted(sheet.rows):
        cells = sheet.rows[row]
        shown = [cells.get(c, "") for c in range(columns[0], min(max(cells), columns[1]) + 1)]
        lines.append(f"{row}: " + " | ".join(shown))
    if left_out:
        lines.append(f"[{left_out} more cells not read: name a smaller range]")
    return "\n".join(lines)


def xlsx_full(path: Path) -> str:
    with _book(path) as book:
        names = [s.name for s in _sheets(book)]
    return "\n".join(f"[{name}]\n{xlsx_part(path, f'sheet {name}')}" for name in names)
