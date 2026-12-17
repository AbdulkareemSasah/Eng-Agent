"""The run's own actions through the real gateway, over the harness's test kit (eng_harness.testing): take over and
retry a run, attach a file to a path answer, and the actions the harness does not offer, refused in words. No host
program, no network; every state is read back from the harness's journal or the run folder."""

import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from eng_harness import runs
from eng_harness.ports import InputAnswer, InputRequest
from eng_harness.testing import KIT_WORKFLOW, kit_services, write_kit_config

from eng_ui.gateway import FieldKind, GatewayError, PermissionMode, RunDetail, RunState
from eng_ui.harness_link import LinkedGateway
from eng_ui.not_linked import NOT_LINKED

ENGINEER = "Test Engineer"
TIMEOUT_S = 120.0  # generous under parallel suites; a wait returns as soon as the state is reached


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


def _running(environ: dict[str, str], run_id: str) -> bool:
    return runs.is_running(runs.open_workspace(environ), run_id)


def _status(environ: dict[str, str], run_id: str) -> str:
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        return journal.run().status


def _approve_open(gw: LinkedGateway, run_id: str) -> None:
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )


def test_previews_are_an_empty_list_not_a_refusal(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, [])
    assert tuple(gw.previews()) == ()
    assert tuple(gw.previews("run_any")) == ()
    assert gw.preview("any") is None


def test_reconcile_without_a_question_and_restore_are_refused_in_words(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path, [])
    with pytest.raises(GatewayError, match="interrupted write") as reconcile:
        gw.answer_reconcile("run_any", "1", applied=True, engineer=ENGINEER)
    with pytest.raises(GatewayError, match="model file") as restore:
        gw.restore_revision("run_any", 1, ENGINEER)
    assert NOT_LINKED not in str(reconcile.value)
    assert NOT_LINKED not in str(restore.value)


def test_take_over_pauses_the_run_and_retry_resumes_it(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: bool(d.approvals))

    gw.take_over(run_id, "1")
    _until(
        gw,
        run_id,
        lambda d: d.summary.state in (RunState.PAUSED, RunState.WAITING) and not _running(environ, run_id),
    )
    with pytest.raises(GatewayError, match="not running"):
        gw.take_over(run_id, "1")

    gw.retry_step(run_id, "1")
    _until(gw, run_id, lambda d: bool(d.approvals) and _running(environ, run_id))
    _approve_open(gw, run_id)
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    assert _status(environ, run_id) == "COMPLETED"


def test_retry_of_an_ended_run_is_refused_and_reruns_nothing(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, [])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    with pytest.raises(GatewayError, match="ended"):
        gw.retry_step(run_id, "1")
    assert _status(environ, run_id) == "COMPLETED"
    assert not _running(environ, run_id)


def _path_request(request_id: str) -> InputRequest:
    """A data request with one path field, shaped as the engine shapes a `PurePath` field of a workflow's model."""
    return InputRequest(
        request_id=request_id,
        kind="block",
        title="Which model?",
        fields_schema={
            "x-eng-input": "data",
            "type": "object",
            "properties": {
                "model": {"type": "string", "format": "path", "title": "Model"},
                "note": {"type": "string", "title": "Note"},
            },
            "required": ["model"],
        },
    )


def test_a_path_answer_takes_a_file_saved_in_the_run_folder(tmp_path: Path) -> None:
    gw, environ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(gw, run_id, lambda d: bool(d.approvals))
    request = _path_request("inp_path_test")
    gw._exchange.present_input(run_id, request)  # as the engine's input port presents it

    view = gw.input_request(request.request_id)
    assert view is not None
    kinds = {f.name: f.field_kind for f in view.fields}
    assert kinds == {"model": FieldKind.FILE, "note": FieldKind.TEXT}

    with pytest.raises(GatewayError, match="takes no file"):
        gw.attach_file(request.request_id, "note", "m.EDB", b"bytes")
    with pytest.raises(GatewayError, match="empty"):
        gw.attach_file(request.request_id, "model", "m.EDB", b"")
    gw.attach_file(request.request_id, "model", "..\\..\\outside\\m.EDB", b"model bytes")

    saved = runs.run_folder(runs.open_workspace(environ), run_id) / "attachments" / request.request_id / "m.EDB"
    assert saved.read_bytes() == b"model bytes"  # only the file's own name is kept, inside the run folder
    assert not (tmp_path / "outside").exists()

    gw.answer_input(request.request_id, {"model": "m.EDB"}, ENGINEER, shown_sha256=view.shown_sha256)
    answer = gw._exchange.take_answer(request.request_id)
    assert isinstance(answer, InputAnswer)
    assert answer.values == {"model": str(saved)}

    _approve_open(gw, run_id)
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def test_the_reconcile_card_answers_the_engines_question_about_an_interrupted_write(tmp_path: Path) -> None:
    """Lane 22: the engine asks `engine.in_flight` (applied, not_applied or abandon); the run page shows it as a
    reconcile card and the engineer's answer goes back as that choice, bound to the question as presented."""
    from eng_contract.ids import FixedClock, SeededIdSource
    from eng_harness.engine._inputs import Question, build_request, choice_schema
    from eng_harness.ports import InputAnswer

    gw, _ = _gateway(tmp_path, [])
    question = Question(
        name="outcome", prompt="What happened to the write", options=("applied", "not_applied", "abandon")
    )
    clock = FixedClock(1_767_225_600_000, 1)
    request = build_request(SeededIdSource(b"rc", clock), "inf_1", "engine.in_flight", "Write to m1",
                            choice_schema([question]))  # fmt: skip
    gw._exchange.present_input("run_x", request)
    gw.answer_reconcile("run_x", "inf_1", applied=False, engineer=ENGINEER)
    answer = gw._exchange.answers["inf_1"]
    assert isinstance(answer, InputAnswer)
    assert (answer.choices, answer.shown_sha256) == ({"outcome": "not_applied"}, request.fields_schema_sha256)
    with pytest.raises(GatewayError, match="interrupted write"):
        gw.answer_reconcile("another_run", "inf_1", applied=True, engineer=ENGINEER)  # not this run's question


def test_a_notice_names_its_run_and_its_title(tmp_path: Path) -> None:
    """Lane 24: the notifications page groups notices by run, with the run's title as the harness gives it."""
    gw, _ = _gateway(tmp_path, ["approval"])
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    [notice] = [n for n in gw.notices() if n.run_id == run_id]
    assert notice.run_title == detail.summary.title
    assert notice.link == f"/approvals/{detail.approvals[0]}"
    _approve_open(gw, run_id)
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def _sign_off_with_exceptions(gw: LinkedGateway, environ: dict[str, str]) -> Any:
    """A sign-off request whose stored preview holds one output and two exceptions, as decision 9 builds it."""
    from eng_contract.canonical import payload_sha256
    from eng_contract.envelope import Provenance
    from eng_harness.ports import ApprovalRequest
    from pydantic import JsonValue

    preview: dict[str, JsonValue] = {
        "items": [
            {"id": "out_0", "label": "Footing schedule", "refs": []},
            {"id": "outcome", "label": "Review accepted", "refs": []},
            {"id": "exc_1", "label": "footing F1 aci318_14.bearing FAIL", "refs": []},
            {"id": "exc_2", "label": "footing F2 aci318_14.shear NEEDS_ENGINEER", "refs": []},
        ],
        "diff_ref": None,
        "models": [],
    }
    store = runs.open_store(kit_services(), runs.open_workspace(environ))
    producer = Provenance(tool="test/sign-off", tool_version="1", inputs={}, started_at="2026-01-01T00:00:00.000Z",
                          duration_ms=0)  # fmt: skip
    ref = store.put("harness.approval_preview/1", preview, producer).result_id
    request = ApprovalRequest(
        request_id="apr_sign", run_id="run_x", kind="sign_off", title="Sign off the footing design", preview_ref=ref,
        shown_sha256=payload_sha256(preview), binding=(), items=("out_0", "outcome", "exc_1", "exc_2"),
    )  # fmt: skip
    gw._exchange.present_approval("run_x", request)
    return request


def test_a_sign_off_with_exceptions_needs_a_reason_for_each_and_keeps_the_verdicts(tmp_path: Path) -> None:
    """Lane 22 (B1): the sign-off page lists the sign-off's own exceptions (its exc_<n> items, from the run's
    results), each needs a written reason, and the answer accepts them with those reasons, bound to the shown hash."""
    from eng_harness.ports import ApprovalAnswer

    gw, environ = _gateway(tmp_path, [])
    request = _sign_off_with_exceptions(gw, environ)
    listed = gw._sign_off_exceptions(request)
    assert [(c.check_id, c.title, c.verdict.value) for c in listed] == [
        ("exc_1", "footing F1 aci318_14.bearing FAIL", "fail"),
        ("exc_2", "footing F2 aci318_14.shear NEEDS_ENGINEER", "needs_engineer"),
    ]
    with pytest.raises(GatewayError, match="exc_2"):  # one reason missing: not signed
        gw.sign_off("run_x", ENGINEER, {"exc_1": "checked by hand", "exc_2": "  "}, shown_sha256=request.shown_sha256)
    with pytest.raises(GatewayError, match="not an exception"):
        gw.sign_off("run_x", ENGINEER, {"out_0": "x", "exc_1": "a", "exc_2": "b"}, shown_sha256=request.shown_sha256)
    assert "apr_sign" not in gw._exchange.answers
    with pytest.raises(GatewayError):  # another hash than the one shown: refused
        gw.sign_off("run_x", ENGINEER, {"exc_1": "a", "exc_2": "b"}, shown_sha256="0" * 64)
    reasons = {"exc_1": "checked by hand", "exc_2": "temporary support, removed later"}
    gw.sign_off("run_x", ENGINEER, reasons, shown_sha256=request.shown_sha256)
    answer = gw._exchange.answers["apr_sign"]
    assert isinstance(answer, ApprovalAnswer)
    assert (answer.decision, answer.rejected_items, dict(answer.item_reasons)) == ("approve", (), reasons)
