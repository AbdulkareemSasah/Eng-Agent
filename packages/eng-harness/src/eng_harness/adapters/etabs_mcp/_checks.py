"""ETABS check_model code mapping (plan 0016 T4; spec 0016 AC10, §4.4).

Every server issue code maps to the harness issue kinds of spec 0002 §4.5.8: the three codes with a
0002 twin remap, the rest pass through as the adapter's own tolerance-free codes (spec 0002 §4.5.8
amendment B-085); no tolerance is applied. The server's summary counts are checked against the mapped
issues and its `clean` recomputed to the contract rule (errors zero: the server counts warnings too).
Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without its issues, a miscounted
summary, or an unknown severity or subject kind.
"""

from collections import Counter
from collections.abc import Mapping
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import CheckModelSummary, ModelIssue, Severity
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness.adapters.etabs_mcp._replies import data_of, parse_etabs_reply

__all__ = ["check_issues"]

_CODE = {  # server code to harness kind; the three 0002 twins remap, the rest pass through
    "FRAME_WITHOUT_SECTION": "SECTION_UNDEFINED",
    "FRAME_DUPLICATE": "FRAME_DUPLICATE",
    "FRAME_ZERO_LENGTH": "FRAME_ZERO_LENGTH",
    "FRAME_END_NEAR_MISS": "FRAME_END_NEAR_MISS",
    "AREA_WITHOUT_SECTION": "SECTION_UNDEFINED",
    "AREA_OUTSIDE_STORY": "AREA_OUTSIDE_STORY",
    "JOINT_UNCONNECTED": "JOINT_UNCONNECTED",
    "JOINT_DUPLICATE": "JOINT_DUPLICATE",
    "STRUCTURE_WITHOUT_RESTRAINTS": "STRUCTURE_WITHOUT_RESTRAINTS",
    "COMBINATION_MISSING_REFERENCE": "COMBO_REFERENCE_MISSING",
    "MASS_SOURCE_MISSING": "MASS_SOURCE_MISSING",
    "ANALYSIS_WARNING": "ANALYSIS_WARNING",
    "ANALYSIS_INSTABILITY": "ANALYSIS_INSTABILITY",
    "UNIT_STATE_UNKNOWN": "UNIT_STATE_UNKNOWN",
    "MODEL_PATH_NOT_ASCII": "MODEL_PATH_NOT_ASCII",
}

_SEVERITY = {"error": Severity.ERROR, "warning": Severity.WARNING, "info": Severity.INFO}

_SUBJECT = {  # the server's `analysis` subject has no SubjectKind twin, so it maps to the model
    "frame": SubjectKind.FRAME,
    "area": SubjectKind.AREA,
    "joint": SubjectKind.JOINT,
    "load_combination": SubjectKind.LOAD_COMBINATION,
    "model": SubjectKind.MODEL,
    "analysis": SubjectKind.MODEL,
}


def _unexpected(message: str) -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR, message, retryable=False, host_code="UNEXPECTED_REPLY", field="issues"
    )


def _issue(row: Mapping[str, Any]) -> ModelIssue:
    try:
        return ModelIssue(
            severity=_SEVERITY[row["severity"]],
            code=_CODE[row["code"]],
            subject=Subject(kind=_SUBJECT[row["subject"]["kind"]], id=row["subject"]["id"]),
            message=row["message"],
        )
    except (KeyError, TypeError, ValueError) as error:  # pydantic's ValidationError is a ValueError
        raise ContractError(
            ErrorCode.HOST_ERROR,
            f"a check_model issue cannot be mapped: {error}",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
            field="issues",
        ) from error


def check_issues(result: Mapping[str, Any]) -> tuple[CheckModelSummary, list[ModelIssue]]:
    """Map an `etabs_check_model` tool result to its harness issues and validated summary."""
    try:
        body = parse_etabs_reply(dict(result)).body
        data = data_of(body)
        raw_rows = data["issues"]
        summary = body["summary"]
        if not isinstance(raw_rows, list) or not isinstance(summary, Mapping):
            raise TypeError("the check_model reply issues and summary are not a list and an object")
        rows = []
        for row in raw_rows:
            if not isinstance(row, Mapping):
                raise TypeError(f"a check_model issue is not an object: {row!r}"[:200])
            rows.append(dict(row))
        counts = dict(summary)
        expected = (counts["errors"], counts["warnings"], counts["infos"])
    except (KeyError, TypeError, ValueError) as error:
        _unexpected(f"the check_model reply has no usable issues: {error}")
    issues = [_issue(row) for row in rows]
    tally = Counter(issue.severity for issue in issues)
    found = (tally[Severity.ERROR], tally[Severity.WARNING], tally[Severity.INFO])
    if expected != found:
        _unexpected(f"the check_model summary counts {expected} disagree with its {found} issues")
    return CheckModelSummary(errors=found[0], warnings=found[1], infos=found[2], clean=found[0] == 0), issues
