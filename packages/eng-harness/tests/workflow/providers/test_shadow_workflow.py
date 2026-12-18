"""Shadow-mode workflow tests (spec 0009 AC31 to AC34, AC48; plan 0009 T10b)."""

import asyncio
import time
from collections.abc import Iterator, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import Workspace
from fakes.decision_providers import FakeDecisionProvider, FakeLLMProvider
from fakes.ports import FakeBasisPort, FakeCalcPort
from fakes.recorded_providers import (
    INFO,
    RecordedDecisionProvider,
    RecordedLLMProvider,
)
from pydantic import BaseModel, ConfigDict
from workflows.ctx_flows import flow
from workflows.rig import Rig, make_rig, request

from eng_harness.block import BlockDef, Registry
from eng_harness.ctx import DecisionRequest
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import Label, PointRegistry, decision_point
from eng_harness.decisions._policy import DecisionPolicy, DecisionSettings
from eng_harness.decisions.interfaces import (
    ChoiceAnswer,
    LLMAnswer,
    ProviderError,
    ProviderErrorCode,
    ProviderFailure,
    ProviderRequest,
)
from eng_harness.decisions.types import Pick, RuleBasis, rule
from eng_harness.engine import Engine, EnginePorts, EngineSettings, RunStatus, rule_guard
from eng_harness.engine import _decide as decide_module
from eng_harness.journal import _events as ev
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


def _assemble(
    workspace: Workspace,
    tables: Mapping[str, Any] | None = None,
    settings: DecisionSettings | None = None,
    policies: Mapping[str, DecisionPolicy] | None = None,
) -> DecisionRuntime:
    config = load_providers_config(TABLES if tables is None else tables)
    return assemble_decision_runtime(config, settings or DecisionSettings(), workspace, policies or {})


def _provider_entries(node: object) -> list[dict[str, Any]]:
    """Every provider entry (a mapping with `tier` and `status`) under `node`, whatever the summary's shape."""
    if isinstance(node, Mapping):
        found: list[dict[str, Any]] = [dict(node)] if "tier" in node and "status" in node else []
        for value in node.values():
            found += _provider_entries(value)
        return found
    if isinstance(node, list):
        return [entry for item in node for entry in _provider_entries(item)]
    return []


def _engine(
    rig: Rig,
    workflow: BlockDef[Any, Any],
    stores: list[LabelStore],
    runtime: DecisionRuntime,
    *,
    engine_settings: EngineSettings | None = None,
) -> tuple[Engine, Cascade]:
    settings = engine_settings or EngineSettings()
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


def test_timeouts_fall_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]) -> None:
    """AC31: slow providers time out according to tier policies; suggestions have outcome timeout, run does not stop."""
    model = RecordedDecisionProvider(delayed=True)
    llm = RecordedLLMProvider(delayed=True)
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm)

    rig = make_rig(tmp_path)
    policy = DecisionPolicy(llm=True, timeout_ms_model=50, timeout_ms_llm=50)
    runtime = _assemble(rig.workspace, policies={"pick_action": policy})
    assert runtime.model is not None
    assert runtime.llm is not None

    async def _ask_timeouts(ctx: Any) -> list[str]:
        await ctx.decide("pick_action", Action, State(failing=False), [enlarge], policy)
        return []

    engine, _ = _engine(rig, flow(_ask_timeouts), stores, runtime)
    t0 = time.monotonic()
    paused = asyncio.run(engine.start(request()))
    elapsed = time.monotonic() - t0

    assert paused.status is RunStatus.PAUSED
    assert elapsed < 5.0
    shown = rig.inputs.presented[-1]
    pending_row = stores[0].get_pending(shown.request_id)
    assert pending_row is not None
    item = pending_row.screen.items[0]
    outcomes = {s.tier: s.outcome for s in item.suggestions}
    assert outcomes.get(2) == "timeout"
    assert outcomes.get(3) == "timeout"


def test_one_screen_with_both_suggestions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]
) -> None:
    """AC32: shadow mode queries both providers, shows one screen with both suggestions."""
    model = RecordedDecisionProvider()
    llm = RecordedLLMProvider()
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm)

    rig = make_rig(tmp_path)
    runtime = _assemble(rig.workspace)
    assert runtime.model is not None
    assert runtime.llm is not None

    engine, _ = _engine(rig, flow(_ask_both), stores, runtime)
    paused = asyncio.run(engine.start(request()))
    assert paused.status is RunStatus.PAUSED
    assert len(model.requests) == 1
    assert len(llm.requests) == 1
    assert len(rig.inputs.presented) == 1

    shown = rig.inputs.presented[-1]
    pending_row = stores[0].get_pending(shown.request_id)
    assert pending_row is not None
    item = pending_row.screen.items[0]
    assert len(item.suggestions) == 2
    by_tier = {s.tier: s for s in item.suggestions}
    assert by_tier[2].outcome == "shadow"
    assert by_tier[2].confidence is not None
    assert by_tier[3].outcome == "shadow"
    assert by_tier[3].reasoning is not None

    _answer(rig, "rebar")
    done = asyncio.run(engine.resume(paused.run_id))
    assert done.status is RunStatus.COMPLETED

    events = [e.payload for e in rig.events(paused.run_id) if isinstance(e.payload, ev.DecisionMade)]
    assert len(events) == 1
    assert events[0].decided_by == "engineer:ada"
    assert events[0].choice == "rebar"

    labels = stores[0].read("pick_action")
    assert len(labels) == 1
    assert labels[0].label == "rebar"
    assert labels[0].engineer == "ada"
    assert len(labels[0].suggestions) == 2


class _CountingDecision(FakeDecisionProvider):
    """Counts the batch calls, so a test can tell one batched request from several single ones."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.batch_calls = 0

    async def batch(self, requests: Sequence[ProviderRequest]) -> Sequence[ChoiceAnswer | ProviderFailure]:
        self.batch_calls += 1
        return await super().batch(requests)


class _Gauge:
    def __init__(self) -> None:
        self.now = 0
        self.most = 0

    async def pass_through(self) -> None:
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.01)
        self.now -= 1


class _GaugedLLM(FakeLLMProvider):
    def __init__(self, gauge: _Gauge, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._gauge = gauge

    async def decide(self, request: ProviderRequest) -> LLMAnswer:
        await self._gauge.pass_through()
        return await super().decide(request)


def test_decide_many_one_batched_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]
) -> None:
    """AC33: decide_many batches tier 2, bounds tier 3 concurrency, and shows one screen for all calls."""
    model = _CountingDecision(
        choices=[ChoiceAnswer(choice="enlarge", confidence=0.8)] * 3,
        info=INFO.model_copy(update={"supports_batch": True}),
    )
    gauge = _Gauge()
    llm = _GaugedLLM(
        gauge,
        answers=[LLMAnswer(choice="rebar", rationale="More rebar")] * 3,
        info=INFO,
    )
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm)

    rig = make_rig(tmp_path)
    runtime = _assemble(rig.workspace)
    assert runtime.model is not None
    assert runtime.llm is not None

    async def _batch_step(ctx: Any) -> list[Any]:
        policy = DecisionPolicy(llm=True)
        return cast(
            list[Any],
            await ctx.decide_many(
                [
                    DecisionRequest("pick_action", Action, State(failing=False), [enlarge], policy),
                    DecisionRequest("pick_action", Action, State(failing=False), [enlarge], policy),
                    DecisionRequest("pick_action", Action, State(failing=False), [enlarge], policy),
                ]
            ),
        )

    engine_settings = EngineSettings(max_concurrent_decisions=2)
    engine, _ = _engine(rig, flow(_batch_step), stores, runtime, engine_settings=engine_settings)

    paused = asyncio.run(engine.start(request()))
    assert paused.status is RunStatus.PAUSED

    assert model.batch_calls == 1
    assert len(model.requests) == 3
    assert len(llm.requests) == 3
    assert gauge.most <= engine_settings.max_concurrent_decisions

    assert len(rig.inputs.presented) == 1
    # The cascade stores one pending row per call request_id; all rows share one batch id and one screen (AC33).
    request_ids = [provider_request.request_id for provider_request in model.requests]
    assert len(set(request_ids)) == 3
    rows = [stores[0].get_pending(request_id) for request_id in request_ids]
    assert all(row is not None for row in rows)
    pending_rows = [row for row in rows if row is not None]
    assert len({row.batch_id for row in pending_rows}) == 1
    assert pending_rows[0].batch_id is not None
    assert all(row.screen == pending_rows[0].screen for row in pending_rows)
    screen_items = pending_rows[0].screen.items
    assert len(screen_items) == 3
    assert sorted(item.request_id for item in screen_items) == sorted(request_ids)
    for item in screen_items:
        assert len(item.suggestions) == 2


def test_provider_outage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]) -> None:
    """AC34: failing providers do not crash the run; failure codes appear as error/timeout suggestions."""
    failures = (
        ProviderErrorCode.NETWORK,
        ProviderErrorCode.TIMEOUT,
        ProviderErrorCode.AUTH,
        ProviderErrorCode.INVALID_OUTPUT,
    )
    for idx, code in enumerate(failures):
        model = FakeDecisionProvider(choices=[ProviderError(code)])
        llm = FakeLLMProvider(answers=[ProviderError(code)])
        monkeypatch.setattr(
            "eng_harness.providers._factory.build_jev_provider",
            lambda *args, m=model, **kwargs: m,
        )
        monkeypatch.setattr(
            "eng_harness.providers._factory.build_llm_provider",
            lambda *args, l_val=llm, **kwargs: l_val,
        )

        rig = make_rig(tmp_path / f"outage_{idx}")
        runtime = _assemble(rig.workspace)
        assert runtime.model is not None
        assert runtime.llm is not None

        engine, _ = _engine(rig, flow(_ask_both), stores, runtime)
        paused = asyncio.run(engine.start(request()))
        assert paused.status is RunStatus.PAUSED

        shown = rig.inputs.presented[-1]
        pending_row = stores[-1].get_pending(shown.request_id)
        assert pending_row is not None
        item = pending_row.screen.items[0]
        assert len(item.suggestions) == 2
        for s in item.suggestions:
            if code is ProviderErrorCode.TIMEOUT:
                assert s.outcome == "timeout"
            else:
                assert s.outcome == "error"
                assert s.error == f"ProviderError:{code.value}"

        _answer(rig, "enlarge")
        done = asyncio.run(engine.resume(paused.run_id))
        assert done.status is RunStatus.COMPLETED

        events = [e.payload for e in rig.events(paused.run_id) if isinstance(e.payload, ev.DecisionMade)]
        assert len(events) == 1
        assert events[0].suggestions == [s.model_dump(mode="json", by_alias=True) for s in item.suggestions]


def test_run_header_records_runtime_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]
) -> None:
    """AC48: run_started records summary; resume records updated summary when version changes."""
    model1 = RecordedDecisionProvider()
    llm1 = RecordedLLMProvider()
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model1)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm1)

    rig = make_rig(tmp_path)
    tables1 = {
        "decision": {**TABLES["decision"], "model_version": "v1"},
        "llm": {**TABLES["llm"], "model_version": "v1"},
    }
    runtime1 = _assemble(rig.workspace, tables=tables1)
    entries = _provider_entries(runtime1.summary)
    assert len(entries) == 2  # one per configured tier; the summary's shape is not fixed here
    assert all(entry["status"] == "ok" for entry in entries)

    engine1, _ = _engine(rig, flow(_ask_both), stores, runtime1)
    paused = asyncio.run(engine1.start(request()))
    assert paused.status is RunStatus.PAUSED

    header = rig.header(paused.run_id)
    assert header.decision_runtime == dict(runtime1.summary)

    tables2 = {
        "decision": {**TABLES["decision"], "model_version": "v2"},
        "llm": {**TABLES["llm"], "model_version": "v2"},
    }
    model2 = FakeDecisionProvider(info=INFO.model_copy(update={"version": "v2"}))
    llm2 = FakeLLMProvider(info=INFO.model_copy(update={"version": "v2"}))
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model2)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm2)

    runtime2 = _assemble(rig.workspace, tables=tables2)
    engine2, _ = _engine(rig, flow(_ask_both), stores, runtime2)
    _answer(rig, "rebar")
    done = asyncio.run(engine2.resume(paused.run_id))
    assert done.status is RunStatus.COMPLETED

    resumes = [e.payload for e in rig.events(paused.run_id) if isinstance(e.payload, ev.RunResumed)]
    assert len(resumes) == 1
    assert resumes[0].decision_runtime == dict(runtime2.summary)
    assert resumes[0].decision_runtime != header.decision_runtime  # AC48: the model_version change gives a new summary

    journal = b"".join(
        path.read_bytes() for path in (rig.workspace.root / "runs" / paused.run_id).rglob("*") if path.is_file()
    )
    for needle in (KEY_REF, HOST, "https://"):
        assert needle.encode() not in journal


def test_the_shadow_suggestions_are_shown_read_only_beside_the_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[LabelStore]
) -> None:
    """Lane 22 (decided for v1): each suggestion a model made in shadow is read-only evidence on the engineer's
    decision screen, labelled as not used, with its choice, confidence and provider (and the rationale of the language
    model); the engineer's question has no default, so nothing is chosen for the engineer."""
    from eng_harness.engine._decide import SHADOW_LABEL

    model = RecordedDecisionProvider()
    llm = RecordedLLMProvider()
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *args, **kwargs: model)
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *args, **kwargs: llm)
    rig = make_rig(tmp_path)
    engine, _ = _engine(rig, flow(_ask_both), stores, _assemble(rig.workspace))
    paused = asyncio.run(engine.start(request()))
    assert paused.status is RunStatus.PAUSED
    shown = rig.inputs.presented[-1]
    props = cast(dict[str, Any], shown.fields_schema["properties"])
    item = stores[0].get_pending(shown.request_id)
    assert item is not None
    suggestions = item.screen.items[0].suggestions
    evidence = {name: prop for name, prop in props.items() if prop.get("x-eng-evidence")}
    shadow = [prop for prop in evidence.values() if prop["title"] == SHADOW_LABEL]
    assert len(shadow) == len([s for s in suggestions if s.outcome == "shadow" and s.choice is not None]) == 2
    for suggestion in suggestions:
        text = next(prop["default"] for prop in shadow if f"by {suggestion.by}" in prop["default"])
        assert f"({suggestion.choice})" in text
        assert prop_read_only(props, text)
        if suggestion.confidence is not None:
            assert f"confidence {suggestion.confidence:.2f}" in text
        if suggestion.reasoning:
            assert suggestion.reasoning in text
    questions = [prop for prop in props.values() if "enum" in prop]
    assert questions
    assert all("default" not in prop for prop in questions)  # never preselected


def prop_read_only(props: dict[str, Any], text: str) -> bool:
    return any(prop.get("default") == text and prop.get("readOnly") is True for prop in props.values())
