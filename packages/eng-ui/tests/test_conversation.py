"""The conversation (owner's order of 2026-12-17): one sentence, the questions with suggestions, Start, the run in
the thread. Over the demo gateway, which reads no message (the fixed questions)."""

import asyncio

import pytest
from nicegui import ui
from nicegui.testing.user import User

from eng_ui.context import UiContext
from eng_ui.conversations import ConversationStore
from eng_ui.gateway import SETUP_KEYS, AgentReply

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
