"""Provider replay and resume behavior (spec 0009 AC35; plan 0009 T10b)."""

import asyncio
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import Workspace
from fakes.ports import FakeBasisPort, FakeCalcPort
from fakes.recorded_providers import RecordedDecisionProvider, RecordedLLMProvider
from pydantic import BaseModel, ConfigDict
from workflows.ctx_flows import flow
from workflows.rig import Rig, make_rig, request

from eng_harness.block import BlockDef, Registry
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import Label, PointRegistry, decision_point
from eng_harness.decisions._policy import DecisionPolicy, DecisionSettings
from eng_harness.decisions.types import Pick, RuleBasis, rule
from eng_harness.engine import Engine, EnginePorts, EngineSettings, RunStatus, rule_guard
from eng_harness.engine import _decide as decide_module
from eng_harness.ports import InputAnswer
from eng_harness.providers import (
    DecisionRuntime,
    assemble_decision_runtime,
    load_providers_config,
)

KEY_REF = "-".join(("ref", "secret", "name"))
HOST = "endpoint-host.example.test"
TABLES = {
    "decision": {
        "base_url": f"https://{HOST}/v1",
        "model": "vendor/model-x",
        "model_version": "2026-01",
        "key_ref": KEY_REF,
        "request_timeout_ms": 1500,
    },
    "llm": {
        "base_url": f"https://{HOST}/v1",
        "model": "vendor/model-y",
        "model_version": "2026-02",
        "key_ref": KEY_REF,
        "request_timeout_ms": 20000,
        "max_output_tokens": 64,
    },
}


class Action(StrEnum):
    DEEPEN = "deepen"  # the option of the synthetic recordings (tests/data/recordings/providers/synthetic.json)
    ENLARGE = "enlarge"
    REBAR = "rebar"


class State(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    failing: bool
    member: Label = "Column C7"


ACTION = decision_point(name="pick_action", version=1, title="Pick an action", options=Action, state=State)(object)


@rule(id="pick_action.enlarge", version=1, point="pick_action", rationale="Enlarge when the check fails.")
def enlarge(state: State, basis: RuleBasis) -> Pick[Action] | None:
    return Pick(Action.ENLARGE) if state.failing else None


@pytest.fixture(autouse=True)
def registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decide_module, "points", lambda: PointRegistry([ACTION]))


@pytest.fixture
def stores() -> Iterator[list[LabelStore]]:
    opened: list[LabelStore] = []
    yield opened
    for store in opened:
        store.close()


def _assemble(workspace: Workspace) -> DecisionRuntime:
    config = load_providers_config(TABLES)
    return assemble_decision_runtime(config, DecisionSettings(), workspace, {})


def _engine(
    rig: Rig,
    workflow: BlockDef[Any, Any],
    stores: list[LabelStore],
    runtime: DecisionRuntime,
) -> tuple[Engine, Cascade]:
    settings = EngineSettings()
    decisions = DecisionSettings()
    clock = FixedClock(1_767_225_600_000, 1)
    labels = LabelStore(rig.workspace.root, decisions, clock, SeededIdSource(b"labels", clock))
    stores.append(labels)
    cascade = Cascade(
        PointRegistry([ACTION]),
        decisions,
        labels,
        clock=rig.clock,
        monotonic=lambda: 0.0,
        rule_guard=rule_guard,
        model=runtime.model,
        llm=runtime.llm,
        max_concurrent_decisions=settings.max_concurrent_decisions,
        runtime=runtime.summary,
    )
    ports = EnginePorts(
        tool=rig.host,
        host=rig.host,
        calc=FakeCalcPort(rig.run_class, rig.calc_infos),
        basis=FakeBasisPort(rig.bases),
        approvals=rig.approvals,
        inputs=rig.inputs,
        decision=cascade,
    )
    engine = Engine(rig.workspace, Registry([workflow]), ports, rig.store, settings, rig.clock, rig.ids)
    return engine, cascade


def _answer(rig: Rig, option: str) -> None:
    shown = rig.inputs.presented[-1]
    props = cast(dict[str, Any], shown.fields_schema["properties"])
    choices = {name: option for name, prop in props.items() if "enum" in prop}
    answer = InputAnswer(
        request_id=shown.request_id, shown_sha256=shown.fields_schema_sha256, choices=choices, by="engineer:ada"
    )
    rig.inputs.script(shown.request_id, answer)


async def _ask_both(ctx: Any) -> list[str]:
    await ctx.decide("pick_action", Action, State(failing=False), [enlarge], DecisionPolicy(llm=True))
    return []


def test_resume_does_not_requery_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]
) -> None:
    """AC35: killed run resumes without requerying providers; replayed run makes zero provider requests."""
    model = RecordedDecisionProvider()
    llm = RecordedLLMProvider()
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm)

    rig = make_rig(tmp_path)
    runtime = _assemble(rig.workspace)
    assert runtime.model is not None
    assert runtime.llm is not None

    workflow = flow(_ask_both)
    engine1, _ = _engine(rig, workflow, stores, runtime)

    paused = asyncio.run(engine1.start(request()))
    assert paused.status is RunStatus.PAUSED
    assert len(model.requests) == 1
    assert len(llm.requests) == 1
    first_prompt = rig.inputs.presented[-1]

    # Killed while engineer prompt is pending, then resumed
    engine2, _ = _engine(rig, workflow, stores, runtime)
    resumed = asyncio.run(engine2.resume(paused.run_id))
    assert resumed.status is RunStatus.PAUSED
    assert len(model.requests) == 1
    assert len(llm.requests) == 1
    assert resumed.pending == paused.pending
    assert [r.request_id for r in rig.inputs.presented] == [first_prompt.request_id, first_prompt.request_id]

    _answer(rig, "rebar")
    done = asyncio.run(engine2.resume(paused.run_id))
    assert done.status is RunStatus.COMPLETED

    # Replayed run: zero provider requests
    replay_model = RecordedDecisionProvider()
    replay_llm = RecordedLLMProvider()
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: replay_model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: replay_llm)
    replay_runtime = _assemble(rig.workspace)

    engine3, _ = _engine(rig, workflow, stores, replay_runtime)
    replayed = asyncio.run(engine3.resume(paused.run_id))
    assert replayed.status is RunStatus.COMPLETED
    assert len(replay_model.requests) == 0
    assert len(replay_llm.requests) == 0
