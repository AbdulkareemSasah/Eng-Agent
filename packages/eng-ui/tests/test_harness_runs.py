"""A whole run through the real gateway, against the harness's test kit (eng_harness.testing, ADR-0008 Proposed): no
host program, no network. Start, the approval, the data request and the sign-off are answered through the gateway as
the screens answer them; every state the test checks is read back from the harness's journal."""

import json
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from eng_harness import runs
from eng_harness.testing import KIT_WORKFLOW, kit_services, write_kit_config

from eng_ui.gateway import FieldKind, GatewayError, PermissionMode, RunDetail, RunState
from eng_ui.harness_link import LinkedGateway

ENGINEER = "Test Engineer"
TIMEOUT_S = 120.0  # generous: the suites run in parallel tonight; a wait returns as soon as the state is reached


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


def _gateway(tmp_path: Path, steps: list[str]) -> tuple[LinkedGateway, dict[str, str]]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    environ = {"ENG_WORKSPACE": str(root)}
    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _flow, _model: {"steps": steps}, report=False)
    return gw, environ


def _until(gw: LinkedGateway, run_id: str, ready: Callable[[RunDetail], bool]) -> RunDetail:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        detail = gw.run(run_id)
        if detail is not None and ready(detail):
            return detail
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not reach the state in {TIMEOUT_S} s: {gw.run(run_id)}")


def _journal_status(environ: dict[str, str], run_id: str) -> str:
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        return journal.run().status


def test_a_whole_run_from_start_to_sign_off(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, ["approval", "data", "sign_off"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    assert run_id in {r.run_id for r in gw.runs()}

    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    assert detail.summary.state is RunState.WAITING
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    assert approval.run_id == run_id
    assert approval.title == "Test kit: approve the change"
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )

    detail = _until(gw, run_id, lambda d: bool(d.inputs))
    asked = gw.input_request(detail.inputs[0])
    assert asked is not None
    assert [f.name for f in asked.fields] == ["label"]
    assert asked.fields[0].field_kind is FieldKind.TEXT
    gw.answer_input(asked.request_id, {"label": "kit label"}, ENGINEER, shown_sha256=_input_hash(gw, asked.request_id))

    detail = _until(gw, run_id, lambda d: d.awaiting_sign_off)
    gw.sign_off(run_id, ENGINEER, {}, shown_sha256=_sign_off_hash(gw, run_id))

    detail = _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    assert _journal_status(environ, run_id) == "COMPLETED"
    assert detail.approvals == detail.inputs == ()
    # The sign-off is the journal's: who signed and when, so the run is no longer shown as a draft.
    assert detail.signed_by == ENGINEER
    assert detail.signed_at is not None
    assert detail.draft is False


def test_the_sign_off_is_not_also_an_approval_and_notices_name_their_request(tmp_path: Path) -> None:
    # Found walking a run in the browser (lane 7): the run page counted the sign-off among its approvals, so it
    # was offered twice ("Open approval" to the approval page and "Sign off" to its own), the bell counted it
    # twice, and each notice's subject carried the request's raw id instead of what it asks.
    gw, _environ = _gateway(tmp_path, ["approval", "data", "sign_off"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())

    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    [notice] = gw.notices()
    assert (notice.kind.value, notice.subject) == ("approval", "Test kit: approve the change")
    assert detail.approvals[0] not in notice.subject
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )

    detail = _until(gw, run_id, lambda d: bool(d.inputs))
    [notice] = gw.notices()
    assert (notice.kind.value, notice.subject) == ("input", "Test kit: give a label")
    assert detail.inputs[0] not in notice.subject
    asked = gw.input_request(detail.inputs[0])
    assert asked is not None
    gw.answer_input(asked.request_id, {"label": "kit label"}, ENGINEER, shown_sha256=_input_hash(gw, asked.request_id))

    detail = _until(gw, run_id, lambda d: d.awaiting_sign_off and bool(d.sign_off_request))
    assert detail.approvals == ()  # the sign-off alone is open, reached through its own page
    assert detail.sign_off_request not in detail.approvals
    [notice] = gw.notices()
    assert (notice.kind.value, notice.subject) == ("sign_off", "Test kit: sign off the test run")
    assert notice.link == f"/runs/{run_id}/sign-off"


def test_a_stale_approval_answer_is_refused(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    with pytest.raises(GatewayError, match=r"another version"):
        gw.answer_approval(detail.approvals[0], shown_sha256="0" * 64, approve=True, reason="", engineer=ENGINEER)
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_a_rejection_without_a_reason_is_refused(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    with pytest.raises(GatewayError):
        gw.answer_approval(
            approval.request_id, shown_sha256=approval.shown_sha256, approve=False, reason="", engineer=ENGINEER
        )
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=False, reason="not this one", engineer=ENGINEER
    )
    _until(gw, run_id, lambda d: d.summary.state is not RunState.WAITING and not d.approvals)


def test_pause_then_resume(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: bool(d.approvals))
    gw.request_stop(run_id, gw.stop_modes()[0])
    _until(
        gw,
        run_id,
        lambda d: (
            d.summary.state in (RunState.PAUSED, RunState.WAITING)
            and not runs.is_running(runs.open_workspace(environ), run_id)
        ),
    )
    gw.resume(run_id)
    detail = _until(gw, run_id, lambda d: bool(d.approvals) and runs.is_running(runs.open_workspace(environ), run_id))
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_an_answer_given_right_after_resume_is_taken(tmp_path: Path) -> None:
    """The engineer may answer the card again in the moment after Resume, before the engine shows it again: the same
    request shown with the same hash keeps that answer (lane 22), so the run goes on instead of waiting forever."""
    gw, environ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    gw.request_stop(run_id, gw.stop_modes()[0])
    _until(gw, run_id, lambda d: not runs.is_running(runs.open_workspace(environ), run_id))
    gw.resume(run_id)
    approval = gw.approval(detail.approvals[0])  # answered at once, from the card shown before the pause
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_a_refused_start_is_raised_before_any_run_exists(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, [])
    with pytest.raises(GatewayError):
        gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.PRODUCTION, {}, ())  # the kit makes trial runs only
    with pytest.raises(GatewayError):
        gw.start_run("no_such_workflow", "", "", PermissionMode.TRIAL, {}, ())
    with pytest.raises(GatewayError, match=r"dry_run"):
        gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.DRY_RUN, {}, ())
    assert gw.runs() == []


def test_a_run_with_no_requests_completes(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, [])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    assert _journal_status(environ, run_id) == "COMPLETED"


def test_a_sign_off_quoting_what_another_version_showed_is_refused(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, ["sign_off"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: d.awaiting_sign_off and bool(d.sign_off_sha256))
    with pytest.raises(GatewayError, match=r"another version"):
        gw.sign_off(run_id, ENGINEER, {}, shown_sha256="0" * 64)
    gw.sign_off(run_id, ENGINEER, {}, shown_sha256=detail.sign_off_sha256)  # the hash the page drew is bound
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_an_input_answer_quoting_what_another_version_showed_is_refused(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, ["data"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: bool(d.inputs))
    asked = gw.input_request(detail.inputs[0])
    assert asked is not None
    assert asked.shown_sha256
    with pytest.raises(GatewayError, match=r"another version"):
        gw.answer_input(asked.request_id, {"label": "x"}, ENGINEER, shown_sha256="0" * 64)
    gw.answer_input(asked.request_id, {"label": "x"}, ENGINEER, shown_sha256=asked.shown_sha256)
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_the_report_is_the_file_the_harness_wrote_and_its_absence_is_said(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, [])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    with pytest.raises(GatewayError, match=r"wrote no report"):
        gw.report_html(run_id)  # the kit's runs ask for no report (report=False)
    path = runs.report_path(runs.open_workspace(environ), run_id)  # where finish() writes it
    path.parent.mkdir(parents=True, exist_ok=True)
    written = "<html><body>report as the harness wrote it (test data)</body></html>"
    path.write_text(written, encoding="utf-8")
    assert gw.report_html(run_id) == written
    with pytest.raises(GatewayError):
        gw.report_html("run_01ARZ3NDEKTSV4RRFFQ69G5FAV")


def test_each_step_carries_the_workflow_title_in_both_languages_copied_from_the_harness(tmp_path: Path) -> None:
    """A step the workflow titles shows its title (spec: copied from `runs.step_title`, never generated); the screen
    shows the one for the interface's language, falls back to the other, then to the step identifier."""
    from eng_ui.context import UiContext
    from eng_ui.gateway import StepView
    from eng_ui.screens.run_view import step_name

    gw, _ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    waiting = _until(gw, run_id, lambda d: bool(d.approvals))
    approval = gw.approval(waiting.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )  # an approval step is journaled once it is answered
    detail = _until(gw, run_id, lambda d: any(step.title == "change_set" for step in d.steps))
    (approve,) = [step for step in detail.steps if step.title == "change_set"]
    expected = runs.step_title(KIT_WORKFLOW, "approve", "change_set")
    assert expected is not None
    assert (approve.title_en, approve.title_ar) == (expected.en, expected.ar)
    ar = UiContext(gateway=gw, lang="ar")
    en = UiContext(gateway=gw, lang="en")
    assert (step_name(ar, approve), step_name(en, approve)) == (expected.ar, expected.en)
    english_only = StepView("s1", "change_set", approve.state, title_en="Approve")
    assert step_name(ar, english_only) == "Approve"  # the other language before the identifier
    untitled = StepView("s2", "some_tool", approve.state)
    assert step_name(en, untitled) == "some_tool"


def test_propose_run_and_last_run_come_from_the_harness(tmp_path: Path) -> None:
    """Lane 22: with no language model set up the harness says so and asks every question with its suggestions; after
    a run, the last run is read from its journal and offered first."""
    gw, _ = _gateway(tmp_path, [])
    proposal = gw.propose_run("test the kit", {})
    assert proposal.by_model is False
    assert "no language model" in proposal.model_note
    assert [q.key for q in proposal.questions] == ["workflow", "model_file", "basis", "mode"]  # no model: all four
    assert gw.last_run() is None
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    last = gw.last_run()
    assert last is not None
    assert (last.run_id, last.workflow_id, last.mode) == (run_id, KIT_WORKFLOW, PermissionMode.TRIAL)
    first = gw.propose_run("again", {}).questions[0].suggestions[0]
    assert (first.value, first.source) == (KIT_WORKFLOW, "last run")


def test_a_finished_runs_summary_comes_from_the_harnesss_checked_reply(tmp_path: Path) -> None:
    """Lane 22's agent.run_reply: without a language model the run's reply is the harness's fixed sentences, with the
    note saying so; an unknown run is refused in words."""
    gw, _ = _gateway(tmp_path, [])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    reply = gw.run_summary(run_id)
    assert reply.understood
    assert reply.proposal is None
    with pytest.raises(GatewayError):
        gw.run_summary("run_does_not_exist")


def _fake_workspace(workflow: str, root: Path) -> Any:
    """The harness tests' fake-workspace helper (`fakes.workspaces`, lane 7): eng-ui's tests cannot reach
    eng-harness's `tests/fakes` by default, so the folder goes on `sys.path` first, as the walk launchers did."""
    tests_dir = Path(__file__).resolve().parents[2] / "eng-harness" / "tests"
    if str(tests_dir) not in sys.path:
        sys.path.insert(0, str(tests_dir))
    from fakes.workspaces import fake_workspace  # type: ignore[import-not-found]  # not on eng-ui's path above

    return fake_workspace(workflow, root)


def _stop(gw: LinkedGateway, environ: dict[str, str], run_id: str) -> None:
    """Pause the waiting run and wait until its worker has left, so no fake server process outlives the test."""
    if runs.is_running(runs.open_workspace(environ), run_id):
        gw.request_stop(run_id, gw.stop_modes()[0])
    _until(gw, run_id, lambda _d: not runs.is_running(runs.open_workspace(environ), run_id))


def test_model_edit_cycle_over_the_csi_fake_waits_on_its_first_request(tmp_path: Path) -> None:
    """Lane 7's helper over the sasaah-csi fake: the shipped workflow opens the synthetic model through the fake
    server process and waits on the engineer's first request (no host program is started)."""
    ws = _fake_workspace("model_edit_cycle", tmp_path / "ws")
    gw = LinkedGateway(ws.environ, services=ws.services, run_input=ws.run_input, report=False)
    run_id = gw.start_run(
        "model_edit_cycle", ws.template, str(ws.model_file), PermissionMode.TRIAL, ws.basis, ws.confirmed
    )
    detail = _until(gw, run_id, lambda d: bool(d.approvals or d.inputs))
    assert detail.summary.state is RunState.WAITING
    calls = json.loads(ws.control.read_text(encoding="utf-8")).get("calls", [])
    assert "csi_open_model" in {call["tool"] for call in calls}
    _stop(gw, ws.environ, run_id)


def test_column_design_over_the_etabs_fake_answers_scope_and_layouts_then_waits(tmp_path: Path) -> None:
    """Lane 7's helper over the etabs-mcp fake: answer the scope and layout asks as the screens would (JSON
    text for the object fields), and the cycle reads the synthetic model through the fake before it waits again."""
    ws = _fake_workspace("column_design", tmp_path / "ws")
    gw = LinkedGateway(ws.environ, services=ws.services, run_input=ws.run_input, report=False)
    run_id = gw.start_run(
        "column_design", ws.template, str(ws.model_file), PermissionMode.TRIAL, ws.basis, ws.confirmed
    )
    detail = _until(gw, run_id, lambda d: bool(d.inputs))
    asked = gw.input_request(detail.inputs[0])
    assert asked is not None
    scope_id = asked.request_id
    gw.answer_input(
        asked.request_id,
        {"scope": json.dumps({"frames": ["Steel"], "combinations": ["ULS"], "special_seismic": False})},
        ENGINEER,
        shown_sha256=asked.shown_sha256,
    )
    # The answered scope ask stays listed until the engine journals it, so wait for the layouts ask by its own id.
    detail = _until(gw, run_id, lambda d: any(i != scope_id for i in d.inputs))
    asked = gw.input_request(next(i for i in detail.inputs if i != scope_id))
    assert asked is not None
    layouts_id = asked.request_id
    layout = {
        "section": "ConcSq",
        "transverse_kind": "tied",
        "n_bars_b": 4,
        "n_bars_h": 4,
        "A_bar": {"source": "input", "value": 314.0, "unit": "mm2"},
        "d_prime": {"source": "input", "value": 50.0, "unit": "mm"},
    }
    gw.answer_input(
        asked.request_id, {"layouts": json.dumps({"sections": [layout]})}, ENGINEER, shown_sha256=asked.shown_sha256
    )
    detail = _until(gw, run_id, lambda d: bool(d.approvals) or any(i not in {scope_id, layouts_id} for i in d.inputs))
    assert detail.summary.state is RunState.WAITING
    calls = json.loads(ws.control.read_text(encoding="utf-8")).get("calls", [])
    assert "etabs_get_frame_forces" in {call["tool"] for call in calls}
    _stop(gw, ws.environ, run_id)


def test_isolated_footing_design_over_the_etabs_and_safe_fakes_waits_on_its_first_request(tmp_path: Path) -> None:
    """Lane 7's helper over lane 18's footing walk (the etabs-mcp and safe-mcp fakes): the shipped workflow reads
    the synthetic ETABS model through the fake server process and waits on the engineer's first request (the
    footing cases), with no host program started."""
    ws = _fake_workspace("isolated_footing_design", tmp_path / "ws")
    gw = LinkedGateway(ws.environ, services=ws.services, run_input=ws.run_input, report=False)
    run_id = gw.start_run(
        "isolated_footing_design", ws.template, str(ws.model_file), PermissionMode.TRIAL, ws.basis, ws.confirmed
    )
    detail = _until(gw, run_id, lambda d: bool(d.approvals or d.inputs) or d.summary.state is RunState.DONE)
    assert detail.summary.state is RunState.WAITING
    assert detail.inputs
    calls = json.loads(ws.control.read_text(encoding="utf-8")).get("calls", [])
    assert "etabs_get_joint_reactions" in {call["tool"] for call in calls}
    _stop(gw, ws.environ, run_id)


def test_a_workflow_without_a_server_fake_is_refused_in_words(tmp_path: Path) -> None:
    """Only the workflows with a server-process fake have a fake workspace; the refusal names them."""
    with pytest.raises(ValueError, match="no fake workspace"):
        _fake_workspace("no_such_workflow", tmp_path / "ws")


def test_an_engine_failure_is_the_runs_error_never_its_title(tmp_path: Path) -> None:
    # Lane 7 column walk: the engine's crash text ("unhandled errors in a TaskGroup") rode in the run's title, so the
    # thread and the calc note headed an Arabic page with it. It belongs in the run's error, shown as a failure note.
    gw, _environ = _gateway(tmp_path, ["approval", "data", "sign_off"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: bool(d.approvals))
    gw._exchange.record_error(run_id, "unhandled errors in a TaskGroup (1 sub-exception)")
    detail = gw.run(run_id)
    assert detail is not None
    assert "TaskGroup" not in detail.summary.title
    assert "TaskGroup" not in detail.summary.title_en
    assert "TaskGroup" not in detail.summary.title_ar
    assert detail.error == "unhandled errors in a TaskGroup (1 sub-exception)"


_LAYOUT = {
    "section": "ConcSq",
    "transverse_kind": "tied",
    "n_bars_b": 4,
    "n_bars_h": 4,
    "A_bar": {"source": "input", "value": 314.0, "unit": "mm2"},
    "d_prime": {"source": "input", "value": 50.0, "unit": "mm"},
}
_ANSWERS = {
    "Column scope": {"scope": json.dumps({"frames": ["Steel"], "combinations": ["ULS"], "special_seismic": False})},
    "Column layouts": {"layouts": json.dumps({"sections": [_LAYOUT]})},
}


def test_column_design_over_the_etabs_fake_reaches_approval_and_sign_off(tmp_path: Path) -> None:
    """Lane 22: with the code-pack route (#853), a column design run over lane 7's fake answers its asks and the
    engineer's turn, passes its promotion approval and is signed off: it ends done, past check_columns."""
    ws = _fake_workspace("column_design", tmp_path / "ws")
    gw = LinkedGateway(ws.environ, services=ws.services, run_input=ws.run_input, report=False)
    run_id = gw.start_run(
        "column_design", ws.template, str(ws.model_file), PermissionMode.TRIAL, ws.basis, ws.confirmed
    )
    done: set[str] = set()
    steps: list[str] = []

    def moved(d: RunDetail) -> bool:
        open_now = [r for r in (*d.approvals, *d.inputs) if r not in done]
        return (
            d.summary.state in (RunState.DONE, RunState.FAILED)
            or bool(open_now)
            or (d.awaiting_sign_off and "sign_off" not in done)
        )

    try:
        for _ in range(20):
            detail = _until(gw, run_id, moved)
            if detail.summary.state in (RunState.DONE, RunState.FAILED):
                break
            open_now = [r for r in (*detail.approvals, *detail.inputs) if r not in done]
            if not open_now:
                gw.sign_off(run_id, ENGINEER, {}, shown_sha256=detail.sign_off_sha256)
                done.add("sign_off")
                steps.append("sign off")
                continue
            request_id = open_now[0]
            if request_id in detail.approvals:
                approval = gw.approval(request_id)
                assert approval is not None
                gw.answer_approval(
                    request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
                )
                steps.append("approve")
            else:
                asked = gw.input_request(request_id)
                assert asked is not None
                values = _ANSWERS.get(asked.title) or {f.name: f.choices[0] for f in asked.fields if f.choices}
                gw.answer_input(request_id, values, ENGINEER, shown_sha256=asked.shown_sha256)
                steps.append(asked.title)
            done.add(request_id)
        assert detail.summary.state is RunState.DONE, (steps, detail.error)
        assert steps[-2:] == ["approve", "sign off"]
    finally:
        _stop(gw, ws.environ, run_id)
