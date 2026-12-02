"""SAP2000 run cases and analysis on the single main role (plan 0018 T6; spec 0018 section 4.7, AC17).

Run-case selection is a served tool, so the run cases are set with `sap_set_run_cases` first; the
analysis runs on the `long` class after the engine's save, and the status reports the host lock
state as read. Every write carries an adapter-generated `op_id`, journaled with the step and reused
across retries. Units: none (no quantity crosses this module). Errors: the session-path mapping of
`_errors` for failure replies; `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without its data.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import wraps
from typing import Any, Literal, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.mcp import extract_raw_reply
from pydantic import BaseModel, ConfigDict

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.servers import CallEffect

__all__ = [
    "AnalysisRun",
    "AnalysisStatus",
    "RunCaseFlag",
    "RunCasesSet",
    "SapMcpAnalysis",
    "StatusRow",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result in JSON mode (`model_dump(by_alias=True, mode="json")`)."""


class RunCaseFlag(BaseModel):
    """One load case with its run flag, as read back by the server."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case: str
    run: bool


class RunCasesSet(BaseModel):
    """The run flags as read back after `sap_set_run_cases`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    flags: list[RunCaseFlag]


class StatusRow(BaseModel):
    """One load case with the host's raw status code and name, never decoded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case: str
    status_code: int
    status_name: str


class AnalysisStatus(BaseModel):
    """`sap_get_analysis_status` as read: per-case rows plus the host lock state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[StatusRow]
    all_finished: bool
    locked: bool
    saved_to: str | None


class AnalysisRun(BaseModel):
    """`sap_run_analysis` as read back: the status, the wait echo and the host lock state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["finished", "started"]
    wait: bool
    all_finished: bool
    locked: bool
    saved_to: str | None
    items: list[StatusRow]


def _bad_reply(field: str, received: object, message: str = "") -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR,
        message or f"the host reply field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _mapped[**P, R](mapper: Callable[P, R]) -> Callable[P, R]:
    """`mapper` with a missing or unusable reply value raised as `UNEXPECTED_REPLY`, no bare error."""

    @wraps(mapper)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return mapper(*args, **kwargs)
        except ContractError:
            raise
        except KeyError as error:
            _bad_reply("rows", None, f"{mapper.__name__}: the host reply has no field {error.args[0]}")
        except AttributeError, TypeError, ValueError:  # a row that is no object; pydantic's error is a ValueError
            _bad_reply("rows", None, f"{mapper.__name__}: a value of the host reply cannot be mapped")

    return run


@_mapped
def _status_rows(data: Mapping[str, Any]) -> list[StatusRow]:
    """The per-case status rows of an analysis reply; `UNEXPECTED_REPLY` for any other shape."""
    return [
        StatusRow(case=row["case_name"], status_code=row["status_code"], status_name=row["status_name"])
        for row in data["items"]
    ]


@_mapped
def _run_cases(data: Mapping[str, Any]) -> RunCasesSet:
    """The read-back run flags of a set-run-cases reply; `UNEXPECTED_REPLY` for any other shape."""
    return RunCasesSet(flags=[RunCaseFlag(case=row["case"], run=row["run"]) for row in data["change_set"]["modified"]])


@_mapped
def _analysis_status(data: Mapping[str, Any]) -> AnalysisStatus:
    """The section 4.7 status: per-case rows, currency, the host lock state and the saved path."""
    return AnalysisStatus(
        items=_status_rows(data),
        all_finished=data["all_finished"],
        locked=data["locked"],
        saved_to=data["saved_to"],
    )


@_mapped
def _analysis_run(data: Mapping[str, Any]) -> AnalysisRun:
    """The run read-back: the finished/started status, the wait echo and the host lock state."""
    return AnalysisRun(
        status=data["status"],
        wait=data["wait"],
        all_finished=data["all_finished"],
        locked=data["locked"],
        saved_to=data["saved_to"],
        items=_status_rows(data),
    )


_DETAIL_FIELDS = ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
"""ErrorDetail fields carried onto the raised `ContractError`, as in `_session_ops`."""


class SapMcpAnalysis:
    """Run-case selection and analysis runs through `call` on the single role of the sap2000-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        self._call = call
        self._ids = ids

    async def set_run_cases(self, items: Sequence[Mapping[str, Any]]) -> RunCasesSet:
        """Set the run flags (SP-6) with one adapter-generated `op_id`; an unknown case is `NOT_FOUND`."""
        data = await self._data(
            "sap_set_run_cases",
            {"op_id": self._ids.new_ulid(), "items": [dict(item) for item in items]},
            CallEffect.WRITE,
        )
        return _run_cases(data)

    async def run(self, cases: Sequence[str] | None = None, *, wait: bool = True) -> AnalysisRun:
        """Run the analysis on the `long` class; `wait: false` reports started and continues it."""
        data = await self._data(
            "sap_run_analysis",
            {
                "op_id": self._ids.new_ulid(),
                "wait": wait,
                "cases": list(cases) if cases is not None else None,
            },
            CallEffect.WRITE,
        )
        return _analysis_run(data)

    async def status(self) -> AnalysisStatus:
        """Read the per-case analysis status with the host lock state."""
        return _analysis_status(await self._data("sap_get_analysis_status", {}, CallEffect.READ))

    async def _data(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """The `data` section of a success reply; errors raise through the session-path mapping."""
        raw = await self._call(tool, arguments, effect)
        reply: ErrorReply | None = parse_sap_error_reply(raw)
        if reply is not None:
            detail = SapErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id="")
            extra = {name: getattr(detail, name) for name in _DETAIL_FIELDS if getattr(detail, name) is not None}
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
        body = extract_raw_reply(raw)
        data = body.json_texts[0] if len(body.json_texts) == 1 else None
        if len(body.texts) != 1 or body.other_blocks or not isinstance(data, dict):
            _bad_reply(tool, None, f"{tool}: the host reply is not a success")
        if data.get("ok") is not True:
            _bad_reply(tool, data.get("ok"), f"{tool}: the host reply is not a success")
        sections = data.get("data")
        summary = data.get("summary")
        if not isinstance(sections, dict) or not isinstance(summary, dict):
            _bad_reply(tool, None, f"{tool}: the host reply has no data section")
        return sections
