"""Property: the IDEA StatiCa load builder preserves plan structure (plan 0020 T7a; spec 0020 AC7)."""

from __future__ import annotations

import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from eng_contract.envelope import HostInfo, Provenance
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import JsonValue

from eng_harness.adapters.idea_statica_mcp import _loads as loads

_MODEL = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_GUID = "00000000-0000-0000-0000-000000000001"
_START = 1_767_225_600_000
_finite = st.floats(min_value=-1e5, max_value=1e5, allow_nan=False, allow_infinity=False)


def _store() -> ResultStore:
    from eng_harness._kinds import HARNESS_KINDS

    root = Path(tempfile.mkdtemp(prefix=f"idea-statica-loads-props-{uuid.uuid4().hex}-"))
    workspace = Workspace(root=root, classification=LocationClass.LOCAL)
    clock = FixedClock(_START, 1)
    return ResultStore(workspace, HARNESS_KINDS, SeededIdSource(b"idea-statica-loads-props", clock), clock)


def _confirmed_test_map() -> loads.LoadMap:
    """Test-only data, named as such: the shipped correspondence marked confirmed explicitly."""
    shipped = loads.load_shipped_map()
    return replace(shipped, status="confirmed", source="test-only confirmed map (not shipped data)")


def _put_row(store: ResultStore, values: tuple[float, ...], *, end: str) -> str:
    p, v2, v3, t, m2, m3 = values
    payload = cast(
        dict[str, JsonValue],
        {
            "sign_convention": "host_local/1",
            "rows": [
                {
                    "member": "B1",
                    "case": {"case": "DEAD", "case_type": "load_case"},
                    "end": end,
                    "station_mm": 0.0,
                    "P_kN": p,
                    "V2_kN": v2,
                    "V3_kN": v3,
                    "T_kNm": t,
                    "M2_kNm": m2,
                    "M3_kNm": m3,
                }
            ],
        },
    )
    prov = Provenance(
        tool="harness",
        tool_version="1",
        host=HostInfo(program="ETABS", version="22", model_id=_MODEL, model_revision=1),
        inputs={},
        started_at="2026-01-01T00:00:00.000Z",
        duration_ms=0,
    )
    return store.put("forces.member_end/1", payload, prov).result_id


@settings(derandomize=True, max_examples=80, deadline=None)
@given(
    first=st.tuples(_finite, _finite, _finite, _finite, _finite, _finite),
    second=st.tuples(_finite, _finite, _finite, _finite, _finite, _finite),
    host_id=st.integers(min_value=1, max_value=10_000),
)
def test_structure_preserved(first: tuple[float, ...], second: tuple[float, ...], host_id: int) -> None:
    """AC7: only force fields come from the rows; connection/name/member/position/order are the plan's."""
    from eng_harness.adapters.idea_statica_mcp import _loads as loads

    store = _store()
    rid_i = _put_row(store, first, end="i")
    rid_j = _put_row(store, second, end="j")
    plan: dict[str, Any] = {
        "connection_id": _GUID,
        "member_map": {"B1": host_id},
        "effects": [
            {
                "name": "LE-PROP",
                "entries": [
                    {"member": "B1", "position": 0, "row": {"$ref": f"{rid_i}#/rows/0"}},
                    {"member": "B1", "position": 1, "row": {"$ref": f"{rid_j}#/rows/0"}},
                ],
            }
        ],
    }
    items, _provenance = loads.build_items(
        plan=loads.LoadPlan.model_validate(plan),
        load_map=_confirmed_test_map(),
        source=store,
        current_revision=lambda _model_id: 1,
    )
    assert len(items) == 2
    for item, values, position in ((items[0], first, 0.0), (items[1], second, 1.0)):
        assert item.connection_id == _GUID
        assert item.load_effect_name == "LE-PROP"
        assert item.member_id == host_id
        assert item.position == position
        # Forces unchanged in kN / kN.m under the server boundary fields (AC7, B-780).
        assert (item.n_kN, item.qy_kN, item.qz_kN) == (values[0], values[1], values[2])
        assert (item.mx_kNm, item.my_kNm, item.mz_kNm) == (values[3], values[4], values[5])
        assert item.abs_position == 0.0
        assert item.force_in == 0
