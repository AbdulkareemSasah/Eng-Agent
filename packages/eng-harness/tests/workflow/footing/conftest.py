"""Stand of the isolated-footing block tests (plan 0010 T8).

Test code, never shipped. Every basis and reaction value below is a synthetic test input labelled so; no case
reproduces a project. The test workflow runs the real `design_isolated_footing` block under the real harness calcs
and the real ACI 318-14 pack through `CodePackRoute`.

"""

import asyncio
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any, cast

from eng_contract.envelope import Provenance, make_success
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.refs import Ref
from eng_contract.store import LocationClass, ResultStore, Workspace
from fakes.decision_providers import FakeDecisionProvider
from fakes.ports import FakeApprovalPort, FakeHost, FakeInputPort
from pydantic import BaseModel, JsonValue
from structural_codes.pack import Registry as PackRegistry

from eng_harness._calc._approvals import ApprovalsFile
from eng_harness._calc._code_packs import FOOTING_CHECK_IDS, CodePackRoute
from eng_harness._calc._port import CalcSettings, HarnessCalcPort
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.basis import StoreBasisPort
from eng_harness.block import BlockDef, Registry, workflow
from eng_harness.calcs import REGISTRY
from eng_harness.calcs.footing.layout import BASIS_FIELDS as LAYOUT_FIELDS
from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as PLAN_FIELDS
from eng_harness.calcs.footing.resize import BASIS_FIELDS as RESIZE_FIELDS
from eng_harness.calcs.footing.schedule import BASIS_FIELDS as SCHEDULE_FIELDS
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import discover
from eng_harness.decisions._policy import DecisionSettings
from eng_harness.decisions.interfaces import ChoiceAnswer
from eng_harness.engine import (
    Engine,
    EnginePorts,
    EngineSettings,
    PermissionMode,
    RunOutcome,
    RunRequest,
    RunStatus,
    rule_guard,
)
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import (
    ApprovalAnswer,
    ApprovalRequest,
    HostInstance,
    InputAnswer,
    InputRequest,
    RunClass,
    ToolInfo,
)

BY = "engineer:test"
SOURCE = "engineer:test@2026-01-01T00:00:00.000Z"
ENTERED_AT = "2026-01-01T00:00:00.000Z"
CHECK_IDS = {base: base for base in FOOTING_CHECK_IDS}

ETABS_TOOLS = (
    ToolInfo(name="etabs_get_analysis_status", effect="read", action="plain", host_key="etabs", model_param="model"),
    ToolInfo(name="etabs_read_model_state", effect="read", action="plain", host_key="etabs", model_param="model"),
    ToolInfo(name="etabs_get_joint_reactions", effect="read", action="plain", host_key="etabs", model_param="model"),
)
"""The ETABS reads the footing workflow calls (plan 0010 T9): the analysis guard, the composed state and the reactions.

Effects, actions and model parameters mirror the served `EtabsToolPort` descriptors (plan 0016 T10)."""

SAFE_TOOLS = (
    ToolInfo(name="safe_read_model_state", effect="read", action="plain", host_key="safe", model_param="model"),
    ToolInfo(name="safe_assign_joint_loads", effect="write", action="plain", host_key="safe", model_param="model"),
    ToolInfo(
        name="safe_define_load_combinations", effect="write", action="plain", host_key="safe", model_param="model"
    ),
    ToolInfo(name="safe_save_model", effect="write", action="save", host_key="safe", model_param="model"),
    ToolInfo(name="safe_run_analysis", effect="write", action="analysis", host_key="safe", model_param="model"),
    ToolInfo(name="safe_get_analysis_status", effect="read", action="plain", host_key="safe", model_param="model"),
    ToolInfo(name="safe_get_soil_pressures", effect="read", action="plain", host_key="safe", model_param="model"),
    ToolInfo(name="safe_get_base_reactions", effect="read", action="plain", host_key="safe", model_param="model"),
)
"""The SAFE tools the footing cross-check calls (plan 0010 T11): effects mirror the `SafeToolPort` descriptors."""

# Synthetic engineer basis for the workflow runs (spec 0010 4.7): T8 BASIS_VALUES plus the workflow-only paths.
WORKFLOW_BASIS: dict[str, tuple[JsonValue, str | None]] = {
    "design.code_pack": ("aci318_14", None),
    "seismic.design_category": ("a", None),
    "seismic.special_system": ("no", None),
    "compare.angle_deg": (1.0, "deg"),
    "compare.length_mm": (50.0, "mm"),
    "checks.equilibrium_relative_tolerance_ratio": (0.01, "1"),
    "safe.cross_check": ("off", None),
    "attempts.cases": (2, None),
}


class Empty(BaseModel):
    """No engineer workflow input beyond the stored refs."""


class Observed(BaseModel):
    """The child block output serialized for assertions at the workflow boundary."""

    value: dict[str, JsonValue]


# Synthetic engineer basis for the footing block scenarios (spec 0010 4.7 paths; values from golden plan-gross
# overburden derivation and ACI packing needs).
BASIS_VALUES: dict[str, tuple[JsonValue, str | None]] = {
    "foundation.allowable_bearing_pressure_kPa": (200.0, "kPa"),
    "foundation.allowable_bearing_kind": ("gross", None),
    "foundation.soil_unit_weight_kN_m3": (18.0, "kN/m3"),
    "foundation.soil_depth_above_footing_mm": (1000.0, "mm"),
    "foundation.surcharge_kPa": (10.0, "kPa"),
    "materials.concrete_unit_weight_kN_m3": (24.0, "kN/m3"),
    "materials.concrete_fc_MPa": (30.0, "MPa"),
    "materials.rebar_fy_MPa": (420.0, "MPa"),
    "materials.concrete_class": ("normalweight", None),
    "materials.rebar_coating": ("uncoated", None),
    "durability.cover_footing_mm": (75.0, "mm"),
    "limits.ratio_limit_ratio": (1.0, "1"),
    "foundation.min_plan_dimension_mm": (900.0, "mm"),
    "foundation.max_plan_dimension_mm": (4000.0, "mm"),
    "foundation.plan_increment_mm": (200.0, "mm"),
    "foundation.plan_shape": ("square", None),
    "foundation.min_depth_mm": (500.0, "mm"),
    "foundation.max_depth_mm": (1200.0, "mm"),
    "foundation.depth_increment_mm": (50.0, "mm"),
    "foundation.reaction_point": ("top_of_footing", None),
    "reinforcement.bar_diameter_mm": (16.0, "mm"),
    "reinforcement.max_spacing_mm": (100.0, "mm"),
    "reinforcement.min_spacing_mm": (50.0, "mm"),
    "reinforcement.spacing_increment_mm": (25.0, "mm"),
    "reinforcement.bottom_layer": ("x_bottom", None),
    "attempts.footing_rounds": (3, None),
    "foundation.min_clear_distance_mm": (50.0, "mm"),
}


def _warm_coverage_multiline_maps(folder: Path, rules_file: Path) -> None:
    """Pre-compute coverage.py's sysmon multiline maps outside `block_code()`."""
    cov_mod = sys.modules.get("coverage")
    current = getattr(getattr(cov_mod, "Coverage", None), "current", lambda: None)()
    collector = getattr(current, "_collector", None)
    for tracer in getattr(collector, "tracers", ()):
        get_map = getattr(tracer, "get_multiline_map", None)
        if callable(get_map):
            for path in (*folder.glob("*.py"), rules_file):
                get_map(str(path))


@dataclass
class Stand:
    """One test's workspace, store, scripted engineer and optional decision-model provider."""

    workspace: Workspace
    store: ResultStore
    clock: FixedClock
    ids: SeededIdSource
    basis_ref: str
    run_id: str
    subjects_ref: str
    reactions_ref: str
    service_ref: str
    factored_ref: str
    early_dims_ref: str
    basis: dict[str, tuple[JsonValue, str | None]]
    approvals: FakeApprovalPort = field(default_factory=FakeApprovalPort)
    inputs: FakeInputPort = field(default_factory=FakeInputPort)
    labels: list[LabelStore] = field(default_factory=list)
    model: FakeDecisionProvider | None = None
    run_schedule: bool = False
    extra_allowed: tuple[str, ...] = ()
    hosts: list[FakeHost] = field(default_factory=list)
    etabs_loads_ref: str | None = None

    @property
    def early_refs(self) -> dict[str, dict[str, str]]:
        return {
            f"engineer_{name}": {"$ref": f"{self.early_dims_ref}#/fields/{field}/value"}
            for name, field in zip(("plan", "depth", "spacing"), ("L", "h", "s"), strict=True)
        }

    def number(self, path: str) -> float:
        value = self.basis[path][0]
        assert isinstance(value, int | float)
        assert not isinstance(value, bool)
        return float(value)

    def flow(self) -> tuple[BlockDef[Any, Any], BlockDef[Empty, Observed]]:
        """Load the production module during the test call, then invoke the exported child through ctx.block."""
        module = "eng_harness.workflows.isolated_footing"
        import_module(f"{module}._block")
        child = import_module(module).design_isolated_footing
        assert isinstance(child, BlockDef)

        from eng_harness.rules import footing as footing_rules

        package = import_module(module)
        assert package.__file__ is not None
        _warm_coverage_multiline_maps(Path(package.__file__).resolve().parent, Path(footing_rules.__file__).resolve())
        given = child.input_model.model_validate(
            {
                "subjects": Ref.model_validate({"$ref": self.subjects_ref}),
                "reactions": Ref.model_validate({"$ref": self.reactions_ref}),
                "service_cases": Ref.model_validate({"$ref": self.service_ref}),
                "factored_cases": Ref.model_validate({"$ref": self.factored_ref}),
                "check_ids": CHECK_IDS,
                **self.early_refs,
            }
        )

        @workflow(
            name="footing_block_test",
            version=1,
            description="Run the footing block against its own calcs and the ACI pack.",
            required_basis=tuple(sorted(self.basis)),
        )
        async def run(ctx: Any, inp: Empty) -> Observed:
            output = await ctx.block(child, given)
            value = output.model_dump(mode="json", by_alias=True)
            if self.run_schedule:
                # These single-footing cases already have all the rows required by step 13.
                # Exercise the merged consumer to check the block's handoff.
                scheduled = await ctx.calc(
                    "harness.footing_schedule",
                    {
                        "subjects": given.subjects,
                        "design": Ref.model_validate(value["design"]),
                        "status": Ref.model_validate(value["status"]),
                        "closures": [
                            {"id": row["id"], "reason": row["reason"]}
                            for row in value["closures"]
                            if row["reason"] is not None
                        ],
                        "verdict_sets": [{"id": "F1", "result": item["$ref"]} for item in value["verdict_sets"]],
                        "decisions": [],
                        "basis": ctx.basis.record_ref(),
                    },
                )
                value["schedule"] = scheduled.ref.ref
            return Observed(value=value)

        return child, run

    def engine(self, *blocks: BlockDef[Any, Any]) -> Engine:
        """An engine over the real calc port and decision cascade."""
        pack_registry = PackRegistry.discover()
        route = CodePackRoute(
            pack_registry,
            self.store,
            max_items=10_000,
            run_class=RunClass.TRIAL,
            clock=self.clock,
            ids=self.ids,
            allowed=frozenset(FOOTING_CHECK_IDS) | frozenset(self.extra_allowed),
        )
        calc = HarnessCalcPort(
            REGISTRY,
            ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
            self.store,
            CalcSettings(max_items=10_000),
            RunClass.TRIAL,
            self.clock,
            self.ids,
            basis_fields={
                "harness.footing_plan_size": PLAN_FIELDS,
                "harness.footing_layout": LAYOUT_FIELDS,
                "harness.footing_resize": RESIZE_FIELDS,
                "harness.footing_schedule": SCHEDULE_FIELDS,
            },
            code_packs=route,
        )
        settings = DecisionSettings()
        labels = LabelStore(self.workspace.root.parent, settings, self.clock, self.ids)
        self.labels.append(labels)
        providers: dict[str, Any] = {} if self.model is None else {"model": self.model}
        cascade = Cascade(
            discover(),
            settings,
            labels,
            clock=self.clock,
            monotonic=lambda: 0.0,
            rule_guard=rule_guard,
            max_concurrent_decisions=EngineSettings().max_concurrent_decisions,
            **providers,
        )
        if not self.hosts:
            self.hosts.append(FakeHost(ETABS_TOOLS, self.ids, self.clock))
        host = self.hosts[-1]
        bound = EnginePorts(
            tool=host,
            host=host,
            calc=calc,
            basis=StoreBasisPort(self.store),
            approvals=self.approvals,
            inputs=self.inputs,
            decision=cascade,
        )
        return Engine(self.workspace, Registry(blocks), bound, self.store, EngineSettings(), self.clock, self.ids)

    def request(self) -> RunRequest:
        return RunRequest(
            workflow="footing_block_test",
            input={},
            basis_ref=self.basis_ref,
            run_class=RunClass.TRIAL,
            mode=PermissionMode.WORK_ON_COPY,
            run_id=self.run_id,
        )

    def play(self, responder: Callable[[Stand, InputRequest], InputAnswer | None]) -> RunOutcome:
        """Start the run and answer every pause until it ends."""

        async def body() -> RunOutcome:
            engine = self.engine(*self.flow())
            outcome = await engine.start(self.request())
            subjects = self.store.payload(self.subjects_ref)["subjects"]
            assert isinstance(subjects, list)
            # §4.6 allows one decision screen and at most one ask per footing in each attempt.
            budget = int(self.number("attempts.footing_rounds")) * (1 + len(subjects))
            for _ in range(budget):
                if outcome.status is not RunStatus.PAUSED:
                    break
                shown = self.shown(outcome.pending[0])
                answered = responder(self, shown)
                assert answered is not None, f"nothing to answer {shown!r}"
                self.inputs.script(shown.request_id, answered)
                outcome = await engine.resume(outcome.run_id)
            assert outcome.status is not RunStatus.PAUSED, f"exceeded the §4.6 screen budget: {outcome}"
            return outcome

        try:
            return asyncio.run(body())
        finally:
            for store in self.labels:
                store.close()
            self.labels.clear()

    def shown(self, request_id: str) -> InputRequest:
        found = [r for r in self.inputs.presented if r.request_id == request_id]
        assert found, request_id
        return found[-1]

    def give(self, request: InputRequest, values: Mapping[str, JsonValue]) -> InputAnswer:
        return InputAnswer(
            request_id=request.request_id, shown_sha256=request.fields_schema_sha256, values=dict(values), by=BY
        )

    def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        """The engineer's approval of the whole set."""
        return ApprovalAnswer(
            request_id=request.request_id, shown_sha256=request.shown_sha256, decision="approve", by=BY
        )

    def choose(self, request: InputRequest, option: str) -> InputAnswer:
        props: dict[str, Any] = cast(dict[str, Any], request.fields_schema["properties"])
        choices = {name: option for name, prop in props.items() if "enum" in prop and option in prop["enum"]}
        return InputAnswer(
            request_id=request.request_id, shown_sha256=request.fields_schema_sha256, choices=choices, by=BY
        )

    def events(self) -> list[Event]:
        reader = JournalReader(self.workspace.root / "runs" / self.run_id)
        try:
            return reader.events()
        finally:
            reader.close()

    def steps(self, kind: str | None = None) -> list[ev.StepStarted]:
        return [
            e.payload for e in self.events() if isinstance(e.payload, ev.StepStarted) and kind in (None, e.payload.kind)
        ]


def _put(
    store: ResultStore,
    kind: str,
    payload: dict[str, JsonValue],
    producer: Provenance,
) -> str:
    return store.put(kind, payload, producer).result_id


def _field(value: JsonValue, unit: str | None) -> dict[str, JsonValue]:
    return {"value": value, "unit": unit, "source": SOURCE, "confirmed": True, "citation": None}


def _engineer_list(names: Sequence[str], field: str) -> dict[str, JsonValue]:
    return {
        "step": "test",
        "fields": {
            field: {"value": list(names), "unit": None, "entered_by": "test", "entered_at": ENTERED_AT},
        },
    }


def _early_engineer_dims(used: Mapping[str, tuple[JsonValue, str | None]]) -> dict[str, JsonValue]:
    """Ask-shaped quantities with engineer provenance (spec 0010 4.4.4; values from the stand basis)."""
    plan = used["foundation.min_plan_dimension_mm"][0]
    depth = used["foundation.min_depth_mm"][0]
    spacing = used["reinforcement.max_spacing_mm"][0]
    entered = {"unit": None, "entered_by": "test", "entered_at": ENTERED_AT}
    return {
        "step": "early_footing_dimensions",
        "fields": {
            "L": {"value": {"value": plan, "unit": "mm"}, **entered},
            "h": {"value": {"value": depth, "unit": "mm"}, **entered},
            "s": {"value": {"value": spacing, "unit": "mm"}, **entered},
        },
    }


def build_stand(
    root: Path,
    *,
    subjects: Mapping[str, JsonValue],
    reactions: Mapping[str, JsonValue],
    service_cases: Sequence[str] = ("S1",),
    factored_cases: Sequence[str] = ("U1",),
    basis: Mapping[str, tuple[JsonValue, str | None]] | None = None,
    model: FakeDecisionProvider | None = None,
) -> Stand:
    """A stand with stored subjects, reactions, case lists and a confirmed design basis."""
    root.mkdir(parents=True, exist_ok=True)
    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"b399-" + root.name.encode(), clock)
    workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    producer = Provenance(tool="test/footing", tool_version="1", inputs={}, started_at=clock.now(), duration_ms=0)
    engineer = producer.model_copy(update={"tool": "harness", "started_at": ENTERED_AT})
    used = BASIS_VALUES if basis is None else {**BASIS_VALUES, **basis}
    fields: dict[str, JsonValue] = {path: _field(value, unit) for path, (value, unit) in used.items()}
    basis_id = _put(store, "basis.design_basis/1", {"template": None, "fields": fields}, producer)
    subjects_id = _put(store, "harness.footing_subjects/1", dict(subjects), producer)
    reactions_id = _put(store, "forces.joint_reactions/1", dict(reactions), producer)
    service_id = _put(store, "basis.engineer_input/1", _engineer_list(service_cases, "service_cases"), producer)
    factored_id = _put(store, "basis.engineer_input/1", _engineer_list(factored_cases, "factored_cases"), producer)
    early_id = _put(store, "basis.engineer_input/1", _early_engineer_dims(used), engineer)
    return Stand(
        workspace,
        store,
        clock,
        ids,
        basis_id,
        f"run_{ids.new_ulid()}",
        subjects_id,
        reactions_id,
        service_id,
        factored_id,
        early_id,
        used,
        model=model,
    )


def subject(
    footing_id: str = "F1",
    joint: str = "J1",
    column: str = "C1",
    *,
    cx_mm: float = 400.0,
    cy_mm: float = 400.0,
) -> dict[str, JsonValue]:
    """One footing subject (synthetic)."""
    return {
        "id": footing_id,
        "joint": joint,
        "column": column,
        "x_mm": 0.0,
        "y_mm": 0.0,
        "cx_mm": cx_mm,
        "cy_mm": cy_mm,
    }


def reaction_row(
    joint: str,
    case: str,
    *,
    fz: float,
    mx: float = 0.0,
    my: float = 0.0,
    fx: float = 0.0,
    fy: float = 0.0,
) -> dict[str, JsonValue]:
    """One joint reaction row (synthetic; forces.joint_reactions/1)."""
    return {
        "joint": joint,
        "case": {"case": case, "case_type": "load_combination", "step": None},
        "FX_kN": fx,
        "FY_kN": fy,
        "FZ_kN": fz,
        "MX_kNm": mx,
        "MY_kNm": my,
        "MZ_kNm": 0.0,
    }


def subjects_payload(*rows: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {
        "subjects": list(rows),
        "excluded": [],
        "calc": {
            "id": "harness.footing_subjects",
            "version": 1,
            "content_sha256": "ab" * 32,
            "status": "draft",
        },
        "draft": True,
        "trace": {
            "calc_id": "harness.footing_subjects",
            "calc_version": "1",
            "content_sha256": "ab" * 32,
            "inputs": [],
            "constants": [],
            "steps": [],
            "outputs": [],
        },
    }


def reactions_payload(*rows: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {"axes": "global", "rows": list(rows)}


def shadow_model(*choices: str) -> FakeDecisionProvider:
    """A fake decision provider that suggests the given options (shadow only; engineer still decides)."""
    return FakeDecisionProvider(choices=[ChoiceAnswer(choice=c, confidence=0.9) for c in choices])


# --- T9 helpers (plan 0010 T9): scripted ETABS answers over the in-process fake host ---
#
# The FakeHost stores nothing itself: every payload the workflow reads is pre-stored here under the
# kind the production `EtabsToolPort` stores (neutral for the state parts and the reactions, the raw
# reply body under `value` for the analysis status), and each scripted answer carries its record id.

_STATE_KINDS = (
    ("stories", "model.stories/1"),
    ("grids", "model.grid_system/1"),
    ("frames", "model.frame_placements/1"),
    ("areas", "model.area_placements/1"),
    ("sections", "model.sections/1"),
    ("materials", "model.materials/1"),
    ("loads", "model.load_set/1"),
    ("restraints", "model.joint_restraints/1"),
)
STATUS_KIND = "harness.csi_model_status/1"
REACTIONS_KIND = "forces.joint_reactions/1"


def _test_producer(stand: Stand) -> Provenance:
    """Provenance of a record the test stores for a scripted tool answer."""
    return Provenance(tool="test/footing", tool_version="1", inputs={}, started_at=stand.clock.now(), duration_ms=0)


def store_part(stand: Stand, kind: str, payload: dict[str, Any]) -> str:
    """Store `payload` as `kind` and return its result id."""
    result_id = stand.store.put(kind, payload, _test_producer(stand)).result_id
    assert isinstance(result_id, str)
    return result_id


def script_tool(stand: Stand, tool: str, record_id: str, summary: dict[str, JsonValue]) -> str:
    """Script the next answer of `tool` as the stored record with `summary`; return its id."""
    stand.hosts[-1].script(tool, make_success(stand.store.get(record_id), summary))
    return record_id


def state_parts(columns: Sequence[tuple[str, str, float, float, float, float]], cases: Sequence[str]) -> dict[str, Any]:
    """Neutral state parts for synthetic columns `(column, joint, cx_mm, cy_mm, x_mm, y_mm)` and load `cases`.

    Every frame is a column whose lower joint is its support joint with a rectangular section; the load
    set holds one dead pattern per case and no combinations. All values are synthetic test inputs.
    """
    frames = [
        {
            "id": column,
            "kind": "column",
            "section": f"{column}-rect",
            "i_joint": joint,
            "j_joint": f"{joint}T",
            "i": {"x_mm": x, "y_mm": y, "z_mm": 0.0},
            "j": {"x_mm": x, "y_mm": y, "z_mm": 3000.0},
            "story": "S1",
            "rotation_deg": 0.0,
        }
        for column, joint, _cx, _cy, x, y in columns
    ]
    sections = {
        "frame_sections": [
            {"name": f"{column}-rect", "material": "C30", "shape": {"type": "rectangular", "b_mm": cx, "h_mm": cy}}
            for column, _joint, cx, cy, _x, _y in columns
        ],
        "area_sections": [],
    }
    loads: dict[str, Any] = {
        "patterns": [{"name": case, "type": "dead", "self_weight_ratio": 0.0} for case in cases],
        "combinations": [],
        "frame_loads": [],
        "area_loads": [],
    }
    return {
        "stories": {
            "base_elevation_mm": 0.0,
            "stories": [
                {
                    "name": "S1",
                    "elevation_mm": 3000.0,
                    "height_mm": 3000.0,
                    "master_story": True,
                    "similar_to": None,
                }
            ],
        },
        "grids": {"systems": []},
        "frames": {"frames": frames},
        "areas": {"areas": []},
        "sections": sections,
        "materials": {"materials": []},
        "loads": loads,
        "restraints": {"joints": []},
    }


def script_state(
    stand: Stand,
    model_name: str,
    parts: Mapping[str, Any],
    *,
    analysed: bool = True,
    cases: Sequence[str] = (),
) -> dict[str, JsonValue]:
    """Script the analysis guard and the composed state read; return the part result ids by key."""
    refs = cast(dict[str, JsonValue], {key: store_part(stand, kind, parts[key]) for key, kind in _STATE_KINDS})
    status = store_part(
        stand,
        STATUS_KIND,
        {
            "units": "kN_m_C",
            "locked": False,
            "object_counts": {"stories": 1, "joints": len(parts["frames"]["frames"]), "frames": 2},
            "program_version": "22.0.0",
            "file_name": model_name,
        },
    )
    script_tool(stand, "etabs_read_model_state", status, refs)
    guard = store_part(
        stand,
        "harness.run_output/1",
        {
            "value": {
                "ok": True,
                "summary": {"truncated": False},
                "data": {
                    "running": False,
                    "has_results": analysed,
                    "locked": False,
                    "cases": [{"case": case} for case in cases],
                },
            }
        },
    )
    script_tool(stand, "etabs_get_analysis_status", guard, {})
    return refs


def etabs_stand(
    root: Path,
    *,
    columns: Sequence[tuple[str, str, float, float, float, float]] = (("C1", "J1", 400.0, 400.0, 0.0, 0.0),),
    service_cases: Sequence[str] = ("S1",),
    factored_cases: Sequence[str] = ("U1",),
    basis: Mapping[str, tuple[JsonValue, str | None]] | None = None,
    analysed: bool = True,
    service_joints: Sequence[str] | None = None,
) -> tuple[Stand, Path]:
    """A footing stand whose ETABS answers are scripted: one column per entry with reactions for every case.

    Returns the stand and the model file. Service reactions carry the T8 synthetic load and moment, factored
    reactions the concentric load; the load set holds one pattern per named case. `service_joints` names the
    joints that get service-case rows (all by default); a joint without any service row closes `NO_SERVICE_LOAD`.
    """
    cases = (*service_cases, *factored_cases)
    joints = service_joints if service_joints is not None else [joint for _, joint, _, _, _, _ in columns]

    def rows() -> Any:
        return reactions_payload(
            *(
                reaction
                for _, joint, _cx, _cy, _x, _y in columns
                for reaction in (
                    *(reaction_row(joint, case, fz=576.0, my=50.0) for case in service_cases if joint in joints),
                    *(reaction_row(joint, case, fz=800.0) for case in factored_cases),
                )
            )
        )

    stand = build_stand(
        root,
        subjects=subjects_payload(
            *(
                subject(f"F{i}", joint, column, cx_mm=cx, cy_mm=cy)
                for i, (column, joint, cx, cy, _x, _y) in enumerate(columns, 1)
            )
        ),
        reactions=rows(),
        service_cases=service_cases,
        factored_cases=factored_cases,
        basis={**WORKFLOW_BASIS, **(basis or {})},
    )
    stand.engine(stand.flow()[0], stand.flow()[1])
    model = root / "tower.EDB"
    model.write_bytes(b"synthetic ETABS model")
    stand.hosts[-1].add_model(
        model.name, HostInstance(instance_id="etabs-1", pid=4242, process_started_at=stand.clock.now(), program="ETABS")
    )
    script_state(stand, model.name, state_parts(columns, cases), analysed=analysed, cases=cases)
    script_tool(stand, "etabs_get_joint_reactions", store_part(stand, REACTIONS_KIND, rows()), {})
    return stand, model


async def run_flow(
    stand: Stand,
    flow: BlockDef[Any, Any],
    model: Path,
    *,
    mode: PermissionMode = PermissionMode.WORK_ON_COPY,
    responder: Callable[[Stand, InputRequest | ApprovalRequest], InputAnswer | ApprovalAnswer | None] | None = None,
    limit: int = 16,
) -> RunOutcome:
    """Run the shipped `flow` on `model` and answer every pause until it ends; return the outcome as-is."""
    engine = stand.engine(flow)
    outcome = await engine.start(
        RunRequest(
            workflow=flow.name,
            input={"model": str(model)},
            basis_ref=stand.basis_ref,
            run_class=RunClass.TRIAL,
            mode=mode,
            run_id=stand.run_id,
        )
    )
    for _ in range(limit):
        if outcome.status is not RunStatus.PAUSED:
            return outcome
        assert responder is not None, f"nothing answers {outcome.pending}"
        request_id = outcome.pending[0]
        candidates: list[InputRequest | ApprovalRequest] = [*stand.approvals.presented, *stand.inputs.presented]
        shown = next((request for request in candidates if request.request_id == request_id), None)
        assert shown is not None, request_id
        answered = responder(stand, shown)
        assert answered is not None, f"nothing to answer {shown!r}"
        if isinstance(shown, ApprovalRequest):
            assert isinstance(answered, ApprovalAnswer)
            stand.approvals.script(shown.request_id, answered)
        else:
            assert isinstance(answered, InputAnswer)
            stand.inputs.script(shown.request_id, answered)
        outcome = await engine.resume(outcome.run_id)
    raise AssertionError(f"the run did not end: {outcome}")


def play_flow(
    stand: Stand,
    flow: BlockDef[Any, Any],
    model: Path,
    *,
    mode: PermissionMode = PermissionMode.WORK_ON_COPY,
    responder: Callable[[Stand, InputRequest | ApprovalRequest], InputAnswer | ApprovalAnswer | None],
) -> RunOutcome:
    """Run the shipped `flow` to completion, answering every pause with `responder`."""
    outcome = asyncio.run(run_flow(stand, flow, model, mode=mode, responder=responder))
    assert outcome.status is RunStatus.COMPLETED, outcome
    return outcome
