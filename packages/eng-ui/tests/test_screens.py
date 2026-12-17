import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User

from eng_ui.app import ROUTES
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode, RunState, StopMode

pytestmark = pytest.mark.anyio


def _input_hash(gw: Any, request_id: str) -> str:
    """The hash of the input request as the ask card showed it (what an answer must quote)."""
    view = gw.input_request(request_id)
    assert view is not None
    return str(view.shown_sha256)


def _sign_off_hash(gw: Any, run_id: str) -> str:
    """The hash of the sign-off as the sign-off page showed it (what a sign-off must quote)."""
    detail = gw.run(run_id)
    assert detail is not None
    return str(detail.sign_off_sha256)


def _step_titles(user: User) -> list[str]:
    return [label.text for label in user.find(marker="step-title").elements if isinstance(label, ui.label)]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _badge_classes(user: User, word: str) -> list[list[str]]:
    """Classes of the pill that holds each label reading ``word``."""
    labels = [e for e in user.find(kind=ui.label, content=word).elements if isinstance(e, ui.label) and e.text == word]
    return [label.parent_slot.parent.classes for label in labels if label.parent_slot is not None]


def _classes(user: User, *, marker: str) -> set[str]:
    return {cls for element in user.find(marker=marker).elements for cls in element.classes}


def set_value(user: User, marker: str, value: object) -> None:
    """Set the value of the one field with this marker, as the engineer would."""
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _table_cells(user: User) -> set[str]:
    return {str(value) for table in user.find(ui.table).elements for row in table.rows for value in row.values()}


def test_routes() -> None:
    assert set(ROUTES) == {
        "/workflows",
        "/connectors",
        "/connectors/new",
        "/connectors/{name}",
        "/programs",
        "/providers",
        "/providers/new",
        "/providers/{name}",
        "/decisions",
        "/skills",
        "/skills/new",
        "/skills/{name}",
        "/profile",
        "/doctor",
        "/welcome",
        "/start",
        "/",
        "/home",
        "/c/{conversation_id}",
        "/runs/new",
        "/runs/{run_id}",
        "/runs/{run_id}/sign-off",
        "/runs/{run_id}/calc-note",
        "/usage",
        "/approvals/{request_id}",
        "/inputs/{request_id}",
        "/audit",
        "/results",
        "/previews/{preview_id}",
        "/notifications",
        "/settings",
        "/projects",
        "/projects/new",
        "/projects/{project_id}",
        "/ecosystem",
        "/logs",
        "/about",
    }


async def test_home_shows_demo_banner_and_waiting_run(user: User) -> None:
    await user.open("/")
    await user.should_see("Demo data")
    await user.should_see("Model edit cycle (demo)")
    await user.should_see("Waiting on you")


async def test_run_view_shows_steps_and_controls(user: User) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see("Pause at a safe point")
    await user.should_see("Open approval")
    assert {"Read model", "Plan changes", "Dry run", "Report"} <= set(_step_titles(user))


async def test_run_view_shows_its_servers_and_each_step_server(user: User) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see("Servers")
    await user.should_see("etabs_mcp · etabs-mcp")
    assert user.find(marker="run-servers").elements
    assert user.find(marker="run-server-etabs_mcp").elements
    labels = [e.text for e in user.find(marker="step-server").elements if isinstance(e, ui.label)]
    assert labels == ["etabs_mcp", "etabs_mcp"]  # the read-model and dry-run tool steps

    await user.open("/runs/run-demo-6")
    await user.should_see("safe · safe-mcp")
    assert user.find(marker="run-server-safe").elements


async def test_unknown_run(user: User) -> None:
    await user.open("/runs/nope")
    await user.should_see("No such run")


async def test_approve_from_the_screen(user: User, gateway: DemoGateway) -> None:
    await user.open("/approvals/apr-demo-1")
    await user.should_see("Engineer")
    assert "demo-element-1" in _table_cells(user)
    user.find("Engineer").type("eng")
    user.find("Approve").click()
    await user.should_see("Pause at a safe point")
    assert gateway.approval("apr-demo-1") is None


async def test_reject_without_reason_is_refused(user: User, gateway: DemoGateway) -> None:
    await user.open("/approvals/apr-demo-1")
    user.find("Engineer").type("eng")
    user.find("Reject").click()
    await user.should_see("a rejection needs a reason")
    assert gateway.approval("apr-demo-1") is not None


async def test_input_request_form(user: User, gateway: DemoGateway) -> None:
    await user.open("/inputs/inp-demo-1")
    await user.should_see("The design basis does not name this value.")
    value = user.find(marker="ask-inp-demo-1-demo_value").elements.pop()
    assert value.props["suffix"] == "demo-unit"  # the unit comes from the harness, as a suffix
    assert value.props["hint"] == "Minimum 0"
    await user.should_see("Agent's suggestion")  # marked, never preselected
    await user.should_see(marker="ask-inp-demo-1-demo_choice-demo-option-b")
    upload = user.find(marker="ask-inp-demo-1-demo_drawing").elements.pop()
    assert upload.props["accept"] == ".dxf,.pdf,.png,.jpg"


async def test_audit_and_settings(user: User) -> None:
    await user.open("/audit")
    await user.should_see("Audit log")
    assert any("apr-demo-1" in cell for cell in _table_cells(user))
    await user.open("/settings")
    await user.should_see("Project folder")
    await user.should_see(marker="nav-/connectors")  # Settings' own menu


async def test_decisions_release_and_return_to_shadow(user: User, gateway: DemoGateway) -> None:
    await user.open("/decisions")
    await user.should_see("Until this point is released, a model's answer is shown as a shadow suggestion only")
    await user.should_see("Policy changes can only make this point stricter")
    point = gateway.decisions().points[0].point
    user.find(marker=f"release-{point}").click()  # a blank record is refused in words
    await user.should_see(marker=f"release-{point}")
    assert gateway.decisions().points[0].shadow
    user.find(marker=f"record-{point}").type("owner review 2026-12-17")
    user.find(marker=f"release-{point}").click()
    await user.should_see(marker=f"shadow-{point}")  # released: the badge flips and Return appears
    assert not gateway.decisions().points[0].shadow
    user.find(marker=f"shadow-{point}").click()
    await user.should_see(marker=f"release-{point}")
    assert gateway.decisions().points[0].shadow


async def test_decisions_policy_controls_only_offer_stricter_choices(user: User, gateway: DemoGateway) -> None:
    await user.open("/decisions")
    point = gateway.decisions().points[0].point
    llm = user.find(marker=f"llm-{point}").elements.pop()  # off in the demo policy: it cannot be turned on
    assert "disable" in llm.props
    set_value(user, f"confidence-{point}", 0.9)  # raising the threshold is the stricter choice offered
    user.find(marker=f"save-{point}").click()
    await _settle()
    assert gateway.decisions().points[0].min_confidence == 0.9


async def test_run_setup_starts_a_run(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/new")
    user.find(marker="setup-model").type("demo-model.EDB")
    set_value(user, "basis-value-demo_cover", 40)
    for section in ("code", "model", "run"):
        set_value(user, f"confirm-{section}", True)
    await user.should_see(marker="ready-accepts")  # the readiness card enables Start once the harness accepts
    user.find(marker="setup-start").click()
    await user.should_see("Pause at a safe point")
    assert len(gateway.runs()) == 7


async def test_retry_a_failed_step(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-3")
    await user.should_see("demo: the host did not answer")
    user.find("Retry step").click()
    await user.should_see("Running")
    detail = gateway.run("run-demo-3")
    assert detail is not None
    assert {s.step_id: s.state.value for s in detail.steps}["s2"] == "running"


async def test_pause_then_resume_from_the_screen(user: User, gateway: DemoGateway, start: Callable[..., str]) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    user.find(kind=ui.button, content="Pause at a safe point").click()
    await user.should_see(kind=ui.button, content="Resume")  # the pause hint also says the word Resume
    user.find(kind=ui.button, content="Resume").click()
    await user.should_see(kind=ui.button, content="Pause at a safe point")
    detail = gateway.run(run_id)
    assert detail is not None
    assert detail.summary.state is RunState.RUNNING


async def test_take_over_a_waiting_step(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    user.find(kind=ui.button, content="Take over").click()
    assert any("took over" in e.text for e in gateway.audit("run-demo-1"))


async def test_input_refused_then_accepted(user: User, gateway: DemoGateway) -> None:
    await user.open("/inputs/inp-demo-1")
    user.find("Submit").click()
    await user.should_see("Demo value: required")
    user.find(marker="ask-inp-demo-1-demo_value").type("2")
    user.find(marker="ask-inp-demo-1-demo_choice-demo-option-a").click()
    user.find(marker="ask-inp-demo-1-engineer").type("eng")
    user.find("Submit").click()
    await user.should_see("Pause at a safe point")
    assert gateway.input_request("inp-demo-1") is None


async def test_sign_off_screen(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1/sign-off")
    await user.should_see("Nothing waits on you")
    view = gateway.approval("apr-demo-1")
    assert view is not None
    gateway.answer_approval("apr-demo-1", shown_sha256=view.shown_sha256, approve=True, reason="", engineer="eng")
    await user.open("/runs/run-demo-1/sign-off")
    user.find("Engineer").type("eng")
    user.find(kind=ui.button, content="Sign off").click()
    await user.should_see("Pause at a safe point")
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert not detail.awaiting_sign_off


async def test_sign_off_unknown_run(user: User) -> None:
    await user.open("/runs/nope/sign-off")
    await user.should_see("No such run")


async def test_unknown_approval_and_input(user: User) -> None:
    await user.open("/approvals/nope")
    await user.should_see("No open approval with this id")
    await user.open("/inputs/nope")
    await user.should_see("No open input request with this id")


def _clear_pending(gateway: DemoGateway) -> None:
    view = gateway.approval("apr-demo-1")
    assert view is not None
    gateway.answer_approval("apr-demo-1", shown_sha256=view.shown_sha256, approve=False, reason="demo", engineer="e")
    gateway.answer_input(
        "inp-demo-1",
        {"demo_value": "1", "demo_choice": "demo-option-b"},
        "e",
        shown_sha256=_input_hash(gateway, "inp-demo-1"),
    )
    gateway.sign_off(
        "run-demo-2",
        "e",
        {"c2": "demo reason", "c3": "demo reason"},
        shown_sha256=_sign_off_hash(gateway, "run-demo-2"),
    )
    gateway.answer_reconcile("run-demo-5", "s5", applied=True, engineer="e")


async def test_home_with_nothing_pending(user: User, gateway: DemoGateway) -> None:
    _clear_pending(gateway)
    await user.open("/home")
    await user.should_see("Nothing waits on you")


async def test_home_shows_the_new_run_card_when_nothing_waits(user: User, gateway: DemoGateway) -> None:
    _clear_pending(gateway)
    await user.open("/home")
    await user.should_see(marker="home-new-run")
    await user.should_see(marker="home-workflow")
    await user.should_see(marker="home-model")
    await user.should_see(marker="home-continue")
    await user.should_not_see(marker="home-ask-inp-demo-1")  # no waiting card
    await user.should_see(marker="home-runs")  # recent runs still show below


async def test_home_new_run_carries_workflow_and_model_into_setup(
    user: User, gateway: DemoGateway, ctx: UiContext
) -> None:
    _clear_pending(gateway)
    active = gateway.active_project()
    assert active is not None
    expected_model = next(f.path for f in active.files if f.name == "demo-model.EDB")
    await user.open("/home")
    set_value(user, "home-workflow", "column_design")
    user.find(marker="home-model-file-demo-model.EDB").click()
    await _settle()
    user.find(marker="home-continue").click()
    await _settle()
    await user.should_see(marker="setup-workflow")
    chosen = user.find(marker="setup-workflow-column_design").elements.pop()
    model = user.find(marker="setup-model").elements.pop()
    assert isinstance(model, ValueElement)
    assert chosen.props["aria-checked"] == "true"
    assert model.value == expected_model
    assert ctx.next_workflow == ""  # read and cleared by run setup
    assert ctx.next_model == ""


async def test_switch_to_arabic(user: User, ctx: UiContext) -> None:
    await user.open("/settings")  # language is a setting now, not in the side bar
    user.find(kind=ui.toggle, marker="settings-lang").elements.pop().value = "ar"
    assert ctx.lang == "ar"


async def test_audit_filter_and_csv_export(user: User) -> None:
    await user.open("/audit")
    user.find(kind=ui.button, content="Isolated footing design (demo)").click()
    await _settle()  # a refresh runs on the event loop after the click
    rows = [row for table in user.find(ui.table).elements for row in table.rows]
    assert {row["run_id"] for row in rows} == {"run-demo-3"}
    assert {row["run"] for row in rows} == {"Isolated footing design (demo)"}  # the run's title, not its id
    assert "is-active" in {
        c for e in user.find(kind=ui.button, content="Isolated footing design (demo)").elements for c in e.classes
    }
    user.find(kind=ui.button, content="Export CSV").click()
    response = await user.download.next()
    lines = response.text.splitlines()
    assert lines[0] == "at,run_id,source,kind,text"
    assert all(",run-demo-3," in line for line in lines[1:])


async def test_run_view_states(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see("The run waits on your decision to go on")
    await user.should_see("3 of 7 steps")
    await user.should_see("demo: a warning from the dry run")
    await user.open("/runs/run-demo-3")
    await user.should_see("A step stopped with an error: retry it or take its decision over")
    await user.should_not_see("Pause at a safe point")  # a failed run has no controls
    await user.open("/runs/run-demo-2")
    await user.should_see("5 of 5 steps")
    await user.should_not_see("Retry step")


async def test_cancel_from_the_screen(user: User, gateway: DemoGateway, start: Callable[..., str]) -> None:
    run_id = start(gateway, PermissionMode.TRIAL)
    await user.open(f"/runs/{run_id}")
    user.find(kind=ui.button, content="Cancel").click()
    await user.should_see("Cancelled")
    await user.should_not_see("Pause at a safe point")
    detail = gateway.run(run_id)
    assert detail is not None
    assert detail.summary.state is RunState.CANCELLED


async def test_paused_run_says_so(user: User, gateway: DemoGateway, start: Callable[..., str]) -> None:
    run_id = start(gateway, PermissionMode.TRIAL)
    gateway.request_stop(run_id, StopMode.PAUSE)
    await user.open(f"/runs/{run_id}")
    await user.should_see("The run is paused at a safe point")


async def test_sidebar_waiting_list_active_item_and_servers(user: User) -> None:
    await user.open("/audit")
    await user.should_see("Open requests: 2")  # the waiting run, in the sidebar
    await user.should_see(marker="top-status")  # one chip for the servers and the model roles
    assert "is-active" in _classes(user, marker="nav-/audit")  # Settings' own menu
    assert "is-active" in _classes(user, marker="nav-settings")  # the side bar's one Settings entry
    user.find(marker="session-run-demo-1").click()
    await user.should_see("The run waits on your decision to go on")
    assert "is-active" in _classes(user, marker="session-run-demo-1")
    assert "is-active" not in _classes(user, marker="nav-settings")


async def test_settings_hold_what_configures_and_the_side_bar_only_daily_places(user: User) -> None:
    await user.open("/")
    for path in ("/connectors", "/providers", "/decisions", "/programs", "/skills", "/usage", "/audit", "/about"):
        await user.should_not_see(marker=f"nav-{path}")
    for marker in ("conv-new", "nav-/projects", "nav-/results", "nav-settings"):
        await user.should_see(marker=marker)
    await user.open("/connectors")
    await user.should_see(marker="settings-nav")
    assert "is-active" in _classes(user, marker="nav-/connectors")


async def test_theme_switch_changes_the_mode(user: User, ctx: UiContext) -> None:
    await user.open("/")
    assert ctx.dark
    await user.open("/settings")  # the theme is a setting now, not in the side bar
    user.find(kind=ui.switch, marker="settings-dark").elements.pop().value = False
    assert not ctx.dark


async def test_home_pending_card_opens_the_input(user: User) -> None:
    await user.open("/home")
    await user.should_see("Runs and what waits on your decision")
    user.find(kind=ui.button, content="Open input request").click()
    await user.should_see("The design basis does not name this value.")


async def test_states_are_dot_plus_word(user: User) -> None:
    await user.open("/runs/run-demo-3")
    pills = _badge_classes(user, "Failed")
    assert any("eng-badge" in classes and "is-failed" in classes for classes in pills)


async def test_new_run_is_one_page_in_five_steps(user: User) -> None:
    await user.open("/runs/new")
    for step in ("1. What to do", "2. On which model", "3. The design basis", "4. How it may write",
                 "5. Ready to start"):  # fmt: skip
        await user.should_see(step)
    await user.should_see(marker="setup-workflow-column_design")
    await user.should_see(marker="setup-needs-column_design")
    mode = user.find(marker="setup-mode").elements.pop()
    assert isinstance(mode, ui.radio)
    assert "dry_run" in mode.options  # the demo runs a dry run, so it is offered, not shown as unavailable
    await user.should_not_see(marker="setup-dry-run-unavailable")
    await user.should_see("Trial on a copy of the file")


async def test_new_run_picks_a_workflow_by_its_card(user: User) -> None:
    await user.open("/runs/new")
    card = user.find(marker="setup-workflow-isolated_footing_design").elements.pop()
    assert card.props["aria-checked"] == "false"
    user.find(marker="setup-workflow-isolated_footing_design").click()
    await _settle()
    assert card.props["aria-checked"] == "true"
    other = user.find(marker="setup-workflow-column_design").elements.pop()
    assert other.props["aria-checked"] == "false"
