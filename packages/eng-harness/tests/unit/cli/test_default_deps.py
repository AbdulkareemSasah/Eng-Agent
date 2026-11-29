"""The `CliDeps` defaults bound to the merged real implementations (spec 0006 AC62; plan 0006 T18a).

The port builder default is not checked here: plan 0006 T18b binds it. The calc-port factory default is plan 0006
T18c (amendment B-655, spec Q25).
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

    with pytest.raises(ConfigError) as caught:
        build_calc_port(HarnessConfig(), workspace, store, RunClass.PRODUCTION, clock, ids)
    assert caught.value.key == "calc.max_items"
