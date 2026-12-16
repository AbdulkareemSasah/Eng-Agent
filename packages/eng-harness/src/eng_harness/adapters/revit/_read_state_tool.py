"""`revit_read_model_state`, the adapter-local composed read (plan 0013 T13 R3, R8; spec 0013 section 4.6).

The tool composes the merged Revit state reader (`_state.py`, plan 0011 T7) and answers parts
`(key, kind, payload)`: the tool port stores each part as its own result and the answering result's summary
holds the stored references by `key`. Only the parts `column_revit_update` reads from the summary are stored:
`structure` (`harness.revit_structure/1`) and `frames` (the derived `model.frame_placements/1`). The tool is
not in the server's tool list, so it is not in the allowlist file; the port adds its descriptor beside the
allowlisted tools (the etabs-mcp and CSI `_local` pattern). No call carries a model key to the host: the
server serves the bound document. Units: canonical millimetres out of the reader. Errors: the reader's own
`ContractError`s pass through unchanged.
"""

from pathlib import Path

from eng_contract.params import ParamModel
from pydantic import JsonValue

from eng_harness.adapters.revit._parameters import RoleMap
from eng_harness.adapters.revit._state import HostCall, RevitStateReader

__all__ = ["READ_TOOLS", "ModelArgs", "Part", "read_model_state"]

Part = tuple[str, str, dict[str, JsonValue]]  # (summary key, result kind, payload)
_SET = {  # summary key: stored kind (the parts `column_revit_update` reads, spec 0013 section 4.6 R3, R8)
    "structure": "harness.revit_structure/1",
    "frames": "model.frame_placements/1",
}


class ModelArgs(ParamModel):
    """The arguments of the composed read: the model."""

    model: str


async def read_model_state(
    call: HostCall,
    *,
    bound_path: Path,
    role_map: RoleMap,
    catalog_version: str = "",
) -> list[Part]:
    """The composed read set over the merged state reader, as stored parts in summary order."""
    state = await RevitStateReader(call=call, role_map=role_map, catalog_version=catalog_version).read(
        bound_path=bound_path
    )
    return [(key, kind, state.payloads[kind].model_dump(mode="json")) for key, kind in _SET.items()]


READ_TOOLS = ("revit_read_model_state",)
"""The adapter-local read tool names served by the Revit tool port beside the allowlist."""
