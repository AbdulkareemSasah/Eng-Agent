import pytest
from nicegui import ui
from nicegui.testing.user import User

from eng_ui.app import ROUTES
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode, RunState

pytestmark = pytest.mark.anyio


def _step_titles(user: User) -> list[str]:
    return [entry.props["title"] for entry in user.find(ui.timeline_entry).elements]


def _table_cells(user: User) -> set[str]:
    return {str(value) for table in user.find(ui.table).elements for row in table.rows for value in row.values()}


def test_seven_v1_screens_plus_sign_off_route() -> None:
    assert set(ROUTES) == {
        "/",
        "/runs/new",
        "/runs/{run_id}",
        "/runs/{run_id}/sign-off",
        "/approvals/{request_id}",
        "/inputs/{request_id}",
        "/audit",
        "/settings",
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


async def test_unknown_run(user: User) -> None:
    await user.open("/runs/nope")
    await user.should_see("No such run")


async def test_approve_from_the_screen(user: User, gateway: DemoGateway) -> None:
    await user.open("/approvals/apr-demo-1")
    await user.should_see("Engineer")
    assert "demo-element-1" in _table_cells(user)
    user.find("Engineer").type("eng")
    user.find("Approve").click()
    await user.should_see("Run: Model edit cycle (demo)")
    assert gateway.approval("apr-demo-1") is None


async def test_reject_without_reason_is_refused(user: User, gateway: DemoGateway) -> None:
    await user.open("/approvals/apr-demo-1")
    user.find("Engineer").type("eng")
    user.find("Reject").click()
    await user.should_see("a rejection needs a reason")
    assert gateway.approval("apr-demo-1") is not None


async def test_input_request_form(user: User, gateway: DemoGateway) -> None:
    await user.open("/inputs/inp-demo-1")
    await user.should_see("Demo value (demo-unit)")
    await user.should_see("The design basis does not name this value.")


async def test_audit_and_settings(user: User) -> None:
    await user.open("/audit")
    await user.should_see("Audit log")
    assert any("apr-demo-1" in cell for cell in _table_cells(user))
    await user.open("/settings")
    await user.should_see("etabs-mcp")
    await user.should_see("Decision policy")


async def test_run_setup_starts_a_run(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/new")
    user.find("Model file").type("demo-model.EDB")
    user.find("Start").click()
    await user.should_see("Run: Model edit cycle (demo)")
    assert len(gateway.runs()) == 4


async def test_retry_a_failed_step(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-3")
    await user.should_see("demo: the host did not answer")
    user.find("Retry step").click()
    await user.should_see("Running")
    detail = gateway.run("run-demo-3")
    assert detail is not None
    assert {s.step_id: s.state.value for s in detail.steps}["s2"] == "running"


async def test_pause_then_resume_from_the_screen(user: User, gateway: DemoGateway) -> None:
    run_id = gateway.start_run("blank@0.1.0", "demo-model.EDB", PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    user.find("Pause at a safe point").click()
    await user.should_see("Resume")
    user.find("Resume").click()
    await user.should_see("Pause at a safe point")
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
    user.find(kind=ui.input, content="Demo value").type("2")
    user.find(ui.select).elements.pop().value = "demo-option-a"
    user.find(kind=ui.input, content="Engineer").type("eng")
    user.find("Submit").click()
    await user.should_see("Run: Model edit cycle (demo)")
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
    await user.should_see("Run: Model edit cycle (demo)")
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


async def test_home_with_nothing_pending(user: User, gateway: DemoGateway) -> None:
    view = gateway.approval("apr-demo-1")
    assert view is not None
    gateway.answer_approval("apr-demo-1", shown_sha256=view.shown_sha256, approve=False, reason="demo", engineer="e")
    gateway.answer_input("inp-demo-1", {"demo_value": "1", "demo_choice": "demo-option-b"}, "e")
    await user.open("/")
    await user.should_see("Nothing waits on you")


async def test_switch_to_arabic(user: User, ctx: UiContext) -> None:
    await user.open("/")
    user.find(ui.toggle).elements.pop().value = "ar"
    assert ctx.lang == "ar"
