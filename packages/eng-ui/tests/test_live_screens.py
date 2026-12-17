"""Round four: the ask card, the agent's thinking, the goal and task list, previews of drawings and models, the results
browser, notifications, and a demo run that moves on by itself."""

import asyncio
import re
import zlib
from collections.abc import Callable, MutableMapping
from dataclasses import replace
from typing import Any

import pytest
from nicegui import app as nicegui_app
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing.user import User

from eng_ui import demo, demo_previews
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import (
    FieldKind,
    GatewayError,
    InputField,
    NoticeKind,
    PermissionMode,
    PreviewKind,
    RunDetail,
    RunState,
    StepState,
    TaskState,
    ThoughtKind,
)
from eng_ui.screens.notifications import on_notice_page
from eng_ui.screens.previews import PREVIEW_URL, PreviewFiles, preview_response, serve_previews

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


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _until_waiting(gateway: DemoGateway, run_id: str) -> None:
    for _ in range(10):
        detail = gateway.run(run_id)
        assert detail is not None
        if detail.inputs:
            return
        gateway.advance(run_id)
    raise AssertionError("the demo run never asked")


# ---- demo data -----------------------------------------------------------------------------------------------------
def test_field_kinds_follow_the_schema() -> None:
    assert InputField("a", "A", choices=("x",)).field_kind is FieldKind.CHOICE
    assert InputField("a", "A", unit="m").field_kind is FieldKind.NUMBER
    assert InputField("a", "A", minimum=0).field_kind is FieldKind.NUMBER
    assert InputField("a", "A").field_kind is FieldKind.TEXT
    assert InputField("a", "A", kind=FieldKind.FILE).field_kind is FieldKind.FILE


def test_seeded_run_has_goal_tasks_and_thoughts(gateway: DemoGateway) -> None:
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert detail.goal
    assert {t.state for t in detail.tasks} >= {TaskState.DONE, TaskState.RUNNING, TaskState.NEXT}
    kinds = {t.kind for s in detail.steps for t in s.thoughts}
    assert {ThoughtKind.RULE, ThoughtKind.THOUGHT, ThoughtKind.TOOL_CALL, ThoughtKind.DECISION} <= kinds
    ask = gateway.input_request("inp-demo-1")
    assert ask is not None
    assert ask.step_id == "s4"
    assert ask.asked_by
    kinds_asked = {f.field_kind for f in ask.fields}
    assert kinds_asked == {FieldKind.NUMBER, FieldKind.CHOICE, FieldKind.FILE, FieldKind.TEXT}
    choice = next(f for f in ask.fields if f.field_kind is FieldKind.CHOICE)
    assert choice.suggested in choice.choices
    assert len(choice.choice_notes) == len(choice.choices)


def test_previews_are_valid_files(gateway: DemoGateway) -> None:
    found = {p.preview_id: p for p in gateway.previews()}
    assert {"pv-demo-model", "pv-demo-plan", "pv-demo-schedule", "pv-demo-sheet"} <= set(found)
    assert [p.preview_id for p in gateway.previews("run-demo-2")] == ["pv-demo-schedule"]
    times = [p.at for p in gateway.previews() if p.at is not None]
    assert times == sorted(times, reverse=True)

    plan = gateway.preview("pv-demo-plan")
    assert plan is not None
    assert plan.data.startswith(b"<svg")
    assert b"<script" not in plan.data
    sheet = gateway.preview("pv-demo-sheet")
    assert sheet is not None
    assert sheet.data.startswith(b"\x89PNG\r\n\x1a\n")
    idat = sheet.data.index(b"IDAT")
    size = int.from_bytes(sheet.data[idat - 4 : idat], "big")
    zlib.decompress(sheet.data[idat + 4 : idat + 4 + size])  # the image data inflates
    schedule = gateway.preview("pv-demo-schedule")
    assert schedule is not None
    assert schedule.data.startswith(b"%PDF-")
    assert schedule.data.rstrip().endswith(b"%%EOF")
    start = int(schedule.data.rsplit(b"startxref", 1)[1].split()[0])
    assert schedule.data[start:].startswith(b"xref")
    model = gateway.preview("pv-demo-model")
    assert model is not None
    assert model.summary.kind is PreviewKind.MODEL
    assert len(model.frames) == len(demo_previews.frames())
    assert {s.label for s in model.frames if s.changed} == {"demo-B12-S2", "demo-CB2", "demo-CC2"}
    assert {s.label: s.ratio for s in model.frames if s.label == "demo-CB2"} == {"demo-CB2": 1.08}
    assert gateway.preview("nope") is None


def test_preview_bytes_are_served_sandboxed(gateway: DemoGateway) -> None:
    served = preview_response(gateway, "pv-demo-plan")
    assert served.status == 200
    assert served.media == "image/svg+xml"
    assert preview_response(gateway, "pv-demo-schedule").media == "application/pdf"
    assert preview_response(gateway, "pv-demo-model").status == 404  # a model is drawn, never served
    assert preview_response(gateway, "nope").status == 404


async def _call(app: PreviewFiles, method: str, path: str) -> tuple[int, dict[bytes, bytes], bytes]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    await app({"type": "http", "method": method, "path": path}, receive, send)
    return sent[0]["status"], dict(sent[0]["headers"]), sent[1]["body"]


async def test_the_byte_route(gateway: DemoGateway) -> None:
    app = PreviewFiles(gateway)
    status, headers, body = await _call(app, "GET", "/eng-preview/pv-demo-sheet")
    assert status == 200
    assert headers[b"content-type"] == b"image/png"
    assert headers[b"content-security-policy"] == b"sandbox"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert body.startswith(b"\x89PNG")
    status, _, body = await _call(app, "HEAD", "/eng-preview/pv-demo-sheet")
    assert (status, body) == (200, b"")
    assert (await _call(app, "POST", "/eng-preview/pv-demo-sheet"))[0] == 405
    assert (await _call(app, "GET", "/eng-preview/../../etc/passwd"))[0] == 404
    await app({"type": "lifespan"}, receive=_never, send=_never)  # anything but http is left alone


async def test_the_byte_route_follows_a_gateway_switch(gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch) -> None:
    # Lane 15: the route is mounted with the context behind /start (demo gateway), and the engineer then switches
    # that same context to another gateway; the bytes must come from the new gateway, per request, not the old one.
    ctx = UiContext(gateway=gateway, lang="en")
    app = PreviewFiles(ctx)
    status, _, _body = await _call(app, "GET", "/eng-preview/pv-demo-sheet")
    assert status == 200
    other = DemoGateway()

    def no_preview(_preview_id: str) -> None:
        return None

    monkeypatch.setattr(other, "preview", no_preview)
    ctx.gateway = other
    assert app.gateway is other
    status, _, _body = await _call(app, "GET", "/eng-preview/pv-demo-sheet")
    assert status == 404


async def _never(*_args: object) -> Any:
    raise AssertionError("not called")


def test_the_route_is_mounted_once(gateway: DemoGateway) -> None:
    serve_previews(gateway)
    serve_previews(gateway)
    assert sum(getattr(r, "path", "") == PREVIEW_URL for r in nicegui_app.routes) == 1


def test_attach_file_rules(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="no input request"):
        gateway.attach_file("nope", "demo_drawing", "a.dxf", b"x")
    with pytest.raises(GatewayError, match="not a file field"):
        gateway.attach_file("inp-demo-1", "demo_value", "a.dxf", b"x")
    with pytest.raises(GatewayError, match="one of"):
        gateway.attach_file("inp-demo-1", "demo_drawing", "a.exe", b"x")
    with pytest.raises(GatewayError, match="empty"):
        gateway.attach_file("inp-demo-1", "demo_drawing", "a.dxf", b"")
    gateway.attach_file("inp-demo-1", "demo_drawing", "plan.DXF", b"0\nSECTION")
    assert any("plan.DXF (9 bytes)" in e.text for e in gateway.audit("run-demo-1"))


def test_a_file_answer_must_have_an_accepted_type(gateway: DemoGateway) -> None:
    values = {"demo_value": "1", "demo_choice": "demo-option-a", "demo_drawing": "notes.txt"}
    with pytest.raises(GatewayError, match="one of"):
        gateway.answer_input("inp-demo-1", values, "eng", shown_sha256=_input_hash(gateway, "inp-demo-1"))
    gateway.answer_input(
        "inp-demo-1", {**values, "demo_drawing": "plan.pdf"}, "eng", shown_sha256=_input_hash(gateway, "inp-demo-1")
    )
    assert gateway.input_request("inp-demo-1") is None


def test_a_started_run_moves_on_and_asks(gateway: DemoGateway, start: Callable[..., str]) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    detail = gateway.run(run_id)
    assert detail is not None
    assert detail.goal.startswith("demo:")
    assert detail.tasks[0].state is TaskState.RUNNING
    _until_waiting(gateway, run_id)
    detail = gateway.run(run_id)
    assert detail is not None
    assert detail.inputs == (f"inp-{run_id}",)
    assert {s.title: s.state for s in detail.steps}["Approval"] is StepState.WAITING
    assert all(s.thoughts for s in detail.steps if s.state is StepState.DONE)
    assert gateway.preview(f"pv-{run_id}-model") is not None  # added after the dry run
    gateway.advance(run_id)  # waits while the question is open
    assert gateway.run(run_id) == detail
    ask = gateway.input_request(f"inp-{run_id}")
    assert ask is not None
    choice = ask.fields[0]
    gateway.answer_input(
        ask.request_id, {choice.name: choice.suggested}, "eng", shown_sha256=_input_hash(gateway, ask.request_id)
    )
    for _ in range(10):
        gateway.advance(run_id)
    detail = gateway.run(run_id)
    assert detail is not None
    assert detail.summary.state is RunState.DONE
    assert all(t.state is TaskState.DONE for t in detail.tasks)
    gateway.advance(run_id)  # a finished run stays as it is
    assert gateway.run(run_id) == detail


def test_the_view_moves_a_live_run(
    gateway: DemoGateway, start: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    first = gateway.run(run_id)
    assert first is not None
    assert gateway.run(run_id) == first  # not yet: at most one step per LIVE_SECONDS
    monkeypatch.setattr(demo, "LIVE_SECONDS", 0.0)
    moved = gateway.run(run_id)
    assert moved is not None
    assert moved.steps[0].state is StepState.DONE


def test_an_open_ask_is_a_notice(gateway: DemoGateway) -> None:
    kinds = {n.kind for n in gateway.notices()}
    assert {NoticeKind.INPUT, NoticeKind.APPROVAL} <= kinds


# ---- run view ------------------------------------------------------------------------------------------------------
async def test_run_view_shows_goal_tasks_thoughts_previews_and_the_ask(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see(marker="run-goal")
    await user.should_see(marker="run-goal-text")
    await user.should_see("Tasks")
    await user.should_see(marker="task-0-done")
    await user.should_see("working on it")
    await user.should_see(marker="thoughts-s2")
    await user.should_see("How the agent worked (4)")
    await user.should_see(marker="preview-pv-demo-plan")
    await user.should_see(marker="ask-inp-demo-1")  # the question shows inside the run, not only on its own page
    user.find(marker="ask-inp-demo-1-demo_value").type("2")
    user.find(marker="ask-inp-demo-1-demo_choice-demo-option-a").click()
    user.find(marker="ask-inp-demo-1-engineer").type("eng")
    user.find(marker="ask-inp-demo-1-submit").click()
    await _settle()
    await user.should_not_see(marker="ask-inp-demo-1")
    assert gateway.input_request("inp-demo-1") is None


async def test_a_choice_shows_which_is_picked(user: User) -> None:
    await user.open("/inputs/inp-demo-1")
    a = user.find(marker="ask-inp-demo-1-demo_choice-demo-option-a")
    b = user.find(marker="ask-inp-demo-1-demo_choice-demo-option-b")
    a.click()
    assert "is-active" in a.elements.pop().classes
    b.click()
    assert "is-active" in b.elements.pop().classes
    assert "is-active" not in user.find(marker="ask-inp-demo-1-demo_choice-demo-option-a").elements.pop().classes


async def test_a_file_reaches_the_gateway(user: User, gateway: DemoGateway) -> None:
    await user.open("/inputs/inp-demo-1")
    upload = user.find(marker="ask-inp-demo-1-demo_drawing").elements.pop()
    assert isinstance(upload, ui.upload)
    await upload.handle_uploads([SmallFileUpload("plan.dxf", "application/dxf", b"0\nSECTION")])
    await user.should_see("Attached: plan.dxf")
    await upload.handle_uploads([SmallFileUpload("plan.exe", "application/octet-stream", b"x")])
    await user.should_see("Reference drawing: one of")
    assert any("plan.dxf" in e.text for e in gateway.audit("run-demo-1"))


async def test_the_view_redraws_only_on_change(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    user.find(marker="ask-inp-demo-1-demo_value").type("7")
    await asyncio.sleep(2.2)  # one timer tick with nothing new: the typed answer is kept
    value = user.find(marker="ask-inp-demo-1-demo_value").elements.pop()
    assert isinstance(value, ValueElement)
    assert value.value == "7"


async def test_home_lists_the_open_asks(user: User) -> None:
    await user.open("/home")
    await user.should_see(marker="home-ask-inp-demo-1")


# ---- previews and results ------------------------------------------------------------------------------------------
async def test_drawing_preview_with_zoom(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ui, "run_javascript", calls.append)
    await user.open("/previews/pv-demo-plan")
    await user.should_see("Plan with the changed columns (demo)")
    await user.should_see(marker="preview-image")
    await user.should_see("Drag to pan, scroll to zoom")
    await user.should_see(marker="preview-download")
    user.find(marker="zoom-in").click()
    user.find(marker="zoom-fit").click()
    await _settle()
    zooms = [call for call in calls if call.startswith("engZoom")]  # the root also sets Quasar's lang direction
    assert len(zooms) == 2
    assert zooms[0].endswith(", 1.25)")
    assert zooms[1].endswith(", 0)")


async def test_pdf_and_model_previews(user: User) -> None:
    await user.open("/previews/pv-demo-schedule")
    await user.should_see(marker="preview-pdf")
    await user.open("/previews/pv-demo-model")
    await user.should_see(marker="preview-model")
    await user.should_see("Members this run changed: demo-B12-S2, demo-CB2, demo-CC2")
    await user.open("/previews/nope")
    await user.should_see("This preview was not found")


async def test_results_are_grouped_by_run_newest_first(user: User, gateway: DemoGateway) -> None:
    await user.open("/results")
    await user.should_see("What each run gave, newest first: report, calculation note, schedules and drawings")
    for preview_id in ("pv-demo-model", "pv-demo-plan", "pv-demo-schedule", "pv-demo-sheet"):
        await user.should_see(marker=f"preview-{preview_id}")
    with_previews = {p.run_id for p in gateway.previews()}
    for run_id in with_previews:
        await user.should_see(marker=f"results-run-{run_id}")  # each run with outputs is its own group
    _set(user, "results-search", "no such words")
    await _settle()
    await user.should_see("No run with results matches the search")
    await user.should_not_see(marker="preview-pv-demo-sheet")
    _set(user, "results-search", "")
    await _settle()
    user.find(marker="preview-pv-demo-sheet").click()
    await user.should_see(marker="preview-image")


async def test_bell_list_and_read_all(user: User, gateway: DemoGateway) -> None:
    await user.open("/")
    await user.should_see(marker="top-bell")
    await user.should_see(marker="top-unread")
    user.find(marker="top-bell").click()
    await user.should_see(marker="bell-menu")
    await user.should_see(marker="bell-input:inp-demo-1")  # the newest notices, in words, in the bell's menu
    user.find(marker="bell-all").click()
    await user.should_see("Notifications")
    await user.should_see(marker="notice-input:inp-demo-1")
    user.find(marker="notices-read-all").click()
    await _settle()
    assert all(n.read for n in gateway.notices())
    await user.should_not_see(marker="top-unread")


async def test_notices_are_grouped_by_run_newest_first(user: User, gateway: DemoGateway) -> None:
    notices = gateway.notices()
    waiting = next(n for n in notices if n.notice_id == "input:inp-demo-1")
    assert waiting.run_id
    assert waiting.run_title
    await user.open("/notifications")
    await user.should_see(marker=f"notices-group-{waiting.run_id}")
    await user.should_see(marker=f"notices-run-{waiting.run_id}")
    await user.should_see(marker=f"notice-unread-{waiting.notice_id}")
    row = user.find(marker=f"notice-{waiting.notice_id}").elements.pop()
    words = [e.text for e in row.descendants() if isinstance(e, ui.label)]
    assert words
    assert not any("inp-demo-1" in w for w in words)  # the row says it in words; the id is in the group's Details
    await user.should_see(marker=f"details-notices-{waiting.run_id}")
    stamps = [n.at for n in notices]
    assert stamps == sorted(stamps, reverse=True)


async def test_opening_a_notice_marks_it_read(user: User, gateway: DemoGateway) -> None:
    await user.open("/notifications")
    user.find(marker="notice-open-input:inp-demo-1").click()
    await user.should_see(marker="ask-inp-demo-1")
    assert next(n for n in gateway.notices() if n.notice_id == "input:inp-demo-1").read


async def test_desktop_alerts_ask_the_window(user: User, gateway: DemoGateway) -> None:
    user.javascript_rules[re.compile(r"engAskNotify\(\)")] = lambda _m: "granted"
    user.javascript_rules[re.compile(r"engNotify\(.*\)")] = lambda _m: "granted"
    await user.open("/notifications")
    await user.should_see("not known yet")
    _set(user, "notices-desktop", True)
    await _settle()
    assert gateway.notify_prefs().desktop
    await user.should_see("allowed")
    _set(user, "notify-run_done", False)
    await _settle()
    assert NoticeKind.RUN_DONE not in gateway.notify_prefs().kinds
    user.find(marker="notices-test").click()
    await _settle()
    await user.should_see("allowed")


async def test_a_new_notice_shows_a_toast(user: User, gateway: DemoGateway, start: Callable[..., str]) -> None:
    await user.open("/")
    run_id = start(gateway, PermissionMode.DRY_RUN)
    _until_waiting(gateway, run_id)
    await user.open("/audit")  # the notifier looks again on each page change
    await user.should_see("Input waiting: Model edit cycle (demo)")


def test_on_notice_page() -> None:
    cases = [
        ("/approvals/apr-1", "/approvals/apr-1", True),  # the notice's own page
        ("/approvals/apr-1?meter=1", "/approvals/apr-1", True),  # a query on the current path still matches
        ("/inputs/inp-1", "/inputs/inp-1", True),
        ("/usage", "/usage", True),
        ("/runs/run-1", "/runs/run-1", True),
        ("/runs/run-1/sign-off", "/runs/run-1", True),  # a tab of the same run
        ("/runs/run-1", "/runs/run-1/sign-off", True),  # the run page for a notice under it
        ("/runs/run-1/calc-note", "/runs/run-1/sign-off", True),
        ("/runs/run-1/", "/runs/run-1", True),  # a trailing slash is the same page
        ("/approvals/other", "/approvals/apr-1", False),
        ("/runs/run-2", "/runs/run-1/sign-off", False),  # a different run
        ("/runs/new", "/runs/run-1", False),
        ("/", "/runs/run-1", False),
        ("/runs/run-1", "/approvals/apr-1", False),  # the run page is not the approval page
        ("/runs/run-1", "/inputs/inp-1", False),
        ("", "/approvals/apr-1", False),
        ("/", "", False),
    ]
    for current, link, expected in cases:
        assert on_notice_page(current, link) is expected, (current, link)
    # the conversation of the same run answers the notice in place; another run's conversation does not
    assert on_notice_page("/c/conv-1", "/runs/run-1", "run-1") is True
    assert on_notice_page("/c/conv-1", "/runs/run-1/sign-off", "run-1") is True
    assert on_notice_page("/c/conv-1?meter=1", "/runs/run-1", "run-1") is True
    assert on_notice_page("/c/conv-1", "/runs/run-1", "run-2") is False
    assert on_notice_page("/c/conv-1", "/runs/run-2", "run-1") is False
    assert on_notice_page("/c/conv-1", "/runs/run-1", "") is False
    assert on_notice_page("/runs/run-1", "/approvals/apr-1", "run-1") is False
    assert on_notice_page("/c/conv-1", "/approvals/apr-1", "run-1", notice_run_id="run-1") is True
    assert on_notice_page("/c/conv-1", "/approvals/apr-1", "run-2", notice_run_id="run-1") is False


async def test_provider_shows_the_request_its_style_sends(user: User) -> None:
    await user.open("/providers/demo-messages")
    await user.should_see(marker="provider-test-request")
    await user.should_see("POST https://example.invalid/messages/v1/messages")


def test_arabic_labels_cover_round_four(ctx: UiContext) -> None:
    ctx.lang = "ar"
    for key in ("ask.suggested", "run.goal", "task.running", "thought.thought", "preview.changed", "results.title"):
        assert ctx.tr(key) != key


# ---- lane 15: polling, the current step, the pause hint -------------------------------------------------------------


def _counting_runs(gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    calls = {"n": 0}
    original = gateway.run

    def counting(run_id: str) -> RunDetail | None:
        calls["n"] += 1
        return original(run_id)

    monkeypatch.setattr(gateway, "run", counting)
    return calls


async def test_polling_stops_for_an_ended_run(
    user: User, gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _counting_runs(gateway, monkeypatch)
    await user.open("/runs/run-demo-4")  # done
    await _settle()
    before = calls["n"]
    await asyncio.sleep(2.2)
    assert calls["n"] == before


async def test_polling_continues_for_a_waiting_run(
    user: User, gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _counting_runs(gateway, monkeypatch)
    await user.open("/runs/run-demo-1")  # waiting on the engineer: still live
    await _settle()
    before = calls["n"]
    await asyncio.sleep(2.2)
    assert calls["n"] > before


async def test_a_new_request_appears_as_the_waiting_card_on_the_next_tick(
    user: User, gateway: DemoGateway, start: Callable[..., str]
) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    await user.should_not_see(marker=f"waiting-input-inp-{run_id}")
    _until_waiting(gateway, run_id)  # the request opens outside the page; no reload happens
    await asyncio.sleep(2.5)
    await _settle()
    await user.should_see(marker=f"waiting-input-inp-{run_id}")


async def test_the_current_step_is_marked_and_counts_up(
    user: User, gateway: DemoGateway, start: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo, "LIVE_SECONDS", 3600.0)  # the demo run does not move on by itself here
    run_id = start(gateway, PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    current = user.find(marker="step-current").elements
    assert len(current) == 1
    assert "eng-step-current" in current.pop().classes
    await user.should_see(marker="step-elapsed")

    def elapsed_text() -> str:
        label = user.find(marker="step-elapsed").elements.pop()
        assert isinstance(label, ui.label)
        assert re.search(r"\d", label.text) is not None
        return str(label.text)

    before = elapsed_text()
    for _ in range(50):  # the label ticks once a second; a loaded machine may be late, so wait up to 5 s
        await asyncio.sleep(0.1)
        if elapsed_text() != before:
            break
    assert elapsed_text() != before


async def test_no_elapsed_label_without_a_journaled_start(
    user: User, gateway: DemoGateway, start: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo, "LIVE_SECONDS", 3600.0)
    run_id = start(gateway, PermissionMode.DRY_RUN)
    original = gateway.run

    def unstamped(one_id: str) -> RunDetail | None:
        detail = original(one_id)
        if detail is None:
            return None
        return replace(detail, steps=tuple(replace(s, started_at=None) for s in detail.steps))

    monkeypatch.setattr(gateway, "run", unstamped)
    await user.open(f"/runs/{run_id}")
    assert len(user.find(marker="step-current").elements) == 1
    await user.should_not_see(marker="step-elapsed")


async def test_the_pause_hint_sits_next_to_pause(user: User) -> None:
    await user.open("/runs/run-demo-1")
    await user.should_see(marker="run-pause-hint")
    await user.should_see(
        "Pause stops the run at its next safe point: the step that is running finishes, "
        "nothing is undone, and Resume continues from there."
    )


def test_the_pause_hint_in_both_languages(ctx: UiContext) -> None:
    ctx.lang = "en"
    assert ctx.tr("run.pause_hint").startswith("Pause stops the run at its next safe point")
    ctx.lang = "ar"
    assert ctx.tr("run.pause_hint") != "run.pause_hint"
    assert "تشغيل" in ctx.tr("run.pause_hint")
