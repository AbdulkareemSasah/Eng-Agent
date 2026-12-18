"""The run report in Arabic (lane 22): no English word outside names and the calc library's quoted text.

The recorded reports (the edit-cycle snapshot and the footing notes) are rendered in Arabic. What is left in Latin
letters must be a name (an id, a file, a unit, a code name, an acronym, a number) or the calc library's own engineering
text, which is quoted as written inside `lang="en"`. The page reads right to left; English stays as it was.
"""

import html.parser
import re
from pathlib import Path

from eng_harness.report import localized

DATA = Path(__file__).resolve().parents[2] / "data"
REPORTS = sorted((DATA / "golden" / "report").glob("*.html")) + sorted((DATA / "snapshots" / "report").glob("*.html"))
NAMES = frozenset(
    {"mm", "mm2", "mm3", "mm4", "kN", "kPa", "MPa", "deg", "SI", "UTC", "ETABS", "SAFE", "Revit", "ACI", "Engineer"}
)  # the fixtures' own names too


class _Shown(html.parser.HTMLParser):
    """Text nodes outside style, script and quoted English."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self._skip: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script") or ("lang", "en") in attrs:
            self._skip.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._skip and self._skip[-1] == tag:
            self._skip.pop()

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.texts.append(data.strip())


def _words(text: str) -> list[str]:
    found = []
    for token in text.split():
        if re.search(r"\d|[_/\\=.:#@~]", token) or token.isupper() or len(token) > 30:  # ids, acronyms, hashes
            continue
        if re.fullmatch(r"[a-z]+(-[a-z]+)+", token):  # a key or id with hyphens: a name
            continue
        found += [w for w in re.findall(r"[A-Za-z]{2,}", token) if w not in NAMES]
    return found


def test_every_recorded_report_reads_in_arabic_but_names_and_quoted_text() -> None:
    assert REPORTS
    stray: list[str] = []
    for path in REPORTS:
        page = localized(path.read_text(encoding="utf-8"), "ar")
        assert 'lang="ar" dir="rtl"' in page  # the page, or a fragment's own block
        assert "direction:rtl" in page  # right to left on screen and in print
        shown = _Shown()
        shown.feed(page)
        stray += [f"{path.name}: {w!r} in {t[:80]!r}" for t in shown.texts for w in _words(t)]
    assert stray == [], "\n".join(sorted(set(stray))[:60])


def test_an_english_report_is_unchanged() -> None:
    page = REPORTS[0].read_text(encoding="utf-8")
    assert localized(page, "en") == page
