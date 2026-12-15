"""IDEA StatiCa calculation and host-verdict reads (plan 0020 T8a; spec 0020 AC10, AC11, sections 4.5, 4.8).

Purpose: run `idea_run_calculation` (only `connection_ids` and `wait`; never an `op_id` -- the server takes
none and runs it as a non-mutating call, B-783), decide a queued (`wait: false`) run by polling
`idea_get_model_status.analysis_current` within the caller's harness timeout, and read
`idea_get_check_results` only when analysis is current -- else `PRECONDITION_FAILED` (`analysis_current`)
before any verdict is read. Host verdicts leave through `_verdicts.build_verdict_set`; kernel messages are
carried verbatim. A calculation timeout keeps `TIMEOUT_NO_EFFECT`, wedges the host in `HostHealth`, and is
never re-run automatically: a later status read decides it (`_reconcile.reconcile_calculation`).

Functions take a small caller protocol (`StaticaCaller`: server name, role, tool, arguments -> raw result,
satisfied by `ServerManager`) so the tool port (T9) can wire them; this module sends no `confirm` and
launches no host. Units: none here (check ratios are host dimensionless values, see `_verdicts`). Errors:
`ContractError` from the T4 mapper for host failure replies, `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply
that is not the asserted shape (via `_replies`).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import anyio
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail, Precondition
from eng_contract.kinds.verdicts import VerdictSet

from eng_harness.adapters._errors import HostHealth
from eng_harness.adapters.idea_statica_mcp._errors import (
    IdeaStaticaErrorMapper,
    apply_timeout,
    parse_idea_statica_error_reply,
    timeout_detail,
)
from eng_harness.adapters.idea_statica_mcp._replies import (
    StaticaCheckResults,
    StaticaStatus,
    data_of,
    parse_check_results,
    parse_idea_reply,
    parse_status,
)
from eng_harness.adapters.idea_statica_mcp._verdicts import build_verdict_set, kernel_messages
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect

__all__ = [
    "CALCULATION_TOOL",
    "CHECK_RESULTS_TOOL",
    "STATUS_TOOL",
    "CalculationResult",
    "CheckResultsResult",
    "StaticaCaller",
    "call_tool_data",
    "get_check_results",
    "get_status",
    "run_calculation",
]

CALCULATION_TOOL = "idea_run_calculation"
CHECK_RESULTS_TOOL = "idea_get_check_results"
STATUS_TOOL = "idea_get_model_status"
_TIMEOUT_CODES = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_WEDGING_CODES = _TIMEOUT_CODES | {ErrorCode.HOST_NOT_CONNECTED}


class StaticaCaller(Protocol):
    """The session side of one host call, returning the raw result (`ServerManager` satisfies it)."""

    async def call(self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect) -> Any:
        """Send one tool call and return the raw result (a `CallToolResult` or its dumped mapping)."""
        ...


def _dump(result: Any) -> Mapping[str, Any]:
    """The raw result as a mapping (`model_dump(by_alias=True, mode="json")` when it offers one)."""
    dumped = result.model_dump(by_alias=True, mode="json") if hasattr(result, "model_dump") else result
    return dumped if isinstance(dumped, Mapping) else {"value": dumped}


def _contract(detail: ErrorDetail) -> ContractError:
    """A `ContractError` carrying every set field of an already-validated `ErrorDetail`."""
    extra = {
        name: value
        for name in (
            "field",
            "expected",
            "received",
            "hint",
            "precondition",
            "host_code",
            "host_method",
            "op_id",
            "incident_id",
        )
        if (value := getattr(detail, name, None)) is not None
    }
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


async def call_tool_data(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    tool: str,
    arguments: Mapping[str, Any],
    effect: CallEffect,
    mapper: IdeaStaticaErrorMapper,
    op_id: str = "",
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> dict[str, Any]:
    """The `data` object of one successful host call; a mapped `ContractError` on any failure.

    A server timeout reply wedges the host here (`bump_epoch=True`: the session did not); a client-side
    `ToolFailed` timeout is remapped by `apply_timeout`/`timeout_detail` (a calculation keeps
    `TIMEOUT_NO_EFFECT`, B-783) and wedges without an epoch bump (the session already bumped its own).
    `op_id` is the harness-local wedge key only; it is sent to the host solely when present in
    `arguments` by the caller.
    """
    try:
        result = await caller.call(server, role, tool, arguments, effect)
    except ToolFailed as error:
        detail = error.detail
        if detail.code in _TIMEOUT_CODES:
            mapped = (
                apply_timeout(health, host_key, tool=tool, effect=effect, op_id=op_id)
                if health is not None
                else timeout_detail(tool=tool, effect=effect, op_id=op_id)
            )
            raise _contract(mapped) from error
        if health is not None and detail.code in _WEDGING_CODES:
            health.mark_wedged(host_key, detail.op_id or op_id, bump_epoch=False)
        raise _contract(detail) from error
    dumped = _dump(result)
    if (failure := parse_idea_statica_error_reply(dumped)) is not None:
        detail = mapper.map(failure, effect=effect, tool=tool, op_id=op_id)
        if health is not None and detail.code in _TIMEOUT_CODES:
            health.mark_wedged(host_key, detail.op_id or op_id, bump_epoch=True)
        raise _contract(detail)
    return data_of(parse_idea_reply(dumped))


async def get_status(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> StaticaStatus:
    """One `idea_get_model_status` read as a `StaticaStatus` (status reads are never refused while wedged)."""
    data = await call_tool_data(
        caller,
        server=server,
        role=role,
        tool=STATUS_TOOL,
        arguments={},
        effect=CallEffect.READ,
        mapper=mapper,
        health=health,
        host_key=host_key,
    )
    return parse_status(data)


@dataclass(frozen=True)
class CheckResultsResult:
    """Host verdicts, verbatim kernel messages and the status that cleared the read."""

    verdicts: VerdictSet
    kernel_messages: tuple[dict[str, Any], ...]
    status: StaticaStatus
    raw: StaticaCheckResults


async def get_check_results(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    design_code: str,
    route: str,
    load_map_confirmed: bool,
    connection_id: str | None = None,
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> CheckResultsResult:
    """Fresh host verdicts of `idea_get_check_results` (AC10); stale analysis refuses before any verdict read.

    The status read comes first: when `analysis_current` is false this raises `PRECONDITION_FAILED`
    (`analysis_current`) and `idea_get_check_results` is never sent.
    """
    status = await get_status(caller, server=server, role=role, mapper=mapper, health=health, host_key=host_key)
    if not status.analysis_current:
        raise ContractError(
            ErrorCode.PRECONDITION_FAILED,
            "analysis results are not current; run idea_run_calculation before reading verdicts",
            precondition=Precondition.analysis_current,
        )
    arguments: dict[str, Any] = {} if connection_id is None else {"connection_id": connection_id}
    data = await call_tool_data(
        caller,
        server=server,
        role=role,
        tool=CHECK_RESULTS_TOOL,
        arguments=arguments,
        effect=CallEffect.READ,
        mapper=mapper,
        health=health,
        host_key=host_key,
    )
    raw = parse_check_results(data)
    verdicts = build_verdict_set(raw, design_code=design_code, route=route, load_map_confirmed=load_map_confirmed)
    return CheckResultsResult(
        verdicts=verdicts,
        kernel_messages=tuple(kernel_messages(raw)),
        status=status,
        raw=raw,
    )


@dataclass(frozen=True)
class CalculationResult:
    """The verdicts of one completed calculation, its kernel messages and deciding status read."""

    verdicts: VerdictSet
    kernel_messages: tuple[dict[str, Any], ...]
    status: StaticaStatus
    calculation: dict[str, Any]


async def _poll_until_current(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    timeout_s: float,
    poll_interval_s: float,
    op_id: str,
    health: HostHealth | None,
    host_key: str,
) -> StaticaStatus:
    """Poll `analysis_current` until current or `timeout_s` passes; then `TIMEOUT_NO_EFFECT`, never a re-run."""
    deadline = time.monotonic() + timeout_s
    while True:
        status = await get_status(caller, server=server, role=role, mapper=mapper, health=health, host_key=host_key)
        if status.analysis_current:
            return status
        if time.monotonic() >= deadline:
            detail = timeout_detail(tool=CALCULATION_TOOL, effect=CallEffect.READ, op_id=op_id)
            if health is not None:
                health.mark_wedged(host_key, op_id, bump_epoch=False)
            raise ContractError(
                detail.code,
                f"{CALCULATION_TOOL} is still queued after {timeout_s} s; the outcome is unknown "
                "until a status read decides it and it is never re-run automatically",
                retryable=detail.retryable,
            )
        await anyio.sleep(poll_interval_s)


async def run_calculation(
    caller: StaticaCaller,
    *,
    server: str,
    role: str,
    mapper: IdeaStaticaErrorMapper,
    design_code: str,
    route: str,
    load_map_confirmed: bool,
    connection_ids: list[str] | None = None,
    wait: bool = True,
    timeout_s: float = 30.0,
    poll_interval_s: float = 0.05,
    op_id: str = "",
    health: HostHealth | None = None,
    host_key: str = "idea",
) -> CalculationResult:
    """Run one calculation and return its fresh host verdicts (AC10, AC11, B-783).

    Sends `idea_run_calculation` with `connection_ids` (when given) and `wait` only -- never an `op_id`.
    With `wait: false` (or a reply that is not yet current) completion is decided by polling
    `idea_get_model_status.analysis_current` for at most `timeout_s`; expiry raises `TIMEOUT_NO_EFFECT`
    with the outcome `unknown` and wedges the host, without any automatic re-run. `op_id` is only the
    harness-local wedge key for that undecided outcome.
    """
    arguments: dict[str, Any] = {"wait": wait}
    if connection_ids is not None:
        arguments = {"connection_ids": list(connection_ids), "wait": wait}
    data = await call_tool_data(
        caller,
        server=server,
        role=role,
        tool=CALCULATION_TOOL,
        arguments=arguments,
        effect=CallEffect.READ,
        mapper=mapper,
        op_id=op_id,
        health=health,
        host_key=host_key,
    )
    if not data.get("analysis_current"):
        await _poll_until_current(
            caller,
            server=server,
            role=role,
            mapper=mapper,
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            op_id=op_id,
            health=health,
            host_key=host_key,
        )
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
    return CalculationResult(
        verdicts=results.verdicts,
        kernel_messages=results.kernel_messages,
        status=results.status,
        calculation=data,
    )
