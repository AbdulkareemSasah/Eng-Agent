"""The `CliDeps` defaults bound to the merged real implementations (spec 0006 AC62; plan 0006 T18a).

The port builder default and the run id drawn at step 1 are plan 0006 T18b (amendment B-661, spec AC66). The calc-port
factory default is plan 0006 T18c (amendment B-655, spec Q25).
"""

from pathlib import Path

import pytest

from eng_harness.block import Registry, WorkflowDef, discover
from eng_harness.cli import CliDeps
from eng_harness.providers import assemble_decision_runtime
from eng_harness.workflows import SHIPPED


def test_defaults_are_the_real_implementations() -> None:
    deps = CliDeps()

    assert isinstance(deps.workflow_registry, Registry)
    assert [block.name for block in deps.workflow_registry.blocks] == [block.name for block in discover().blocks]
    assert deps.decision_assembler is assemble_decision_runtime
    assert deps.point_policies == {}
    assert deps.decision_port_factory is not None
    assert deps.basis_fields_of is not None
    for block in SHIPPED:
        if isinstance(block, WorkflowDef):
            assert deps.basis_fields_of(block) == block.basis_fields


def test_calc_port_default_is_real(tmp_path: Path) -> None:
    # Imported here so that, before T18c, this test fails on the missing default rather than on collection.
    from eng_contract.ids import FixedClock, SeededIdSource
    from eng_contract.store import LocationClass, ResultStore, Workspace

    from eng_harness._calc._port import HarnessCalcPort
    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.calcs.model_diff import BASIS_FIELDS
    from eng_harness.cli import build_calc_port
    from eng_harness.cli._config import HarnessConfig
    from eng_harness.ports import RunClass
    from eng_harness.servers import ConfigError

    deps = CliDeps()
    assert deps.calc_port_factory is build_calc_port

    clock = FixedClock(1_767_225_600_000, 1)
    ids = SeededIdSource(b"harness", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)

    config = HarnessConfig.model_validate({"calc": {"max_items": 1000}})
    port = build_calc_port(config, workspace, store, RunClass.PRODUCTION, clock, ids)
    assert isinstance(port, HarnessCalcPort)
    assert port.run_class is RunClass.PRODUCTION
    # Spec 0007 section 4.5 (amendment B-498): both calc ids take the BASIS_FIELDS of model_diff.
    for calc_id in ("harness.model_diff", "harness.readback_check"):
        assert port.describe(calc_id).basis_fields == tuple(BASIS_FIELDS)
    # Spec 0010 4.3: the production port serves the footing checks through the code-pack route, and the footing
    # calcs declare their basis paths, or a production footing run stops at its first check.
    from eng_harness._calc._code_packs import FOOTING_CHECK_IDS
    from eng_harness.calcs.footing.layout import BASIS_FIELDS as LAYOUT_FIELDS
    from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as PLAN_FIELDS
    from eng_harness.calcs.footing.resize import BASIS_FIELDS as RESIZE_FIELDS
    from eng_harness.calcs.footing.schedule import BASIS_FIELDS as SCHEDULE_FIELDS

    for check_id in FOOTING_CHECK_IDS:
        assert port.describe(f"aci318_14:{check_id}").id == check_id
    for calc_id, fields in (
        ("harness.footing_plan_size", PLAN_FIELDS),
        ("harness.footing_layout", LAYOUT_FIELDS),
        ("harness.footing_resize", RESIZE_FIELDS),
        ("harness.footing_schedule", SCHEDULE_FIELDS),
    ):
        assert port.describe(calc_id).basis_fields == tuple(fields)

    # Spec 0013 4.5: column_design calls its three checks by these ids (lane 7's walk stopped at the first).
    from eng_harness._calc._code_packs import COLUMN_CHECK_IDS

    assert "aci318_14.22_4_2_1.max_axial_strength" in COLUMN_CHECK_IDS
    for check_id in COLUMN_CHECK_IDS:
        assert port.describe(check_id).id == check_id

    with pytest.raises(ConfigError) as caught:
        build_calc_port(HarnessConfig(), workspace, store, RunClass.PRODUCTION, clock, ids)
    assert caught.value.key == "calc.max_items"


def test_port_builder_bound_and_run_id_drawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Imported here so that, before T18b, this test fails on the missing default rather than on collection.
    from typing import Any

    from eng_contract.ids import FixedClock, SeededIdSource
    from eng_contract.store import LocationClass, ResultStore, Workspace
    from helpers.cli_deps import WORKFLOW, FakePorts, Rig

    import eng_harness.cli as cli_module
    from eng_harness._kinds import HARNESS_KINDS
    from eng_harness.cli import CliDeps, ExitCode, build_run_ports
    from eng_harness.cli._config import HarnessConfig
    from eng_harness.servers import ServersConfig

    # AC66 (amendment B-661): the default is a module-level function over spec 0002 build_ports and servers_config.
    assert CliDeps().port_builder is build_run_ports
    seen: dict[str, Any] = {}

    def fake_build_ports(
        config: Any, workspace: Any, store: Any, run_dir: Path, clock: Any, ids: Any, **kwargs: Any
    ) -> Any:
        seen.update(config=config, run_dir=run_dir, **kwargs)
        return ports

    ports: Any = object()
    monkeypatch.setattr(cli_module, "build_ports", fake_build_ports)
    clock = FixedClock(1_767_225_600_000, 1)
    ids = SeededIdSource(b"harness", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    run_dir = tmp_path / "ws" / "runs" / "run_x"
    model = tmp_path / "plan.edb"
    built = build_run_ports(
        HarnessConfig(), workspace, store, lambda: run_dir, clock, ids, files={"plan.edb": model}, visible=True
    )
    assert built is ports
    assert isinstance(seen["config"], ServersConfig)
    assert (seen["run_dir"], seen["files"], seen["visible"]) == (run_dir, {"plan.edb": model}, True)

    # `run` draws the run id at step 1: the cell holds it when the port builder is called, the line is on stderr
    # before that call, and the engine receives the same id in RunRequest.run_id.
    rig = Rig(tmp_path / "rig")
    during: dict[str, Any] = {}

    def stub_builder(
        config: Any, workspace: Any, store: Any, run_folder: Any, clock: Any, ids: Any, **kwargs: Any
    ) -> Any:
        during.update(folder=run_folder(), stderr=rig.err.getvalue())
        return FakePorts(rig.log)

    argv = ["run", WORKFLOW, "--no-wait", "--no-report", "--progress", "plain"]
    assert rig.main(*argv, port_builder=stub_builder) == ExitCode.OK, rig.err.getvalue()
    [run_id] = rig.run_ids()
    assert run_id.startswith("run_")
    assert len(run_id) == len("run_") + 26
    assert during["folder"] == rig.runs / run_id
    assert f"run id: {run_id}\n" in during["stderr"]
    assert rig.engines[-1].run_request is not None
    assert rig.engines[-1].run_request.run_id == run_id


def test_run_id_line_follows_the_progress_mode(tmp_path: Path) -> None:
    # AC66, amendment B-664: plain prints `run id: <id>`, json prints one run_id object, off prints nothing.
    import json
    from typing import Any

    from helpers.cli_deps import WORKFLOW, FakePorts, Rig

    from eng_harness.cli import ExitCode

    def stub_builder(*args: Any, **kwargs: Any) -> Any:
        return FakePorts([])

    for mode in ("plain", "json", "off"):
        rig = Rig(tmp_path / mode)
        argv = ["run", WORKFLOW, "--no-wait", "--no-report", "--progress", mode]
        assert rig.main(*argv, port_builder=stub_builder) == ExitCode.OK, rig.err.getvalue()
        [run_id] = rig.run_ids()
        first = rig.err.getvalue().splitlines()[0] if rig.err.getvalue() else ""
        if mode == "plain":
            assert first == f"run id: {run_id}"
        elif mode == "json":
            line = json.loads(first)
            assert (line["event"], line["run_id"]) == ("run_id", run_id)
            assert line["at"].startswith("2026-01-01T00:00:00.")
        else:
            assert "run id" not in rig.err.getvalue()
