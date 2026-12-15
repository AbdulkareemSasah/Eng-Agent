"""Revit-MCP read-back and `check_model` wiring (plan 0019 T9; spec 0019 §4.8, AC19).

After a write the written items are read back with the §4.4 read-back tool of the write tool
(`revit_get_type_parameters`, `revit_get_element_parameters`, `revit_get_elements`,
`revit_list_family_types`) and compared with the requested state: a length within the design
basis field `checks.readback_relative_tolerance_ratio` (never a constant here; without it a
length read-back is `READBACK_UNAVAILABLE`), other numbers for equality, and a type assignment
by `type_id` per `unique_id`. A read-back that differs is `READBACK_MISMATCH` (error), one that
cannot be read is `READBACK_UNAVAILABLE`, and an element missing after `revit_set_element_type`
is `ELEMENT_MISSING` (error).

`revit_check_model` runs on the touched scope: its fixed §12 codes (the server's 20 codes at the
pin, `service/checks.py` `CHECK_CODES`/`SEVERITY`) map 1:1 into `issues.model_check/1` by the
server's severity, `HOST_WARNING` rows are grouped by message, and `MODEL_CHANGED_OUTSIDE`
passes through. `REVIT_WARNINGS_INCREASED` (warning) is added by the adapter when a warning
type is new or more frequent than in the pre-image. The summary is recomputed from the mapped
issues (`clean` means zero errors); a server summary that disagrees with its own issues is
`HOST_ERROR` (`UNEXPECTED_REPLY`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NoReturn, cast

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.issues import CheckModelSummary, ModelIssue, Severity
from eng_contract.units import UnitError, convert
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.servers import CallEffect

__all__ = [
    "READBACK_TOLERANCE_FIELD",
    "SERVER_CHECK_CODES",
    "SERVER_SEVERITY",
    "Expect",
    "ParamWant",
    "WriteTool",
    "check_model",
    "check_model_issues",
    "compare",
    "expect_write",
    "readback_issues",
    "warnings_increased",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
READBACK_TOLERANCE_FIELD = "checks.readback_relative_tolerance_ratio"

# The §4.4 read-back tool of each write tool (allowlist `readback` column).
READBACK_TOOL: dict[str, str] = {
    "revit_create_family_type": "revit_list_family_types",
    "revit_set_family_type_parameters": "revit_get_type_parameters",
    "revit_set_element_parameters": "revit_get_element_parameters",
    "revit_set_element_type": "revit_get_elements",
}
# The server's 20 §12 codes and severities at the pin (service/checks.py CHECK_CODES/SEVERITY).
SERVER_CHECK_CODES: tuple[str, ...] = (
    "ELEMENT_WITHOUT_TYPE",
    "COLUMN_NOT_ATTACHED_TO_LEVEL",
    "FRAMING_ZERO_LENGTH",
    "ELEMENT_DUPLICATE",
    "ELEMENT_ON_MISSING_LEVEL",
    "FRAMING_END_UNSUPPORTED",
    "MATERIAL_STRUCTURAL_ASSET_MISSING",
    "ANALYTICAL_NOT_ASSOCIATED",
    "ANALYTICAL_NODE_DISCONNECTED",
    "BOUNDARY_CONDITIONS_MISSING",
    "LOAD_WITHOUT_CASE",
    "LOAD_HOST_MISSING",
    "COMBINATION_MISSING_REFERENCE",
    "REBAR_HOST_INVALID",
    "REBAR_OUTSIDE_HOST",
    "REBAR_COVER_VIOLATION",
    "LEVEL_NAME_DUPLICATE",
    "GRID_NAME_DUPLICATE",
    "HOST_WARNING",
    "LINK_NOT_LOADED",
)
SERVER_SEVERITY: dict[str, str] = {
    "ELEMENT_WITHOUT_TYPE": "error",
    "COLUMN_NOT_ATTACHED_TO_LEVEL": "error",
    "FRAMING_ZERO_LENGTH": "error",
    "ELEMENT_DUPLICATE": "warning",
    "ELEMENT_ON_MISSING_LEVEL": "error",
    "FRAMING_END_UNSUPPORTED": "warning",
    "MATERIAL_STRUCTURAL_ASSET_MISSING": "warning",
    "ANALYTICAL_NOT_ASSOCIATED": "warning",
    "ANALYTICAL_NODE_DISCONNECTED": "warning",
    "BOUNDARY_CONDITIONS_MISSING": "error",
    "LOAD_WITHOUT_CASE": "error",
    "LOAD_HOST_MISSING": "error",
    "COMBINATION_MISSING_REFERENCE": "error",
    "REBAR_HOST_INVALID": "error",
    "REBAR_OUTSIDE_HOST": "warning",
    "REBAR_COVER_VIOLATION": "warning",
    "LEVEL_NAME_DUPLICATE": "warning",
    "GRID_NAME_DUPLICATE": "warning",
    "HOST_WARNING": "warning",
    "LINK_NOT_LOADED": "info",
}
_SEVERITY = {"error": Severity.ERROR, "warning": Severity.WARNING, "info": Severity.INFO}
_LENGTH_UNIT = "mm"


WriteTool = Literal[
    "revit_create_family_type",
    "revit_set_family_type_parameters",
    "revit_set_element_parameters",
    "revit_set_element_type",
]
"""The four §4.8 write tools `expect_write` builds expectations for, and no others."""


@dataclass(frozen=True)
class ParamWant:
    """One requested parameter value: its typed ref, the value, and the unit it was sent in."""

    ref: dict[str, str]
    value: Any
    unit: str | None


@dataclass(frozen=True)
class Expect:
    """One written item: its write tool, subject, host arguments and the requested state."""

    tool: WriteTool
    subject: Subject
    host_args: Mapping[str, Any]
    parameters: tuple[ParamWant, ...] = ()
    type_ref: Mapping[str, Any] | None = None
    unique_id: str | None = None
    family: str | None = None
    new_name: str | None = None


def _unexpected(message: str) -> NoReturn:
    raise ContractError(ErrorCode.HOST_ERROR, message, retryable=False, host_code="UNEXPECTED_REPLY", field="issues")


def _subject_id(ref: Mapping[str, Any] | None) -> str:
    if ref is None:
        return "model"
    if isinstance(ref.get("unique_id"), str):
        return str(ref["unique_id"])
    if isinstance(ref.get("element_id"), int):
        return str(ref["element_id"])
    if isinstance(ref.get("family"), str) and isinstance(ref.get("type"), str):
        return f"{ref['family']}: {ref['type']}"
    return "model"


def expect_write(tool: str, host_args: Mapping[str, Any]) -> list[Expect]:
    """The read-back expectations of one §4.8 write, from its wire arguments (AC19)."""
    if tool not in READBACK_TOOL:
        raise ContractError(ErrorCode.INVALID_ARGUMENT, f"no read-back tool for {tool}", field="tool", retryable=False)
    kind = cast(WriteTool, tool)
    items = host_args.get("items")
    if not isinstance(items, list) or not items:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT, f"{tool} arguments carry no items", field="items", retryable=False
        )
    expects: list[Expect] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        args = dict(item)
        if tool in ("revit_set_family_type_parameters", "revit_set_element_parameters"):
            wants = tuple(
                ParamWant(
                    ref=dict(entry["parameter"]),
                    value=entry.get("value"),
                    unit=entry.get("unit") if isinstance(entry.get("unit"), str) else None,
                )
                for entry in args.get("parameters") or ()
                if isinstance(entry, Mapping) and isinstance(entry.get("parameter"), Mapping)
            )
            if tool == "revit_set_family_type_parameters":
                ref = args.get("type") if isinstance(args.get("type"), Mapping) else None
                subject = Subject(kind=SubjectKind.SECTION, id=_subject_id(ref))
            else:
                ref = args.get("element") if isinstance(args.get("element"), Mapping) else None
                subject = Subject(kind=SubjectKind.FRAME, id=_subject_id(ref))
            expects.append(Expect(kind, subject, args, parameters=wants))
        elif tool == "revit_set_element_type":
            element = args.get("element") if isinstance(args.get("element"), Mapping) else None
            type_ref = args.get("type") if isinstance(args.get("type"), Mapping) else None
            unique_id = element.get("unique_id") if element is not None else None
            expects.append(
                Expect(
                    kind,
                    Subject(kind=SubjectKind.FRAME, id=_subject_id(element)),
                    args,
                    type_ref=type_ref,
                    unique_id=unique_id if isinstance(unique_id, str) else None,
                )
            )
        else:  # revit_create_family_type
            family_ref = args.get("family") if isinstance(args.get("family"), Mapping) else {}
            family = family_ref.get("name") if isinstance(family_ref, Mapping) else None
            name = args.get("name") if isinstance(args.get("name"), str) else None
            expects.append(
                Expect(
                    kind,
                    Subject(kind=SubjectKind.SECTION, id=name or "model"),
                    args,
                    family=family if isinstance(family, str) else None,
                    new_name=name,
                )
            )
    return expects


class _UnavailableError(Exception):
    """The read-back reply could not be read (its issue is READBACK_UNAVAILABLE)."""


async def _read_data(call: HostCall, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One read call's `data` object; a failure reply raises the mapped contract error."""
    raw = await call(tool, arguments, CallEffect.READ)
    parsed = parse_revit_mcp_reply(dict(raw))
    if parsed.raw_error is not None:
        error_data = parsed.raw_error
        code_value = error_data.get("code")
        detail = RevitMcpErrorMapper(SeededIdSource(b"revit-mcp-checks", FixedClock(1_700_000_000_000, 1))).map(
            ErrorReply(
                code=code_value if isinstance(code_value, str) else None,
                message=str(error_data.get("message") or f"{tool} failed"),
                data={str(key): value for key, value in error_data.items()},
            ),
            effect=CallEffect.READ,
            tool=tool,
            op_id="",
        )
        raise ContractError(detail.code, detail.message, retryable=detail.retryable)
    if parsed.data is None:
        raise _UnavailableError(f"the {tool} reply carries no data")
    return dict(parsed.data)


def _param_record_value(record: Mapping[str, Any], want: ParamWant) -> Any:
    """The read-back value of one parameter in the wanted unit, or `_UnavailableError` when unmappable."""
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int | float) or want.unit is None:
        return value
    reported = record.get("unit")
    if isinstance(reported, str) and reported and reported != "none" and reported != want.unit:
        try:
            return convert(float(value), reported, want.unit)
        except UnitError as error:
            raise _UnavailableError(str(error)) from error
    return float(value)


def _matches_param(record: Mapping[str, Any], ref: Mapping[str, str]) -> bool:
    kind, wanted = next(iter(ref.items()))
    if kind == "name":
        return record.get("name") == wanted or record.get("key") == wanted
    return wanted in {record.get("key"), record.get("guid"), record.get("builtin")}


def _is_length(want: ParamWant) -> bool:
    return want.unit == _LENGTH_UNIT and isinstance(want.value, int | float) and not isinstance(want.value, bool)


def compare(expect: Expect, got: Mapping[str, Any] | None, tolerance_ratio: float | None) -> ModelIssue | None:
    """The read-back issue of one item (`got` = observed parameter values), or `None` when it matches.

    `got` maps each wanted parameter ref (as `kind:value`) to its observed value for parameter
    writes. Type assignments and creations compare their own fields and never reach here with a
    parameter map; they are judged in `_observe`/`readback_issues` directly.
    """
    name = expect.subject.id
    if got is None:
        return ModelIssue(
            severity=Severity.ERROR,
            code="READBACK_MISMATCH",
            subject=expect.subject,
            message=f"{name} is absent on read-back",
        )
    for want in expect.parameters:
        key = next(iter(want.ref.items()))
        seen = got.get(f"{key[0]}:{key[1]}")
        if _is_length(want):
            if tolerance_ratio is None:
                return ModelIssue(
                    severity=Severity.ERROR,
                    code="READBACK_UNAVAILABLE",
                    subject=expect.subject,
                    message=f"no read-back tolerance ({READBACK_TOLERANCE_FIELD}) for the length of {name}",
                )
            if seen is None or not isinstance(seen, int | float) or isinstance(seen, bool):
                return ModelIssue(
                    severity=Severity.ERROR,
                    code="READBACK_MISMATCH",
                    subject=expect.subject,
                    message=f"{name} parameter {want.ref} reads {seen!r}, requested {want.value!r}",
                )
            if abs(float(seen) - float(want.value)) > tolerance_ratio * abs(float(want.value)):
                return ModelIssue(
                    severity=Severity.ERROR,
                    code="READBACK_MISMATCH",
                    subject=expect.subject,
                    message=f"{name} parameter {want.ref} reads {seen!r}, requested {want.value!r}",
                )
        elif seen != want.value:
            return ModelIssue(
                severity=Severity.ERROR,
                code="READBACK_MISMATCH",
                subject=expect.subject,
                message=f"{name} parameter {want.ref} reads {seen!r}, requested {want.value!r}",
            )
    return None


def _issue(code: str, subject: Subject, message: str, severity: Severity = Severity.ERROR) -> ModelIssue:
    return ModelIssue(severity=severity, code=code, subject=subject, message=message)


async def _observe_params(call: HostCall, expect: Expect) -> dict[str, Any]:
    """Observed values of one parameter write, keyed by wanted ref; absent parameters stay absent."""
    if expect.tool == "revit_set_family_type_parameters":
        data = await _read_data(call, "revit_get_type_parameters", {"type": dict(expect.host_args["type"])})
    else:
        data = await _read_data(call, "revit_get_element_parameters", {"element": dict(expect.host_args["element"])})
    records = [row for row in data.get("parameters") or () if isinstance(row, Mapping)]
    got: dict[str, Any] = {}
    for want in expect.parameters:
        record = next((row for row in records if _matches_param(row, want.ref)), None)
        if record is None:
            continue
        kind, wanted = next(iter(want.ref.items()))
        got[f"{kind}:{wanted}"] = _param_record_value(record, want)
    return got


def _type_matches(detail: Mapping[str, Any], type_ref: Mapping[str, Any] | None) -> bool:
    """True when one element detail carries the requested type (by unique_id, else family+name)."""
    if type_ref is None:
        return False
    raw_type = detail.get("type")
    detail_type: Mapping[str, Any] = raw_type if isinstance(raw_type, Mapping) else {}
    if isinstance(type_ref.get("unique_id"), str):
        return bool(
            detail.get("type_unique_id") == type_ref["unique_id"]
            or detail_type.get("unique_id") == type_ref["unique_id"]
        )
    return bool(detail_type.get("family") == type_ref.get("family") and detail_type.get("name") == type_ref.get("type"))


async def readback_issues(
    call: HostCall, expects: Sequence[Expect], *, tolerance_ratio: float | None
) -> list[ModelIssue]:
    """Read back every written item with its §4.4 tool and judge it (AC19)."""
    issues: list[ModelIssue] = []
    for expect in expects:
        try:
            match expect.tool:
                case "revit_set_family_type_parameters" | "revit_set_element_parameters":
                    got = await _observe_params(call, expect)
                    found = compare(expect, got, tolerance_ratio)
                    if found is not None:
                        issues.append(found)
                case "revit_set_element_type":
                    try:
                        data = await _read_data(
                            call, "revit_get_elements", {"elements": [dict(expect.host_args["element"])]}
                        )
                    except ContractError as error:
                        if error.detail.code is ErrorCode.NOT_FOUND:
                            issues.append(
                                _issue(
                                    "ELEMENT_MISSING",
                                    expect.subject,
                                    f"element {expect.subject.id} is absent by unique_id after the type assignment",
                                )
                            )
                            continue
                        raise
                    rows = [row for row in data.get("items") or () if isinstance(row, Mapping)]
                    row = rows[0] if rows else None
                    if row is None or (expect.unique_id is not None and row.get("unique_id") != expect.unique_id):
                        issues.append(
                            _issue(
                                "ELEMENT_MISSING",
                                expect.subject,
                                f"element {expect.subject.id} is absent by unique_id after the type assignment",
                            )
                        )
                    elif not _type_matches(row, expect.type_ref):
                        issues.append(
                            _issue(
                                "READBACK_MISMATCH",
                                expect.subject,
                                f"{expect.subject.id} reads type {row.get('type_unique_id')!r}, "
                                f"requested {dict(expect.type_ref or {})}",
                            )
                        )
                case "revit_create_family_type":
                    created: Mapping[str, Any] | None = None
                    offset = 0
                    while True:
                        data = await _read_data(call, "revit_list_family_types", {"offset": offset, "limit": 5000})
                        rows = [row for row in data.get("items") or () if isinstance(row, Mapping)]
                        created = next(
                            (
                                row
                                for row in rows
                                if row.get("name") == expect.new_name
                                and (expect.family is None or row.get("family") == expect.family)
                            ),
                            None,
                        )
                        total = data.get("total")
                        offset += len(rows)
                        if created is not None or not rows or (isinstance(total, int) and offset >= total):
                            break
                    if created is None:
                        issues.append(
                            _issue(
                                "READBACK_MISMATCH",
                                expect.subject,
                                f"type {expect.new_name!r} is absent on read-back",
                            )
                        )
        except _UnavailableError:
            issues.append(
                _issue(
                    "READBACK_UNAVAILABLE",
                    expect.subject,
                    f"the read-back of {expect.subject.id} could not be read",
                )
            )
        except ContractError:
            issues.append(
                _issue(
                    "READBACK_UNAVAILABLE",
                    expect.subject,
                    f"the read-back of {expect.subject.id} could not be read",
                )
            )
    return issues


def _warning_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        name = str(row.get("code") or row.get("type") or row.get("name") or "unknown")
        count = row.get("count")
        counts[name] = counts.get(name, 0) + (
            int(count) if isinstance(count, int) and not isinstance(count, bool) else 1
        )
    return counts


def warnings_increased(
    pre_image: Sequence[Mapping[str, Any]], current: Sequence[Mapping[str, Any]]
) -> list[ModelIssue]:
    """`REVIT_WARNINGS_INCREASED` for every warning type new or more frequent than the pre-image."""
    pre = _warning_counts(pre_image)
    found: list[ModelIssue] = []
    for name, count in sorted(_warning_counts(current).items()):
        if count > pre.get(name, 0):
            found.append(
                _issue(
                    "REVIT_WARNINGS_INCREASED",
                    Subject(kind=SubjectKind.MODEL, id="model"),
                    f"warning {name} increased from {pre.get(name, 0)} to {count}",
                    Severity.WARNING,
                )
            )
    return found


def _summary(issues: Sequence[ModelIssue]) -> CheckModelSummary:
    tally = Counter(issue.severity for issue in issues)
    return CheckModelSummary(
        errors=tally[Severity.ERROR],
        warnings=tally[Severity.WARNING],
        infos=tally[Severity.INFO],
        clean=tally[Severity.ERROR] == 0,
    )


def _check_issue(row: Mapping[str, Any]) -> ModelIssue:
    """One server check row mapped 1:1 by the server's severity (subject: first element, else model)."""
    code = row.get("code")
    severity_value = row.get("severity")
    severity = _SEVERITY.get(severity_value) if isinstance(severity_value, str) else None
    message = row.get("message")
    if not isinstance(code, str) or not code or severity is None or not isinstance(message, str) or not message:
        _unexpected(f"a check_model issue cannot be mapped: {dict(row)!r}"[:200])
    elements = [item for item in row.get("elements") or () if isinstance(item, str) and item]
    if elements:
        subject = Subject(kind=SubjectKind.FRAME, id=elements[0])
        text = message
        if len(elements) > 1:
            text = f"{message} (elements: {', '.join(elements)})"
    else:
        subject = Subject(kind=SubjectKind.MODEL, id="model")
        text = message
    return ModelIssue(severity=severity, code=code, subject=subject, message=text)


def check_model_issues(result: Mapping[str, Any]) -> tuple[CheckModelSummary, list[ModelIssue]]:
    """Map one `revit_check_model` tool result to its harness summary and issues (AC19).

    Codes pass through 1:1 with the server's severity — the pin's 20 codes, plus
    `MODEL_CHANGED_OUTSIDE` should the server ever carry it. `HOST_WARNING` rows are grouped by
    message (their elements merged). The server summary counts are checked against the raw rows
    before grouping.
    """
    parsed = parse_revit_mcp_reply(dict(result))
    if parsed.raw_error is not None or parsed.data is None:
        _unexpected("the check_model reply carries no usable issues")
    data = parsed.data
    raw_rows = data.get("issues")
    summary = parsed.summary or {}
    total = data.get("total")
    if not isinstance(raw_rows, list) or not isinstance(summary, Mapping):
        _unexpected("the check_model reply issues and summary are not a list and an object")
    rows: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, Mapping):
            _unexpected(f"a check_model issue is not an object: {row!r}"[:200])
        rows.append(dict(row))
    raw_issues = [_check_issue(row) for row in rows]
    raw_tally = Counter(issue.severity for issue in raw_issues)
    expected_errors, expected_warnings = summary.get("errors"), summary.get("warnings")
    if (
        not isinstance(expected_errors, int)
        or not isinstance(expected_warnings, int)
        or (raw_tally[Severity.ERROR], raw_tally[Severity.WARNING]) != (expected_errors, expected_warnings)
        or (isinstance(total, int) and total != len(rows))
        or (isinstance(summary.get("issue_count"), int) and summary["issue_count"] != len(rows))
    ):
        _unexpected(
            f"the check_model summary counts {(expected_errors, expected_warnings)} "
            f"disagree with its {(raw_tally[Severity.ERROR], raw_tally[Severity.WARNING])} issues"
        )
    issues: list[ModelIssue] = []
    host_groups: dict[str, ModelIssue] = {}
    for row, issue in zip(rows, raw_issues, strict=True):
        if issue.code != "HOST_WARNING":
            issues.append(issue)
            continue
        message = str(row.get("message") or issue.message)
        raw_elements = row.get("elements")
        elements = (
            [item for item in raw_elements if isinstance(item, str) and item] if isinstance(raw_elements, list) else []
        )
        existing = host_groups.get(message)
        if existing is None:
            host_groups[message] = issue
            issues.append(issue)
        elif elements:
            prior_elements = _host_elements(existing)
            if not prior_elements and existing.subject.kind is SubjectKind.FRAME:
                prior_elements = [existing.subject.id]
            merged = f"{message} (elements: {', '.join(dict.fromkeys([*prior_elements, *elements]))})"
            replacement = ModelIssue(
                severity=existing.severity, code=existing.code, subject=existing.subject, message=merged
            )
            host_groups[message] = replacement
            issues[issues.index(existing)] = replacement
    return _summary(issues), issues


def _host_elements(issue: ModelIssue) -> list[str]:
    """The element ids a grouped HOST_WARNING message already lists (empty when it lists none)."""
    marker = "(elements: "
    start = issue.message.find(marker)
    if start < 0 or not issue.message.endswith(")"):
        return []
    return [item.strip() for item in issue.message[start + len(marker) : -1].split(",") if item.strip()]


async def check_model(
    call: HostCall,
    expects: Sequence[Expect],
    *,
    tolerance_ratio: float | None,
    pre_image_warnings: Sequence[Mapping[str, Any]] = (),
    model_changed_outside: bool = False,
) -> tuple[CheckModelSummary, list[ModelIssue]]:
    """A write's read-back plus `revit_check_model` and the warning increase (AC19).

    `tolerance_ratio` is the frozen basis value of `checks.readback_relative_tolerance_ratio`;
    `pre_image_warnings` are the pre-write `revit_get_model_warnings` rows.
    """
    issues = await readback_issues(call, expects, tolerance_ratio=tolerance_ratio)
    raw = await call("revit_check_model", {}, CallEffect.READ)
    _, server_issues = check_model_issues(raw)
    issues.extend(server_issues)
    warnings_data = await _read_data(call, "revit_get_model_warnings", {})
    current = [row for row in warnings_data.get("warnings") or () if isinstance(row, Mapping)]
    issues.extend(warnings_increased(pre_image_warnings, current))
    if model_changed_outside:
        issues.append(
            _issue(
                "MODEL_CHANGED_OUTSIDE",
                Subject(kind=SubjectKind.MODEL, id="model"),
                "the model revision moved with no adapter write since the last read (MODEL_CHANGED_OUTSIDE)",
                Severity.WARNING,
            )
        )
    return _summary(issues), issues
