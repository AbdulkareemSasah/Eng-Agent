"""SAFE load read-back, check_model mapping and soil-support integrity (plan 0017 T7).

Spec 0017 AC17 and section 4.7: `SafeLoadChecker` reads the assigned point loads back after a
joint-load import and compares every written row with the requested state, reads `safe_check_model`
and maps its findings to the harness issue kinds, and adds the harness-only integrity issues. The
row comparison and the assigned-loads read below are also the read-back rules the reconciler
(`_reconcile.py`) applies row by row. Units: `kN`, `kN.m`, `mm`.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.issues import CheckModelSummary, ModelIssue, Severity
from eng_contract.units import convert
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness._kinds import JointLoad, JointLoads
from eng_harness.adapters.safe_mcp._edits import _zero
from eng_harness.adapters.safe_mcp._errors import (
    SafeErrorMapper,
    page_items,
    parse_safe_error_reply,
    success_body,
)
from eng_harness.adapters.safe_mcp._state import _PAGE_LIMIT as _SERVER_PAGE_LIMIT
from eng_harness.adapters.safe_mcp._state import HostCall, _num
from eng_harness.servers import CallEffect

__all__ = [
    "READBACK_MISMATCH",
    "READBACK_UNAVAILABLE",
    "CheckResult",
    "SafeLoadChecker",
    "compare_row",
    "compare_rows",
    "index_assigned",
    "index_punch_dims",
    "invoke_tool",
    "map_check_issues",
    "merge_punch_dims",
    "read_area_details",
    "read_assigned_loads",
    "read_punch_dims",
    "soil_issues",
]

READBACK_MISMATCH = "READBACK_MISMATCH"  # a written row does not read back as requested (spec 0017 AC17)
READBACK_UNAVAILABLE = "READBACK_UNAVAILABLE"  # no read-back tolerance to compare a quantity with

_ASSIGNED_TOOL = "safe_get_assigned_loads"
_AREAS_TOOL = "safe_list_areas"
_CHECK_TOOL = "safe_check_model"
_DETAILS_TOOL = "safe_get_area_details"
_DETAILS_BATCH = 500  # the server cap on one detail batch (safe_mcp read_service)
_TABLE_TOOL = "safe_read_table"
_JOINT_LOADS_TABLE = "Joint Loads Assignments - Force"  # the SAFE table carrying XDim/YDim (safe_mcp fake host seed)
_JOINT_LOAD_FIELDS = ("UniqueName", "LoadPattern", "XDim", "YDim")

_ERROR = Severity.ERROR
_INFO = Severity.INFO
_WARNING = Severity.WARNING

_FIELDS: tuple[tuple[str, str], ...] = (
    ("fx_kn", "fx_kN"),
    ("fy_kn", "fy_kN"),
    ("fz_kn", "fz_kN"),
    ("mx_knm", "mx_kNm"),
    ("my_knm", "my_kNm"),
    ("mz_knm", "mz_kNm"),
)
"""One written component: the `JointLoad` attribute and the assigned-load row field (spec 0017 4.5)."""

_CODE_MAP = {  # server code to harness kind; the three 0017 twins remap, the rest pass through
    "AREA_WITHOUT_SECTION": "SECTION_UNDEFINED",
    "FRAME_WITHOUT_SECTION": "SECTION_UNDEFINED",
    "COMBINATION_MISSING_REFERENCE": "COMBO_REFERENCE_MISSING",
}
_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")  # the contract `ModelIssue.code` shape, enforced here

_SEVERITY = {"error": _ERROR, "warning": _WARNING, "info": _INFO}

_SUBJECT = {  # the server's `spring` and `analysis` subjects have no neutral twin, so both map to the model
    "frame": SubjectKind.FRAME,
    "area": SubjectKind.AREA,
    "joint": SubjectKind.JOINT,
    "load_combination": SubjectKind.LOAD_COMBINATION,
    "model": SubjectKind.MODEL,
    "spring": SubjectKind.MODEL,
    "analysis": SubjectKind.MODEL,
}


def _bad(tool: str, field: str, message: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply value outside the documented shape."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{tool}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=tool,
        field=field,
    )


async def invoke_tool(call: HostCall, ids: IdSource, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The success envelope body of a read `tool`; an error reply raises the mapped `ContractError`."""
    raw = dict(await call(tool, arguments, CallEffect.READ))
    if (reply := parse_safe_error_reply(raw)) is not None:
        detail = SafeErrorMapper(ids).map(reply, effect=CallEffect.READ, tool=tool, op_id="")
        extra = {
            name: getattr(detail, name)
            for name in (
                "incident_id",
                "host_code",
                "host_method",
                "precondition",
                "hint",
                "field",
                "op_id",
                "expected",
                "received",
            )
            if getattr(detail, name) is not None
        }
        raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
    return success_body(raw, tool=tool)


async def read_assigned_loads(call: HostCall, ids: IdSource) -> list[dict[str, Any]]:
    """Every assigned point-load row, paged to the end; `LIMIT_EXCEEDED` on the first incomplete page."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = await invoke_tool(
            call, ids, _ASSIGNED_TOOL, {"object_type": "point", "offset": offset, "limit": _SERVER_PAGE_LIMIT}
        )
        items, truncated = page_items(page, tool=_ASSIGNED_TOOL)
        rows.extend(items)
        if not truncated:
            return rows
        if not items:
            _bad(_ASSIGNED_TOOL, "items", "the host truncated a page without rows")
        offset += len(items)


async def read_area_details(call: HostCall, ids: IdSource) -> list[dict[str, Any]]:
    """Every area detail row, named from `safe_list_areas` in batches of at most 500.

    The real server refuses an unnamed `safe_get_area_details` call (at least one area unique
    name is required), so the names come from the paged area list first; with no areas there is
    no details call at all.
    """
    names: list[str] = []
    offset = 0
    while True:
        page = await invoke_tool(call, ids, _AREAS_TOOL, {"offset": offset, "limit": _SERVER_PAGE_LIMIT})
        items, truncated = page_items(page, tool=_AREAS_TOOL)
        for row in items:
            name = row.get("name")
            if not isinstance(name, str) or not name:
                _bad(_AREAS_TOOL, "items", "an area row names no area")
            names.append(name)
        if not truncated:
            break
        if not items:
            _bad(_AREAS_TOOL, "items", "the host truncated a page without rows")
        offset += len(items)
    rows: list[dict[str, Any]] = []
    for start in range(0, len(names), _DETAILS_BATCH):
        page = await invoke_tool(call, ids, _DETAILS_TOOL, {"names": names[start : start + _DETAILS_BATCH]})
        items, _truncated = page_items(page, tool=_DETAILS_TOOL)
        rows.extend(items)
    return rows


def _punch_dim_mm(cell: Any, unit: Any, *, field: str) -> float | None:
    """One table dimension cell as mm: blank is none, metres convert, millimetres pass; anything else is refused."""
    if cell is None or cell == "":
        return None
    if isinstance(cell, bool) or not isinstance(cell, int | float | str):
        _bad(_TABLE_TOOL, field, f"{field}: the table value is not a number")
    try:
        value = float(cell)
    except ValueError:
        _bad(_TABLE_TOOL, field, f"{field}: the table value is not a number")
    if unit == "m":
        return convert(value, "m", "mm")
    if unit == "mm":
        return value
    _bad(_TABLE_TOOL, field, f"{field}: the table unit {unit!r} is not one the adapter reads (m, mm)")


def index_punch_dims(rows: Any, column_units: Any) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """Table rows by `(joint, pattern)` with XDim/YDim in mm; `UNEXPECTED_REPLY` outside the shape."""
    if not isinstance(rows, list):
        _bad(_TABLE_TOOL, "rows", "the joint-loads table rows are not a list")
    units = column_units if isinstance(column_units, dict) else {}
    found: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    for row in rows:
        if not isinstance(row, dict):
            _bad(_TABLE_TOOL, "rows", "a joint-loads table row is not an object")
        joint, pattern = row.get("UniqueName"), row.get("LoadPattern")
        if not isinstance(joint, str) or not joint or not isinstance(pattern, str) or not pattern:
            _bad(_TABLE_TOOL, "rows", "a joint-loads table row names no joint and pattern")
        found[(joint, pattern)] = (
            _punch_dim_mm(row.get("XDim"), units.get("XDim"), field="XDim"),
            _punch_dim_mm(row.get("YDim"), units.get("YDim"), field="YDim"),
        )
    return found


def merge_punch_dims(
    by_key: Mapping[tuple[str, str], dict[str, Any]],
    dims: Mapping[tuple[str, str], tuple[float | None, float | None]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Assigned rows carrying the table dimensions (the assigned-loads reply itself has none)."""
    return {
        key: {**row, "x_dim_mm": dims.get(key, (None, None))[0], "y_dim_mm": dims.get(key, (None, None))[1]}
        for key, row in by_key.items()
    }


async def read_punch_dims(call: HostCall, ids: IdSource) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """Every punch dimension, paged from the joint-loads table (spec 0017 section 4.3: table-backed read-back).

    The server's assigned-loads rows carry no dimensions, so this is the only read-back of
    `x_dim_mm`/`y_dim_mm`; an incomplete page is `LIMIT_EXCEEDED`.
    """
    found: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    offset = 0
    while True:
        body = await invoke_tool(
            call,
            ids,
            _TABLE_TOOL,
            {
                "table_key": _JOINT_LOADS_TABLE,
                "fields": list(_JOINT_LOAD_FIELDS),
                "offset": offset,
                "limit": _SERVER_PAGE_LIMIT,
            },
        )
        data = body["data"]
        rows = data.get("rows")
        if body.get("complete") is False:
            received = len(rows) if isinstance(rows, list) else 0
            raise ContractError(
                ErrorCode.LIMIT_EXCEEDED, f"{_TABLE_TOOL}: the host page is incomplete", received=received
            )
        found.update(index_punch_dims(rows, data.get("column_units")))
        summary = body.get("summary")
        if not isinstance(summary, dict) or summary.get("truncated") is not True:
            return found
        if not rows:
            _bad(_TABLE_TOOL, "rows", "the host truncated a page without rows")
        offset += len(rows)


def index_assigned(rows: Any) -> dict[tuple[str, str], dict[str, Any]]:
    """Assigned rows by `(joint, pattern)`; `UNEXPECTED_REPLY` for a row outside the documented shape."""
    if not isinstance(rows, list):
        _bad(_ASSIGNED_TOOL, "items", "the assigned loads are not a list")
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            _bad(_ASSIGNED_TOOL, "items", "an assigned load is not an object")
        joint, pattern = row.get("object_name"), row.get("load_pattern")
        if not isinstance(joint, str) or not joint or not isinstance(pattern, str) or not pattern:
            _bad(_ASSIGNED_TOOL, "items", "an assigned load names no joint and pattern")
        found[(joint, pattern)] = row
    return found


def _subject(want: JointLoad) -> Subject:
    """The read-back issue subject: the joint with the pattern as its case (spec 0008 4.3)."""
    return Subject(kind=SubjectKind.JOINT, id=want.joint, case=want.pattern)


def _issue(subject: Subject, code: str, message: str, severity: Severity = _ERROR) -> ModelIssue:
    """One read-back issue for `subject`."""
    return ModelIssue(severity=severity, code=code, subject=subject, message=message)


def compare_row(
    want: JointLoad,
    got: dict[str, Any] | None,
    before: tuple[float | None, float | None],
    tolerance_ratio: float | None,
    *,
    dims_unavailable: bool = False,
) -> ModelIssue | None:
    """The first read-back issue of one written row, or `None` when it shows the requested state.

    A load-value mismatch or absence stays one issue, while each drifted punch dimension is its
    own issue: use `compare_rows` for every per-row issue. See it for the rule details.
    """
    found = compare_rows(want, got, before, tolerance_ratio, dims_unavailable=dims_unavailable)
    return found[0] if found else None


def compare_rows(
    want: JointLoad,
    got: dict[str, Any] | None,
    before: tuple[float | None, float | None],
    tolerance_ratio: float | None,
    *,
    dims_unavailable: bool = False,
) -> list[ModelIssue]:
    """Every read-back issue of one written row, in check order (spec 0017 AC17).

    An all-zero row clears its assignment: absence is the requested state and presence is
    `READBACK_MISMATCH`. Floats compare within `tolerance_ratio` of the wanted value (the frozen
    basis field `checks.readback_relative_tolerance_ratio`); without a tolerance a quantity is
    `READBACK_UNAVAILABLE`. The punch dimensions read after the write must equal the written ones,
    or the ones read before the write when the write set none: each drifted dimension is its own
    `READBACK_MISMATCH`. When the dimension read itself failed (`dims_unavailable`), a dimension
    with a target is `READBACK_UNAVAILABLE`, never a silent pass and never a guessed mismatch.
    """
    subject = _subject(want)
    if _zero(want):
        if got is None:
            return []
        return [
            _issue(
                subject,
                READBACK_MISMATCH,
                f"joint load on {want.joint!r} pattern {want.pattern!r} is still present after a clearing write",
            )
        ]
    if got is None:
        return [_issue(subject, READBACK_MISMATCH, f"joint load on {want.joint!r} pattern {want.pattern!r} is absent")]
    if tolerance_ratio is None:
        return [
            _issue(
                subject,
                READBACK_UNAVAILABLE,
                f"joint load on {want.joint!r} pattern {want.pattern!r} could not be compared:"
                " no read-back tolerance (checks.readback_relative_tolerance_ratio)",
                _WARNING,
            )
        ]
    seen = {key: _num(got.get(key), field=key, tool=_ASSIGNED_TOOL) for _, key in _FIELDS}
    wanted = {key: getattr(want, attr) for attr, key in _FIELDS}
    for key in seen:
        if abs(seen[key] - wanted[key]) > tolerance_ratio * abs(wanted[key]):
            return [
                _issue(
                    subject,
                    READBACK_MISMATCH,
                    f"joint load on {want.joint!r} pattern {want.pattern!r} reads {seen}, requested {wanted}",
                )
            ]
    found: list[ModelIssue] = []
    for label, key, written, past in (
        ("punch_x_mm", "x_dim_mm", want.punch_x_mm, before[0]),
        ("punch_y_mm", "y_dim_mm", want.punch_y_mm, before[1]),
    ):
        target = written if written is not None else _num_or_none(past, field=label)
        seen_dim = got.get(key)
        if seen_dim is None and target is None:
            continue
        if seen_dim is None and dims_unavailable:
            found.append(
                _issue(
                    subject,
                    READBACK_UNAVAILABLE,
                    f"{label} of joint {want.joint!r} pattern {want.pattern!r} could not be read back:"
                    f" the joint-loads table read failed (requested {target})",
                    _WARNING,
                )
            )
            continue
        if seen_dim is None or target is None:
            found.append(
                _issue(
                    subject,
                    READBACK_MISMATCH,
                    f"{label} of joint {want.joint!r} pattern {want.pattern!r} reads {seen_dim}, requested {target}",
                )
            )
            continue
        number = _num(seen_dim, field=key, tool=_ASSIGNED_TOOL)
        if abs(number - target) > tolerance_ratio * abs(target):
            found.append(
                _issue(
                    subject,
                    READBACK_MISMATCH,
                    f"{label} of joint {want.joint!r} pattern {want.pattern!r} reads {number}, requested {target}",
                )
            )
    return found


def _num_or_none(value: Any, *, field: str) -> float | None:
    """A punch dimension of the `before` snapshot: a finite float or null, else `UNEXPECTED_REPLY`."""
    if value is None:
        return None
    return _num(value, field=field, tool=_ASSIGNED_TOOL)


def _map_issue(row: Any) -> ModelIssue:
    """One `safe_check_model` row as a harness issue; the severities, codes and subjects are documented."""
    if not isinstance(row, dict):
        _bad(_CHECK_TOOL, "issues", "a check_model issue is not an object")
    raw_severity = row.get("severity")
    severity = _SEVERITY.get(raw_severity) if isinstance(raw_severity, str) else None
    if severity is None:
        _bad(_CHECK_TOOL, "issues", f"a check_model issue has an unknown severity: {row.get('severity')!r}")
    code = row.get("code")
    if not isinstance(code, str) or not code:
        _bad(_CHECK_TOOL, "issues", "a check_model issue has no code")
    if not _CODE_PATTERN.match(code):
        _bad(_CHECK_TOOL, "issues", f"a check_model issue has a code outside the contract shape: {code!r}")
    subject = row.get("subject")
    if not isinstance(subject, dict):
        _bad(_CHECK_TOOL, "issues", "a check_model issue has no subject")
    raw_kind = subject.get("kind")
    kind = _SUBJECT.get(raw_kind) if isinstance(raw_kind, str) else None
    if kind is None:
        _bad(_CHECK_TOOL, "issues", f"a check_model issue has an unknown subject kind: {subject.get('kind')!r}")
    name = subject.get("id")
    if not isinstance(name, str) or not name:
        _bad(_CHECK_TOOL, "issues", "a check_model issue names no subject")
    message = row.get("message")
    if not isinstance(message, str) or not message:
        _bad(_CHECK_TOOL, "issues", "a check_model issue has no message")
    return ModelIssue(
        severity=severity,
        code=_CODE_MAP.get(code, code),
        subject=Subject(kind=kind, id=name),
        message=message,
    )


def map_check_issues(rows: Any) -> list[ModelIssue]:
    """The `data.issues` of a `safe_check_model` reply as harness issues (spec 0017 4.7)."""
    if not isinstance(rows, list):
        _bad(_CHECK_TOOL, "issues", "the check_model reply carries no issue list")
    return [_map_issue(row) for row in rows]


def soil_issues(detail_rows: Any) -> list[ModelIssue]:
    """`AREA_WITHOUT_SOIL_SUPPORT` for every non-opening area whose spring is null (spec 0017 4.7).

    The server counts a blank or `none` spring as no support (PLAN 12); an opening is never a
    footing area, so it is never flagged.
    """
    if not isinstance(detail_rows, list):
        _bad(_DETAILS_TOOL, "items", "the area details are not a list")
    found: list[ModelIssue] = []
    for row in detail_rows:
        if not isinstance(row, dict):
            _bad(_DETAILS_TOOL, "items", "an area detail is not an object")
        name = row.get("name")
        if not isinstance(name, str) or not name:
            _bad(_DETAILS_TOOL, "items", "an area detail names no area")
        opening = row.get("is_opening")
        if not isinstance(opening, bool):
            _bad(_DETAILS_TOOL, "items", f"area {name!r} has no opening flag")
        spring = row.get("spring")
        if spring is not None and not isinstance(spring, str):
            _bad(_DETAILS_TOOL, "items", f"area {name!r} has a spring outside the documented shape")
        if not opening and not (spring is not None and spring.strip() != "" and spring.strip().lower() != "none"):
            found.append(
                ModelIssue(
                    severity=_WARNING,
                    code="AREA_WITHOUT_SOIL_SUPPORT",
                    subject=Subject(kind=SubjectKind.AREA, id=name),
                    message=f"area {name!r} has no soil support",
                )
            )
    return found


@dataclass(frozen=True)
class CheckResult:
    """One read-back and check run: the mapped issues and their summary."""

    summary: CheckModelSummary
    issues: tuple[ModelIssue, ...]


class SafeLoadChecker:
    """Assigned-load read-back, check_model mapping and soil-support integrity (spec 0017 AC17)."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        """`call` is one role call returning the raw tool result; `ids` mints incident ids."""
        self._call, self._ids = call, ids

    async def check(
        self,
        expected: JointLoads,
        *,
        before: Mapping[tuple[str, str], tuple[float | None, float | None]],
        tolerance_ratio: float | None,
        locked: bool,
    ) -> CheckResult:
        """Check `expected` against the host: read-back issues, model findings, then integrity.

        `before` holds the punch dimensions read before the write by `(joint, pattern)` (a missing
        key reads as null); `tolerance_ratio` is the frozen basis field
        `checks.readback_relative_tolerance_ratio`; `locked` is the model status the state read
        carries (an info `MODEL_LOCKED` when set).
        """
        by_key = index_assigned(await read_assigned_loads(self._call, self._ids))
        try:
            dims = await read_punch_dims(self._call, self._ids)
            dims_unavailable = False
        except ContractError:
            dims, dims_unavailable = {}, True
        by_key = merge_punch_dims(by_key, dims)
        issues: list[ModelIssue] = []
        for want in expected.loads:
            key = (want.joint, want.pattern)
            issues.extend(
                compare_rows(
                    want,
                    by_key.get(key),
                    before.get(key, (None, None)),
                    tolerance_ratio,
                    dims_unavailable=dims_unavailable,
                )
            )
        reply = await invoke_tool(self._call, self._ids, _CHECK_TOOL, {})
        issues.extend(map_check_issues(reply["data"].get("issues")))
        if locked:
            issues.append(
                ModelIssue(
                    severity=_INFO,
                    code="MODEL_LOCKED",
                    subject=Subject(kind=SubjectKind.MODEL, id="model"),
                    message="the model is locked",
                )
            )
        issues.extend(soil_issues(await read_area_details(self._call, self._ids)))
        tally = {severity: sum(1 for issue in issues if issue.severity is severity) for severity in Severity}
        return CheckResult(
            CheckModelSummary(
                errors=tally[_ERROR], warnings=tally[_WARNING], infos=tally[_INFO], clean=not tally[_ERROR]
            ),
            tuple(issues),
        )
