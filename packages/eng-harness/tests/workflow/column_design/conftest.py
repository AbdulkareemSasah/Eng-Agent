"""Real Engine, CSI adapter and ACI 318-14 pack over the edit-cycle fake-host stand."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue
from structural_codes.pack import Registry as PackRegistry

from eng_harness._calc._code_packs import CodePackRoute
from eng_harness._calc._port import HarnessCalcPort
from eng_harness.block import WorkflowDef, discover
from eng_harness.calcs.column_design.column_demands import BASIS_FIELDS as DEMANDS_FIELDS
from eng_harness.calcs.column_design.column_review import BASIS_FIELDS as REVIEW_FIELDS
from eng_harness.calcs.column_design.column_select import BASIS_FIELDS as SELECT_FIELDS
from eng_harness.engine import Engine, RunOutcome
from eng_harness.journal import _events as ev
from eng_harness.kinds.column_design import ColumnReview
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest, RunClass

from ..edit_cycle.conftest import (
    CLEAN_STEEL,
    VALUES,
    Stand,
    _warm_coverage_multiline_maps,
    build_stand,
    is_d3,
    seed_clean,
    turn_options,
)

COMBINATION = "C1"
STEEL = "F1"
CONCRETE = ("Biaxial", "Slender", "Tension", "Circular", "Concrete")
CHECKS = (
    "aci318_14.22_4_2_1.max_axial_strength",
    "aci318_14.22_4_1_1.axial_flexure_uniaxial",
    "aci318_14.10_6_1_1.longitudinal_reinforcement_limits",
)
DATA = Path(__file__).resolve().parents[2] / "data" / "golden" / "column_design"


class ColumnStand(Stand):
    """Extend the edit-cycle stand's real CalcPort configuration to serve code-pack batches and column calcs."""

    def engine(self, ports: Any, flow: Any) -> Engine:
        engine = super().engine(ports, flow)
        calc = engine._ports.calc
        assert isinstance(calc, HarnessCalcPort)
        calc._basis.update(
            {
                "harness.column_select": SELECT_FIELDS,
                "harness.column_demands": DEMANDS_FIELDS,
                "harness.column_review": REVIEW_FIELDS,
            }
        )
        calc._packs = CodePackRoute(
            PackRegistry.discover(),
            self.store,
            max_items=calc._settings.max_items,
            run_class=RunClass.TRIAL,
            clock=self.clock,
            ids=self.ids,
        )
        return engine


@pytest.fixture
def column_stand(tmp_path: Path) -> ColumnStand:
    # Synthetic inputs already used by the square-column golden case and the edit-cycle stand.
    case = json.loads((DATA / "column-demands-square-uniaxial.json").read_text(encoding="utf-8"))["input"]
    column_values = {path: (row["value"], row["unit"]) for path, row in case["basis"]["fields"].items()}
    # The section-round increment is the synthetic basis in the column-match-one golden derivation.
    stand = ColumnStand(
        **vars(
            build_stand(
                tmp_path,
                values={
                    **VALUES,
                    **column_values,
                    "modeling.section_increment_mm": (50.0, "mm"),
                    "modeling.section_rounding": ("up", None),
                    "attempts.column_inputs": VALUES["attempts.change_set"],
                },
            )
        )
    )
    seed_clean(stand)
    return stand


def run_columns(stand: ColumnStand, *, include_concrete: bool) -> RunOutcome:
    definitions = {block.name: block for block in discover().blocks}
    assert "column_design" in definitions, "column_design is missing from shipped block discovery"
    flow = definitions["column_design"]
    assert isinstance(flow, WorkflowDef)
    from eng_harness.rules import column_design as rules
    from eng_harness.workflows import column_design as package
    from eng_harness.workflows import model_edit_cycle as edit_cycle

    _warm_coverage_multiline_maps(Path(package.__file__).resolve().parent, Path(rules.__file__).resolve())
    _warm_coverage_multiline_maps(Path(edit_cycle.__file__).resolve().parent, Path(rules.__file__).resolve())
    source = json.loads((DATA / "column-demands-square-uniaxial.json").read_text(encoding="utf-8"))["input"]
    sections = _seed_columns(stand, source, include_concrete=include_concrete)
    return stand.play(flow, _responder(sections, include_concrete=include_concrete))


def _seed_columns(stand: Stand, source: dict[str, Any], *, include_concrete: bool) -> list[JsonValue]:
    data = json.loads(stand.control.read_text(encoding="utf-8"))
    seed = data["seed"]
    base = seed["frames"][0]
    # ACI 318-14 6.2.5(a), 6.2.5.1(b). The synthetic 500 mm square from the
    # code-pack route fixture admits the seed's one storey and excludes two at k = 1.
    size = 500.0  # tests/unit/calcs/test_code_pack_route.py, ColumnRig.check_items_payload
    seed["frame_sections"] = [
        {"name": "Steel", "material": "Steel", "shape": {"type": "rectangular", "b_mm": size, "h_mm": size}},
    ]
    base["section"] = "Steel"
    seed["materials"] = [{"name": "Steel", "type": "steel"}]
    frames = [STEEL]
    layouts: list[JsonValue] = []
    if include_concrete:
        layouts = [{**source["layouts"]["sections"][0], "section": "Square"}]
        seed["materials"].append({"name": "C30", "type": "concrete"})
        seed["frame_sections"] += [
            {"name": "Square", "material": "C30", "shape": {"type": "rectangular", "b_mm": size, "h_mm": size}},
            {"name": "Round", "material": "C30", "shape": {"type": "circular", "D_mm": size}},
        ]
        for name in CONCRETE:
            end = list(base["point2"])
            if name == "Slender":
                end[-1] = seed["stories"][-1]["elevation"]
            seed["frames"].append(
                {
                    **base,
                    "name": name,
                    "label": name,
                    "point2": end,
                    "section": "Round" if name == "Circular" else "Square",
                }
            )
        frames.extend(CONCRETE)
    first, second = source["forces"]["rows"]
    seed["results"]["csi_results_frame_forces"] = [
        {
            "frame": name,
            "case": COMBINATION,
            "kind": "combo",
            "end": first["end"],
            "station": first["station_mm"],
            "P": -first["P_kN"] if name == "Tension" else first["P_kN"],
            "V2": first["V2_kN"],
            "V3": first["V3_kN"],
            "T": first["T_kNm"],
            "M2": second["M2_kNm"] if name == "Biaxial" else first["M2_kNm"],
            "M3": first["M3_kNm"],
        }
        for name in frames
    ]
    if include_concrete:
        seed["design_results"]["concrete"] = []  # CW-G1: concrete host results contain no columns.
    stand.control.write_text(json.dumps(data), encoding="utf-8")
    return layouts


def _responder(
    sections: list[JsonValue], *, include_concrete: bool
) -> Callable[[Stand, InputRequest | ApprovalRequest], InputAnswer | ApprovalAnswer]:
    def respond(stand: Stand, request: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
        if isinstance(request, ApprovalRequest):
            assert request.kind in {"promotion", "sign_off"}, request
            return stand.approve(request)
        properties = request.fields_schema["properties"]
        assert isinstance(properties, dict)
        if request.kind == "block":
            if "combinations" in properties:
                frames: list[JsonValue] = [STEEL, *CONCRETE] if include_concrete else [STEEL]
                combinations: list[JsonValue] = [COMBINATION]
                return stand.give(request, {"frames": frames, "combinations": combinations, "special_seismic": False})
            assert "sections" in properties, request
            return stand.give(request, {"sections": sections})
        if is_d3(request):
            return stand.choose(request, "continue")
        assert turn_options(request) == {"accept", "revise", "hand_edit"}, request
        return stand.choose(request, "accept")

    return respond


def review(stand: Stand) -> ColumnReview:
    (payload,) = stand.results("harness.column_review")
    return ColumnReview.model_validate(payload)


def steel_ratio() -> float:
    ratio = CLEAN_STEEL[0]["ratio"]
    assert isinstance(ratio, float)
    return ratio


def calc_results(stand: Stand, calc_id: str) -> list[ev.StepResult]:
    found = [
        row.result
        for event in stand.events()
        if isinstance(row := event.payload, ev.StepCompleted)
        and row.calc
        and row.calc.id == calc_id
        and row.result is not None
    ]
    assert all(isinstance(item, ev.StepResult) for item in found)
    return found


def calc_result(stand: Stand, calc_id: str) -> ev.StepResult:
    (result,) = calc_results(stand, calc_id)
    return result
