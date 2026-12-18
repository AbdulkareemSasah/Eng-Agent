"""IDEA argument models and the confirm rule (plan 0020 T3a; spec 0020 AC4, section 4.11)."""

import pytest
from pydantic import ValidationError

from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._tools import (
    TOOL_MODELS,
    RunCalculationInput,
    SetJointLinkInput,
    SetLoadEffectsInput,
    model_payload,
    with_confirm,
)

_GUID = "00000000-0000-0000-0000-000000000001"
_LOAD_ITEM = {
    "connection_id": _GUID,
    "load_effect_name": "synthetic-load",
    "member_id": 1,
    "position": 0,
    "n_kN": 1.0,
    "qy_kN": 2.0,
    "qz_kN": 3.0,
    "mx_kNm": 4.0,
    "my_kNm": 5.0,
    "mz_kNm": 6.0,
}


def test_confirm_only_under_approval() -> None:
    """AC4: confirm is never a caller field; it is set true only when the call carries an approval."""
    payload = model_payload(SetLoadEffectsInput.model_validate({"items": [_LOAD_ITEM]}))
    assert "confirm" not in payload
    assert "dry_run" not in payload
    assert "op_id" not in payload

    approved = with_confirm(payload, approved=True)
    assert approved["confirm"] is True
    assert "confirm" not in payload  # pure: the input mapping is unchanged

    smuggled = with_confirm({**payload, "confirm": True}, approved=False)
    assert "confirm" not in smuggled
    assert with_confirm(payload, approved=False) == payload

    # No model accepts confirm (or any other port-added field) from a caller.
    for model in TOOL_MODELS.values():
        with pytest.raises(ValidationError):
            model.model_validate({"confirm": True})
    with pytest.raises(ValidationError):
        SetLoadEffectsInput.model_validate({"items": [_LOAD_ITEM], "confirm": True})
    with pytest.raises(ValidationError):
        SetLoadEffectsInput.model_validate({"items": [_LOAD_ITEM], "op_id": "op-1"})


def test_models_match_allowlist() -> None:
    """Each workflow tool's allowlist `args_model` names its model class; extras are forbidden."""
    from eng_harness.adapters.idea_statica_mcp._tools import ListConnectionsInput

    for route in ("legacy21", "rest"):
        allowlist = idea_statica_mcp_allowlist(route)
        for tool, model in TOOL_MODELS.items():
            assert allowlist.descriptor(tool).args_model == model.__name__
    with pytest.raises(ValidationError):
        ListConnectionsInput.model_validate({"bogus": 1})
    assert model_payload(ListConnectionsInput.model_validate({})) == {"limit": 200, "offset": 0}


def test_run_calculation_takes_no_op_id() -> None:
    """AC11: run calculation carries only connection_ids and wait; the server takes no op_id."""
    assert model_payload(RunCalculationInput.model_validate({})) == {"wait": True}
    payload = model_payload(RunCalculationInput.model_validate({"connection_ids": [_GUID], "wait": False}))
    assert payload == {"connection_ids": [_GUID], "wait": False}
    with pytest.raises(ValidationError):
        RunCalculationInput.model_validate({"op_id": "op-1"})
    with pytest.raises(ValidationError):
        RunCalculationInput.model_validate({"connection_ids": []})


def test_load_effect_item_bounds() -> None:
    """Load effect items keep the server bounds: positive member, end position, GUID connection."""
    SetLoadEffectsInput.model_validate({"items": [_LOAD_ITEM]})
    for change in ({"member_id": 0}, {"position": 2}, {"connection_id": "not-a-guid"}, {"member_id": 1.5}):
        with pytest.raises(ValidationError):
            SetLoadEffectsInput.model_validate({"items": [{**_LOAD_ITEM, **change}]})
    with pytest.raises(ValidationError):
        SetLoadEffectsInput.model_validate({"items": []})


def test_joint_link_model_round_trip() -> None:
    """The sidecar link model validates a minimal link and dumps it under the server field names."""
    link = {
        "schema": "sasaah.idea-link/1",
        "idea_file": "model.ideaCon",
        "connection_id": _GUID,
        "member_map": [{"beam_segment_id": 9, "direction": [1.0, 0.0, 0.0], "frame": "F1", "idea_member": 1}],
    }
    payload = model_payload(SetJointLinkInput.model_validate({"connection_id": _GUID, "link": link}))
    link_payload = payload["link"]
    assert isinstance(link_payload, dict)
    assert link_payload["schema"] == "sasaah.idea-link/1"
    member_map = link_payload["member_map"]
    assert isinstance(member_map, list)
    first_member = member_map[0]
    assert isinstance(first_member, dict)
    assert first_member["direction"] == [1.0, 0.0, 0.0]
    with pytest.raises(ValidationError):
        model_payload(SetJointLinkInput.model_validate({"connection_id": _GUID, "link": {**link, "member_map": []}}))
