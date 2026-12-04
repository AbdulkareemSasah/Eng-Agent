"""`safe_read_model_state`, the adapter-local composed read (plan 0017 T13; spec 0017 §4.4, AC9).

The tool composes the T5 state reader and answers parts `(key, kind, payload)`: the tool port stores each as
its own result; the last answers and its summary holds the references of the others by `key`. The read set is the
nine §4.4 neutral kinds plus the host status under the carried `harness.csi_model_status/1` kind. No call carries a
`target`: the server binds its instance at startup (spec 0017 §4.2). Units: canonical out of the reader.
Errors (`ContractError`): `LIMIT_EXCEEDED` on a page cut, `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without
its rows, and the state reader's own errors.
"""

from collections.abc import Awaitable, Callable

from eng_contract.ids import IdSource
from eng_contract.params import ParamModel
from pydantic import JsonValue

from eng_harness.adapters.safe_mcp._state import HostCall, SafeStateReader

__all__ = ["READ_TOOLS", "ModelArgs", "Part"]

Part = tuple[str, str, dict[str, JsonValue]]  # (summary key, result kind, payload)
_SET = {  # summary key: stored kind (spec 0017 §4.4)
    "grids": "model.grid_system/1",
    "points": "harness.model_points/1",
    "areas": "model.area_placements/1",
    "frames": "model.frame_placements/1",
    "sections": "model.sections/1",
    "materials": "model.materials/1",
    "loads": "model.load_set/1",
    "joint_loads": "harness.joint_loads/1",
    "soil_supports": "harness.safe_soil_supports/1",
}
_STATUS = "harness.csi_model_status/1"


class ModelArgs(ParamModel):
    """The arguments of the composed read: the model."""

    model: str


async def _model_state(call: HostCall, ids: IdSource) -> list[Part]:
    state = await SafeStateReader(call=call, ids=ids).read()
    parts: list[Part] = [(key, kind, state.payloads[kind].model_dump(mode="json")) for key, kind in _SET.items()]
    status: dict[str, JsonValue] = {
        "units": state.status.units,
        "locked": state.status.locked,
        "object_counts": dict(state.status.object_counts),
        "program_version": state.status.program_version,
        "file_name": state.status.file_name,
    }
    return [*parts, ("status", _STATUS, status)]


READ_TOOLS: dict[str, Callable[[HostCall, IdSource], Awaitable[list[Part]]]] = {
    "safe_read_model_state": _model_state,
}
