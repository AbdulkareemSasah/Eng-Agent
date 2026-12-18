"""The conversation (owner's order of 2026-12-17): one sentence, the questions with suggestions, Start, the run in
the thread. Over the demo gateway, which reads no message (the fixed questions)."""

import asyncio
from dataclasses import replace

import pytest
from nicegui import ui
from nicegui.testing.user import User

from eng_ui.context import UiContext
from eng_ui.conversations import ConversationStore
from eng_ui.gateway import SETUP_KEYS, AgentReply, GatewayError, RunProposal

pytestmark = pytest.mark.anyio


async def _settle() -> None:
    await asyncio.sleep(0.2)


async def _say(user: User, text: str) -> None:
    user.find(marker="conv-input").type(text)
    user.find(marker="conv-send").click()
    await _settle()


async def test_the_app_opens_on_the_conversation_box(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="conv-hello")
    await user.should_see(marker="conv-input")
    await user.should_see(marker="conv-no-model")  # the demo reads no message: the one line about the key


def _value_markers(user: User) -> list[str]:
    found = set()
    for element in user.find(kind=ui.input).elements:
        for marker in element._markers:
            if marker.startswith("conv-value-") and not marker.startswith("conv-value-use-"):
                found.add(marker)
    return sorted(found)


async def test_one_sentence_asks_the_questions_with_suggestions(user: User, ctx: UiContext) -> None:
    await user.open("/")
    await _say(user, "صمم أعمدة النموذج")
    conv = ctx.conversations.all()[0]
    assert conv.title == "صمم أعمدة النموذج"
    assert conv.setup
    await user.open(f"/c/{conv.conversation_id}")
    for key in SETUP_KEYS:
        await user.should_see(marker=f"conv-q-{key}")
    await user.should_see(marker=f"conv-item-{conv.conversation_id}")  # listed in the side bar by what was asked


async def test_clicking_the_suggestions_then_start_starts_a_run_in_the_thread(user: User, ctx: UiContext) -> None:
    await user.open("/")
    await _say(user, "عدّل النموذج وحلّل")
    conv_id = ctx.conversations.all()[0].conversation_id
    await user.open(f"/c/{conv_id}")
    for key in SETUP_KEYS:
        user.find(marker=f"conv-s-{key}-0").click()
        await _settle()
    await user.should_see(marker="conv-summary")
    for key in SETUP_KEYS:
        await user.should_see(marker=f"conv-sum-{key}")
    await user.should_see(marker="conv-refusal")  # a value asked each run is still empty: no start yet
    for name in [n.removeprefix("conv-value-") for n in _value_markers(user)]:
        user.find(marker=f"conv-value-{name}").type("1")
        user.find(marker=f"conv-value-use-{name}").click()
        await _settle()
    user.find(marker="conv-start").click()
    await _settle()
    conv = ctx.conversations.get(conv_id)
    assert conv is not None
    run_id = conv.run_id
    assert run_id
    assert ctx.gateway.run(run_id) is not None


async def test_the_missing_basis_refusal_is_shown_in_the_interfaces_words(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The harness refuses a start in its own sentence, naming fields by path; the summary must not show that
    # raw sentence (English dotted paths on an Arabic page), but the same fields in the interface's labels.
    monkeypatch.setattr(
        ctx.gateway,
        "start_refusal",
        lambda *a: (
            "missing required basis fields: foundation.soil_unit_weight_kN_m3, "
            "checks.equilibrium_relative_tolerance_ratio"
        ),
    )
    await user.open("/")
    await _say(user, "عدّل النموذج وحلّل")
    conv_id = ctx.conversations.all()[0].conversation_id
    await user.open(f"/c/{conv_id}")
    for key in SETUP_KEYS:
        user.find(marker=f"conv-s-{key}-0").click()
        await _settle()
    await user.should_see(marker="conv-refusal")
    await user.should_see("Missing required basis values:")
    await user.should_see("Unit weight of the soil above the footing")
    await user.should_not_see("missing required basis fields")
    await user.should_not_see("foundation.soil_unit_weight_kN_m3")


async def test_answers_settled_by_the_proposal_are_recorded_and_start_uses_them(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The model read the sentence and settled workflow, model file and mode itself (basis still asked):
    # those answers must be recorded on the conversation, or the summary shows blanks and Start does nothing.
    settled = {"workflow": "model_edit_cycle", "model_file": "C:/p/tower.EDB", "basis": "template", "mode": "trial"}
    monkeypatch.setattr(
        ctx.gateway,
        "propose_run",
        lambda text, answers: RunProposal(
            understood="",
            workflow_id="model_edit_cycle",
            template_id="blank@0.1.0",
            questions=(),
            by_model=True,
            settled=settled,
        ),
    )
    await user.open("/")
    await _say(user, "صمم القواعد")
    conv_id = ctx.conversations.all()[0].conversation_id
    await user.open(f"/c/{conv_id}")
    await _settle()
    conv = ctx.conversations.get(conv_id)
    assert conv is not None
    assert conv.answers["model_file"] == "C:/p/tower.EDB"
    assert conv.answers["mode"] == "trial"
    await user.should_see(marker="conv-summary")
    for name in [n.removeprefix("conv-value-") for n in _value_markers(user)]:
        user.find(marker=f"conv-value-{name}").type("1")
        user.find(marker=f"conv-value-use-{name}").click()
        await _settle()
    user.find(marker="conv-start").click()
    await _settle()
    conv = ctx.conversations.get(conv_id)
    assert conv is not None
    assert conv.run_id  # Start started a run with the settled answers


async def test_change_reopens_one_question(user: User, ctx: UiContext) -> None:
    await user.open("/")
    await _say(user, "صمم القواعد")
    conv_id = ctx.conversations.all()[0].conversation_id
    await user.open(f"/c/{conv_id}")
    for key in SETUP_KEYS:
        user.find(marker=f"conv-s-{key}-0").click()
        await _settle()
    user.find(marker="conv-change-mode").click()
    await _settle()
    await user.should_see(marker="conv-q-mode")
    await user.should_not_see(marker="conv-q-workflow")


async def test_an_agent_reply_is_shown_in_its_fixed_order(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = AgentReply(
        understood="فهمت: تريد قراءة ملف المخطط.",
        result="عدد الأعمدة: 12",
        sources=("plan.dxf, layer COLUMNS",),
        needs=("سماكة البلاطة",),
        wrote=(".eng/extracts/plan-columns.json",),
        next_step="أقرأ ملف النموذج؟",
    )
    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: reply)  # the agent's turn, faked
    await user.open("/")
    await _say(user, "اقرأ المخطط")
    conv = ctx.conversations.all()[0]
    assert not conv.setup  # no run was asked for: no setup questions
    text = conv.messages[-1].text
    order = [reply.understood, reply.result, reply.sources[0], reply.needs[0], reply.wrote[0], reply.next_step]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)


async def test_a_typed_answer_in_the_thread_survives_the_poll(user: User, ctx: UiContext) -> None:
    """While the run waits, the conversation polls it; a poll tick must not rebuild the pending card and wipe
    what the engineer has already typed (or picked) into it."""
    ctx.engineer = "مهندس الاختبار"  # the thread asks the name once before any answer card; given here
    conv = ctx.conversations.start("عدّل النموذج وحلّل", "")
    ctx.conversations.set_run(conv.conversation_id, "run-demo-1")  # a waiting run with a data request
    await user.open(f"/c/{conv.conversation_id}")
    await user.should_see(marker="thread-input-inp-demo-1")
    user.find(marker="ask-inp-demo-1-demo_value").type("3")
    await asyncio.sleep(3.4)  # past the conversation poll interval (POLL_S = 3s)
    box = user.find(marker="ask-inp-demo-1-demo_value").elements.pop()
    assert isinstance(box, ui.input)
    assert box.value == "3"


def test_conversations_are_kept_in_their_file(tmp_path: object) -> None:
    from pathlib import Path

    path = Path(str(tmp_path)) / "c.json"
    store = ConversationStore(path)
    conv = store.start("صمم الأعمدة", "C:/p")
    store.answer(conv.conversation_id, "mode", "trial")
    again = ConversationStore(path).get(conv.conversation_id)
    assert again is not None
    assert again.answers == {"mode": "trial"}
    assert again.title == "صمم الأعمدة"


def test_the_ui_module_imports() -> None:
    assert ui is not None


_REPLY = AgentReply(
    understood="فهمت: تريد قراءة ملف المخطط.",
    result="عدد الأعمدة: 12",
    sources=("plan.dxf, layer COLUMNS",),
    read=("plan.dxf: full",),
    needs=("سماكة البلاطة",),
    wrote=(".eng/extracts/plan-columns.json",),
    next_step="أقرأ ملف النموذج؟",
)


async def test_an_agent_reply_is_drawn_in_its_parts_at_reply_density(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 24: understood and result as prose, sources and what was read as a quiet list, needs as a list, what it
    wrote as file chips, the next step as one line; the reply is kept with its message and drawn again."""
    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: _REPLY)
    await user.open("/")
    await _say(user, "اقرأ المخطط")
    for marker in ("agent-understood", "agent-result", "agent-sources", "agent-needs", "agent-draft-0", "agent-next"):
        await user.should_see(marker=marker)
    await user.should_see("plan-columns.json")
    conv = ctx.conversations.all()[0]
    assert conv.messages[-1].parts is not None  # kept, so the thread draws it again after a reload


async def test_put_in_project_folder_names_the_target_and_shows_a_refusal_in_words(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def deliver(draft_name: str, target: str) -> str:
        calls.append((draft_name, target))
        raise GatewayError("plan-columns.json exists in the project folder: it is not replaced")

    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: _REPLY)
    monkeypatch.setattr(ctx.gateway, "deliver", deliver)
    await user.open("/")
    await _say(user, "اقرأ المخطط")
    user.find(marker="agent-deliver-0").click()
    await user.should_see(marker="agent-deliver-target-0")  # the target is named before anything is written
    assert calls == []
    user.find(marker="agent-deliver-confirm-0").click()
    await user.should_see("it is not replaced")
    assert calls == [(".eng/extracts/plan-columns.json", "plan-columns.json")]


async def test_put_in_project_folder_writes_on_confirm(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[str] = []

    def deliver(draft_name: str, target: str) -> str:
        written.append(target)
        return f"C:/project/{target}"

    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: _REPLY)
    monkeypatch.setattr(ctx.gateway, "deliver", deliver)
    await user.open("/")
    await _say(user, "اقرأ المخطط")
    user.find(marker="agent-deliver-0").click()
    user.find(marker="agent-deliver-confirm-0").click()
    await _settle()
    assert written == ["plan-columns.json"]


def test_conversations_live_in_the_open_projects_eng_folder(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from eng_ui.demo import DemoGateway

    folder = Path(str(tmp_path)) / "villa"
    folder.mkdir()
    gw = DemoGateway()
    project = gw.active_project()
    assert project is not None
    monkeypatch.setattr(gw, "active_project", lambda: replace(project, folder=str(folder)))
    ctx = UiContext(gateway=gw, lang="ar", conversations_in_project=True)
    ctx.sync_conversations().start("صمم الأعمدة", str(folder))
    assert (folder / ".eng" / "conversations.json").is_file()
    assert [c.title for c in UiContext(gateway=gw, conversations_in_project=True).sync_conversations().all()] == [
        "صمم الأعمدة"
    ]


async def test_a_request_that_is_no_workflow_is_answered_plainly_and_a_long_one_says_it_was_shortened(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 24: no proposal means no setup questions, the nearest thing offered as the next step, and the note that
    older turns were shortened (the harness's count) in the reply's density."""
    reply = AgentReply(
        understood="فهمت: تريد تصميم بلاطة مسطحة.",
        result="لا يوجد في هذا النظام سير عمل لتصميم البلاطات بعد.",
        next_step="أقرب ما يمكنني: تعديل النموذج وتشغيل التحليل ثم قراءة القوى؛ هل أبدأ؟",
        compacted=3,
    )
    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: reply)
    await user.open("/")
    await _say(user, "صمم البلاطة")
    await user.should_see(marker="agent-next")
    await user.should_see("أقرب ما يمكنني")
    await user.should_see(marker="agent-compacted")
    conv = ctx.conversations.all()[0]
    assert not conv.setup  # no shipped workflow asked for: no setup questions
    await user.should_not_see(marker="conv-q-workflow")


async def test_a_model_file_the_agent_asks_to_read_opens_on_one_click_as_the_next_turn(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 24: each file in to_open is an 'open to read' chip; a click is the engineer's own action, kept in the
    thread, and the next turn goes to the agent with that file in open_models."""
    asked = AgentReply(understood="أحتاج أن أقرأ النموذج لأعدّ الأعمدة.", to_open=("C:/p/villa.EDB",))
    answered = AgentReply(understood="قرأت النموذج.", result="عدد الأعمدة: 12")
    calls: list[tuple[str, tuple[str, ...]]] = []

    def converse(conversation_id: str, text: str, open_models: tuple[str, ...] = ()) -> AgentReply:
        calls.append((text, tuple(open_models)))
        return answered if open_models else asked

    monkeypatch.setattr(ctx.gateway, "converse", converse)
    await user.open("/")
    await _say(user, "كم عمودًا في النموذج؟")
    await user.should_see(marker="agent-to-open")
    assert calls == [("كم عمودًا في النموذج؟", ())]  # nothing opened before the click
    user.find(marker="agent-open-0").click()
    await _settle()
    assert calls[-1] == (ctx.tr("agent.open_to_read_said", name="villa.EDB"), ("C:/p/villa.EDB",))
    await user.should_see("عدد الأعمدة: 12")
    conv = ctx.conversations.all()[0]
    assert [m.role for m in conv.messages] == ["engineer", "app", "engineer", "app"]


async def test_an_arabic_reply_in_the_english_interface_lays_out_by_its_own_text(
    user: User, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 15's first-start walk: the reply's paragraphs, the engineer's bubble and the lists follow their own
    text's direction (dir=auto), whatever the interface's language."""
    monkeypatch.setattr(ctx.gateway, "converse", lambda conversation_id, text: _REPLY)
    await user.open("/")
    await _say(user, "اقرأ المخطط")
    for marker in ("agent-understood", "agent-result", "conv-msg-0"):
        element = user.find(marker=marker).elements.pop()
        assert element.props.get("dir") == "auto", marker
    needs = user.find(marker="agent-needs").elements.pop()
    assert all(e.props.get("dir") == "auto" for e in needs.descendants() if isinstance(e, ui.label))
