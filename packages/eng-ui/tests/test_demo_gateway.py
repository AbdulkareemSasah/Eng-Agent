from collections.abc import Callable
from typing import Any

import pytest

from eng_ui.demo import DemoGateway
from eng_ui.gateway import GatewayError, HarnessGateway, PermissionMode, RunServer, RunState, StopMode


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


def test_demo_satisfies_the_port() -> None:
    gateway: HarnessGateway = DemoGateway()
    assert gateway.runs()


def test_demo_runs_name_their_servers(gateway: DemoGateway) -> None:
    waiting = gateway.run("run-demo-1")
    assert waiting is not None
    assert waiting.servers == (RunServer("etabs_mcp", "etabs-mcp", "etabs"),)
    by_id = {s.step_id: s.server for s in waiting.steps}
    assert by_id["s1"] == by_id["s3"] == "etabs_mcp"
    assert by_id["s4"] == ""  # the approval step is no tool step

    footing = gateway.run("run-demo-6")
    assert footing is not None
    assert footing.servers == (RunServer("etabs_mcp", "etabs-mcp", "etabs"), RunServer("safe", "safe-mcp", "safe"))
    by_id = {s.step_id: s.server for s in footing.steps}
    assert by_id["s6"] == "safe"  # the SAFE cross-check step
    assert by_id["s1"] == "etabs_mcp"


def test_demo_values_are_marked_as_demo(gateway: DemoGateway) -> None:
    view = gateway.approval("apr-demo-1")
    assert view is not None
    for change in view.changes:
        assert all(v.startswith("demo-") for v in (change.element, change.before, change.after))


def test_stale_approval_is_refused(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="changed"):
        gateway.answer_approval("apr-demo-1", shown_sha256="0" * 64, approve=True, reason="", engineer="e")


def test_rejection_needs_a_reason(gateway: DemoGateway) -> None:
    view = gateway.approval("apr-demo-1")
    assert view is not None
    with pytest.raises(GatewayError, match="reason"):
        gateway.answer_approval("apr-demo-1", shown_sha256=view.shown_sha256, approve=False, reason=" ", engineer="e")


def test_approve_then_sign_off_clears_the_wait(gateway: DemoGateway) -> None:
    view = gateway.approval("apr-demo-1")
    assert view is not None
    gateway.answer_approval("apr-demo-1", shown_sha256=view.shown_sha256, approve=True, reason="", engineer="eng")
    gateway.answer_input(
        "inp-demo-1",
        {"demo_value": "1", "demo_choice": "demo-option-a"},
        "eng",
        shown_sha256=_input_hash(gateway, "inp-demo-1"),
    )
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert detail.awaiting_sign_off
    gateway.sign_off("run-demo-1", "eng", {}, shown_sha256=_sign_off_hash(gateway, "run-demo-1"))
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert detail.summary.pending == 0
    assert detail.summary.state is RunState.RUNNING
    assert gateway.approval("apr-demo-1") is None


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"demo_value": "", "demo_choice": "demo-option-a"}, "required"),
        ({"demo_value": "x", "demo_choice": "demo-option-a"}, "number"),
        ({"demo_value": "-1", "demo_choice": "demo-option-a"}, "minimum"),
        ({"demo_value": "1", "demo_choice": "other"}, "choices"),
    ],
)
def test_input_is_checked_against_the_field_schema(gateway: DemoGateway, values: dict[str, str], message: str) -> None:
    with pytest.raises(GatewayError, match=message):
        gateway.answer_input("inp-demo-1", values, "eng", shown_sha256=_input_hash(gateway, "inp-demo-1"))


def _state(gateway: DemoGateway, run_id: str) -> RunState:
    detail = gateway.run(run_id)
    assert detail is not None
    return detail.summary.state


def test_pause_resume_cancel(gateway: DemoGateway, start: Callable[..., str]) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    gateway.request_stop(run_id, StopMode.PAUSE)
    assert _state(gateway, run_id) is RunState.PAUSED
    gateway.resume(run_id)
    assert _state(gateway, run_id) is RunState.RUNNING
    gateway.request_stop(run_id, StopMode.CANCEL)
    with pytest.raises(GatewayError):
        gateway.request_stop(run_id, StopMode.PAUSE)
    with pytest.raises(GatewayError):
        gateway.resume(run_id)


def test_start_needs_a_model_file_and_a_known_template(gateway: DemoGateway, start: Callable[..., str]) -> None:
    with pytest.raises(GatewayError, match="model file"):
        start(gateway, PermissionMode.DRY_RUN, model=" ")
    with pytest.raises(GatewayError, match="no workflow"):
        start(gateway, PermissionMode.DRY_RUN, workflow="nope")
    with pytest.raises(GatewayError, match="does not fit"):
        start(gateway, PermissionMode.DRY_RUN, template="nope")


def test_only_a_failed_step_is_retried(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError):
        gateway.retry_step("run-demo-1", "s1")


def test_audit_filters_by_run(gateway: DemoGateway) -> None:
    assert {e.run_id for e in gateway.audit("run-demo-1")} == {"run-demo-1"}
    assert len(gateway.audit()) >= len(gateway.audit("run-demo-1"))


def test_the_demo_binds_sign_off_and_input_answers_to_what_was_shown(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match=r"another version"):
        gateway.answer_input(
            "inp-demo-1", {"demo_value": "1", "demo_choice": "demo-option-a"}, "eng", shown_sha256="0" * 64
        )
    with pytest.raises(GatewayError, match=r"another version"):
        gateway.sign_off("run-demo-2", "e", {"c2": "r", "c3": "r"}, shown_sha256="0" * 64)


def test_every_demo_step_has_an_english_and_an_arabic_title() -> None:
    """The demo app the owner opens without a workspace shows readable step names in both languages, never raw ids."""
    from eng_ui.demo import DemoGateway

    gw = DemoGateway()
    steps = [step for run in gw.runs() if (detail := gw.run(run.run_id)) is not None for step in detail.steps]
    assert steps
    assert all(step.title_en and step.title_ar for step in steps), [s.title for s in steps if not s.title_ar]
