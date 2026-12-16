"""Real Engine, real etabs-mcp adapter and ACI 318-14 pack over the synthetic etabs-mcp fake process.

The fake is seeded through its control file (`ETABS_MCP_FAKE_CONTROL`, `seed`) with the column scenario
below. Every value is synthetic test data and says so: no case reproduces a project. Forces, dimensions and
basis values are chosen so each named column makes its spec 0013 AC18 case true (see `test_checks.py`).
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import JsonValue
from structural_codes.pack import Registry as PackRegistry

from eng_harness._calc._code_packs import COLUMN_CHECK_IDS, CodePackRoute
from eng_harness._calc._port import HarnessCalcPort
from eng_harness.block import WorkflowDef, discover
from eng_harness.calcs.column_design.column_demands import BASIS_FIELDS as DEMANDS_FIELDS
from eng_harness.calcs.column_design.column_review import BASIS_FIELDS as REVIEW_FIELDS
from eng_harness.calcs.column_design.column_select import BASIS_FIELDS as SELECT_FIELDS
from eng_harness.engine import Engine, RunOutcome
from eng_harness.journal import _events as ev
from eng_harness.kinds.column_design import ColumnReview
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest, RunClass

from ..edit_cycle.conftest import BY, VALUES, Stand, _warm_coverage_multiline_maps, build_stand, is_d3

COMBINATION = "ULS"
STEEL = "Steel"
CONCRETE = ("Biaxial", "Slender", "Tension", "Circular", "Concrete")
FAILING = "Failing"
FAILING2 = "Failing2"
BIG_SECTION = "ConcBig"
CHECKS = (
    "aci318_14.22_4_2_1.max_axial_strength",
    "aci318_14.22_4_1_1.axial_flexure_uniaxial",
    "aci318_14.10_6_1_1.longitudinal_reinforcement_limits",
)
STEEL_RATIO = 0.5  # synthetic host steel ratio, below the basis limits.ratio_limit_ratio 1.0 (spec Q19)
LAYOUT: dict[str, JsonValue] = {
    "section": "ConcSq",
    "transverse_kind": "tied",
    "n_bars_b": 4,
    "n_bars_h": 4,
    "A_bar": {"source": "input", "value": 314.0, "unit": "mm2"},
    "d_prime": {"source": "input", "value": 50.0, "unit": "mm"},
}
LAYOUT_BIG: dict[str, JsonValue] = {**LAYOUT, "section": BIG_SECTION}
FAILING_P_KN = -5500.0
"""Synthetic host P of the failing columns (Pu = 5500 kN by E3): above phi*Pn,max 4088 kN of ConcSq and
below about 6375 kN of ConcBig (hand-derived in `test_cycle.py`), so the axial check fails at 500x500 and
passes at 650x650."""
MODEL_KEY = "original.EDB"


def _joint(name: str, x_mm: float, z_mm: float, *, restrained: bool = False) -> dict[str, Any]:
    """One synthetic fake joint (boundary millimetres)."""
    return {
        "name": name,
        "x_mm": x_mm,
        "y_mm": 0.0,
        "z_mm": z_mm,
        "label": f"P{name}",
        "story": "S1",
        "restraint": [restrained] * 6,
    }


def _column(name: str, x_mm: float, top_mm: float, section: str, joints: list[dict[str, Any]]) -> dict[str, Any]:
    """One synthetic vertical frame and its two joints (length = top_mm)."""
    bottom, top = f"{name}B", f"{name}T"
    joints.append(_joint(bottom, x_mm, 0.0, restrained=True))
    joints.append(_joint(top, x_mm, top_mm))
    return {
        "name": name,
        "point1": bottom,
        "point2": top,
        "section": section,
        "label": name,
        "story": "S1",
        "design_orientation": "Column",
    }


def _forces(frame: str, p_kn: float, m2_knm: float, m3_knm: float) -> dict[str, Any]:
    """One synthetic frame-force row in the fake's reply shape (host-local signs, combo ULS)."""
    return {
        "frame": frame,
        "station_mm": 0.0,
        "element": "1",
        "element_station_mm": 0.0,
        "load_case": COMBINATION,
        "step_type": "",
        "step": 0,
        "p_kN": p_kn,
        "v2_kN": 0.0,
        "v3_kN": 0.0,
        "t_kNm": 0.0,
        "m2_kNm": m2_knm,
        "m3_kNm": m3_knm,
    }


def _seed() -> dict[str, Any]:
    """The column scenario for the etabs-mcp fake, seeded through its control file (synthetic only).

    Sections are 500x500 mm squares (conc. and steel) and a 500 mm circle; normal columns are 3000 mm long
    and Slender is 7000 mm. Forces are one ULS row per column at station 0: compression P = -800 kN
    (host tension-positive, so Pu = 800) with M3 = -60 kNm, except Biaxial (M2 = -40 too) and Tension
    (P = +800, so Pu = -800). Basis fc = 30 MPa, fy = 420 MPa, k = 1.0 (from the fixture below) make the
    AC18 verdicts and gaps derived in `test_checks.py` true.
    """
    from workflow.adapters.test_etabs_state import _seed_kinds

    seed = _seed_kinds()
    seed["areas"] = []  # the scenario holds columns only; the seed's area names joints this seed replaces
    joints: list[dict[str, Any]] = []
    seed["joints"] = joints
    seed["frames"] = [
        _column(STEEL, 0.0, 3000.0, "SteelSq", joints),
        _column("Biaxial", 6000.0, 3000.0, "ConcSq", joints),
        _column("Slender", 12000.0, 7000.0, "ConcSq", joints),
        _column("Tension", 18000.0, 3000.0, "ConcSq", joints),
        _column("Circular", 24000.0, 3000.0, "ConcRound", joints),
        _column("Concrete", 30000.0, 3000.0, "ConcSq", joints),
        _column(FAILING, 36000.0, 3000.0, "ConcSq", joints),
        _column(FAILING2, 42000.0, 3000.0, "ConcSq", joints),
    ]
    seed["frame_sections"] = [
        {"name": "SteelSq", "type": "Rectangular", "material": "S355", "dims_mm": {"d": 500.0, "b": 500.0}},
        {"name": "ConcSq", "type": "Rectangular", "material": "C30", "dims_mm": {"d": 500.0, "b": 500.0}},
        {"name": "ConcRound", "type": "Circular", "material": "C30", "dims_mm": {"D": 500.0}},
        {"name": BIG_SECTION, "type": "Rectangular", "material": "C30", "dims_mm": {"d": 650.0, "b": 650.0}},
    ]
    seed["materials"] = [
        {
            "name": "C30",
            "type": "Concrete",
            "e_MPa": 30000.0,
            "poisson": 0.2,
            "unit_weight_kN_m3": 25.0,
            "fc_MPa": 30.0,
        },
        {
            "name": "S355",
            "type": "Steel",
            "e_MPa": 210000.0,
            "poisson": 0.3,
            "unit_weight_kN_m3": 78.5,
            "fy_MPa": 355.0,
            "fu_MPa": 490.0,
        },
    ]
    seed["load_combos"] = [
        {"name": COMBINATION, "type": "linear_add", "items": [{"kind": "case", "name": "Dead", "factor": 1.2}]}
    ]
    seed["results"] = {
        "etabs_get_frame_forces": [
            _forces(STEEL, -800.0, 0.0, -60.0),
            _forces("Biaxial", -800.0, -40.0, -60.0),
            _forces("Slender", -800.0, 0.0, -60.0),
            _forces("Tension", 800.0, 0.0, -60.0),
            _forces("Circular", -800.0, 0.0, -60.0),
            _forces("Concrete", -800.0, 0.0, -60.0),
            _forces(FAILING, FAILING_P_KN, 0.0, -60.0),
            _forces(FAILING2, FAILING_P_KN, 0.0, -60.0),
        ],
        "etabs_get_story_drifts": [
            {
                "story": "S1",
                "load_case": COMBINATION,
                "step_type": "",
                "step": 0,
                "direction": "X",
                "drift_ratio": 0.004,
                "label": "SteelB",
                "x_mm": 0.0,
                "y_mm": 0.0,
                "z_mm": 3000.0,
            }
        ],
    }
    seed["design_results"] = {
        "steel": [
            {
                "frame": STEEL,
                "section": "SteelSq",
                "combo": COMBINATION,
                "station_mm": 0.0,
                "ratio": STEEL_RATIO,
                "verdict": "Pass",
                "error_summary": "",
                "warning_summary": "",
            }
        ],
        # the summaries are the real etabs-mcp server's columns, empty on a clean row (host_design_verdicts v2)
        "concrete": [],
    }
    seed["tables"] = {"Analysis Messages": {"columns": ["Message"], "rows": []}}
    seed["model_open"] = False
    seed["locked"] = False
    seed["has_results"] = False
    seed["analysis_current"] = False
    return seed


class _EtabsPorts:
    """The production etabs-mcp ports over the synthetic fake process (entered with `async with`)."""

    def __init__(self, stand: ColumnStand) -> None:
        self.stand = stand
        self.manager: Any = None

    async def __aenter__(self) -> Any:
        from eng_contract.store import ModelStateStore

        from eng_harness.adapters._identity import IdentityStore
        from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation
        from eng_harness.servers import ServerManager
        from eng_harness.servers._hostlock import HostLocks
        from eng_harness.servers._platform import platform_inspector, platform_launcher
        from eng_harness.servers._procinfo import ProcessIdentity
        from workflow.adapters.test_etabs_session_ops import EtabsInspector, _etabs_config, _launched
        from workflow.edit_cycle.test_etabs_cycle import _host_call, _live_binder, _wired_port
        from workflow.test_etabs_cycle import _CycleReader

        stand = self.stand
        stand.control.write_text(json.dumps({"faults": [], "seed": _seed(), "persist_model": True}), encoding="utf-8")
        server_ws = stand.root / "srvws"
        config = _etabs_config(
            stand.control,
            "--toolsets",
            "core,read,results,file,define,edit,loads,analysis,tables,host_design",
            "--host-mode",
            "launch",
            "--workspace",
            str(server_ws),
        )
        inspector = EtabsInspector()
        from workflow.adapters.test_etabs_session_ops import _StartSpy

        spy = _StartSpy(platform_launcher(platform_inspector()))
        # The servers' own dir stays apart from the engine run dir, which the pre-run open must not touch.
        ports_dir = stand.root / "ports"
        manager = ServerManager(config, ports_dir, launcher=spy, check={"etabs_mcp": etabs_build_expectation()})
        self.manager = manager
        await manager.__aenter__()
        identity = IdentityStore(
            workspace=stand.workspace,
            states=ModelStateStore(stand.workspace, stand.clock),
            ids=stand.ids,
        )
        copy = stand.run_dir / "copies" / MODEL_KEY
        host_port = EtabsHostPort(
            identity=identity,
            sessions=manager,
            inspector=inspector,
            locks=HostLocks(
                stand.root / "locks",
                run_id=stand.run_id,
                engine=ProcessIdentity(os.getpid(), "t0", "python"),
                clock=stand.clock,
            ),
            clock=stand.clock,
            ids=stand.ids,
            run_dir=ports_dir,
            files={MODEL_KEY: stand.original, f"{MODEL_KEY}@copy": copy},
            config=config.servers["etabs_mcp"],
            reader=_CycleReader(
                identity, stand.ids, call=_host_call(manager, stand.ids), store=stand.store, clock=stand.clock
            ),
        )
        await _launched(stand.root, host_port, manager, spy, stand.control, inspector, server_ws)
        await host_port.open_original(MODEL_KEY)
        tool_port = _wired_port(stand, manager, config, host_port, _live_binder(identity, host_port, MODEL_KEY))
        return SimpleNamespace(tool_port=tool_port, host_port=host_port)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.manager is not None:
            await self.manager.__aexit__(exc_type, exc, tb)


class ColumnStand(Stand):
    """The edit-cycle stand over the etabs-mcp fake, with the column calcs and the code-pack route."""

    def ports(self) -> Any:
        """The production etabs-mcp ports of the run over the fake server process."""
        return _EtabsPorts(self)

    def engine(self, ports: Any, flow: Any) -> Engine:
        """The edit-cycle engine plus the column calcs' basis fields and the ACI 318-14 route."""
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
            allowed=frozenset(COLUMN_CHECK_IDS),
        )
        return engine


@pytest.fixture
def column_stand(tmp_path: Path) -> ColumnStand:
    """A stand with the synthetic confirmed basis of the column scenario (all values synthetic)."""
    stand = ColumnStand(
        **vars(
            build_stand(
                tmp_path,
                values={
                    **VALUES,
                    "materials.concrete_fc_MPa": (30.0, "MPa"),
                    "materials.rebar_fy_MPa": (420.0, "MPa"),
                    "columns.effective_length_factor_ratio": (1.0, "1"),
                    "modeling.section_increment_mm": (50.0, "mm"),
                    "modeling.section_rounding": ("up", None),
                    "attempts.column_inputs": (2, None),
                    # Synthetic: the AC17 hand-edit script needs four cycles (revise, hand edit, revise, accept).
                    "attempts.cycles": (6, None),
                },
            )
        )
    )
    return stand


def run_columns(stand: ColumnStand, *, include_concrete: bool) -> RunOutcome:
    """Run the shipped `column_design` workflow over the fake and answer every pause."""
    frames = [STEEL, *CONCRETE] if include_concrete else [STEEL]
    return run_design(stand, DesignScript(frames=frames, turns=["accept"]))


def run_design(stand: ColumnStand, script: DesignScript) -> RunOutcome:
    """Run the shipped `column_design` workflow answering every pause from `script` (plan 0013 T12)."""
    from eng_harness.rules import column_design as rules
    from eng_harness.workflows import column_design as package
    from eng_harness.workflows import model_edit_cycle as edit_package

    _warm_coverage_multiline_maps(Path(package.__file__).resolve().parent, Path(rules.__file__).resolve())
    _warm_coverage_multiline_maps(Path(edit_package.__file__).resolve().parent, Path(rules.__file__).resolve())
    definitions = {block.name: block for block in discover().blocks}
    assert "column_design" in definitions, "column_design is missing from shipped block discovery"
    flow = definitions["column_design"]
    assert isinstance(flow, WorkflowDef)
    return stand.play(flow, _scripted(script))


def rect_proposal(frame_id: str, mm: float) -> dict[str, JsonValue]:
    """One synthetic proposal row: a square required size, an engineer input value with unit (spec 0013 4.3)."""
    size: dict[str, JsonValue] = {"source": "input", "value": mm, "unit": "mm"}
    return {"frame_id": frame_id, "required": {"b": size, "h": dict(size)}}


def hand_assign(stand: Stand, frame_id: str, section: str) -> None:
    """Assign a frame to an existing section on the fake between cycles, as the engineer would by hand."""

    def edit(model: dict[str, Any]) -> None:
        for row in model["frames"]:
            if row["name"] == frame_id:
                row["section"] = section

    stand.hand_edit(edit)


def hand_define_and_assign(stand: Stand, frame_id: str, section_name: str, dim_mm: float) -> None:
    """Define a square concrete section on the fake and assign the frame to it, by hand between cycles."""

    def edit(model: dict[str, Any]) -> None:
        model["frame_sections"].append(
            {
                "name": section_name,
                "type": "Rectangular",
                "material": "C30",
                # The persisted snapshot holds canonical metres (the fake converts seeds on load).
                "dims": {"d": dim_mm / 1000.0, "b": dim_mm / 1000.0},
            }
        )
        for row in model["frames"]:
            if row["name"] == frame_id:
                row["section"] = section_name

    stand.hand_edit(edit)


@dataclass
class DesignScript:
    """The engineer's scripted answers of one run (plan 0013 T12): consumed in order, never repeated."""

    frames: list[str]
    layouts: list[dict[str, JsonValue]] = field(default_factory=lambda: [LAYOUT])
    turns: list[str] = field(default_factory=list)
    proposals: list[list[dict[str, JsonValue]]] = field(default_factory=list)
    member_choices: list[list[str]] = field(default_factory=list)
    on_hand_edit: Callable[[Stand], None] | None = None


def _scripted(
    script: DesignScript,
) -> Callable[[Stand, InputRequest | ApprovalRequest], InputAnswer | ApprovalAnswer]:
    """Approve every approval; answer scope, layouts, proposals, turns and member actions from the script."""
    turns = list(script.turns)
    proposals = list(script.proposals)
    members = list(script.member_choices)

    def respond(stand: Stand, request: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
        if isinstance(request, ApprovalRequest):
            return stand.approve(request)
        properties = request.fields_schema["properties"]
        assert isinstance(properties, dict)
        if request.kind == "block":
            if "scope" in properties:
                return stand.give(
                    request,
                    {
                        "scope": {
                            "frames": list(script.frames),
                            "combinations": [COMBINATION],
                            "special_seismic": False,
                        }
                    },
                )
            if "layouts" in properties:
                sections: list[JsonValue] = [*script.layouts]
                return stand.give(request, {"layouts": {"sections": sections}})
            assert "proposals" in properties, request
            assert proposals, "no scripted proposals left for the proposal request"
            columns: list[JsonValue] = [*proposals.pop(0)]
            return stand.give(request, {"proposals": {"columns": columns}})
        options = {
            option
            for prop in properties.values()
            if isinstance(prop, dict)
            for option in (cast(list[str], prop.get("enum") or ()))
        }
        if {"accept", "revise", "hand_edit"} <= options:
            assert turns, "no scripted engineer turn left"
            choice = turns.pop(0)
            if choice == "hand_edit" and script.on_hand_edit is not None:
                script.on_hand_edit(stand)
            return stand.choose(request, choice)
        if {"keep", "change_section", "refer_to_engineer"} <= options:
            names = [name for name, prop in properties.items() if isinstance(prop, dict) and prop.get("enum")]
            assert members, "no scripted member choices left for the batched screen"
            choices = members.pop(0)
            assert len(choices) == len(names), (names, choices)
            return InputAnswer(
                request_id=request.request_id,
                shown_sha256=request.fields_schema_sha256,
                choices=dict(zip(names, choices, strict=True)),
                by=BY,
            )
        if is_d3(request):
            return stand.choose(request, "continue")
        return stand.choose(request, "accept")

    return respond


def review(stand: Stand) -> ColumnReview:
    """The stored column review of the run."""
    (payload,) = stand.results("harness.column_review")
    return ColumnReview.model_validate(payload)


def calc_results(stand: Stand, calc_id: str) -> list[ev.StepResult]:
    """The journaled results of every run of `calc_id`, in journal order."""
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
    """The single journaled result of `calc_id`."""
    (result,) = calc_results(stand, calc_id)
    return result
