"""IDEA StatiCa load plan and builder (plan 0020 T7a; spec 0020 AC7, section 4.7).

The packaged map is `owner-unconfirmed`, so these tests pass a map marked confirmed explicitly
(`_confirmed_test_map`, test-only data named as such): forces go unchanged in kN / kN.m to the
server boundary fields; refs must be `forces.member_end/1` rows; members resolve through the
caller's explicit member map; position is 0 or 1 only.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from eng_contract.envelope import HostInfo, Provenance
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.store import ResultStore
from pydantic import JsonValue

from eng_harness.adapters.idea_statica_mcp import _loads as loads
from eng_harness.errors import NotImplementedGap

_MODEL = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_GUID = "00000000-0000-0000-0000-000000000001"


def _provenance(revision: int) -> Provenance:
    return Provenance(
        tool="harness",
        tool_version="1",
        host=HostInfo(program="ETABS", version="22", model_id=_MODEL, model_revision=revision),
        inputs={},
        started_at="2026-01-01T00:00:00.000Z",
        duration_ms=0,
    )


def _put_row(store: ResultStore, row: dict[str, Any], *, revision: int = 1) -> str:
    payload = cast(dict[str, JsonValue], {"sign_convention": "host_local/1", "rows": [row]})
    return store.put("forces.member_end/1", payload, _provenance(revision)).result_id


def _row(
    *,
    member: str = "B1",
    end: str = "i",
    p: float = 10.0,
    v2: float = 1.0,
    v3: float = -2.0,
    t: float = 0.5,
    m2: float = 3.0,
    m3: float = -4.0,
) -> dict[str, Any]:
    return {
        "member": member,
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


def _plan_raw(
    store: ResultStore, entries: list[dict[str, Any]], member_map: dict[str, int] | None = None
) -> dict[str, Any]:
    return {
        "connection_id": _GUID,
        "member_map": member_map if member_map is not None else {"B1": 7},
        "effects": [{"name": "LE1", "entries": entries}],
    }


def _current(_model_id: str) -> int:
    return 1


def _confirmed_test_map() -> loads.LoadMap:
    """Test-only data, named as such: the shipped correspondence marked confirmed explicitly."""
    shipped = loads.load_shipped_map()
    return replace(shipped, status="confirmed", source="test-only confirmed map (not shipped data)")


def test_refs_resolved_converted(store: ResultStore) -> None:
    """AC7: refs resolve to host member ids; forces unchanged in kN / kN.m boundary fields."""
    rid_i = _put_row(store, _row(end="i"))
    rid_j = _put_row(store, _row(end="j", p=-10.0, v2=-1.0, v3=2.0, t=-0.5, m2=-3.0, m3=4.0))
    plan = loads.LoadPlan.model_validate(
        _plan_raw(
            store,
            [
                {"member": "B1", "position": 0, "row": {"$ref": f"{rid_i}#/rows/0"}},
                {"member": "B1", "position": 1, "row": {"$ref": f"{rid_j}#/rows/0"}},
            ],
        )
    )
    items, provenance = loads.build_items(
        plan=plan, load_map=_confirmed_test_map(), source=store, current_revision=_current
    )
    assert len(items) == 2
    first, second = items
    assert (first.connection_id, first.load_effect_name) == (_GUID, "LE1")
    assert (first.member_id, first.position) == (7, 0.0)
    assert (first.n_kN, first.qy_kN, first.qz_kN) == (10.0, 1.0, -2.0)
    assert (first.mx_kNm, first.my_kNm, first.mz_kNm) == (0.5, 3.0, -4.0)
    assert (second.member_id, second.position) == (7, 1.0)
    assert (second.n_kN, second.qy_kN, second.qz_kN) == (-10.0, -1.0, 2.0)
    assert (second.mx_kNm, second.my_kNm, second.mz_kNm) == (-0.5, -3.0, 4.0)
    assert set(provenance) == {"effects.LE1.entries.0.row", "effects.LE1.entries.1.row"}


def test_literal_force_refused(store: ResultStore) -> None:
    """AC7: a literal row object or literal force fields are refused before sending."""
    rid = _put_row(store, _row())
    literal_row = _plan_raw(store, [{"member": "B1", "position": 0, "row": _row()}])
    with pytest.raises(ContractError) as caught:
        loads.build_items_from_raw(literal_row, load_map=_confirmed_test_map(), source=store, current_revision=_current)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "row"

    literal_field = _plan_raw(store, [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}, "P_kN": 10.0}])
    with pytest.raises(ContractError) as caught_field:
        loads.build_items_from_raw(
            literal_field, load_map=_confirmed_test_map(), source=store, current_revision=_current
        )
    assert caught_field.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught_field.value.detail.field == "row"


def test_stale_ref_refused(store: ResultStore) -> None:
    """AC7: a reference older than the current model revision is REF_STALE, before sending."""
    rid = _put_row(store, _row(), revision=1)
    plan = loads.LoadPlan.model_validate(
        _plan_raw(store, [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}])
    )
    with pytest.raises(ContractError) as caught:
        loads.build_items(
            plan=plan,
            load_map=_confirmed_test_map(),
            source=store,
            current_revision=lambda _model_id: 2,
        )
    assert caught.value.detail.code is ErrorCode.REF_STALE
    assert caught.value.detail.field == "row"


def test_unmapped_member_refused(store: ResultStore) -> None:
    """AC7: a member with no host id in the caller's explicit map is refused before sending."""
    rid = _put_row(store, _row(member="B1"))
    plan = loads.LoadPlan.model_validate(
        _plan_raw(
            store,
            [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}],
            member_map={"C9": 3},
        )
    )
    with pytest.raises(ContractError) as caught:
        loads.build_items(plan=plan, load_map=_confirmed_test_map(), source=store, current_revision=_current)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "member_map"
    assert caught.value.detail.received == "B1"


def test_wrong_kind_and_position_and_sign_gap(store: ResultStore) -> None:
    """AC7 guards: wrong-kind ref, fractional position, and a conversion-requesting map."""
    other = store.put(
        "forces.joint_reactions/1",
        cast(
            dict[str, JsonValue],
            {
                "axes": "global",
                "rows": [
                    {
                        "joint": "J1",
                        "case": {"case": "DEAD", "case_type": "load_case"},
                        "FX_kN": 1.0,
                        "FY_kN": 0.0,
                        "FZ_kN": 0.0,
                        "MX_kNm": 0.0,
                        "MY_kNm": 0.0,
                        "MZ_kNm": 0.0,
                    }
                ],
            },
        ),
        _provenance(1),
    ).result_id
    wrong_kind = loads.LoadPlan.model_validate(
        _plan_raw(store, [{"member": "B1", "position": 0, "row": {"$ref": f"{other}#/rows/0"}}])
    )
    with pytest.raises(ContractError) as caught_kind:
        loads.build_items(plan=wrong_kind, load_map=_confirmed_test_map(), source=store, current_revision=_current)
    assert caught_kind.value.detail.code is ErrorCode.REF_KIND_MISMATCH

    rid = _put_row(store, _row())
    fractional = loads.LoadPlan.model_validate(
        _plan_raw(store, [{"member": "B1", "position": 0.5, "row": {"$ref": f"{rid}#/rows/0"}}])
    )
    with pytest.raises(ContractError) as caught_pos:
        loads.build_items(plan=fractional, load_map=_confirmed_test_map(), source=store, current_revision=_current)
    assert caught_pos.value.detail.code is ErrorCode.OUT_OF_RANGE
    assert caught_pos.value.detail.field == "position"

    converting = replace(_confirmed_test_map(), sign_convention="etabs_to_idea/1")
    plan = loads.LoadPlan.model_validate(
        _plan_raw(store, [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}])
    )
    with pytest.raises(NotImplementedGap) as caught_gap:
        loads.build_items(plan=plan, load_map=converting, source=store, current_revision=_current)
    assert caught_gap.value.evidence == ("IG-2S",)


def test_packaged_map_raises_owner_unconfirmed_gap(store: ResultStore) -> None:
    """IG-2/L4: the packaged map refuses to map forces.member_end/1 components, before sending."""
    shipped = loads.load_shipped_map()
    assert shipped.status == "owner-unconfirmed"
    rid = _put_row(store, _row())
    plan = loads.LoadPlan.model_validate(
        _plan_raw(store, [{"member": "B1", "position": 0, "row": {"$ref": f"{rid}#/rows/0"}}])
    )
    with pytest.raises(NotImplementedGap) as caught:
        loads.build_items(plan=plan, load_map=shipped, source=store, current_revision=_current)
    assert caught.value.evidence == ("IG-2",)
    assert "L4" in str(caught.value)
