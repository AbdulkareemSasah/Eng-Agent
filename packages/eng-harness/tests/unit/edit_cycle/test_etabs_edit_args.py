"""Each change-set item kind on the etabs-mcp edit column (plan 0016 T12; spec 0016 §4.11, AC26).

The per-item edit dispatch gains the adapter-keyed etabs column: each v1 item kind selects its §4.6
`etabs_*` tool with etabs-shaped canonical arguments built in the cycle from the same resolved
references (plain data matching the T5 canonical models; block code imports no adapter, spec 0001
§4.1.2). The CSI column is unchanged. Imports are inside the test, so a missing module or name
fails the test and not the collection.
"""

MODEL = "m1"


def _ref(pointer: str) -> dict[str, str]:
    """A resolved reference at `pointer`, as the check calc stores it (the value, never the number)."""
    return {"pointer": pointer, "ref": f"res_01KCC000000000000000000061#/value/{pointer.removeprefix('/')}"}


def _row(item_id: str, kind: str, targets: list[str], values: list[dict[str, str]]) -> dict[str, object]:
    """A resolved check row: the item, its explicit targets and its referenced values."""
    return {"item_id": item_id, "kind": kind, "targets": targets, "values": values}


def test_etabs_edit_names_and_args() -> None:
    """AC26: each item kind selects the §4.6 `etabs_*` tool with etabs-shaped arguments on the
    etabs column, and the `csi_*` tool with CSI-shaped arguments on the CSI column."""
    from eng_contract.refs import Ref

    from eng_harness.workflows.model_edit_cycle._change_set import (
        AreaLoadInput,
        AreaSection,
        AreaUniformLoad,
        ChangeSetDraft,
        ComboCase,
        ComboTerm,
        FrameSection,
        FrameUniformLoad,
        JointRestraints,
        LengthInput,
        LineLoadInput,
        LoadCombinationDelete,
        LoadCombinationSet,
        LoadPatternAdd,
        RatioInput,
        WallSection,
    )
    from eng_harness.workflows.model_edit_cycle._cycle import _item_calls

    def _refs(node: object) -> object:
        """Plain `{"$ref": ...}` dicts as `Ref`, matching what the dispatch splices in."""
        if isinstance(node, dict):
            if set(node) == {"$ref"}:
                return Ref.model_validate(node)
            return {key: _refs(value) for key, value in node.items()}
        if isinstance(node, list):
            return [_refs(value) for value in node]
        return node

    items = ChangeSetDraft(
        items=[
            FrameSection(kind="frame_section", id="a1", frames=["F1"], section="B30x60"),
            AreaSection(kind="area_section", id="a2", areas=["A1"], section="S20"),
            WallSection(
                kind="wall_section",
                id="a3",
                name="W1",
                material="C30",
                thickness=LengthInput(source="input", value=250.0, unit="mm"),
                shell_type="ShellThin",
            ),
            FrameUniformLoad(
                kind="frame_uniform_load",
                id="a4",
                frames=["F1"],
                pattern="Dead",
                direction="gravity",
                w=LineLoadInput(source="input", value=20.0, unit="kN/m"),
            ),
            AreaUniformLoad(
                kind="area_uniform_load",
                id="a5",
                areas=["A1"],
                pattern="Dead",
                direction="gravity",
                q=AreaLoadInput(source="input", value=5.0, unit="kPa"),
            ),
            LoadPatternAdd(
                kind="load_pattern_add",
                id="a6",
                name="P1",
                type="dead",
                self_weight=RatioInput(source="input", value=1.0, unit="1"),
            ),
            LoadCombinationSet(
                kind="load_combination_set",
                id="a7",
                name="C1",
                type="linear_add",
                items=[
                    ComboTerm(
                        case=ComboCase(case="Dead", case_type="load_case", step=None),
                        scale=RatioInput(source="input", value=1.0, unit="1"),
                    )
                ],
            ),
            LoadCombinationDelete(kind="load_combination_delete", id="a8", name="C1"),
            JointRestraints(
                kind="joint_restraints",
                id="a9",
                joints=["J1"],
                ux=True,
                uy=True,
                uz=True,
                rx=False,
                ry=False,
                rz=False,
            ),
        ]
    ).items
    rows = [
        _row("a1", "frame_section", ["F1"], []),
        _row("a2", "area_section", ["A1"], []),
        _row("a3", "wall_section", ["W1"], [_ref("/thickness_mm")]),
        _row("a4", "frame_uniform_load", ["F1"], [_ref("/w_kN_m")]),
        _row("a5", "area_uniform_load", ["A1"], [_ref("/q_kPa")]),
        _row("a6", "load_pattern_add", ["P1"], [_ref("/self_weight_ratio")]),
        _row("a7", "load_combination_set", ["C1"], [_ref("/items/0/scale_ratio")]),
        _row("a8", "load_combination_delete", ["C1"], []),
        _row("a9", "joint_restraints", ["J1"], []),
    ]
    csi = [
        ("csi_assign_frame_section", {"model": MODEL, "section": "B30x60", "frame": "F1"}),
        ("csi_assign_area_section", {"model": MODEL, "section": "S20", "area": "A1"}),
        (
            "csi_define_wall_section",
            {
                "model": MODEL,
                "name": "W1",
                "material": "C30",
                "shell_type": "ShellThin",
                "thickness_mm": {"$ref": "res_01KCC000000000000000000061#/value/thickness_mm"},
            },
        ),
        (
            "csi_set_frame_load_distributed",
            {
                "model": MODEL,
                "pattern": "Dead",
                "direction": "gravity",
                "frame": "F1",
                "w_kN_m": {"$ref": "res_01KCC000000000000000000061#/value/w_kN_m"},
            },
        ),
        (
            "csi_set_area_load_uniform",
            {
                "model": MODEL,
                "pattern": "Dead",
                "direction": "gravity",
                "area": "A1",
                "q_kPa": {"$ref": "res_01KCC000000000000000000061#/value/q_kPa"},
            },
        ),
        (
            "csi_add_load_pattern",
            {
                "model": MODEL,
                "name": "P1",
                "type": "dead",
                "self_weight_ratio": {"$ref": "res_01KCC000000000000000000061#/value/self_weight_ratio"},
            },
        ),
        (
            "csi_add_load_combo",
            {
                "model": MODEL,
                "name": "C1",
                "type": "linear_add",
                "items": [
                    {
                        "case": {"case": "Dead", "case_type": "load_case", "step": None},
                        "scale_ratio": {"$ref": "res_01KCC000000000000000000061#/value/items/0/scale_ratio"},
                    }
                ],
            },
        ),
        ("csi_delete_load_combo", {"model": MODEL, "name": "C1"}),
        (
            "csi_set_point_restraint",
            {
                "model": MODEL,
                "ux": True,
                "uy": True,
                "uz": True,
                "rx": False,
                "ry": False,
                "rz": False,
                "joint": "J1",
            },
        ),
    ]
    etabs = [
        ("etabs_assign_frame_sections", {"model": MODEL, "name": "F1", "section": "B30x60"}),
        ("etabs_assign_area_sections", {"model": MODEL, "name": "A1", "section": "S20"}),
        (
            "etabs_define_area_sections",
            {
                "model": MODEL,
                "name": "W1",
                "section_kind": "Wall",
                "material": "C30",
                "thickness_mm": {"$ref": "res_01KCC000000000000000000061#/value/thickness_mm"},
                "shell_type": "ShellThin",
            },
        ),
        (
            "etabs_assign_frame_loads",
            {
                "model": MODEL,
                "name": "F1",
                "load_pattern": "Dead",
                "kind": "distributed",
                "load_type": "force",
                "direction": "gravity",
                "w1_kn_m": {"$ref": "res_01KCC000000000000000000061#/value/w_kN_m"},
                "replace": True,
            },
        ),
        (
            "etabs_assign_area_loads",
            {
                "model": MODEL,
                "name": "A1",
                "load_pattern": "Dead",
                "q_kpa": {"$ref": "res_01KCC000000000000000000061#/value/q_kPa"},
                "direction": "gravity",
                "replace": True,
            },
        ),
        (
            "etabs_define_load_patterns",
            {
                "model": MODEL,
                "name": "P1",
                "pattern_type": "dead",
                "self_weight_ratio": {"$ref": "res_01KCC000000000000000000061#/value/self_weight_ratio"},
            },
        ),
        (
            "etabs_define_load_combinations",
            {
                "model": MODEL,
                "name": "C1",
                "combo_type": "linear_add",
                "replace": True,
                "items": [
                    {
                        "case": {"case": "Dead", "case_type": "load_case", "step": None},
                        "scale_ratio": {"$ref": "res_01KCC000000000000000000061#/value/items/0/scale_ratio"},
                    }
                ],
            },
        ),
        (
            "etabs_delete_definitions",
            {"model": MODEL, "name": "C1", "kind": "load_combination"},
        ),
        (
            "etabs_assign_restraints",
            {"model": MODEL, "name": "J1", "values": [True, True, True, False, False, False]},
        ),
    ]
    for item, row, (csi_tool, csi_args) in zip(items, rows, csi, strict=True):
        assert _item_calls(MODEL, item, row, "sasaah-csi-mcp") == [(csi_tool, _refs(csi_args))]
    for item, row, (etabs_tool, etabs_args) in zip(items, rows, etabs, strict=True):
        assert _item_calls(MODEL, item, row, "etabs-mcp") == [(etabs_tool, _refs(etabs_args))]


def test_unknown_adapter_and_kind_raise() -> None:
    """A wiring error, never a silent CSI fall-back: an unknown adapter or item kind is `KeyError`."""
    from types import SimpleNamespace

    import pytest

    from eng_harness.workflows.model_edit_cycle._cycle import _etabs_item_args, _item_calls

    item = SimpleNamespace(kind="frame_section")
    row = {"item_id": "a1", "kind": "frame_section", "targets": ["F1"], "values": []}
    with pytest.raises(KeyError):
        _item_calls(MODEL, item, row, "no-such-adapter")
    with pytest.raises(KeyError):
        _item_calls(MODEL, item, row, "etabs-mcp"[:5])
    unknown = SimpleNamespace(kind="no-such-kind", model_dump=lambda mode="json": {})
    with pytest.raises(KeyError):
        _etabs_item_args(MODEL, unknown, row, None)
