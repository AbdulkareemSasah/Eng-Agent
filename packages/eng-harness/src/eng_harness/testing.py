"""A test kit: the real engine over fakes, for tests of a caller such as the desktop interface (ADR-0008, Proposed).

Purpose: let a package that may not import the harness's own tests drive a real run, through `eng_harness.runs`, with
no host program, no network and no process. The kit holds one test workflow (`KIT_WORKFLOW`) in a registry of its
own: it is never returned by `eng_harness.block.discover()`, `runs.production_services()` or the shipped listings, and
no other module of `eng_harness` imports this one. A kit run is a test run, never an engineering result:

- its journal header's `decision_runtime` is `KIT_MARKER` (`{"test_kit": true}`), recorded by the engine as given;
- a production run class is refused (`RunRefusedError`, `refused`): the kit makes trial runs only;
- its ports start no process, open no socket and read no credential store; its host refuses every host call (the
  test workflow makes none). Importing the kit loads the harness, whose other modules import such libraries.

The test workflow asks, in the order of `KitInput.steps`: an approval of kind `change_set` (`KitStep.APPROVAL`), one
data request of kind `block` for `KitValues` (`KitStep.DATA`) and the engineer's sign-off (`KitStep.SIGN_OFF`); with
no steps it completes at once. A choice (`engine.in_flight`, `engine.host_state`) arises only around a host write, so
the kit builds one with `kit_choice_request` for tests of a choice screen and its answer, without a run.

Units: none. Errors: as `eng_harness.runs`; `RuntimeError` from a fake port the test workflow does not call.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from eng_contract.envelope import Envelope
from eng_contract.ids import Clock, IdSource, SystemClock, SystemIdSource
from eng_contract.store import ResultStore, Workspace
from pydantic import BaseModel, ConfigDict, JsonValue

from eng_harness.basis import FieldSpec
from eng_harness.block import Registry, WorkflowDef, workflow
from eng_harness.cli._config import HarnessConfig, load_config
from eng_harness.cli._runlayer import RefusalKind, RunRefusedError
from eng_harness.cli._wiring import EngineFactory, default_engine_factory
from eng_harness.ctx import ApprovalKind, Preview, PreviewItem
from eng_harness.decisions.types import DecisionPolicy
from eng_harness.engine._inputs import Question, build_request, choice_schema
from eng_harness.ports import CalcInfo, DecisionPort, InputRequest, RunClass, ServerCheck
from eng_harness.providers import DecisionRuntime, ProvidersConfig, load_providers_config

KIT_WORKFLOW = "testing_kit"
KIT_MARKER: Mapping[str, JsonValue] = {"test_kit": True}
_NO_HOST = "the test kit has no host program"


class KitStep(StrEnum):
    """One request the test workflow makes, in the order given."""

    APPROVAL = "approval"  # an approval of kind change_set with one item
    DATA = "data"  # a data request (kind block) for `KitValues`
    SIGN_OFF = "sign_off"  # the engineer's sign-off


class KitInput(BaseModel):
    """The test workflow's input: the requests it makes, in order (none: it completes at once)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: tuple[KitStep, ...] = ()


class KitValues(BaseModel):
    """What the data request of `KitStep.DATA` asks for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str


class KitOutput(BaseModel):
    """The test workflow's output; `label` is the data answer when one was asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    test_kit: bool = True
    label: str | None = None


@workflow(name=KIT_WORKFLOW, version=1, description="Test kit workflow: a test run, never an engineering result.")
async def testing_kit(ctx: Any, inp: KitInput) -> KitOutput:
    """Make the requests of `inp.steps` in order; no host call, no calc, no decision."""
    label: str | None = None
    for step in inp.steps:
        if step is KitStep.APPROVAL:
            item = PreviewItem(id="kit_change", label="Test kit change (not an engineering change)", refs=())
            await ctx.approve("Test kit: approve the change", Preview(items=(item,), diff_ref=None, models=()))
        elif step is KitStep.DATA:
            label = (await ctx.ask(KitValues, title="Test kit: give a label")).answer.label
        else:
            await ctx.approve(
                "Test kit: sign off the test run",
                Preview(items=(), diff_ref=None, models=()),
                kind=ApprovalKind.SIGN_OFF,
            )
    return KitOutput(label=label)


def kit_registry() -> Registry:
    """A registry with the test workflow only, built for the caller; the shipped registry never holds it."""
    return Registry([testing_kit])


class _NoHostPorts:
    """Tool and host ports that start nothing: no tool is released, no server is checked, every host call fails."""

    tool_port: _NoHostPorts
    host_port: _NoHostPorts

    def __init__(self) -> None:
        self.tool_port = self.host_port = self

    async def __aenter__(self) -> _NoHostPorts:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def unreleased_tools(self) -> Mapping[str, str]:
        return {}

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        return []

    async def started_instances(self, host_key: str) -> list[Any]:
        return []

    async def close_started(self, host_key: str, instances: Sequence[Any]) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"{_NO_HOST}: {name} is not available")


class _KitCalc:
    """A calc port with no calc; the kit's runs are trial runs."""

    def __init__(self, run_class: RunClass) -> None:
        self._run_class = run_class

    @property
    def run_class(self) -> RunClass:
        return self._run_class

    def describe(self, calc_id: str) -> CalcInfo:
        raise RuntimeError(f"the test kit has no calc {calc_id}")

    def run(self, calc_id: str, args: Mapping[str, JsonValue]) -> Envelope:
        raise RuntimeError(f"the test kit has no calc {calc_id}")

    def preflight(self, calc_ids: Sequence[str]) -> list[Any]:
        return []


class _KitDecisions:
    """A decision port that marks the run as a test run in its journal header and decides nothing."""

    async def decide(self, call: Any) -> Any:
        raise RuntimeError("the test kit decides nothing")

    async def decide_many(self, calls: Sequence[Any]) -> list[Any]:
        raise RuntimeError("the test kit decides nothing")

    def runtime_summary(self) -> Mapping[str, JsonValue]:
        return dict(KIT_MARKER)


def _ports(
    config: HarnessConfig, workspace: Workspace, store: ResultStore, run_folder: Callable[[], Path], clock: Clock,
    ids: IdSource, *, files: Mapping[str, Path], visible: bool,
) -> _NoHostPorts:  # fmt: skip
    return _NoHostPorts()


def _calc(
    config: HarnessConfig, workspace: Workspace, store: ResultStore, run_class: RunClass, clock: Clock, ids: IdSource
) -> _KitCalc:
    if run_class is RunClass.PRODUCTION:
        raise RunRefusedError(RefusalKind.REFUSED, "the test kit makes trial runs only: a production run is refused")
    return _KitCalc(run_class)


def _assemble(
    providers: ProvidersConfig, settings: Any, workspace: Workspace, policies: Mapping[str, DecisionPolicy]
) -> DecisionRuntime:
    return DecisionRuntime()  # no provider, no credential store, no network


def _decisions(
    runtime: DecisionRuntime, config: HarnessConfig, workspace: Workspace, clock: Clock, ids: IdSource
) -> DecisionPort:
    return _KitDecisions()


def _basis_fields(flow: WorkflowDef[Any, Any]) -> Sequence[FieldSpec]:
    return flow.basis_fields


@dataclass(frozen=True)
class KitServices:
    """The `eng_harness.runs.RunServices` of the kit: the real engine, the kit registry and the fakes above."""

    clock: Clock = field(default_factory=SystemClock)
    ids: IdSource = field(default_factory=lambda: SystemIdSource(SystemClock()))
    engine_factory: EngineFactory = default_engine_factory
    workflow_registry: Registry | None = field(default_factory=kit_registry)
    port_builder: Any = _ports
    calc_port_factory: Any = _calc
    providers_loader: Callable[[Mapping[str, Any] | None], ProvidersConfig] = load_providers_config
    decision_assembler: Any = _assemble
    point_policies: Mapping[str, DecisionPolicy] | None = field(default_factory=dict)
    decision_port_factory: Any = _decisions
    basis_fields_of: Any = _basis_fields


def kit_services(*, clock: Clock | None = None, ids: IdSource | None = None) -> KitServices:
    """The kit's services; `clock` and `ids` default to the system's (pass seeded ones for repeatable runs)."""
    clock = clock or SystemClock()
    return KitServices(clock=clock, ids=ids or SystemIdSource(clock))


def write_kit_config(folder: Path) -> Path:
    """Write a minimal `harness.toml` into `folder` (which must exist) and return its path; nothing else is written.

    It holds the test engineer's name and no secret, server or provider. An existing file is never overwritten, and a
    file the harness refuses is removed before the error is raised.

    Raises:
        FileExistsError: `folder` already has a `harness.toml`.
        NotADirectoryError: `folder` is not a directory.
    """
    if not folder.is_dir():
        raise NotADirectoryError(str(folder))
    path = folder / "harness.toml"
    with path.open("x", encoding="utf-8") as file:
        file.write("# Test kit configuration (eng_harness.testing), written for tests only.\n[engine]\n")
        file.write('engineer = "Test Engineer"\n')
    try:
        load_config(path)  # the harness's own validation
    except BaseException:
        path.unlink(missing_ok=True)  # leave nothing the harness refused
        raise
    return path


def kit_choice_request(
    kind: Literal["engine.in_flight", "engine.host_state", "engine.escalation", "engine.decision"],
    *, request_id: str = "kit_choice", options: tuple[str, ...] = ("yes", "no"),
) -> InputRequest:  # fmt: skip
    """A choice request of `kind` with one question (`answer`), as the engine builds it, for a choice screen's tests."""
    question = Question(name="answer", prompt="Test kit question", options=options)
    return build_request(kit_services().ids, request_id, kind, "Test kit choice", choice_schema([question]))


__all__ = [
    "KIT_MARKER",
    "KIT_WORKFLOW",
    "KitInput",
    "KitOutput",
    "KitServices",
    "KitStep",
    "KitValues",
    "kit_choice_request",
    "kit_registry",
    "kit_services",
    "write_kit_config",
]
