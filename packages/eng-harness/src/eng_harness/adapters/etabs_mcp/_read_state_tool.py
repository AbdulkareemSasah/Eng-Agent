"""`etabs_read_model_state` and `etabs_read_analysis_messages`, adapter-local reads (spec 0016 §4.10).

Each tool composes allowlisted host reads and answers parts `(key, kind, payload)`: the tool port stores each as
its own result; the last answers and its summary holds the references of the others by `key`. The read set is the
eight neutral kinds of the T4 reader plus the host status under the carried `harness.csi_model_status/1` kind (A1),
and the rows-as-read analysis-messages table. No call carries a `target`: the server binds its instance at startup
(spec 0016 §4.3). Units: none pass through here (canonical out of the reader, rows as read for the messages).
Errors (`ContractError`): `LIMIT_EXCEEDED` for the messages table cut at the server maximum, `HOST_ERROR`
(`UNEXPECTED_REPLY`) for a reply without its rows or columns, the state reader's own errors. The messages table
key is pinned by the §12 live check.
"""

from collections.abc import Awaitable, Callable

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.params import ParamModel
from pydantic import JsonValue

from eng_harness.adapters.etabs_mcp._replies import data_of, parse_etabs_reply
from eng_harness.adapters.etabs_mcp._state import EtabsStateReader, HostCall
from eng_harness.servers import CallEffect

__all__ = ["MESSAGES", "READ_TOOLS", "ModelArgs", "Part"]

Part = tuple[str, str, dict[str, JsonValue]]  # (summary key, result kind, payload)
_SET = {  # summary key: stored kind (spec 0016 §4.10)
    "stories": "model.stories/1",
    "grids": "model.grid_system/1",
    "frames": "model.frame_placements/1",
    "areas": "model.area_placements/1",
    "sections": "model.sections/1",
    "materials": "model.materials/1",
    "loads": "model.load_set/1",
    "restraints": "model.joint_restraints/1",
}
_STATUS = "harness.csi_model_status/1"
_MESSAGES_KIND = "harness.etabs_analysis_messages/1"
MESSAGES = "Analysis Messages"  # the host's analysis-messages table key (pinned by the §12 live check)
_TABLE_LIMIT = 5000  # the server maximum (spec 0016 §4.5 Q2); a cut page is `LIMIT_EXCEEDED`, never silent


class ModelArgs(ParamModel):
    """The arguments of both read tools: the model."""

    model: str


async def _model_state(call: HostCall) -> list[Part]:
    state = await EtabsStateReader(call=call).read()
    parts: list[Part] = [(key, kind, state.payloads[kind].model_dump(mode="json")) for key, kind in _SET.items()]
    status: dict[str, JsonValue] = {
        "units": state.status.units,
        "locked": state.status.locked,
        "object_counts": dict(state.status.object_counts),
        "program_version": state.status.program_version,
        "file_name": state.status.file_name,
    }
    return [*parts, ("status", _STATUS, status)]


async def _analysis_messages(call: HostCall) -> list[Part]:
    raw = await call("etabs_read_table", {"table": MESSAGES, "offset": 0, "limit": _TABLE_LIMIT}, CallEffect.READ)
    body = parse_etabs_reply(dict(raw)).body
    data = data_of(body)
    rows = data.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        raise ContractError(
            ErrorCode.HOST_ERROR,
            f"the reply of {MESSAGES} has no usable rows",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
            host_method="etabs_read_table",
            field="rows",
        )
    columns = data.get("columns")
    if not isinstance(columns, list) or not all(isinstance(column, str) for column in columns):
        raise ContractError(
            ErrorCode.HOST_ERROR,
            f"the reply of {MESSAGES} has no usable columns",
            retryable=False,
            host_code="UNEXPECTED_REPLY",
            host_method="etabs_read_table",
            field="columns",
        )
    summary = body.get("summary")
    if isinstance(summary, dict) and summary.get("truncated") is True:
        raise ContractError(
            ErrorCode.LIMIT_EXCEEDED, f"{MESSAGES} was truncated at {_TABLE_LIMIT} rows", received=len(rows)
        )
    payload: dict[str, JsonValue] = {"table": MESSAGES, "columns": columns, "rows": rows}
    return [("messages", _MESSAGES_KIND, payload)]


READ_TOOLS: dict[str, Callable[[HostCall], Awaitable[list[Part]]]] = {
    "etabs_read_model_state": _model_state,
    "etabs_read_analysis_messages": _analysis_messages,
}
