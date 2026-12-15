"""IDEA StatiCa host-verdict mapping (plan 0020 T5; spec 0020 AC10, section 4.5).

Purpose: map the server's check items (`idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/results.py`,
`CheckVerdictItem`) to contract `Verdict` values with `source: host` and assemble one `verdicts.set/1`.
This module is engineering content: it stays draft and the owner reviews it. The rules are the spec 0014
rules unchanged, reparsed from the new shape: the adapter never recomputes a host status and never changes
a host `FAIL` to `PASS`. Units: `ratio` is the host utilization ratio beside the governing percent in the
reply summary (percent is presentation; the verdict uses `ratio` only); `ratio_limit` is the contract
default 1.0. Errors: `ContractError` `PRECONDITION_FAILED` (`analysis_current`) when no connection is
calculated or no check item is present; `ValueError` when a non-host item is offered to a host-only set
(AC10). Kernel messages are carried verbatim by `kernel_messages` (never cut, never paraphrased).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.kinds.verdicts import VerdictSet
from eng_contract.verdicts import Subject, SubjectKind, Verdict, VerdictSource, VerdictStatus
from pydantic import BaseModel

from eng_harness.adapters.idea_statica_mcp._replies import StaticaCheckResults, cut_text

__all__ = [
    "HOST_ASSUMPTION",
    "ZERO_UTILIZATION_ASSUMPTION",
    "build_verdict_set",
    "kernel_messages",
    "map_check",
    "require_host_only",
    "slug",
]

HOST_ASSUMPTION = "host-native check of IDEA StatiCa; not merged with code-pack verdicts"
"""Always present on every IDEA host verdict (spec 0014 section 4.5, kept)."""

ZERO_UTILIZATION_ASSUMPTION = "utilization is exactly zero; the value may be missing in the host reply"
"""AC10 / spec 0014 section 4.5: ratio 0 with host PASS cannot be told from a host-filled missing value."""

_REST_CODE_ASSUMPTION = "design code declared in the design basis, not read from the host"
_REST_LOADS_ASSUMPTION = "loads as stored in the opened file"
_RATIO_LIMIT = 1.0
_SLUG_BAD = re.compile(r"[^a-z0-9_.-]+")


def slug(name: str) -> str:
    """Lower-case check name with characters outside `[a-z0-9_.-]` replaced by `_`; `check` when empty."""
    cleaned = _SLUG_BAD.sub("_", name.strip().lower())
    return cleaned or "check"


def _assumptions(*, route: str, extras: Sequence[str] = ()) -> list[str]:
    items = [HOST_ASSUMPTION, *extras]
    if route == "rest":
        items.extend((_REST_CODE_ASSUMPTION, _REST_LOADS_ASSUMPTION))
    return [cut_text(item) for item in items]


def _subject_of(check: Mapping[str, Any]) -> Mapping[str, Any]:
    subject = check.get("subject")
    return subject if isinstance(subject, Mapping) else {}


def _finite_ratio(raw: object) -> tuple[float | None, bool]:
    """`(ratio, usable)`: a missing ratio is `(None, True)`; a non-numeric or non-finite one is unusable."""
    if raw is None:
        return None, True
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None, False
    value = float(raw)
    return (value, True) if math.isfinite(value) else (None, False)


def map_check(
    check: Mapping[str, Any],
    *,
    design_code: str,
    route: str,
    connection_name: str | None = None,
) -> Verdict:
    """Map one server check item to a host `Verdict` (spec 0020 AC10, section 4.5; spec 0014 rules kept).

    The host `status` becomes `PASS`/`FAIL` only when consistent with `ratio <= ratio_limit` (1.0);
    disagreements, a negative or missing ratio on a pass/fail, an unknown host status, or a zero ratio
    with host `PASS` go to `NEEDS_ENGINEER`; a non-finite or non-numeric ratio is `ERROR`. The adapter
    never upgrades a host fail to pass. Raises `ValueError` when the item's `source` is not `host`.
    """
    source = check.get("source", "host")
    if source != "host":
        raise ValueError("a verdicts.set of IDEA host checks may not contain a non-host verdict")
    subject = _subject_of(check)
    component = str(subject.get("component") or "") if subject else ""
    name = str(check.get("name") or component or "")
    host_status = str(check.get("status") or "").strip().upper()
    raw_case = subject.get("case") if subject else None
    case_str = None if raw_case is None else str(raw_case)[:200] or None
    subject_id = (
        (str(subject.get("name")) if subject.get("name") else None)
        or (str(subject.get("id")) if subject.get("id") else None)
        or connection_name
        or "connection"
    )
    code = design_code or str(check.get("code") or "")
    extras: list[str] = []

    ratio, usable = _finite_ratio(check.get("ratio"))
    if not usable:
        status = VerdictStatus.ERROR
        ratio = None
    elif host_status == "NOT_APPLICABLE":
        status = VerdictStatus.NOT_APPLICABLE
        ratio = ratio if ratio is not None and ratio >= 0 else None
    elif host_status == "ERROR":
        status = VerdictStatus.ERROR
        ratio = ratio if ratio is not None and ratio >= 0 else None
    elif ratio is None or ratio < 0:
        status = VerdictStatus.NEEDS_ENGINEER
        ratio = None
    elif host_status == "PASS":
        if ratio == 0.0:
            status = VerdictStatus.NEEDS_ENGINEER
            extras.append(ZERO_UTILIZATION_ASSUMPTION)
        elif ratio <= _RATIO_LIMIT:
            status = VerdictStatus.PASS
        else:
            status = VerdictStatus.NEEDS_ENGINEER
    elif host_status == "FAIL":
        # Host says fail: keep FAIL only when ratio > limit; never upgrade to PASS (AC10).
        status = VerdictStatus.FAIL if ratio > _RATIO_LIMIT else VerdictStatus.NEEDS_ENGINEER
    else:
        status = VerdictStatus.NEEDS_ENGINEER

    return Verdict(
        source=VerdictSource.HOST,
        check_id=f"idea:{slug(name)}",
        code=code,
        clause=None,
        subject=Subject(kind=SubjectKind.JOINT, id=subject_id[:200], station_mm=None, case=case_str),
        demand=None,
        capacity=None,
        ratio=ratio,
        ratio_limit=_RATIO_LIMIT,
        status=status,
        governing=False,
        trace_ref=None,
        assumptions=_assumptions(route=route, extras=extras),
    )


def require_host_only(verdicts: Sequence[Verdict]) -> None:
    """Raise `ValueError` when any verdict is not `source: host` (construction error, AC10)."""
    for verdict in verdicts:
        if verdict.source is not VerdictSource.HOST:
            raise ValueError("a verdicts.set of IDEA host checks may not contain a code_pack verdict")


def kernel_messages(data: Mapping[str, Any] | StaticaCheckResults) -> list[dict[str, Any]]:
    """The kernel messages of a check-results payload, verbatim (connection, code, severity, message)."""
    payload = data.model_dump() if isinstance(data, BaseModel) else dict(data)
    messages = payload.get("kernel_messages") or ()
    return [dict(entry) for entry in messages if isinstance(entry, Mapping)]


def _connection_agrees(
    connection: Mapping[str, Any],
    check_verdicts: Sequence[Verdict],
    items: Sequence[Mapping[str, Any]],
) -> bool:
    """True when `passed` agrees with the connection's items (AC10, spec 0014 rule kept).

    When `passed` is true, disagree on any of its items whose host status is `FAIL` or `ERROR`, or on a
    mapped `FAIL` or `ERROR` verdict. A host-pass / high-ratio `NEEDS_ENGINEER` alone is not a disagreement.
    """
    if not bool(connection.get("passed", False)):
        return True
    identifier = str(connection.get("identifier") or "")
    name = str(connection.get("name") or "")
    for item in items:
        subject = _subject_of(item)
        if (identifier and str(subject.get("id") or "") == identifier) or (
            name and str(subject.get("name") or "") == name
        ):
            belongs = True
        else:
            belongs = not identifier and not name
        if belongs and str(item.get("status") or "").strip().upper() in ("FAIL", "ERROR"):
            return False
    return not any(v.status in (VerdictStatus.FAIL, VerdictStatus.ERROR) for v in check_verdicts)


def _mark_governing(verdicts: list[Verdict]) -> list[Verdict]:
    """Set `governing` on the largest-ratio non-`NOT_APPLICABLE` verdicts per connection (ties all)."""
    by_subject: dict[str, list[int]] = {}
    for index, verdict in enumerate(verdicts):
        if verdict.status is VerdictStatus.NOT_APPLICABLE:
            continue
        if verdict.check_id == "idea:connection":
            continue
        by_subject.setdefault(verdict.subject.id, []).append(index)
    out = list(verdicts)
    for indexes in by_subject.values():
        ratios = [out[i].ratio for i in indexes]
        finite = [r for r in ratios if r is not None]
        if not finite:
            continue
        best = max(finite)
        for i in indexes:
            if out[i].ratio == best:
                out[i] = out[i].model_copy(update={"governing": True})
    return out


def build_verdict_set(
    data: Mapping[str, Any] | StaticaCheckResults,
    *,
    design_code: str,
    route: str,
    load_map_confirmed: bool,
) -> VerdictSet:
    """Build one host-only `verdicts.set/1` from an `idea_get_check_results` payload (AC10).

    Raises:
        ContractError: `PRECONDITION_FAILED` (`analysis_current`) when no connection is calculated or
            the payload carries no check item.
        ValueError: when an item is not a host item.
    """
    payload = data.model_dump() if isinstance(data, BaseModel) else dict(data)
    items = [entry for entry in (payload.get("items") or ()) if isinstance(entry, Mapping)]
    connections = [entry for entry in (payload.get("connections") or ()) if isinstance(entry, Mapping)]
    calculated = [c for c in connections if bool(c.get("calculated"))]
    if not items or (connections and not calculated):
        raise ContractError(
            ErrorCode.PRECONDITION_FAILED,
            "no calculated connection in the host reply",
            precondition=Precondition.analysis_current,
        )

    verdicts = [map_check(item, design_code=design_code, route=route) for item in items]
    for connection in calculated:
        name = str(connection.get("name") or connection.get("identifier") or "connection")
        identifier = str(connection.get("identifier") or "")
        own = [
            verdict
            for verdict, item in zip(verdicts, items, strict=True)
            if identifier
            and isinstance(item.get("subject"), Mapping)
            and str(item["subject"].get("id") or "") == identifier
        ]
        if not _connection_agrees(connection, own, items):
            verdicts.append(
                Verdict(
                    source=VerdictSource.HOST,
                    check_id="idea:connection",
                    code=design_code or str(items[0].get("code") or ""),
                    clause=None,
                    subject=Subject(kind=SubjectKind.JOINT, id=name[:200], station_mm=None, case=None),
                    demand=None,
                    capacity=None,
                    ratio=None,
                    ratio_limit=_RATIO_LIMIT,
                    status=VerdictStatus.NEEDS_ENGINEER,
                    governing=False,
                    trace_ref=None,
                    assumptions=_assumptions(
                        route=route,
                        extras=["connection passed disagrees with its checks"],
                    ),
                )
            )

    require_host_only(verdicts)
    verdicts = _mark_governing(verdicts)
    tally = Counter(v.status for v in verdicts)
    counts = {status: tally[status] for status in VerdictStatus}
    draft = (not load_map_confirmed) or route == "rest"
    return VerdictSet(verdicts=verdicts, traces=[], counts=counts, draft=draft)
