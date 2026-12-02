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
    from eng_harness.workflows.model_edit_cycle._change_set import (
        AreaSection,
        AreaUniformLoad,
        ChangeSetDraft,
        FrameSection,
        FrameUniformLoad,
        JointRestraints,
        LoadCombinationDelete,
        LoadCombinationSet,
        LoadPatternAdd,
        WallSection,
    )
    from eng_harness.workflows.model_edit_cycle._cycle import _item_calls

    items = ChangeSetDraft(
        items=[
            FrameSection(id="a1", frames=["F1"], section="B30x60"),
            AreaSection(id="a2", areas=["A1"], section="S20"),
            WallSection(
                id="a3",
                name="W1",
                material="C30",
                thickness={"source": "input", "value": 250.0, "unit": "mm"},
                shell_type="ShellThin",
            ),
            FrameUniformLoad(
                id="a4",
                frames=["F1"],
                pattern="Dead",
                direction="gravity",
                w={"source": "input", "value": 20.0, "unit": "kN/m"},
            ),
            AreaUniformLoad(
                id="a5",
                areas=["A1"],
                pattern="Dead",
                direction="gravity",
                q={"source": "input", "value": 5.0, "unit": "kPa"},
            ),
            LoadPatternAdd(
                id="a6",
                name="P1",
                type="dead",
                self_weight={"source": "input", "value": 1.0, "unit": "1"},
            ),
            LoadCombinationSet(
                id="a7",
                name="C1",
                type="linear_add",
                items=[
                    {
                        "case": {"case": "Dead", "case_type": "load_case", "step": None},
                        "scale": {"source": "input", "value": 1.0, "unit": "1"},
                    }
                ],
            ),
            LoadCombinationDelete(id="a8", name="C1"),
            JointRestraints(
                id="a9", joints=["J1"], ux=True, uy=True, uz=True, rx=False, ry=False, rz=False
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
            {"model": MODEL, "name": "W1", "material": "C30", "shell_type": "ShellThin"},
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
        assert _item_calls(MODEL, item, row, "sasaah-csi-mcp") == [(csi_tool, csi_args)]
    for item, row, (etabs_tool, etabs_args) in zip(items, rows, etabs, strict=True):
        assert _item_calls(MODEL, item, row, "etabs-mcp") == [(etabs_tool, etabs_args)]
