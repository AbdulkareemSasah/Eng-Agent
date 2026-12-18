"""Run report package (spec 0006 section 4.6): build, write, release marks and cycle timings."""

from eng_harness.report._arabic import localized
from eng_harness.report._column_design import register as _register_column
from eng_harness.report._document import build_report
from eng_harness.report._edit_cycle import edit_cycle_timings
from eng_harness.report._footing import footing_notes
from eng_harness.report._footing import register as _register_footing
from eng_harness.report._lineage import ReleaseMarks, ReportError, ResultMark, unreleased_dependencies
from eng_harness.report._write import write_cycle_timings, write_report

__all__ = [
    "ReleaseMarks",
    "ReportError",
    "ResultMark",
    "build_report",
    "edit_cycle_timings",
    "footing_notes",
    "localized",
    "unreleased_dependencies",
    "write_cycle_timings",
    "write_report",
]

_register_footing()
_register_column()
