# ADR-0011: PDF and spreadsheet readers for the conversation, as an optional extra

Status: Accepted · Date: 2026-12-17 · Deciders: decided by the coordinator under the owner's delegation of 2026-12-17,
the owner may reverse it

## Context
The conversation layer (`eng_harness.agent`) reads project files in levels (index, summary, part, full). Text, CSV,
JSON and DXF need nothing beyond the standard library. PDF text and spreadsheets do: a PDF's text needs its content
streams decoded, and an XLSX workbook's XML should not be parsed with the standard XML parser on untrusted files.

## Decision
Add two small, pure-Python, permissively licensed libraries as the optional extra `files` of eng-harness
(`uv sync --extra files`), and to its dev group so the tests always have them:
- `pypdf` (BSD-3-Clause): page count, outline headings and page text. A page with no text layer (a scan) is said to
  be unreadable as text, never guessed (no OCR).
- `openpyxl` (MIT, with `et-xmlfile`, MIT): sheet names, dimensions, header rows, one sheet or range, read-only and
  values only.
Both load only when such a file is read. Without the extra, the read is refused in one sentence, and the rest of the
harness is unchanged. Images need no library: an image goes to the model as binary content, only through the
`view_image` tool, and only when the caller says the model accepts images.

## Alternatives
- `pdfminer.six` or `pymupdf` for PDF: larger, and `pymupdf` is AGPL, outside the gate's licence list.
- No spreadsheet reader, and ask the engineer for CSV: the owner wants spreadsheets read as they are.

## Consequences
- The licences pass the gate's list (MIT, BSD). Removing the extra removes the two readers only.
