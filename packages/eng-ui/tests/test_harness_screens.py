"""End to end through the screens: the real gateway over the harness's test kit (eng_harness.testing, ADR-0008
Proposed), no host program and no network. The engineer starts the run on the setup screen, approves the change,
answers the data request and an in-flight choice on the ask card, and signs off; the journal is the oracle."""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from eng_contract.canonical import payload_sha256
from eng_harness import runs
from eng_harness.ctx import Preview
from eng_harness.ports import InputAnswer
from eng_harness.testing import KIT_WORKFLOW, kit_choice_request, kit_services, write_kit_config
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.app import ROUTES, build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode, RunDetail, RunState
from eng_ui.harness_link import LinkedGateway
from eng_ui.i18n import Lang
from eng_ui.project_folders import load_known_projects

pytestmark = pytest.mark.anyio

ENGINEER = "Test Engineer"
TIMEOUT_S = 30.0
_PAGE_RETRIES = int(TIMEOUT_S / 0.1)  # should_see looks every 0.1 s: the run page within TIMEOUT_S


@pytest.fixture
def environ(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    return {"ENG_WORKSPACE": str(root)}


@pytest.fixture
def linked(environ: dict[str, str]) -> LinkedGateway:
    steps = ["approval", "data", "sign_off"]
    return LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": steps}, report=False)


@pytest.fixture
async def user(linked: LinkedGateway) -> AsyncIterator[User]:
    async with user_simulation(root=build_root(UiContext(gateway=linked, lang="en"))) as simulated:
        yield simulated


async def _answer_as(user: User, name: str) -> None:
    """The page names who answers (the configured engineer); 'change' opens the field, as the engineer would."""
    await user.should_see(f"Answering as {name}")
    user.find(marker="engineer-change").click()
    _set(user, "engineer", name)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


_MISSING_FIELD: object = object()


def _field(row: object, name: str) -> Any:
    """A view field the implementer creates, reached by name so this file type-checks before it exists."""
    value = getattr(row, name, _MISSING_FIELD)
    assert value is not _MISSING_FIELD, f"{type(row).__name__}.{name} is missing"
    return value


def _ref_text(value: object) -> str:
    """One preview ref as its text, however the view carries it: the string, the mapping, or the record."""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        ref = value.get("$ref")
        assert isinstance(ref, str)
        return ref
    ref = getattr(value, "ref", None)
    assert isinstance(ref, str)
    return ref


def _stored_preview(linked: LinkedGateway, environ: dict[str, str], request_id: str) -> Preview:
    """The preview the harness stored for `request_id`, read back from the result store (the oracle)."""
    presented = linked._exchange.presented_approval(request_id)
    assert presented is not None
    store = runs.open_store(linked._services, runs.open_workspace(environ))
    return Preview.model_validate(store.payload(presented[1].preview_ref))


def _element_id(element: object) -> int:
    """An element's id: elements are numbered as the screen builds them, so ids order the page top to bottom."""
    value = _field(element, "id")
    assert isinstance(value, int)
    return value


def _label_with(user: User, text: str) -> Any:
    """The first label, in page order, whose text holds `text`."""
    found = [
        element
        for element in user.find(kind=ui.label).elements
        if isinstance(element, ui.label) and text in element.text
    ]
    assert found, f"no label holds {text!r}"
    return min(found, key=_element_id)


def _button_with(user: User, text: str) -> Any:
    """The first button, in page order, whose text holds `text`."""
    found = [
        element
        for element in user.find(kind=ui.button).elements
        if isinstance(element, ui.button) and text in element.text
    ]
    assert found, f"no button holds {text!r}"
    return min(found, key=_element_id)


def _results_links(user: User) -> list[Any]:
    """The screen's own buttons or links to the results page (the sidebar's nav entry is neither)."""
    found: list[Any] = [
        element
        for element in user.find(kind=ui.button).elements
        if isinstance(element, ui.button) and "result" in element.text.lower()
    ]
    for element in user.find(kind=ui.link).elements:
        if isinstance(element, ui.link):
            props = _field(element, "props")
            href = props.get("href") if isinstance(props, Mapping) else None
            if href == "/results" or "result" in element.text.lower():
                found.append(element)
    return found


async def _start_kit_run(user: User, linked: LinkedGateway) -> str:
    """A kit run started on the setup screen, as the whole-run test starts it."""
    await user.open("/runs/new")
    user.find(marker=f"setup-workflow-{KIT_WORKFLOW}").click()
    _set(user, "setup-mode", "trial")
    await user.should_see(marker="ready-accepts")  # the readiness card enables Start once the harness accepts
    user.find(marker="setup-start").click()
    await user.should_see(marker="run-tabs", retries=_PAGE_RETRIES)  # Start runs off the event loop, then opens it
    [run_id] = [r.run_id for r in linked.runs()]
    return run_id


async def _until(gw: LinkedGateway, run_id: str, ready: Callable[[RunDetail], bool]) -> RunDetail:
    for _ in range(int(TIMEOUT_S / 0.05)):
        detail = gw.run(run_id)
        if detail is not None and ready(detail):
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} did not reach the state: {gw.run(run_id)}")


async def test_a_whole_run_through_the_screens(user: User, linked: LinkedGateway, environ: dict[str, str]) -> None:
    await user.open("/runs/new")
    user.find(marker=f"setup-workflow-{KIT_WORKFLOW}").click()
    _set(user, "setup-mode", "trial")
    await user.should_see(marker="ready-accepts")  # the readiness card enables Start once the harness accepts
    user.find(marker="setup-start").click()
    await user.should_see(marker="run-tabs", retries=_PAGE_RETRIES)  # Start runs off the event loop, then opens it
    [run_id] = [r.run_id for r in linked.runs()]

    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    await user.open(f"/runs/{run_id}")
    await user.should_see("Open approval")
    await user.should_not_see(marker="step-seconds")  # the kit's steps take 0 ms: no '0 s' on a step row
    await user.open(f"/approvals/{detail.approvals[0]}")
    await user.should_see(marker="approval-summary")  # what changes comes first
    await user.should_see(marker="breadcrumb")
    await _answer_as(user, ENGINEER)
    user.find("Approve").click()
    await user.should_see(marker="run-tabs")

    detail = await _until(linked, run_id, lambda d: bool(d.inputs))
    request_id = detail.inputs[0]
    await user.open(f"/inputs/{request_id}")
    user.find(marker=f"ask-{request_id}-label").type("kit label")
    _set(user, f"ask-{request_id}-engineer", ENGINEER)
    user.find(marker=f"ask-{request_id}-submit").click()

    await _until(linked, run_id, lambda d: d.awaiting_sign_off)
    await user.open(f"/runs/{run_id}/sign-off")
    await _answer_as(user, ENGINEER)
    user.find(marker="sign").click()

    await _until(linked, run_id, lambda d: d.summary.state is RunState.DONE)
    await user.open(f"/runs/{run_id}")
    await user.should_see(marker="run-tabs")  # a part not linked yet is left out or a neutral note, never broken
    # The usage tab: the harness records each model call's tokens (lane 22); a kit run calls no model, so none
    await user.should_not_see("This harness does not record model tokens")
    await user.should_not_see("previews: not linked")  # never the raw method name
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        assert journal.run().status == "COMPLETED"
        assert all(r.resolution is not None for r in journal.requests())


async def test_an_in_flight_choice_is_answered_on_the_ask_card(user: User, linked: LinkedGateway) -> None:
    # A choice arises only around a host write, which the kit has none of; the kit builds one as the engine does.
    request = kit_choice_request("engine.in_flight")
    linked._exchange.present_input("run_kit", request)  # what the run's input port does when the engine asks
    await user.open(f"/inputs/{request.request_id}")
    user.find(marker=f"ask-{request.request_id}-answer-yes").click()
    _set(user, f"ask-{request.request_id}-engineer", ENGINEER)
    user.find(marker=f"ask-{request.request_id}-submit").click()
    for _ in range(100):
        answer = linked._exchange.take_answer(request.request_id)
        if answer is not None:
            break
        await asyncio.sleep(0.02)
    assert isinstance(answer, InputAnswer)
    assert answer.choices == {"answer": "yes"}
    assert answer.by == ENGINEER


async def test_the_approval_view_and_page_show_the_stored_preview(
    user: User, linked: LinkedGateway, environ: dict[str, str]
) -> None:
    run_id = await _start_kit_run(user, linked)
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    assert _field(detail, "sign_off_request") == ""  # no sign-off is open yet
    request_id = detail.approvals[0]
    preview = _stored_preview(linked, environ, request_id)

    view = linked.approval(request_id)
    assert view is not None
    shown_items = _field(view, "shown_items")
    shown = [
        (_field(item, "id"), _field(item, "label"), [_ref_text(ref) for ref in _field(item, "refs")])
        for item in shown_items
    ]
    expected = [(item.id, item.label, [ref.ref for ref in item.refs]) for item in preview.items]
    assert shown == expected
    assert [item.id for item in preview.items] == ["kit_change"]
    assert list(_field(view, "shown_models")) == [
        model if isinstance(model, str) else model.model_key for model in preview.models
    ]
    assert _field(view, "shown_diff") == (preview.diff_ref.ref if preview.diff_ref is not None else "")

    await user.open(f"/approvals/{request_id}")
    await user.should_see(preview.items[0].label)
    await user.should_see("Approve")
    # everything the hash covers is on the screen before the button: the item's label precedes Approve
    assert _element_id(_label_with(user, preview.items[0].label)) < _element_id(_button_with(user, "Approve"))


async def test_the_sign_off_page_shows_the_request_and_its_empty_preview(
    user: User, linked: LinkedGateway, environ: dict[str, str]
) -> None:
    run_id = await _start_kit_run(user, linked)
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    approval = linked.approval(detail.approvals[0])
    assert approval is not None
    linked.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )
    detail = await _until(linked, run_id, lambda d: bool(d.inputs))
    asked = linked.input_request(detail.inputs[0])
    assert asked is not None
    linked.answer_input(asked.request_id, {"label": "kit label"}, ENGINEER, shown_sha256=asked.shown_sha256)
    detail = await _until(
        linked,
        run_id,
        lambda d: d.awaiting_sign_off and linked._exchange.sign_off_request(run_id) is not None,
    )

    presented = linked._exchange.sign_off_request(run_id)
    assert presented is not None
    sign_off_id = presented[0]
    assert _field(detail, "sign_off_request") == sign_off_id
    preview = _stored_preview(linked, environ, sign_off_id)
    assert preview.items == ()
    assert preview.models == ()
    assert preview.diff_ref is None

    view = linked.approval(sign_off_id)
    assert view is not None
    assert list(_field(view, "shown_items")) == []
    assert list(_field(view, "shown_models")) == []
    assert _field(view, "shown_diff") == ""

    await user.open(f"/runs/{run_id}/sign-off")
    await user.should_see("Test kit: sign off the test run")
    await user.should_see("holds no items")
    await user.should_see(marker="sign")
    # the request's title and its empty preview are shown before the Sign button, with a way to the results
    sign_button = next(iter(user.find(marker="sign").elements))
    assert _element_id(_label_with(user, "Test kit: sign off the test run")) < _element_id(sign_button)
    assert _element_id(_label_with(user, "holds no items")) < _element_id(sign_button)
    assert _results_links(user)


@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_no_linked_screen_shows_a_raw_not_linked_refusal_or_the_error_card(
    environ: dict[str, str], linked: LinkedGateway, lang: Lang
) -> None:
    # A finished kit run, so that the run pages have something to show.
    run_id = linked.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    approval = linked.approval(detail.approvals[0])
    assert approval is not None
    filled = {"run_id": run_id, "request_id": approval.request_id, "name": "none", "project_id": "workspace"}
    async with user_simulation(root=build_root(UiContext(gateway=linked, lang=lang, demo=False))) as user:
        for route in ROUTES:
            path = route
            for key, value in filled.items():
                path = path.replace("{" + key + "}", value)
            path = path.replace("{preview_id}", "none")
            await user.open(path)
            await asyncio.sleep(0.05)
            # The raw refusal names a method ("usage: not linked ..."); the neutral note does not.
            await user.should_not_see(": not linked to the harness yet", retries=1)
            await user.should_not_see(marker="screen-error", retries=1)


def _tamper_stored_preview(environ: dict[str, str], preview_ref: str) -> None:
    """Add an item to the stored preview and re-seal the record, so the store accepts it while its hash no longer
    equals the request's shown_sha256 (what an answer quotes)."""
    [path] = list(Path(environ["ENG_WORKSPACE"]).rglob(f"{preview_ref}.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    payload = record["payload"]
    assert isinstance(payload, dict)
    items = payload.setdefault("items", [])
    assert isinstance(items, list)
    items.append({"id": "tampered", "label": "[tampered label]", "refs": []})  # also changes an empty preview
    record["payload_sha256"] = payload_sha256(payload)
    path.write_text(json.dumps(record), encoding="utf-8")


async def test_an_approval_whose_stored_preview_does_not_match_its_hash_draws_no_buttons(
    user: User, linked: LinkedGateway, environ: dict[str, str]
) -> None:
    run_id = linked.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    presented = linked._exchange.presented_approval(detail.approvals[0])
    assert presented is not None
    _tamper_stored_preview(environ, presented[1].preview_ref)
    view = linked.approval(detail.approvals[0])
    assert view is not None
    assert view.preview_error  # what the hash binds is checked, not assumed
    await user.open(f"/approvals/{detail.approvals[0]}")
    await user.should_see(marker="preview-mismatch")
    await user.should_not_see("Approve")
    await user.should_not_see("[tampered label]")  # the tampered text is never offered for approval


async def test_a_sign_off_whose_stored_preview_does_not_match_draws_no_sign_button(
    user: User, environ: dict[str, str]
) -> None:
    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": ["sign_off"]}, report=False)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en", demo=False))) as signer:
        run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
        detail = await _until(gw, run_id, lambda d: d.awaiting_sign_off and bool(d.sign_off_request))
        presented = gw._exchange.presented_approval(detail.sign_off_request)
        assert presented is not None
        _tamper_stored_preview(environ, presented[1].preview_ref)
        await signer.open(f"/runs/{run_id}/sign-off")
        await signer.should_see(marker="preview-mismatch")
        await signer.should_not_see(marker="sign")


async def test_a_linked_approval_never_shows_a_zero_it_was_not_given(user: User, linked: LinkedGateway) -> None:
    run_id = linked.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    view = linked.approval(detail.approvals[0])
    assert view is not None
    assert view.changes_given is False  # the change list is linking item 13
    await user.open(f"/approvals/{detail.approvals[0]}")
    await user.should_not_see("0 changes")
    await user.should_see(marker="changes-not-linked")
    await user.should_not_see("items: 1")  # a count is shown with its label, never its raw key
    await user.should_see("Items in the request: 1")


async def test_results_says_how_results_appear_when_no_run_gave_any(user: User, linked: LinkedGateway) -> None:
    await _start_kit_run(user, linked)  # a kit run writes no report, calc note, schedule or drawing
    await user.open("/results")
    await user.should_see("Results appear here when a run gives them")


async def test_new_run_shows_the_workflow_in_arabic_as_the_harness_gives_it(linked: LinkedGateway) -> None:
    [kit] = [flow for flow in runs.list_workflows(kit_services()) if flow.name == KIT_WORKFLOW]
    assert kit.title_ar  # the kit declares its title and purpose in Arabic; the screen copies them
    async with user_simulation(root=build_root(UiContext(gateway=linked, lang="ar"))) as arabic:
        await arabic.open("/runs/new")
        await arabic.should_see(kit.title_ar)
        await arabic.should_see(kit.purpose_ar)
        await arabic.should_see(marker="setup-dry-run-unavailable")  # the harness has no dry run


async def test_a_linked_run_is_listed_by_its_title_in_the_interface_language(user: User, linked: LinkedGateway) -> None:
    """A linked run's summary carries the workflow's English and Arabic titles as the harness declares them, and
    the side list, Home and the run header show the one for the interface's language -- never the workflow's
    internal name or the run id."""
    [kit] = [flow for flow in runs.list_workflows(kit_services()) if flow.name == KIT_WORKFLOW]
    assert kit.title_ar
    assert kit.title_en
    run_id = await _start_kit_run(user, linked)
    [summary] = linked.runs()
    assert (summary.title_en, summary.title_ar) == (kit.title_en, kit.title_ar)
    assert summary.title == kit.title_en
    for lang, title in (("ar", kit.title_ar), ("en", kit.title_en)):
        async with user_simulation(root=build_root(UiContext(gateway=linked, lang=lang))) as shown:  # type: ignore[arg-type]
            await shown.open("/")
            await shown.should_see(title)  # the side list and Home name the run by it
            await shown.should_not_see(KIT_WORKFLOW)
            await shown.should_not_see(run_id)
            await shown.open(f"/runs/{run_id}")
            await shown.should_see(title)  # the run page header
            await shown.should_not_see(KIT_WORKFLOW)


async def test_the_start_screen_opens_a_workspace_folder_on_the_harness(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    # Lane 15: behind the first screen the demo gateway waits; opening the kit workspace (it holds harness.toml)
    # switches this same context to the real gateway, remembers the folder under ENG_UI_HOME, and goes Home.
    folder = environ["ENG_WORKSPACE"]
    ui_environ = {"ENG_UI_HOME": str(tmp_path / "ui-home")}
    ctx = UiContext(gateway=DemoGateway(), lang="en", demo=True, environ=ui_environ, start_pending=True)
    async with user_simulation(root=build_root(ctx)) as opening:
        await opening.open("/start")
        await opening.should_see(marker="start-screen")
        _set(opening, "start-folder", folder)
        opening.find(marker="start-open").click()
        for _ in range(50):
            if not ctx.start_pending:
                break
            await asyncio.sleep(0.02)
        await opening.should_see(marker="top-bar")
        await opening.open("/")
        await opening.should_see(marker="conv-hello")  # the conversation is the first surface
        await opening.should_not_see(marker="start-screen")
        await opening.should_not_see("Demo data: not linked to the harness yet")
    assert isinstance(ctx.gateway, LinkedGateway)
    assert ctx.demo is False
    assert ctx.start_pending is False
    known = load_known_projects(ui_environ)
    assert [Path(entry.folder).resolve() for entry in known] == [Path(folder).resolve()]


async def test_an_approval_answered_in_the_thread_lets_the_kit_run_finish(environ: dict[str, str]) -> None:
    """Lane 24: the conversation's approval card answers the harness's own request, bound to the shown hash."""
    from eng_ui.screens.thread_cards import pending_cards, run_progress

    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": ["approval"]}, report=False)
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = await _until(gw, run_id, lambda d: bool(d.approvals))
    request_id = detail.approvals[0]
    ctx = UiContext(gateway=gw, lang="en")
    ctx.engineer = "Test Engineer"

    def root() -> None:
        run_progress(ctx, run_id)
        pending_cards(ctx, run_id)

    async with user_simulation(root=root) as user:
        await user.open("/")
        await user.should_see(marker=f"thread-approval-{request_id}")
        user.find(marker=f"approve-{request_id}").click()
        await _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


async def test_a_finished_kit_run_reads_as_the_harnesss_checked_reply(environ: dict[str, str]) -> None:
    """Lane 24: run_reply draws the harness's run_summary (lane 22's agent.run_reply) above the activity line, in
    place of the app's fixed sentences."""
    from eng_ui.screens.thread_cards import run_reply

    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": []}, report=False)
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    await _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)
    summary = gw.run_summary(run_id)
    assert "0 of 0" not in summary.result  # a run with no steps says nothing of steps
    ctx = UiContext(gateway=gw, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-summary-{run_id}")
        await user.should_see(summary.understood.splitlines()[0])
        await user.should_not_see(marker=f"reply-intro-{run_id}")
        await user.should_not_see(marker=f"reply-summary-refused-{run_id}")


# The Arabic-only crawl (lane 22, night item 1): the Latin-letter words an Arabic screen may show.
ALLOWED_LATIN = frozenset(
    {
        # programs and the platform
        "ETABS",
        "SAFE",
        "SAP",
        "Revit",
        "AutoCAD",
        "IDEA",
        "StatiCa",
        "Eng-Agent",
        "Sasaah",
        "Studio",
        "Synapse",
        # providers and models
        "Anthropic",
        "OpenAI",
        "DeepSeek",
        "Google",
        "Gemini",
        "Groq",
        "Mistral",
        "OpenRouter",
        "xAI",
        "Claude",
        "Ollama",
        "Jev",
        "typesafe",
        # formats, protocols, tools, keys, units and the language switch
        "stdio",
        "calcnote",
        "uv",
        "ms",
        "Ctrl",
        "Shift",
        "Enter",
        "Esc",
        "Alt",
        "Tab",
        "English",
        "kN",
        "kPa",
        "MPa",
        "mm",
        "cm",
    }
)
KIT_TEXTS = ("Test kit", "testing_kit", "kit_change")  # the test kit's own strings: never on a linked owner's screen


def _shown_texts(user: User) -> list[str]:
    """Every text a visible element shows: labels, button text, placeholders, option labels; never an icon name,
    what was typed into a field, or an identifier drawn in monospace (a name, like a file name)."""
    from nicegui.elements.icon import Icon
    from nicegui.elements.mixins.value_element import ValueElement as _Value

    texts: list[str] = []
    for element in user.current_layout.descendants():
        if isinstance(element, Icon) or "eng-mono" in element.classes:
            continue
        if not all(e.visible for e in (element, *element.ancestors())):
            continue
        props = element.props
        texts += [str(props[k]) for k in ("text", "label", "placeholder", "error-message", "hint") if props.get(k)]
        text = getattr(element, "text", None)
        if isinstance(text, str):
            texts.append(text)
        if isinstance(element, _Value):
            texts += [str(o) for o in getattr(element, "_labels", None) or []]
        content = props.get("content") or props.get("innerHTML")
        if isinstance(content, str):
            texts.append(content)
    return texts


def _latin_words(text: str) -> list[str]:
    """The Latin-letter words of `text` that are not allowed: paths, addresses, file names, ids, tokens holding a
    digit, package and server names (lower-case with hyphens) and acronyms are names, not words."""
    import re

    words: list[str] = []
    for token in re.sub(r"Sasaah Studio for \w+", " ", text).split():
        if re.search(r"\d|[\\/]|://|=", token) or token.startswith("."):
            continue
        if re.fullmatch(r"[\w-]+\.[A-Za-z]{1,6}[.,;:)»]*", token):
            continue
        for word in re.findall(r"[A-Za-z][A-Za-z_'-]*[A-Za-z]", token):
            if word in ALLOWED_LATIN or word.isupper() or re.fullmatch(r"[a-z]+(-[a-z]+)+", word):
                continue
            words.append(word)
    return words


async def test_every_arabic_screen_shows_no_latin_word_but_names(
    environ: dict[str, str], linked: LinkedGateway
) -> None:
    """Every route, the conversation thread with the agent's reply and a run's reply, in Arabic over the kit: no
    English word reaches the owner, only names (programs, providers, formats, files, ids)."""
    from eng_ui.conversations import ConversationStore
    from eng_ui.screens.conversation import reply_text

    run_id = linked.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    approval = linked.approval(detail.approvals[0])
    assert approval is not None
    store = ConversationStore()
    ctx = UiContext(gateway=linked, lang="ar", demo=False, conversations=store)
    said = "صمم أعمدة النموذج"
    conv = store.start(said, "")
    store.add_message(conv.conversation_id, "app", reply_text(ctx, linked.converse(conv.conversation_id, said)))
    store.set_run(conv.conversation_id, run_id)
    filled = {"run_id": run_id, "request_id": approval.request_id, "name": "none", "project_id": "workspace"}
    root = Path(environ["ENG_WORKSPACE"])
    own = (str(root.parents[2]), str(root.parents[2]).replace("\\", "/"), "Test Engineer", root.name)  # his data
    found: list[str] = []
    async with user_simulation(root=build_root(ctx)) as user:
        for route in [*ROUTES, f"/c/{conv.conversation_id}"]:
            path = route
            for key, value in filled.items():
                path = path.replace("{" + key + "}", value)
            await user.open(path.replace("{preview_id}", "none"))
            await asyncio.sleep(0.1)
            for text in _shown_texts(user):
                if any(kit in text for kit in KIT_TEXTS):
                    continue
                for mine in own:
                    text = text.replace(mine, " ")
                found += [f"{route}: {word!r} in {text[:100]!r}" for word in _latin_words(text)]
                if "بيانات تجريبية" in text:  # nothing 'demo' on a linked owner's screen
                    found.append(f"{route}: demo wording in {text[:100]!r}")
    assert found == [], chr(10).join(found)


async def test_a_run_left_when_the_app_closed_offers_resume_then_its_approval(environ: dict[str, str]) -> None:
    """Lane 24, found in an Arabic walk: after the app closed while a run waited, the new app lists the run's approval
    but cannot present it (no worker holds the run). The reply offers Resume instead of a dead end; after resuming,
    the approval is a card again and can be answered."""
    from eng_ui.screens.thread_cards import pending_cards

    first = LinkedGateway(
        environ, services=kit_services(), run_input=lambda _f, _m: {"steps": ["approval"]}, report=False
    )
    run_id = first.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    await _until(first, run_id, lambda d: bool(d.approvals))
    first.take_over(run_id, "1")  # the run stops; its approval stays open in the journal
    await _until(first, run_id, lambda _d: not runs.is_running(runs.open_workspace(environ), run_id))
    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": ["approval"]}, report=False)
    listed = await _until(gw, run_id, lambda d: bool(d.approvals))
    assert gw.approval(listed.approvals[0]) is None  # listed, not presented: nothing holds the run
    ctx = UiContext(gateway=gw, lang="en")
    ctx.engineer = "Test Engineer"
    async with user_simulation(root=lambda: pending_cards(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"thread-resume-{run_id}")
        user.find(marker=f"thread-resume-go-{run_id}").click()
        resumed = await _until(gw, run_id, lambda d: bool(d.approvals) and gw.approval(d.approvals[0]) is not None)
        await user.should_see(marker=f"thread-approval-{resumed.approvals[0]}", retries=100)  # redrawn on a tick
        await user.should_not_see(marker=f"thread-resume-{run_id}")


@pytest.mark.parametrize("workflow", ["model_edit_cycle", "column_design", "isolated_footing_design"])
async def test_a_shipped_workflow_run_reads_in_arabic(tmp_path: Path, workflow: str) -> None:
    """Lane 22 over lane 7's server-process fakes: a run of each shipped workflow that has one, waiting on its first
    request; its run page, its request card and its thread (agent and run reply) show no English word but names."""
    import importlib

    # the sibling test module as pytest's importlib mode names it (a plain import is not found by mypy)
    runs_tests = importlib.import_module("tests.test_harness_runs")
    _fake_workspace, _stop = runs_tests._fake_workspace, runs_tests._stop

    from eng_ui.conversations import ConversationStore

    ws = _fake_workspace(workflow, tmp_path / "ws")
    gw = LinkedGateway(ws.environ, services=ws.services, run_input=ws.run_input, report=False)
    run_id = gw.start_run(workflow, ws.template, str(ws.model_file), PermissionMode.TRIAL, ws.basis, ws.confirmed)
    try:
        detail = await _until(gw, run_id, lambda d: bool(d.approvals or d.inputs))
        request = (detail.inputs or detail.approvals)[0]
        store = ConversationStore()
        conv = store.start("عدّل النموذج", "")
        store.set_run(conv.conversation_id, run_id)
        ctx = UiContext(gateway=gw, lang="ar", demo=False, conversations=store)
        kind = "inputs" if detail.inputs else "approvals"
        servers = ("csi", "etabs_mcp", "safe_mcp")  # the fakes' server section names in their harness.toml
        own = (  # the fake's own data: folders, the model file, the engineer's name, its server section names
            str(tmp_path),
            str(tmp_path).replace("\\",
            "/"),
            Path(ws.model_file).name,
            "Test Engineer",
            "engineer:test",
            "ws",
            *servers,
        )  # fmt: skip
        found: list[str] = []
        async with user_simulation(root=build_root(ctx)) as user:
            for path in (f"/runs/{run_id}", f"/{kind}/{request}", f"/c/{conv.conversation_id}"):
                await user.open(path)
                await asyncio.sleep(0.2)
                for text in _shown_texts(user):
                    if any(kit in text for kit in KIT_TEXTS):
                        continue
                    for mine in own:  # whole tokens only: 'csi' is not cut out of 'sasaah-csi-mcp'
                        text = re.sub(rf"(?<![\w-]){re.escape(mine)}(?![\w-])", " ", text)
                    found += [f"{path}: {word!r} in {text[:100]!r}" for word in _latin_words(text)]
        assert found == [], chr(10).join(found)
    finally:
        _stop(gw, ws.environ, run_id)


def test_a_worker_failure_is_unwrapped_to_its_cause_with_its_traceback() -> None:
    """Lane 22: a task group's wrapper says nothing; the Details text leads with the real sub-exception."""
    from eng_ui.harness_link import _failure_text

    async def check() -> None:
        raise KeyError("max_axial_strength")

    async def run() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(check())

    try:
        asyncio.run(run())
    except ExceptionGroup as failed:
        text = _failure_text(failed)
    assert text.startswith("KeyError: 'max_axial_strength'")
    assert "Traceback" in text
    assert "TaskGroup" not in text.splitlines()[0]


async def test_the_project_memory_is_shown_corrected_and_forgotten_on_the_project_page(
    environ: dict[str, str], linked: LinkedGateway
) -> None:
    """Lane 22: his stated fact is on the project page with its source; a correction keeps the old fact marked
    corrected; forgetting marks it; the greeting links to the section."""
    from eng_harness.agent._memory import ProjectMemory, Quoted, save_memory

    from eng_ui.i18n import t

    project = linked.active_project()
    assert project is not None
    stated = "The soil bearing capacity is 150 kPa."
    save_memory(Path(project.folder), ProjectMemory(facts=(Quoted(stated, 1, "2026-12-18T03:00:00+00:00"),)))
    async with user_simulation(root=build_root(UiContext(gateway=linked, lang="en", demo=False))) as user:
        await user.open("/")
        await user.should_see(marker="conv-memory")
        await user.open(f"/projects/{project.project_id}")
        await user.should_see(marker="project-memory")
        await user.should_see(stated)
        await user.should_see(t("memory.turn", "en", n="1"))
        _set(user, "memory-words-0", "The soil bearing capacity is 200 kPa.")
        user.find(marker="memory-correct-0").click()
        await asyncio.sleep(0.1)
        await user.should_see("The soil bearing capacity is 200 kPa.")
        await user.should_see(marker="memory-state-0")  # the old fact stays, marked corrected
        await user.should_see(t("memory.correction", "en", n="1"))
    assert [(f.text, f.state) for f in linked.project_memory().facts] == [
        (stated, "superseded"),
        ("The soil bearing capacity is 200 kPa.", "current"),
    ]
    linked.forget_fact("The soil bearing capacity is 200 kPa.")
    assert [f.state for f in linked.project_memory().facts] == ["superseded", "forgotten"]
