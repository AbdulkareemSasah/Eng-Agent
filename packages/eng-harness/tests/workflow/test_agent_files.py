"""PDF, spreadsheet and image reading in the conversation layer (lane 22, ADR-0011): levels, cache and budget kept.

Fixtures are made here: a two-page PDF whose second page has no text layer (a scan), a workbook written part by part,
and a one-pixel PNG. The model answers through a fake transport, as in test_agent_context.
"""

import base64
import json
from pathlib import Path
from typing import Any

import pytest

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


_MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_RELS = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def _sheet(rows: str, dimension: str) -> str:
    head = f'<?xml version="1.0"?><worksheet {_MAIN}><dimension ref="{dimension}"/>'
    return f"{head}<sheetData>{rows}</sheetData></worksheet>"


def _workbook(path: Path, *, loads: str | None = None, extra: str = "") -> None:
    """A workbook written part by part: shared strings, an inline string, a number and a formula with its value."""
    import zipfile

    strings = "<si><t>case</t></si><si><t>load_kN</t></si><si><t>D</t></si>"
    shared = f'<?xml version="1.0"?>{extra}<sst {_MAIN}>{strings}</sst>'
    loads = loads or _sheet(
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>250</v></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>L</t></is></c><c r="B3"><f>B2*0.48</f><v>120</v></c></row>',
        "A1:B3",
    )
    with zipfile.ZipFile(path, "w") as book:
        book.writestr(
            "xl/workbook.xml",
            f'<?xml version="1.0"?><workbook {_MAIN} {_RELS}><sheets>'
            '<sheet name="Loads" sheetId="1" r:id="rId1"/><sheet name="Notes" sheetId="2" r:id="rId2"/>'
            "</sheets></workbook>",
        )
        book.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
        )
        book.writestr("xl/sharedStrings.xml", shared)
        book.writestr("xl/worksheets/sheet1.xml", loads)
        book.writestr(
            "xl/worksheets/sheet2.xml",
            _sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>note</t></is></c></row>', "A1"),
        )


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
    assert made == (
        "Sheets: Loads [A1:B3; 3 rows, 2 columns] header: case, load_kN; Notes [A1; 1 rows, 1 columns] header: note"
    )
    assert agent.part(folder, "loads.xlsx", "sheet Loads range A2:B2") == "2: D | 250"
    assert agent.part(folder, "loads.xlsx", "sheet Loads rows 2-3") == "2: D | 250\n3: L | 120 (=B2*0.48)"
    assert "there is no sheet Other" in _refused(lambda: agent.part(folder, "loads.xlsx", "sheet Other"))


def test_a_workbook_part_that_declares_an_entity_is_refused_and_a_large_read_stops_at_the_cell_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eng_harness.agent import _xlsx

    _, folder = _project(tmp_path)
    _workbook(folder / "bomb.xlsx", extra='<!DOCTYPE x [<!ENTITY a "aaaa">]>')
    assert "declares a document type or an entity" in _refused(lambda: agent.part(folder, "bomb.xlsx", "sheet Loads"))
    rows = "".join(f'<row r="{n}"><c r="A{n}"><v>{n}</v></c></row>' for n in range(1, 11))
    _workbook(folder / "long.xlsx", loads=_sheet(rows, "A1:A10"))
    monkeypatch.setattr(_xlsx, "CELLS", 4)
    text = agent.part(folder, "long.xlsx", "sheet Loads")
    assert text.splitlines()[:4] == ["1: 1", "2: 2", "3: 3", "4: 4"]
    assert text.endswith("[6 more cells not read: name a smaller range]")
    monkeypatch.setattr(_xlsx, "PART_BYTES", 10)
    assert "at most 10 are read" in _refused(lambda: agent.part(folder, "long.xlsx", "sheet Loads"))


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


def test_whether_a_model_takes_images_follows_its_style_unless_the_engineer_says() -> None:
    from fakes.credential_stores import FakeCredentialStore

    from eng_harness.providers._llm import build_llm_provider
    from workflow.test_agent_context import CONFIG

    store = FakeCredentialStore()
    anthropic = CONFIG.model_copy(update={"style": "anthropic"})
    assert build_llm_provider(anthropic, store).accepts_images is True  # Claude models take images, as documented
    assert build_llm_provider(CONFIG, store).accepts_images is False  # an OpenAI-compatible model: not until said
    assert build_llm_provider(CONFIG.model_copy(update={"images": True}), store).accepts_images is True


def test_a_number_read_from_an_image_is_offered_to_confirm_and_only_his_words_are_quoted(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    (folder / "detail.png").write_bytes(PNG)
    seen_source = "file detail.png image"
    steps = [
        ("view_image", {"path": "detail.png"}),
        _final("The detail reads a 300 mm footing depth.", [{"value": "300", "unit": "mm", "source": seen_source}]),
    ]
    turn = _converse(workspace, folder, "What depth does detail.png show?", _scripted(steps), images=True)
    assert turn.note == ""
    assert turn.sources == ("file detail.png image (the model's reading, to confirm)",)
    assert turn.needs[-1] == "Confirm 300 mm as read in detail.png"
    stated = "The footing depth is 300 mm."
    _converse(workspace, folder, stated, _scripted([_final("Noted.", [], facts=[stated])]))
    quoted = _scripted([_final("Use 300 mm.", [{"value": "300", "unit": "mm", "source": "engineer, turn 2"}])])
    assert _converse(workspace, folder, "Which depth?", quoted).note == ""  # his statement is what is quoted
