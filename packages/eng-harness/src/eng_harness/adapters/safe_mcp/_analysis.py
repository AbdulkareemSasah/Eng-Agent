"""SAFE analysis run, status and message readers (plan 0017 T8; spec 0017 AC19, AC21, 4.6).

`SafeAnalysisRunner` runs `safe_run_analysis` on the single role as a write with `wait`
(the server runs its `SetRunCaseFlag` sweep first, saves the file, then locks the model
with current results), passing one ledger `op_id` through. The status reader carries the
raw per-case codes 1 to 4 with the lock and currency flags, never decoded into a verdict;
the messages reader carries the raw host output verbatim. Units: none.
"""

from dataclasses import dataclass
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource

from eng_harness._kinds import (
    SafeAnalysisCase,
    SafeAnalysisMessage,
    SafeAnalysisMessages,
    SafeAnalysisStatus,
)
from eng_harness.adapters.safe_mcp._checks import invoke_tool
from eng_harness.adapters.safe_mcp._errors import SafeErrorMapper, parse_safe_error_reply, success_body
from eng_harness.adapters.safe_mcp._state import HostCall
from eng_harness.servers import CallEffect

__all__ = [
    "AnalysisRun",
    "SafeAnalysisRunner",
    "map_analysis_case",
    "map_analysis_message",
]

_RUN_TOOL = "safe_run_analysis"
_STATUS_TOOL = "safe_get_analysis_status"
_MESSAGES_TOOL = "safe_get_analysis_messages"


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


def _name(value: Any, *, tool: str, field: str) -> str:
    """A required host name: a non-empty string, else `UNEXPECTED_REPLY`."""
    if not isinstance(value, str) or not value:
        _bad(tool, field, "the host names nothing")
    return value


def _flag(data: Any, *, tool: str, field: str) -> bool:
    """A required host flag: a bool, else `UNEXPECTED_REPLY`."""
    value = data.get(field) if isinstance(data, dict) else None
    if not isinstance(value, bool):
        _bad(tool, field, f"the host flag is not a bool: {value!r}")
    return value


def map_analysis_case(row: Any) -> SafeAnalysisCase:
    """One `safe_get_analysis_status` row as a harness case; codes outside 1 to 4 are unexpected."""
    if not isinstance(row, dict):
        _bad(_STATUS_TOOL, "cases", "an analysis status case is not an object")
    code = row.get("status_code")
    if isinstance(code, bool) or not isinstance(code, int) or not 1 <= code <= 4:
        _bad(_STATUS_TOOL, "cases", f"an analysis status case has a code outside 1 to 4: {code!r}")
    return SafeAnalysisCase(
        case=_name(row.get("case"), tool=_STATUS_TOOL, field="cases"),
        status_code=code,
        status_label=_name(row.get("status_label"), tool=_STATUS_TOOL, field="cases"),
    )


def map_analysis_message(row: Any) -> SafeAnalysisMessage:
    """One `safe_get_analysis_messages` row as a harness message, carried verbatim."""
    if not isinstance(row, dict):
        _bad(_MESSAGES_TOOL, "messages", "an analysis message is not an object")
    return SafeAnalysisMessage(
        severity=_name(row.get("severity"), tool=_MESSAGES_TOOL, field="messages"),
        message=_name(row.get("message"), tool=_MESSAGES_TOOL, field="messages"),
        source=_name(row.get("source"), tool=_MESSAGES_TOOL, field="messages"),
    )


@dataclass(frozen=True)
class AnalysisRun:
    """The settled `safe_run_analysis` reply: `wait` was true, the file saved, the model locked."""

    started: bool
    completed: bool
    saved_to: str
    locked: bool
    cases: tuple[SafeAnalysisCase, ...]


class SafeAnalysisRunner:
    """Analysis run, status and message readers on the single role of the safe-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        """`call` is one role call returning the raw tool result; `ids` mints adapter `op_id`s."""
        self._call, self._ids = call, ids

    async def run(self) -> AnalysisRun:
        """Run the analysis with `wait` after the engine's save; one ledger `op_id` (AC19)."""
        op_id = self._ids.new_ulid()
        data = await self._send(_RUN_TOOL, {"op_id": op_id, "wait": True}, op_id)
        cases = data.get("cases")
        if not isinstance(cases, list):
            _bad(_RUN_TOOL, "cases", "the analysis run reply carries no case list")
        return AnalysisRun(
            started=_flag(data, tool=_RUN_TOOL, field="started"),
            completed=_flag(data, tool=_RUN_TOOL, field="completed"),
            saved_to=_name(data.get("saved_to"), tool=_RUN_TOOL, field="saved_to"),
            locked=_flag(data, tool=_RUN_TOOL, field="locked"),
            cases=tuple(map_analysis_case(row) for row in cases),
        )

    async def status(self) -> SafeAnalysisStatus:
        """The raw per-case status with the lock and currency flags (AC21)."""
        data = await invoke_tool(self._call, self._ids, _STATUS_TOOL, {})
        cases = data["data"].get("cases")
        if not isinstance(cases, list):
            _bad(_STATUS_TOOL, "cases", "the analysis status reply carries no case list")
        return SafeAnalysisStatus(
            locked=_flag(data["data"], tool=_STATUS_TOOL, field="locked"),
            analysis_current=_flag(data["data"], tool=_STATUS_TOOL, field="analysis_current"),
            all_finished=_flag(data["data"], tool=_STATUS_TOOL, field="all_finished"),
            cases=[map_analysis_case(row) for row in cases],
        )

    async def messages(self) -> SafeAnalysisMessages:
        """The raw host messages of the last analysis run, never a verdict (AC19)."""
        data = await invoke_tool(self._call, self._ids, _MESSAGES_TOOL, {})
        rows = data["data"].get("messages")
        if not isinstance(rows, list):
            _bad(_MESSAGES_TOOL, "messages", "the analysis messages reply carries no message list")
        return SafeAnalysisMessages(messages=[map_analysis_message(row) for row in rows])

    async def _send(self, tool: str, arguments: dict[str, Any], op_id: str) -> dict[str, Any]:
        """The success envelope body of a write `tool`; an error reply raises the mapped `ContractError`."""
        raw = dict(await self._call(tool, arguments, CallEffect.WRITE))
        if (reply := parse_safe_error_reply(raw)) is not None:
            detail = SafeErrorMapper(self._ids).map(reply, effect=CallEffect.WRITE, tool=tool, op_id=op_id)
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
        data: dict[str, Any] = success_body(raw, tool=tool)["data"]
        return data
