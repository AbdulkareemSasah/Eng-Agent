"""Lane 15: the Activity tab as one timeline (tool calls, program messages, audit entries, newest first),
its actor and program filters, and the raw data behind Details."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User

from eng_ui.catalog import catalog
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.engineering import HostMessage, RunEngineering, Severity, ToolCall
from eng_ui.gateway import AuditEntry, PermissionMode, StepState, StepView
from eng_ui.i18n import Lang
from eng_ui.screens.run_activity import build_timeline, filter_timeline

pytestmark = pytest.mark.anyio

BASE = datetime(2026, 12, 16, 8, 48, tzinfo=UTC)  # the demo run's seeded start (run-demo-1, step s1)


def _call(at: datetime, tool: str, ms: int, *, ok: bool = True, role: str = "executor") -> ToolCall:
    result = '{"revision": 6}' if ok else '{"error": {"code": "TIMEOUT", "retryable": true}}'
    return ToolCall(
        f"call-{tool}", at, "etabs-mcp", tool, "read", ms, ok, '{"model_id": "demo-model"}', result, "s1", role
    )


def _sample() -> tuple[RunEngineering, tuple[AuditEntry, ...], tuple[StepView, ...]]:
    engineering = RunEngineering(
        "run-demo-1",
        messages=(HostMessage("ETABS", Severity.WARNING, "demo: a member moved", "demo-B1", "", "s1"),),
        tool_calls=(
            _call(BASE + timedelta(seconds=10), "etabs_get_model_status", 210),
            _call(BASE + timedelta(minutes=5), "etabs_get_joint_reactions", 30000, ok=False, role="leader"),
        ),
    )
    audit = (
        AuditEntry(BASE + timedelta(minutes=2), "run-demo-1", "journal", "answer", "approved apr-1 by eng"),
        AuditEntry(BASE + timedelta(minutes=3), "run-demo-1", "safe-mcp", "event", "safe cross-check done"),
    )
    steps = (StepView("s1", "Read model", StepState.DONE, started_at=BASE),)
    return engineering, audit, steps


def _readable(server: str, tool: str) -> str:
    """The catalog's own words for a tool: its description's first sentence, as the catalog holds it."""
    found = catalog(server)
    assert found is not None
    entry = next(t for t in found.tools if t.name == tool)
    return entry.description.strip().split(". ")[0].rstrip(".")


def test_timeline_merges_newest_first() -> None:
    engineering, audit, steps = _sample()
    timeline = build_timeline(engineering, audit, steps)
    assert [(e.actor, e.program) for e in timeline] == [
        ("agent", "ETABS"),
        ("harness", "SAFE"),
        ("engineer", ""),
        ("agent", "ETABS"),
        ("programs", "ETABS"),
    ]
    failed, _safe, _answer, done, message = timeline
    assert (failed.ok, failed.error, failed.role) == (False, "TIMEOUT", "leader")
    assert done.tool == _readable("etabs-mcp", "etabs_get_model_status")
    assert message.text == "demo: a member moved"
    assert message.at == BASE  # its step's journaled start, copied


def test_timeline_filters_by_actor_and_program() -> None:
    engineering, audit, steps = _sample()
    timeline = build_timeline(engineering, audit, steps)
    assert [e.text for e in filter_timeline(timeline, actor="programs")] == ["demo: a member moved"]
    assert [e.text for e in filter_timeline(timeline, actor="engineer")] == ["approved apr-1 by eng"]
    assert [e.text for e in filter_timeline(timeline, program="SAFE")] == ["safe cross-check done"]
    assert len(filter_timeline(timeline, actor="agent", program="ETABS")) == 2
    assert filter_timeline(timeline, actor="agent", program="SAFE") == []
    assert len(filter_timeline(timeline)) == len(timeline)


def test_an_undated_message_sorts_last_and_shows_no_time() -> None:
    engineering = RunEngineering(
        "run-x", messages=(HostMessage("ETABS", Severity.INFO, "demo: no step", "", "", "s9"),)
    )
    timeline = build_timeline(engineering, (), ())
    assert timeline[0].at is None


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _texts(user: User) -> list[str]:
    return [str(e.text) for e in user.find(marker="activity-text").elements if isinstance(e, ui.label)]


def _ordered_texts(user: User, count: int) -> list[str]:
    """Each row's line by its timeline index (activity-0, activity-1, ...), not by element-id order."""
    texts: list[str] = []
    for index in range(count):
        row = user.find(marker=f"activity-{index}").elements.pop()
        lines = [str(e.text) for e in row.descendants() if isinstance(e, ui.label) and "eng-body" in e.classes]
        assert len(lines) == 1, (index, lines)
        texts.append(lines[0])
    return texts


@pytest.fixture
def sampled(gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch) -> DemoGateway:
    engineering, audit, _steps = _sample()
    monkeypatch.setattr(gateway, "run_engineering", lambda _run_id: engineering)
    monkeypatch.setattr(gateway, "audit", lambda _run_id=None: audit)
    return gateway


async def test_activity_tab_is_one_timeline(user: User, sampled: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see(marker="activity-timeline")
    for marker in ("tab-programs", "tab-agent", "tab-audit"):
        assert user.find(marker=marker).elements, marker
    # the tab panel is built on open; click through to it as an engineer would
    user.find(marker="tab-activity").click()
    await _settle()
    assert _ordered_texts(user, 5) == [
        f"{_readable('etabs-mcp', 'etabs_get_joint_reactions')} on ETABS failed: TIMEOUT",
        "safe cross-check done",
        "approved apr-1 by eng",
        f"{_readable('etabs-mcp', 'etabs_get_model_status')} on ETABS: done in 210 ms",
        "demo: a member moved",
    ]


async def test_activity_filters_on_the_loaded_timeline(user: User, sampled: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    user.find(marker="tab-activity").click()
    await _settle()
    _set(user, "activity-filter-actor", "programs")
    await _settle()
    assert _texts(user) == ["demo: a member moved"]
    _set(user, "activity-filter-actor", "all")
    await _settle()
    _set(user, "activity-filter-program", "SAFE")
    await _settle()
    assert _texts(user) == ["safe cross-check done"]
    _set(user, "activity-filter-program", "ETABS")
    _set(user, "activity-filter-actor", "engineer")
    await _settle()
    await user.should_see(marker="activity-none")


async def test_raw_arguments_stay_behind_details(user: User, sampled: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    user.find(marker="tab-activity").click()
    await _settle()
    assert all('{"model_id"' not in text for text in _texts(user))
    details = user.find(marker="activity-details-0").elements.pop()
    assert isinstance(details, ui.expansion)
    assert not details.value  # folded until opened
    inside = [str(e.text) for e in details.descendants() if isinstance(e, ui.label)]
    assert any('{"model_id": "demo-model"}' in text for text in inside)
    assert any("call-etabs_get_joint_reactions" in text for text in inside)


async def test_an_empty_timeline_says_so(user: User, monkeypatch: pytest.MonkeyPatch, ctx: UiContext) -> None:
    monkeypatch.setattr(ctx.gateway, "run_engineering", lambda _run_id: RunEngineering("run-demo-1"))
    monkeypatch.setattr(ctx.gateway, "audit", lambda _run_id=None: ())
    await user.open("/runs/run-demo-1")
    user.find(marker="tab-activity").click()
    await _settle()
    await user.should_see(marker="activity-empty")
    await user.should_see("Nothing has happened in this run yet")


def test_activity_labels_exist_in_both_languages(ctx: UiContext) -> None:
    langs: tuple[Lang, ...] = ("ar", "en")
    for lang in langs:
        ctx.lang = lang
        for key in ("activity.empty", "activity.filter_actor", "activity.actor.harness", "activity.tool_done"):
            assert ctx.tr(key) != key
    ctx.lang = "ar"
    assert "تشغيل" in ctx.tr("activity.empty")


Starter = Callable[..., str]


async def test_a_started_run_keeps_its_timeline(user: User, gateway: DemoGateway, start: Starter) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    user.find(marker="tab-activity").click()
    await _settle()
    assert user.find(marker="activity-timeline").elements
