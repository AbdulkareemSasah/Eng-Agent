"""`isolated_footing_design` over the real fake server processes, started from a `harness.toml` (lane 18 P3).

`fakes.footing_walk.write` lays out a temp workspace (both `[servers.*]` sections naming the synthetic
etabs-mcp and safe-mcp fakes, their seeded control files) and a project folder with the two synthetic model
files. The run then goes through the public run path the app uses (`eng_harness.runs`: `load_config`,
`open_workspace`, `start_run` over `production_services`), with the services' two test seams set the way the
existing process-cycle tests set them:

- `port_builder` calls the production `build_ports` over the loaded sections with the multi-section fake
  inspector (the etabs attach pid and the safe launch record, both fakes binding host pid 4242) and the
  platform launcher, so both server processes start from the `harness.toml` sections;
- `calc_port_factory` is the footing stand's calc construction (the real ACI 318-14 pack through
  `CodePackRoute`), because the production calc factory carries no code-pack route yet.

Approvals, data requests and the basis confirmation are the scripted fake ports of the existing footing
tests, here answering in `present` so the single `start_run` call runs to completion. Every seeded value is
a synthetic test input (see `fakes.footing_walk`). Like `test_csi_cycle` and `test_safe_mcp_cycle`, this
process-starting test carries no marker.
"""

import json
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from eng_contract.errors import ContractError
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore, Workspace
from fakes import footing_walk
from fakes.ports import FakeApprovalPort, FakeInputPort
from structural_codes.pack import Registry as PackRegistry

from eng_harness import runs
from eng_harness._calc._approvals import ApprovalsFile
from eng_harness._calc._code_packs import FOOTING_CHECK_IDS, CodePackRoute
from eng_harness._calc._port import CalcSettings, HarnessCalcPort
from eng_harness.basis import BasisSetupAnswer, BasisSetupView, EngineerEntry, EngineerValues
from eng_harness.calcs import REGISTRY
from eng_harness.calcs.footing.layout import BASIS_FIELDS as LAYOUT_FIELDS
from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as PLAN_FIELDS
from eng_harness.calcs.footing.resize import BASIS_FIELDS as RESIZE_FIELDS
from eng_harness.calcs.footing.schedule import BASIS_FIELDS as SCHEDULE_FIELDS
from eng_harness.journal import EventType
from eng_harness.journal import _events as ev
from eng_harness.ports import (
    ApprovalAnswer,
    ApprovalRequest,
    InputAnswer,
    InputRequest,
    RunClass,
)
from eng_harness.servers import servers_config
from eng_harness.servers._platform import platform_inspector, platform_launcher
from workflow.adapters.test_multi_section_ports import _inspector as combined_inspector

from .conftest import BASIS_VALUES, WORKFLOW_BASIS

BY = "engineer:test"
CASES_ANSWER: dict[str, Any] = {
    "service_cases": ["S1"],
    "factored_cases": ["U1"],
    "L": {"value": 900.0, "unit": "mm"},
    "h": {"value": 500.0, "unit": "mm"},
    "s": {"value": 100.0, "unit": "mm"},
}
DIMS_ANSWER: dict[str, Any] = {
    "L": {"value": 900.0, "unit": "mm"},
    "h": {"value": 500.0, "unit": "mm"},
    "s": {"value": 100.0, "unit": "mm"},
}


class AutoApprove(FakeApprovalPort):
    """Approves every request (the SAFE change set and the sign-off) as it is presented."""

    async def present(self, request: ApprovalRequest) -> None:
        await super().present(request)
        self.script(
            request.request_id,
            ApprovalAnswer(request_id=request.request_id, shown_sha256=request.shown_sha256, decision="approve", by=BY),
        )


class AutoInput(FakeInputPort):
    """Answers every data request as presented: the footing cases, re-asked dimensions, engine decisions."""

    async def present(self, request: InputRequest) -> None:
        await super().present(request)
        props = cast(dict[str, Any], request.fields_schema["properties"])
        if request.kind == "engine.decision":
            choices: dict[str, str] = {}
            for name, prop in props.items():
                enum = prop.get("enum") if isinstance(prop, dict) else None
                if not enum:
                    continue
                choices[name] = (
                    "accept" if "accept" in enum else "enlarge_plan" if "enlarge_plan" in enum else str(enum[0])
                )
            answer = InputAnswer(
                request_id=request.request_id,
                shown_sha256=request.fields_schema_sha256,
                choices=choices,
                by=BY,
            )
        elif "service_cases" in props:
            answer = InputAnswer(
                request_id=request.request_id,
                shown_sha256=request.fields_schema_sha256,
                values=dict(CASES_ANSWER),
                by=BY,
            )
        elif {"L", "h", "s"} <= set(props):
            answer = InputAnswer(
                request_id=request.request_id,
                shown_sha256=request.fields_schema_sha256,
                values=dict(DIMS_ANSWER),
                by=BY,
            )
        else:
            raise AssertionError(f"unexpected screen: {request.kind} {request.title} {sorted(props)}")
        self.script(request.request_id, answer)


class AutoSetup:
    """Confirms every section of the basis draft the run presents, at the rig's fixed clock."""

    def __init__(self, clock: FixedClock) -> None:
        self._clock = clock
        self.view: BasisSetupView | None = None

    def present(self, view: BasisSetupView) -> None:
        self.view = view

    def answer(self, setup_id: str, *, wait: bool) -> BasisSetupAnswer | None:
        del wait
        assert self.view is not None
        assert self.view.setup_id == setup_id
        return BasisSetupAnswer(
            setup_id=setup_id,
            draft_sha256=self.view.draft_sha256,
            confirmed_sections=tuple(section.name for section in self.view.sections),
            by=BY,
            at=self._clock.now(),
        )


def _port_builder(lock_dir: Path, safe_control: Path) -> Callable[..., Any]:
    """The production `build_ports` over the loaded sections, with the fakes' combined inspector."""

    def build(
        config: runs.HarnessConfig,
        workspace: Workspace,
        store: ResultStore,
        run_folder: Callable[[], Path],
        clock: Any,
        ids: Any,
        *,
        files: Mapping[str, Path],
        visible: bool,
    ) -> Any:
        from eng_harness.adapters import build_ports

        servers = servers_config(
            {
                "servers": config.servers,
                "cli_tools": config.cli_tools,
                "host_programs": config.host_programs,
                "model_servers": config.model_servers,
            }
        )
        return build_ports(
            servers,
            workspace,
            store,
            run_folder(),
            clock,
            ids,
            inspector=combined_inspector(safe_control),
            launcher=platform_launcher(platform_inspector()),
            lock_dir=lock_dir,
            files=files,
            visible=visible,
        )

    return build


def _calc_factory(
    config: runs.HarnessConfig,
    workspace: Workspace,
    store: ResultStore,
    run_class: RunClass,
    clock: Any,
    ids: Any,
) -> Any:
    """The footing stand's calc port: the shipped calcs plus the ACI pack through `CodePackRoute`."""
    del config, workspace
    route = CodePackRoute(
        PackRegistry.discover(),
        store,
        max_items=10_000,
        run_class=run_class,
        clock=clock,
        ids=ids,
        allowed=frozenset(FOOTING_CHECK_IDS),
    )
    return HarnessCalcPort(
        REGISTRY,
        ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
        store,
        CalcSettings(max_items=10_000),
        run_class,
        clock,
        ids,
        basis_fields={
            "harness.footing_plan_size": PLAN_FIELDS,
            "harness.footing_layout": LAYOUT_FIELDS,
            "harness.footing_resize": RESIZE_FIELDS,
            "harness.footing_schedule": SCHEDULE_FIELDS,
        },
        code_packs=route,
    )


def _basis_values() -> EngineerValues:
    """The stand's synthetic basis with the SAFE cross-check on (test input, as in `conftest`)."""
    values = {**BASIS_VALUES, **WORKFLOW_BASIS, "safe.cross_check": ("loads_and_analysis", None)}
    return EngineerValues(
        name="synthetic footing walk basis (test input)",
        values={path: EngineerEntry(value=value, unit=unit) for path, (value, unit) in values.items()},
    )


def _calls(control: Path, tool: str) -> list[dict[str, Any]]:
    data = json.loads(control.read_text(encoding="utf-8"))
    return [entry for entry in data.get("calls", []) if entry.get("tool") == tool]


def test_footing_over_server_processes(tmp_path: Path) -> None:
    """The shipped workflow completes over both fake processes started from the walk's `harness.toml`."""
    workspace_dir = tmp_path / "workspace"
    project_dir = tmp_path / "project"
    config_path = footing_walk.write(workspace_dir, project_dir)
    tower = project_dir / footing_walk.TOWER_NAME
    safe_model = project_dir / footing_walk.SAFE_MODEL_NAME
    originals = {path: path.read_bytes() for path in (tower, safe_model)}

    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(b"b18-footing-walk", clock)
    services = replace(
        runs.production_services(),
        clock=clock,
        ids=ids,
        port_builder=_port_builder(tmp_path / "locks", workspace_dir / footing_walk.SAFE_CONTROL_NAME),
        calc_port_factory=_calc_factory,
    )
    config = runs.load_config(config_path)
    workspace = runs.open_workspace({"ENG_WORKSPACE": str(workspace_dir)})
    request = runs.StartRequest(
        workflow="isolated_footing_design",
        mode=runs.PermissionMode.WORK_ON_COPY,
        run_class=RunClass.TRIAL,
        input={"model": str(tower), "safe_model": str(safe_model)},
        basis_values=_basis_values(),
    )
    engineer = runs.EngineerPorts(
        approvals=AutoApprove(),
        inputs=AutoInput(),
        setup=AutoSetup(clock),
    )
    result = runs.start_run(services, config, workspace, request, engineer, report=False)
    outcome = result.outcome
    assert outcome.status is runs.RunStatus.COMPLETED, outcome

    from eng_harness.workflows.isolated_footing import FootingOutput

    assert isinstance(outcome.output, FootingOutput)
    assert (outcome.output.accepted, outcome.output.signed) == (True, True)
    assert (outcome.output.safe_status, outcome.output.safe_reason) == ("OK", None)
    assert outcome.output.safe is not None

    # Both fake processes were started from the harness.toml sections and answered calls.
    etabs_control = workspace_dir / footing_walk.ETABS_CONTROL_NAME
    safe_control = workspace_dir / footing_walk.SAFE_CONTROL_NAME
    # `etabs_read_model_state` is composed adapter-side from the list reads the fake records.
    for tool in ("etabs_get_analysis_status", "etabs_list_frames", "etabs_get_joint_reactions"):
        assert _calls(etabs_control, tool), tool
    for tool in ("safe_open_model", "safe_assign_joint_loads", "safe_save_model", "safe_run_analysis"):
        assert _calls(safe_control, tool), tool
    assert json.loads(safe_control.read_text(encoding="utf-8")).get("launched") == [footing_walk.ETABS_PID]

    # The journal shows the SAFE save and analysis sequence, and both hosts bound their models.
    with closing(runs.open_journal(workspace, outcome.run_id)) as reader:
        events = reader.events()
    tool_steps = [
        event.payload.name
        for event in events
        if isinstance(event.payload, ev.StepStarted) and event.payload.kind == "tool"
    ]
    for tool in (
        "etabs_get_analysis_status",
        "etabs_read_model_state",
        "etabs_get_joint_reactions",
        "safe_read_model_state",
        "safe_assign_joint_loads",
        "safe_define_load_combinations",
        "safe_save_model",
        "safe_run_analysis",
        "safe_get_analysis_status",
        "safe_get_soil_pressures",
        "safe_get_base_reactions",
    ):
        assert tool in tool_steps, tool
    assert tool_steps.index("safe_save_model") < tool_steps.index("safe_run_analysis")
    types = [event.type for event in events]
    assert EventType.MODEL_BOUND in types
    assert EventType.HOST_STARTED in types

    # The stored results carry the seeded soil pressures and the equilibrium verdicts.
    store = runs.open_store(services, workspace)
    soil_payloads: list[dict[str, Any]] = []
    for event in events:
        if not (isinstance(event.payload, ev.StepCompleted) and event.payload.result is not None):
            continue
        ref = event.payload.result.ref.split("#", 1)[0]
        try:
            record = store.get(ref)
        except ContractError:
            continue
        if record.kind == "harness.safe_soil_pressures/1":
            soil_payloads.append(cast(dict[str, Any], record.payload))
    assert soil_payloads, "no stored soil pressures"
    rows = cast(list[dict[str, Any]], soil_payloads[-1]["rows"])
    assert rows
    assert rows[0]["pressure_kPa"] == 250.0
    equilibrium = cast(dict[str, Any], store.payload(outcome.output.safe.ref))
    assert {row["pattern"]: row["status"] for row in equilibrium["patterns"]} == {
        "DEAD": "PASS",
        "LIVE": "PASS",
    }

    # The originals are untouched (work on copy).
    assert {path: path.read_bytes() for path in (tower, safe_model)} == originals
