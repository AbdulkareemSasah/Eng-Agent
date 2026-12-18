"""Round five: what the engineer sees of the agent's engineering work during and after a run (changes, results against
limits, checks with their calculations and the calculation note, programs and revisions, the agent team's handoffs,
raw tool calls, assumptions, gates, timeline, quantities, schedules, alternatives), usage and cost at three levels,
and the leader and executor team."""

import asyncio
import math
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User

from eng_ui import demo_engineering as eng
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.engineering import (
    Actor,
    Budget,
    BudgetPeriod,
    CheckStatus,
    Price,
    RevisionRole,
    TeamPreset,
    UsageRecord,
    cost_of,
    grand_total,
    totals,
)
from eng_ui.gateway import GatewayError, NoticeKind, PermissionMode, ProviderRole, RunState
from eng_ui.screens.run_engineering import NEAR_LIMIT, attention_first, calc_note_html, check_line, ratio_state

pytestmark = pytest.mark.anyio
KEY = re.compile(r"^[a-z_]+(\.[a-z_]+)+$")


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


# The run page has four tabs; an old tab name opens the new tab holding its section (marked ``tab-<name>`` there).
_NEW_TAB = {
    "changes": "deliverables",
    "results": "deliverables",
    "checks": "deliverables",
    "quantities": "deliverables",
    "programs": "activity",
    "agent": "activity",
    "skills": "activity",
}


async def _tab(user: User, name: str) -> None:
    user.find(marker=f"tab-{_NEW_TAB.get(name, name)}").click()
    await _settle()


# ---- demo numbers ----------------------------------------------------------------------------------------------------
def test_punching_trace_follows_its_formula() -> None:
    trace = eng.punching("demo-F", 500, 500, 1800, 1170.0)
    values = {s.symbol: float(s.value.replace(",", "")) for s in trace.steps}
    d = 500 - 75 - 16
    assert values["d"] == d
    assert values["b0"] == 4 * (500 + d)
    vc = 0.33 * math.sqrt(eng.FC)
    assert values["vc"] == pytest.approx(vc, abs=0.01)
    assert trace.status is CheckStatus.PASSED
    assert trace.ratio is not None
    assert trace.ratio < 1


def test_footing_numbers_agree_with_the_frame() -> None:
    pu, ps = eng.column_loads(1, 1, 1)
    e = eng.footing_design("run-x", datetime(2026, 12, 10, tzinfo=UTC))
    bearing = next(v for v in e.verdicts if v.check_id.endswith("bearing_pressure_service"))
    assert bearing.demand is not None
    assert bearing.capacity == eng.QA
    assert bearing.demand <= eng.QA
    punching = next(v for v in e.verdicts if v.check_id.endswith("punching_shear") and v.code == "ACI 318-14")
    assert punching.demand is not None
    assert 0 < punching.demand < pu
    assert ps < pu
    sbc = [v for v in e.verdicts if v.check_id.startswith("sbc304_2018.")]
    assert sbc
    assert all(v.status is CheckStatus.NEEDS_ENGINEER for v in sbc)
    chosen = [o for alt in e.alternatives for o in alt.options if o.chosen]
    assert len(chosen) == 1
    assert chosen[0].max_ratio <= 1


def test_column_design_shows_the_failing_member() -> None:
    e = eng.column_design("run-x", datetime(2026, 12, 10, tzinfo=UTC))
    failed = [v for v in e.verdicts if v.status is CheckStatus.FAILED]
    assert failed
    assert all((v.ratio or 0) > 1 for v in failed)
    assert all(v.check_id.count(".") == 2 for v in e.verdicts)


def test_ratio_band_is_display_only() -> None:
    assert ratio_state(None) == "idle"
    assert ratio_state(NEAR_LIMIT - 0.01) == "ok"
    assert ratio_state(NEAR_LIMIT) == "warn"
    assert ratio_state(1.0) == "warn"
    assert ratio_state(1.01) == "error"


def test_check_line_reads_like_a_calc_note() -> None:
    trace = eng.punching("demo-F", 500, 500, 1800, 1170.0)
    line = check_line(trace, "ACI 318-14")
    assert "≤" in line
    assert line.endswith("→ OK")
    assert "(ACI 318-14 22.6.5.2)" in line


def test_check_line_invents_no_code_and_no_sign() -> None:
    trace = replace(eng.punching("demo-F", 500, 500, 1800, 1170.0), status=CheckStatus.NEEDS_ENGINEER, clause="")
    line = check_line(trace, "")
    assert "ACI" not in line  # no code pack is named unless the verdict gives one
    assert "≤" not in line  # the sign follows only a pass or a failure
    assert ">" not in line.replace("→", "")
    bare = replace(trace, demand="", capacity="", status=None)
    assert check_line(bare, "") == "→ not given by the harness"


def test_calc_note_is_escaped_and_draft_until_signed(gateway: DemoGateway) -> None:
    ctx = UiContext(gateway=gateway, lang="en")
    detail = gateway.run("run-demo-2")
    assert detail is not None
    page = calc_note_html(ctx, detail, gateway.run_engineering("run-demo-2"))
    assert "Draft: not signed" in page
    assert "Demo data" in page
    signed = gateway.run("run-demo-6")
    assert signed is not None
    assert "Signed off by demo-engineer" in calc_note_html(ctx, signed, gateway.run_engineering("run-demo-6"))
    linked = UiContext(gateway=gateway, lang="ar", demo=False)
    arabic = calc_note_html(linked, signed, gateway.run_engineering("run-demo-6"))
    assert "dir='rtl'" in arabic
    assert "Demo data" not in arabic  # only the demo says it is the demo
    assert "بيانات تجريبية" not in arabic
    assert "مذكرة الحساب" in arabic


def test_usage_totals_and_unpriced_calls() -> None:
    at = datetime(2026, 12, 1, tzinfo=UTC)
    records = [
        UsageRecord(at, "r1", "s1", "leader", "a", "m", 1_000_000, 100_000),
        UsageRecord(at, "r1", "s2", "executor", "b", "m", 500_000, 0),
    ]
    prices = {"a": Price("a", "m", 3.0, 15.0)}
    assert cost_of(records[0], prices) == pytest.approx(4.5)
    assert cost_of(records[1], prices) is None
    total = grand_total(records, prices)
    assert total.cost == pytest.approx(4.5)
    assert total.unpriced == 1
    by_role = {t.key: t for t in totals(records, prices, "role")}
    assert by_role["executor"].unpriced == 1
    assert by_role["leader"].calls == 1


# ---- gateway ---------------------------------------------------------------------------------------------------------
def test_every_run_has_engineering_and_unknown_is_refused(gateway: DemoGateway) -> None:
    for run in gateway.runs():
        assert gateway.run_engineering(run.run_id).run_id == run.run_id
    with pytest.raises(GatewayError):
        gateway.run_engineering("run-none")


def test_prices_are_checked(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError):
        gateway.set_price(Price("demo-local", "m", -1, 1))
    with pytest.raises(GatewayError):
        gateway.set_price(Price("demo-local", "m", 1, 1, "US"))
    with pytest.raises(GatewayError):
        gateway.set_price(Price("demo-local", "m", 1, 1, "EUR"))  # the other prices are in USD
    with pytest.raises(GatewayError):
        gateway.set_price(Price("nobody", "m", 1, 1))
    gateway.set_price(Price("demo-local", "m", 0.1, 0.2))
    assert any(p.provider == "demo-local" for p in gateway.prices())
    gateway.clear_price("demo-local")
    assert all(p.provider != "demo-local" for p in gateway.prices())


def test_budget_is_checked_and_alerts(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError):
        gateway.set_budget(Budget(0))
    with pytest.raises(GatewayError):
        gateway.set_budget(Budget(10, warn_ratio=1.5))
    with pytest.raises(GatewayError):
        gateway.set_budget(Budget(10, currency="EUR"))
    gateway.set_budget(Budget(0.01, BudgetPeriod.MONTH))
    assert any(n.kind is NoticeKind.BUDGET and n.link == "/usage" for n in gateway.notices())
    gateway.set_budget(Budget(None))
    assert not any(n.kind is NoticeKind.BUDGET for n in gateway.notices())
    assert gateway.period_start(BudgetPeriod.DAY) > gateway.period_start(BudgetPeriod.WEEK)


def test_team_follows_the_language_model_role(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError):
        gateway.set_team(TeamPreset.LEADER_EXECUTOR, ["demo-local"], review=True)  # no leader yet
    gateway.assign_role(ProviderRole.LLM, "demo-messages")
    with pytest.raises(GatewayError):
        gateway.set_team(TeamPreset.LEADER_EXECUTOR, [], review=True)
    gateway.set_team(TeamPreset.LEADER_EXECUTOR, ["demo-local"], review=False)
    team = gateway.team()
    assert team.leader == "demo-messages"
    assert team.executors == ("demo-local",)
    assert not team.review
    assert team.provider_of(Actor.EXECUTOR) == "demo-local"
    assert team.provider_of(Actor.LEADER) == "demo-messages"
    with pytest.raises(GatewayError):
        gateway.assign_role(ProviderRole.LLM, "")  # the leader cannot go while the team needs it
    with pytest.raises(GatewayError):
        gateway.remove_provider("demo-local")  # an executor
    gateway.set_team(TeamPreset.SINGLE, ["demo-local"], review=True)
    assert gateway.team().executors == ()


def test_restore_revision(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError):
        gateway.restore_revision("run-demo-1", 5, "")
    with pytest.raises(GatewayError):
        gateway.restore_revision("run-demo-1", 99, "eng")
    gateway.restore_revision("run-demo-1", 5, "eng")
    e = gateway.run_engineering("run-demo-1")
    assert e.revisions[-1].role is RevisionRole.RESTORED
    assert not e.revisions[-1].restorable
    assert any(not p.in_sync for p in e.programs)
    run = gateway.start_run(
        "model_edit_cycle", "blank@0.1.0", "m.EDB", PermissionMode.TRIAL, {"demo_cover": "40"}, ("code", "model", "run")
    )
    detail = gateway.run(run)
    assert detail is not None
    assert detail.summary.state is RunState.RUNNING
    with pytest.raises(GatewayError):
        gateway.restore_revision(run, 1, "eng")


def test_a_running_run_records_its_work(gateway: DemoGateway) -> None:
    run = gateway.start_run(
        "model_edit_cycle", "blank@0.1.0", "m.EDB", PermissionMode.TRIAL, {"demo_cover": "40"}, ("code", "model", "run")
    )
    before = len(gateway.usage(run_id=run))
    gateway.advance(run)
    e = gateway.run_engineering(run)
    assert e.timeline
    assert len(gateway.usage(run_id=run)) > before
    assert e.active in (Actor.EXECUTOR, Actor.ENGINEER, None)


# ---- screens ---------------------------------------------------------------------------------------------------------
async def test_run_tabs_show_the_engineering(user: User) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see(marker="run-tabs")
    await user.should_see(marker="run-active")
    await _tab(user, "changes")
    await user.should_see(marker="changes-table")
    await user.should_see("demo-CB2")
    await _tab(user, "results")
    await user.should_see(marker="results-members")
    await user.should_see(marker="results-drifts")
    await user.should_see(marker="host-messages")
    await _tab(user, "programs")
    await user.should_see(marker="activity-timeline")
    await user.should_see(marker="activity-list")
    await user.should_see(marker="tab-programs")
    await _tab(user, "agent")
    await user.should_see(marker="tab-agent")
    await user.should_see(marker="activity-filter-actor")
    await user.should_see(marker="activity-filter-program")
    await _tab(user, "quantities")
    await user.should_see(marker="quantities")
    await _tab(user, "usage")
    await user.should_see(marker="run-usage")
    await user.should_see(marker="usage-by-role")


async def test_run_page_has_four_tabs_with_arabic_labels(user: User, ctx: UiContext) -> None:
    ctx.lang = "ar"
    await user.open("/runs/run-demo-1")
    await user.should_see(marker="run-tabs")
    for label in ("المجريات", "المخرجات", "النشاط", "الاستهلاك"):
        await user.should_see(label)
    for name in ("overview", "deliverables", "activity", "usage"):
        assert user.find(marker=f"tab-{name}").elements, name


async def test_overview_puts_what_waits_at_its_top(user: User) -> None:
    await user.open("/runs/run-demo-1")  # waits on an approval and a data request
    await user.should_see(marker="waiting-approval-apr-demo-1")
    await user.should_see(marker="waiting-input-inp-demo-1")
    await user.should_see(marker="ask-inp-demo-1")  # the data request's own form, embedded
    await user.open("/runs/run-demo-2")  # waits on sign-off
    await user.should_see(marker="waiting-signoff")


async def test_activity_shows_the_runs_audit_entries(user: User) -> None:
    await user.open("/runs/run-demo-1")
    await _tab(user, "agent")
    await user.should_see(marker="tab-audit")
    await user.should_see(marker="activity-timeline")
    await user.should_see("input requested inp-demo-1")  # an audit entry, in the one timeline


async def test_tab_survives_a_redraw(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    await _tab(user, "agent")
    gateway.restore_revision("run-demo-1", 6, "eng")  # the live view redraws on change
    await asyncio.sleep(2.2)
    await _settle()
    tabs = user.find(marker="run-tabs").elements.pop()
    assert isinstance(tabs, ValueElement)
    assert tabs.value == "activity" or getattr(tabs.value, "_props", {}).get("name") == "activity"


async def test_activity_filter_by_actor(user: User) -> None:
    await user.open("/runs/run-demo-4")
    await _tab(user, "agent")
    total = len(user.find(marker="activity-text").elements)
    _set(user, "activity-filter-actor", "agent")
    await _settle()
    assert user.find(marker="activity-text").elements
    assert len(user.find(marker="activity-text").elements) < total
    actors = {str(e.text) for e in user.find(marker="activity-actor").elements if isinstance(e, ui.label)}
    assert actors
    assert all("Agent" in actor for actor in actors)


async def test_checks_and_calculations(user: User, gateway: DemoGateway) -> None:
    e = gateway.run_engineering("run-demo-2")
    await user.open("/runs/run-demo-2")
    await _tab(user, "checks")
    await user.should_see(marker="checks-summary-0")  # the harness's counts, first
    await user.should_see(marker="checks-fail")
    await user.should_see(f"{e.check_counts[0].total} checks, as the harness counted them:")
    waiting = next(v for v in e.verdicts if v.status is CheckStatus.NEEDS_ENGINEER)
    passing = next(v for v in e.verdicts if v.status is CheckStatus.PASSED)
    _set(user, "checks-filter", "needs_engineer")
    await _settle()
    await user.should_see(marker=f"verdict-{waiting.check_id}-{waiting.subject}")
    await user.should_not_see(marker=f"verdict-{passing.check_id}-{passing.subject}")
    await user.should_see(marker="calc-note-open")
    cited = next(v for v in e.verdicts if v.trace_id)
    _set(user, "checks-filter", "all")
    await _settle()
    await user.should_not_see(marker=f"steps-{cited.trace_id}")  # the calculation is behind a click
    _set(user, f"verdict-{cited.check_id}-{cited.subject}", True)
    await _settle()
    await user.should_see(marker=f"steps-{cited.trace_id}")
    await user.should_see(marker=f"details-verdict-{cited.check_id}-{cited.subject}")


def test_failures_and_needs_engineer_come_before_passes(gateway: DemoGateway) -> None:
    ordered = [v.status for v in attention_first(gateway.run_engineering("run-demo-2").verdicts)]
    assert CheckStatus.PASSED in ordered
    assert CheckStatus.FAILED in ordered
    last_attention = max(i for i, s in enumerate(ordered) if s in (CheckStatus.FAILED, CheckStatus.NEEDS_ENGINEER))
    assert last_attention < ordered.index(CheckStatus.PASSED)


async def test_calc_note_page(user: User, gateway: DemoGateway) -> None:
    e = gateway.run_engineering("run-demo-6")
    await user.open("/runs/run-demo-6/calc-note")
    await user.should_see(marker="calc-note")
    await user.should_see("Two-way (punching) shear")
    await user.should_see(marker="calc-note-summary")
    await user.should_see(marker="calc-note-print")
    for trace in e.traces:  # every trace, in order, each step shown
        await user.should_see(marker=f"calc-note-trace-{trace.trace_id}")
        await user.should_see(marker=f"steps-{trace.trace_id}")
    if e.assumptions:
        await user.should_see(marker="calc-note-basis")
    user.find(marker="calc-note-download").click()
    await user.open("/runs/run-none/calc-note")
    await user.should_see("No such run")


async def test_footing_run_shows_limits_and_alternatives(user: User) -> None:
    await user.open("/runs/run-demo-6")
    await _tab(user, "results")
    await user.should_see(marker="results-limits")
    await _tab(user, "quantities")
    await user.should_see(marker="schedule")
    await user.should_see(marker="option-enlarge_plan")


async def test_model_preview_colors_by_ratio(user: User) -> None:
    await user.open("/previews/pv-demo-model")
    await user.should_see(marker="preview-changed")
    _set(user, "preview-color", "ratio")
    await _settle()
    await user.should_see(marker="preview-ratio-legend")
    await user.should_see(marker="preview-worst")


async def test_usage_page_and_budget(user: User, gateway: DemoGateway) -> None:
    await user.open("/usage")
    await user.should_see(marker="usage-total")
    await user.should_see(marker="usage-providers")
    await user.should_see(marker="usage-roles")
    await user.should_see(marker="usage-runs")
    await user.should_see(marker="usage-total-unpriced")
    await user.should_see(marker="budget-none")
    _set(user, "budget-limit", 0.05)
    user.find(marker="budget-save").click()
    await _settle()
    assert gateway.budget().limit == pytest.approx(0.05)
    await user.should_see(marker="budget-error")
    _set(user, "usage-period", "all")
    await _settle()
    await user.should_see(marker="usage-total")


async def test_provider_price_card(user: User, gateway: DemoGateway) -> None:
    await user.open("/providers/demo-local")
    await user.should_see(marker="price-none")
    await user.should_see(marker="price-used")
    _set(user, "price-input", 0.1)
    _set(user, "price-output", 0.4)
    user.find(marker="price-save").click()
    await _settle()
    assert any(p.provider == "demo-local" and p.output_per_mtok == pytest.approx(0.4) for p in gateway.prices())
    user.find(marker="price-clear").click()
    await _settle()
    assert all(p.provider != "demo-local" for p in gateway.prices())


async def test_team_card(user: User, gateway: DemoGateway) -> None:
    gateway.assign_role(ProviderRole.LLM, "demo-messages")
    await user.open("/decisions")
    await user.should_see(marker="team")
    _set(user, "team-preset", "leader_executor")
    _set(user, "team-executors", ["demo-local"])
    user.find(marker="team-save").click()
    await _settle()
    assert gateway.team().preset is TeamPreset.LEADER_EXECUTOR
    assert gateway.team().executors == ("demo-local",)


async def test_new_pages_have_no_missing_labels(user: User, ctx: UiContext) -> None:
    ctx.lang = "ar"
    for path in (
        "/runs/run-demo-1",
        "/runs/run-demo-2",
        "/runs/run-demo-3",
        "/runs/run-demo-4",
        "/runs/run-demo-5",
        "/runs/run-demo-6",
        "/runs/run-demo-2/calc-note",
        "/usage",
        "/providers/demo-messages",
        "/decisions",
        "/previews/pv-demo-model",
    ):
        await user.open(path)
        texts = [e.text for e in user.find(kind=ui.label).elements if isinstance(e, ui.label)]
        texts += [str(e.props.get("label", "")) for e in user.find(kind=ui.element).elements]
        leaked = [t for t in texts if KEY.match(t)]  # a label key shown instead of its text
        assert leaked == [], (path, leaked)


def test_every_engineering_label_has_both_languages() -> None:
    from eng_ui.i18n_engineering import ENGINEERING_LABELS

    for key, value in ENGINEERING_LABELS.items():
        assert value["ar"], key
        assert value["en"], key


async def test_restore_from_the_screen(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-4")
    await _tab(user, "programs")
    user.find(marker="restore-0").click()
    await _settle()
    _set(user, "restore-engineer", "demo-engineer")
    user.find(marker="restore-yes").click()
    await _settle()
    assert gateway.run_engineering("run-demo-4").revisions[-1].role is RevisionRole.RESTORED


async def test_handoffs_filter_by_actor(user: User) -> None:
    await user.open("/runs/run-demo-4")
    await _tab(user, "agent")
    total = len(user.find(marker="handoff-subtask").elements) + len(user.find(marker="handoff-result").elements)
    _set(user, "handoff-filter", "executor")
    await _settle()
    assert len(user.find(marker="handoff-result").elements) >= 1
    await user.should_not_see(marker="handoff-subtask")
    assert total >= 2


def test_the_calc_note_in_arabic_has_no_english_but_names_and_quoted_engineering_text() -> None:
    """Lane 22: Arabic headings and labels, right to left; the calc library's own text is quoted as written
    (`lang='en'`), and ids, symbols and values stay in monospace."""
    import html.parser
    import re

    from eng_ui.context import UiContext
    from eng_ui.demo import DemoGateway
    from eng_ui.screens.run_engineering import calc_note_html

    gateway = DemoGateway()
    detail = gateway.run("run-demo-1")
    assert detail is not None
    page = calc_note_html(
        UiContext(gateway=gateway, lang="ar", demo=False), detail, gateway.run_engineering("run-demo-1")
    )
    assert "dir='rtl'" in page

    class Shown(html.parser.HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.texts: list[str] = []
            self.skip: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag in ("style", "title") or ("lang", "en") in attrs or ("class", "m") in attrs:
                self.skip.append(tag)

        def handle_endtag(self, tag: str) -> None:
            if self.skip and self.skip[-1] == tag:
                self.skip.pop()

        def handle_data(self, data: str) -> None:
            if not self.skip and data.strip():
                self.texts.append(data.strip())

    shown = Shown()
    shown.feed(page)
    stray = [
        (w, text[:60])
        for text in shown.texts
        for token in text.split()
        if not (re.search(r"\d|[_/.:=]", token) or token.isupper())
        for w in re.findall(r"[A-Za-z]{2,}", token)
        if w not in {"mm", "kN", "kPa", "MPa", "ETABS", "SAFE", "ACI", "EDB"}
    ]
    assert stray == [], stray
