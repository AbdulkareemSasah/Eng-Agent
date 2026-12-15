"""IDEA StatiCa reconciliation by reading (plan 0020 T8b; spec 0020 AC11, AC15, sections 4.8, 4.10).

Purpose: decide the outcome of a write that ended `TIMEOUT_UNKNOWN_OUTCOME` (`idea_set_load_effects`,
`idea_apply_joint_loads`) by calling `idea_reconcile_operation` with its `op_id` as evidence and deciding
from the harness read-back, which is authoritative: for load effects `idea_list_load_effects` must contain
the sent effects (name, connection and segment values in canonical kN/kN·m within the caller-supplied
tolerance ratio -- never a constant invented here). Outcomes are `applied`, `partial`, `not_applied` or
`unknown`; `unknown` never re-sends the write and leaves the host wedged (`HostHealth`) until a later
reconciliation decides it. A lost calculation has no server `op_id` (B-783): it stays `unknown` without a
re-run and is decided by a status read (`reconcile_calculation`).

Functions take the small `StaticaCaller` protocol of `_calculate` (server name, role, tool, arguments ->
raw result) so the tool port (T9) can wire them; `IdeaStaticaReconciler` adapts the same rules to the
shared `Reconciler` protocol. The fake answers exactly one host call after a timeout fault with
`HOST_WEDGED` and then clears (the pinned server wedges until the stuck call returns), so each probe/read
is retried exactly once on `HOST_WEDGED`; a second refusal leaves the outcome `unknown`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from eng_contract.errors import ContractError, ErrorCode
from pydantic import JsonValue

from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters._toolport import Decision, HostRead, LostWrite
from eng_harness.adapters.idea_statica_mcp._calculate import (
    CheckResultsResult,
    StaticaCaller,
    call_tool_data,
    get_check_results,
    get_status,
)
from eng_harness.adapters.idea_statica_mcp._errors import (
    IdeaStaticaErrorMapper,
    clear_wedged_after_status_read,
)
from eng_harness.adapters.idea_statica_mcp._replies import StaticaStatus, parse_loads
from eng_harness.servers import CallEffect

__all__ = [
    "LOAD_EFFECTS_TOOL",
    "RECONCILE_TOOL",
    "CalculationReconciliation",
    "IdeaStaticaReconciler",
    "Outcome",
    "WriteReconciliation",
    "reconcile_calculation",
    "reconcile_write",
]

LOAD_EFFECTS_TOOL = "idea_set_load_effects"
RECONCILE_TOOL = "idea_reconcile_operation"
Outcome = Literal["applied", "partial", "not_applied", "unknown"]
ProbeVerdict = Literal["applied", "partial", "not_applied"]
_PROBE_VERDICTS: tuple[ProbeVerdict, ...] = ("applied", "partial", "not_applied")
CallData = Callable[[str, dict[str, Any], CallEffect], Awaitable[dict[str, Any]]]
# Sent segment fields (server input item) mapped to read-back segment fields (canonical kN / kN·m).
_SENT_FIELDS = ("n_kN", "qy_kN", "qz_kN", "mx_kNm", "my_kNm", "mz_kNm")
_READ_FIELDS = ("nx_kN", "vy_kN", "vz_kN", "mx_kNm", "my_kNm", "mz_kNm")


@dataclass(frozen=True)
class WriteReconciliation:
    """The decided outcome of one lost write, its evidence and the items still missing after a `partial`."""

    outcome: Outcome
    evidence: dict[str, JsonValue]
    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class CalculationReconciliation:
    """The decided outcome of one lost calculation: `completed` (with verdicts) or still `unknown`."""

    outcome: Literal["completed", "unknown"]
    evidence: dict[str, JsonValue]
    status: StaticaStatus | None = None
    results: CheckResultsResult | None = None


def _caller_call_data(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    op_id: str,
    health: HostHealth | None,
    host_key: str,
) -> CallData:
    """A `call_data(tool, arguments, effect)` closure over the `StaticaCaller` protocol."""

    async def call_data(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        return await call_tool_data(
            caller,
            server=server,
            role=role,
            tool=tool,
            arguments=arguments,
            effect=effect,
            mapper=mapper,
            op_id=op_id,
            health=health,
            host_key=host_key,
        )

    return call_data


async def _call_with_wedge_retry(call_data: CallData, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One read, retried exactly once when the host answers `HOST_WEDGED` (see module docstring)."""
    try:
        return await call_data(tool, arguments, CallEffect.READ)
    except ContractError as error:
        if error.detail.code is not ErrorCode.HOST_WEDGED:
            raise
        return await call_data(tool, arguments, CallEffect.READ)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


@dataclass(frozen=True)
class _SentEffect:
    """One sent load effect reduced to the fields the read-back comparison uses."""

    name: str
    connection_id: str | None
    member_id: int | None
    position: int | None
    values: tuple[float, ...] | None  # the six canonical segment values, or None when unreadable


def _sent_effect(item: Mapping[str, Any]) -> _SentEffect:
    name = item.get("load_effect_name") or item.get("name") or ""
    segments = item.get("segments")
    first = segments[0] if isinstance(segments, Sequence) and segments else None
    segment: Mapping[str, Any] = first if isinstance(first, Mapping) else item
    raw_values: list[float] = []
    for sent_key, read_key in zip(_SENT_FIELDS, _READ_FIELDS, strict=True):
        value = _number(segment.get(sent_key))
        if value is None:
            value = _number(segment.get(read_key))
        if value is None:
            break
        raw_values.append(value)
    member = segment.get("member_id", item.get("member_id"))
    position = segment.get("position", item.get("position"))
    return _SentEffect(
        name=str(name),
        connection_id=str(item["connection_id"]) if item.get("connection_id") else None,
        member_id=member if isinstance(member, int) and not isinstance(member, bool) else None,
        position=position if isinstance(position, int) and not isinstance(position, bool) else None,
        values=tuple(raw_values) if len(raw_values) == 6 else None,
    )


def _within(sent: float, got: float, tolerance_ratio: float) -> bool:
    """True when `got` is within `tolerance_ratio` of `sent` (relative, with an absolute 1.0 floor)."""
    return abs(got - sent) <= tolerance_ratio * max(1.0, abs(sent), abs(got))


def _probe_verdict(value: object) -> ProbeVerdict | None:
    """The probe verdict of `value` narrowed to its closed vocabulary, else `None`."""
    if value == "applied":
        return "applied"
    if value == "partial":
        return "partial"
    if value == "not_applied":
        return "not_applied"
    return None


def _segment_values(segment: Mapping[str, Any]) -> tuple[float, ...] | None:
    """The six read-back segment values of `segment`, or `None` when any is unreadable."""
    values: list[float] = []
    for key in _READ_FIELDS:
        value = _number(segment.get(key))
        if value is None:
            return None
        values.append(value)
    return tuple(values)


def _matches(sent: _SentEffect, page_items: Sequence[Mapping[str, Any]], tolerance_ratio: float) -> bool:
    """True when a read-back item carries `sent`'s name, connection and segment values within tolerance."""
    for item in page_items:
        if str(item.get("name") or "") != sent.name:
            continue
        if sent.connection_id is not None and str(item.get("connection_id") or "") != sent.connection_id:
            continue
        segments = item.get("segments")
        if not isinstance(segments, Sequence) or not segments:
            continue
        if sent.values is None:
            return True  # the sent item carried no readable values; name and connection agree
        for segment in segments:
            if not isinstance(segment, Mapping):
                continue
            if sent.member_id is not None and segment.get("member_id") != sent.member_id:
                continue
            if sent.position is not None and segment.get("position") != sent.position:
                continue
            read_values = _segment_values(segment)
            if read_values is not None and all(
                _within(want, got, tolerance_ratio) for want, got in zip(sent.values, read_values, strict=True)
            ):
                return True
    return False


async def _probe(call_data: CallData, op_id: str) -> tuple[dict[str, Any] | None, str | None, bool]:
    """`(probe data, None, False)`, else `(None, reason, not_found)` for `idea_reconcile_operation`."""
    try:
        data = await _call_with_wedge_retry(call_data, RECONCILE_TOOL, {"op_id": op_id})
    except ContractError as error:
        if error.detail.code is ErrorCode.NOT_FOUND:
            return None, f"no oplog entry for op_id {op_id!r}", True
        return None, f"probe failed: {error.detail.code.value}", False
    if _probe_verdict(data.get("verdict")) is None or data.get("op_id") != op_id:
        return None, "probe reply is not a usable reconcile verdict", False
    return data, None, False


async def _decide_write(
    call_data: CallData,
    *,
    tool: str,
    op_id: str,
    sent_effects: Sequence[Mapping[str, Any]] | None,
    tolerance_ratio: float | None,
) -> WriteReconciliation:
    """The shared decision: probe as evidence, harness read-back authoritative for load effects."""
    evidence: dict[str, JsonValue] = {"tool": tool, "op_id": op_id}
    probe, probe_reason, probe_not_found = await _probe(call_data, op_id)
    if probe is not None:
        evidence["probe"] = probe
    elif probe_reason is not None:
        evidence["probe_error"] = probe_reason

    if tool != LOAD_EFFECTS_TOOL:
        if probe is None and probe_not_found:
            # No oplog entry was ever recorded for this op_id: nothing was applied under it.
            evidence["reason"] = probe_reason
            return WriteReconciliation(outcome="not_applied", evidence=evidence)
        if probe is None:
            evidence["reason"] = probe_reason or "no probe verdict"
            return WriteReconciliation(outcome="unknown", evidence=evidence)
        verdict = _probe_verdict(probe.get("verdict"))
        if verdict is None:
            evidence["reason"] = "probe reply is not a usable reconcile verdict"
            return WriteReconciliation(outcome="unknown", evidence=evidence)
        missing = tuple(str(item) for item in (probe.get("missing_ids") or ()))
        return WriteReconciliation(outcome=verdict, evidence=evidence, missing=missing)

    if tolerance_ratio is None:
        evidence["reason"] = "no caller tolerance for the load-effect read-back comparison"
        return WriteReconciliation(outcome="unknown", evidence=evidence)
    sent = [_sent_effect(item) for item in (sent_effects or ())]
    if not sent or any(not effect.name or effect.values is None for effect in sent):
        evidence["reason"] = "no readable sent load effects to compare against the read-back"
        return WriteReconciliation(outcome="unknown", evidence=evidence)
    try:
        page_data = await _call_with_wedge_retry(call_data, "idea_list_load_effects", {})
        page = parse_loads(page_data)
    except ContractError as error:
        evidence["reason"] = f"read-back failed: {error.detail.code.value}"
        return WriteReconciliation(outcome="unknown", evidence=evidence)
    items = [item.model_dump(by_alias=True) for item in page.items]
    found = [effect.name for effect in sent if _matches(effect, items, tolerance_ratio)]
    missing = tuple(effect.name for effect in sent if effect.name not in found)
    evidence["read_back"] = {
        "found": cast("list[JsonValue]", found),
        "missing": cast("list[JsonValue]", list(missing)),
        "total": page.total,
    }
    if not missing:
        return WriteReconciliation(outcome="applied", evidence=evidence)
    if not found:
        return WriteReconciliation(outcome="not_applied", evidence=evidence, missing=missing)
    return WriteReconciliation(outcome="partial", evidence=evidence, missing=missing)


def _settle(health: HostHealth | None, host_key: str, op_id: str, outcome: Outcome) -> None:
    """Free the wedged host once decided; while `unknown` it stays wedged for `op_id`."""
    if health is None:
        return
    if outcome == "unknown":
        health.mark_wedged(host_key, op_id, bump_epoch=False)
    else:
        health.reconciled(op_id)


async def reconcile_write(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    tool: str,
    op_id: str,
    sent_effects: Sequence[Mapping[str, Any]] | None = None,
    tolerance_ratio: float,
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> WriteReconciliation:
    """Decide a lost write (`TIMEOUT_UNKNOWN_OUTCOME`) by probe plus harness read-back; never re-sends it.

    `tolerance_ratio` is the caller's basis tolerance for the load-effect read-back comparison (relative,
    with an absolute 1.0 floor in canonical units); it is required and never defaulted here. For tools
    other than `idea_set_load_effects` the probe verdict decides (`sent_effects` is unused).
    """
    if tolerance_ratio < 0:
        raise ValueError("tolerance_ratio must not be negative")
    call_data = _caller_call_data(
        caller, server=server, role=role, mapper=mapper, op_id=op_id, health=health, host_key=host_key
    )
    if health is not None:
        health.mark_wedged(host_key, op_id, bump_epoch=False)
    decision = await _decide_write(
        call_data, tool=tool, op_id=op_id, sent_effects=sent_effects, tolerance_ratio=tolerance_ratio
    )
    _settle(health, host_key, op_id, decision.outcome)
    return decision


async def reconcile_calculation(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    design_code: str,
    route: str,
    load_map_confirmed: bool,
    op_id: str = "",
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> CalculationReconciliation:
    """Decide a lost calculation by one status read (B-783): current means completed, else `unknown`.

    `completed` frees the wedged host and returns the fresh verdicts; `unknown` never re-runs the
    calculation and leaves the host wedged until a later status read decides it. A failed status read is
    `unknown` with the failure as evidence.
    """
    evidence: dict[str, JsonValue] = {"tool": "idea_run_calculation", "op_id": op_id}
    if health is not None and op_id:
        health.mark_wedged(host_key, op_id, bump_epoch=False)
    try:
        status = await get_status(caller, server=server, role=role, mapper=mapper, health=health, host_key=host_key)
    except ContractError as error:
        evidence["reason"] = f"status read failed: {error.detail.code.value}"
        return CalculationReconciliation(outcome="unknown", evidence=evidence)
    evidence["analysis_current"] = status.analysis_current
    if not status.analysis_current:
        evidence["reason"] = "analysis is not current; the calculation outcome stays unknown"
        return CalculationReconciliation(outcome="unknown", evidence=evidence, status=status)
    if health is not None:
        clear_wedged_after_status_read(health, host_key)
    results = await get_check_results(
        caller,
        server=server,
        role=role,
        mapper=mapper,
        design_code=design_code,
        route=route,
        load_map_confirmed=load_map_confirmed,
        health=health,
        host_key=host_key,
    )
    return CalculationReconciliation(outcome="completed", evidence=evidence, status=status, results=results)


class _HostReadCaller:
    """Adapts a tool port `HostRead` (parsed reply bodies) to the `StaticaCaller` shape."""

    def __init__(self, read: HostRead) -> None:
        self._read = read

    async def call(self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect) -> Any:
        del server, role
        body = await self._read(tool, dict(arguments), effect)
        # `HostRead` hands back the parsed envelope body; wrap it as a raw MCP-shaped result mapping.
        return {
            "content": [{"type": "text", "text": json.dumps(body)}],
            "structuredContent": body,
            "isError": False,
        }


def _sent_from_model(model: Any) -> list[dict[str, Any]] | None:
    """The sent load-effect items of a lost write's canonical model, or `None` when unreadable."""
    dump = model.model_dump(mode="json", by_alias=True) if hasattr(model, "model_dump") else model
    if not isinstance(dump, Mapping):
        return None
    items = dump.get("items") or dump.get("load_effects")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return None
    return [dict(item) for item in items if isinstance(item, Mapping)]


class IdeaStaticaReconciler:
    """The shared `Reconciler` protocol over the same rules (wired by the tool port in T9)."""

    def __init__(
        self,
        *,
        server: str,
        role: str,
        mapper: IdeaStaticaErrorMapper,
        tolerance_ratio: float | None,
        health: HostHealth | None = None,
        host_key: str = "idea",
    ) -> None:
        """`tolerance_ratio` is the caller's basis tolerance; `None` leaves load effects `unknown`."""
        self._server, self._role, self._mapper = server, role, mapper
        self._tolerance, self._health, self._host_key = tolerance_ratio, health, host_key

    async def decide(self, lost: LostWrite, read: HostRead, op_id: str = "") -> Decision:
        """The outcome of `lost`: probe evidence plus the harness read-back; never re-sends the write."""
        caller = _HostReadCaller(read)
        call_data = _caller_call_data(
            caller,
            server=self._server,
            role=self._role,
            mapper=self._mapper,
            op_id=op_id,
            health=self._health,
            host_key=self._host_key,
        )
        if self._health is not None:
            self._health.mark_wedged(self._host_key, op_id, bump_epoch=False)
        sent = _sent_from_model(lost.model) if lost.descriptor.name == LOAD_EFFECTS_TOOL else None
        decision = await _decide_write(
            call_data,
            tool=lost.descriptor.name,
            op_id=op_id,
            sent_effects=sent,
            tolerance_ratio=self._tolerance,
        )
        _settle(self._health, self._host_key, op_id, decision.outcome)
        return Decision(outcome=decision.outcome, evidence=decision.evidence, missing=decision.missing)

    async def observe(self, lost: LostWrite, read: HostRead) -> dict[str, JsonValue] | None:
        """The load effects a lost `idea_set_load_effects` left, or `None` for tools with no read-back."""
        if lost.descriptor.name != LOAD_EFFECTS_TOOL:
            return None
        caller = _HostReadCaller(read)
        call_data = _caller_call_data(
            caller,
            server=self._server,
            role=self._role,
            mapper=self._mapper,
            op_id="",
            health=None,
            host_key=self._host_key,
        )
        try:
            page = parse_loads(await _call_with_wedge_retry(call_data, "idea_list_load_effects", {}))
        except ContractError:
            return None
        return {"observed": [item.model_dump(by_alias=True) for item in page.items]}
