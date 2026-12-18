"""IDEA StatiCa check_model issues (plan 0020 T7c; spec 0020 AC9, section 4.10).

Purpose: map the server `idea_check_model` issues (`severity`, `code`, `subject`, `message` -
the server's own integrity set, including its `JOINT_LINK_STALE` warning) to harness
`ModelIssue`s and combine them with the harness read-back issues remembered from the last
`set_load_effects` write. The summary counts are recomputed from the combined issues
(`clean` is errors == 0, the contract rule).

Units: none. Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`, field `issues`) for a
reply without usable issues, an unknown severity, or a subject kind with no harness twin -
never a guessed mapping.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import CheckModelSummary, ModelIssue, Severity
from eng_contract.verdicts import Subject, SubjectKind

__all__ = ["check_issues", "server_issues"]

_SEVERITY = {"error": Severity.ERROR, "warning": Severity.WARNING, "info": Severity.INFO}

_SUBJECT = {  # server subject kind -> harness kind; joint_bundle is the server's stale-link subject
    "joint": SubjectKind.JOINT,
    "joint_bundle": SubjectKind.JOINT,
    "connection": SubjectKind.JOINT,
    "member": SubjectKind.FRAME,
    "frame": SubjectKind.FRAME,
    "model": SubjectKind.MODEL,
    "project": SubjectKind.MODEL,
}


def _unexpected(message: str) -> NoReturn:
    raise ContractError(ErrorCode.HOST_ERROR, message, retryable=False, host_code="UNEXPECTED_REPLY", field="issues")


def server_issues(data: Mapping[str, Any]) -> list[ModelIssue]:
    """The `idea_check_model` data's issues mapped to harness issues; codes pass through verbatim."""
    raw = data.get("issues")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        _unexpected("the check_model reply carries no issues list")
    issues: list[ModelIssue] = []
    for row in raw:
        if not isinstance(row, Mapping):
            _unexpected("a check_model issue is not an object")
        try:
            severity = _SEVERITY[str(row["severity"]).lower()]
            subject = row["subject"]
            if not isinstance(subject, Mapping):
                raise TypeError("issue subject is not an object")
            kind = _SUBJECT[str(subject["kind"])]
            issues.append(
                ModelIssue(
                    severity=severity,
                    code=str(row["code"]),
                    subject=Subject(kind=kind, id=str(subject["id"])),
                    message=str(row["message"]),
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            _unexpected(f"a check_model issue cannot be mapped: {error}")
    return issues


def check_issues(
    data: Mapping[str, Any], readback_issues: Sequence[ModelIssue] = ()
) -> tuple[CheckModelSummary, list[ModelIssue]]:
    """Server issues plus harness read-back issues, with the summary recomputed (section 4.10)."""
    issues = [*server_issues(data), *readback_issues]
    tally = Counter(issue.severity for issue in issues)
    summary = CheckModelSummary(
        errors=tally[Severity.ERROR],
        warnings=tally[Severity.WARNING],
        infos=tally[Severity.INFO],
        clean=not tally[Severity.ERROR],
    )
    return summary, issues
