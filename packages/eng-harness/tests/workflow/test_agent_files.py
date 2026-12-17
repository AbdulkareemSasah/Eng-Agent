"""PDF, spreadsheet and image reading in the conversation layer (lane 22, ADR-0011): levels, cache and budget kept.

Fixtures are made here: a two-page PDF whose second page has no text layer (a scan), a workbook made with openpyxl,
and a one-pixel PNG. The model answers through a fake transport, as in test_agent_context.
"""

import base64
import json
from importlib import import_module
from pathlib import Path
from typing import Any

from eng_harness import agent
from workflow.test_agent_context import _converse, _final, _project, _scripted

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _pdf(path: Path) -> None:
    """Two pages: the first with the text 'Loads' and 'Dead load 250 kN', the second with no text layer."""
    stream = b"BT /F1 12 Tf 72 720 Td (Loads) Tj 0 -20 Td (Dead load 250 kN) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 5 0 R"
        b" /Resources << /Font << /F1 6 0 R >> >> >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    path.write_bytes(bytes(out))


def _workbook(path: Path) -> None:
    book = import_module("openpyxl").Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Loads"
    for row in (("case", "load_kN"), ("D", 250), ("L", 120)):
        sheet.append(row)
    book.create_sheet("Notes").append(("note",))
    book.save(path)


def test_a_pdf_summary_gives_pages_and_headings_and_says_which_pages_have_no_text(tmp_path: Path) -> None:
    _, folder = _project(tmp_path)
    _pdf(folder / "loads.pdf")
    made, cached = agent.summary(folder, "loads.pdf")
    assert made.startswith("2 pages. Pages with no text layer (unreadable as text): 2.")
    assert "p1: Loads" in made
    assert cached is False
    assert agent.summary(folder, "loads.pdf") == (made, True)
    text = agent.part(folder, "loads.pdf", "pages 1-2")
    assert "Dead load 250 kN" in text
    assert "[page 2: no text layer; not read as text]" in text  # never guessed


def test_a_spreadsheet_summary_gives_sheets_dimensions_and_headers_and_parts_read_a_range(tmp_path: Path) -> None:
    _, folder = _project(tmp_path)
    _workbook(folder / "loads.xlsx")
    made, _ = agent.summary(folder, "loads.xlsx")
    assert made == "Sheets: Loads [A1:B3] header: case, load_kN; Notes [A1:A1] header: note"
    assert agent.part(folder, "loads.xlsx", "sheet Loads range A2:B2") == "2: D | 250"
    assert agent.part(folder, "loads.xlsx", "sheet Loads rows 2-3") == "2: D | 250\n3: L | 120"
    assert "there is no sheet Other" in _refused(lambda: agent.part(folder, "loads.xlsx", "sheet Other"))


def _refused(call: Any) -> str:
    try:
        call()
    except agent.ReadRefusedError as refused:
        return str(refused)
    raise AssertionError("not refused")


def test_a_value_read_from_a_pdf_page_is_sourced(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    _pdf(folder / "loads.pdf")
    source = "file loads.pdf part pages 1-1"
    model = _scripted([
        ("read_part", {"path": "loads.pdf", "part": "pages 1-1"}),
        _final("The dead load is 250 kN.", [{"value": "250", "unit": "kN", "source": source}]),
    ])  # fmt: skip
    turn = _converse(workspace, folder, "What dead load does loads.pdf give?", model)
    assert (turn.result, turn.sources, turn.read) == (
        "The dead load is 250 kN.",
        (source,),
        ("loads.pdf: part pages 1-1",),
    )


def test_an_image_is_shown_only_when_the_model_accepts_images(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    (folder / "site.png").write_bytes(PNG)
    steps = [("view_image", {"path": "site.png"}), _final("The photo shows the site.", [])]
    seen: list[dict[str, Any]] = []
    turn = _converse(workspace, folder, "What does site.png show?", _scripted(steps, seen))
    assert turn.read == ()
    assert turn.unread == ("site.png (image): this model is not set to accept images",)
    assert "image_url" not in json.dumps(seen[1])
    seen.clear()
    turn = _converse(workspace, folder, "What does site.png show?", _scripted(steps, seen), images=True)
    assert turn.read == ("site.png: image",)
    assert "data:image/png;base64," in json.dumps(seen[1])  # the image went to the model, once asked about
