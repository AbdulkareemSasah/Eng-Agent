"""The `CliDeps` defaults bound to the merged real implementations (spec 0006 AC62; plan 0006 T18a).

The port builder default is not checked here: plan 0006 T18b binds it. The calc-port factory default is plan 0006
T18c (amendment B-655, spec Q25).
"""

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
