"""A run read as the assistant's reply (screens/thread_cards.py), over the demo: each part draws only what the
gateway gives, answers in place, and links to the full details."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import pytest
from nicegui import ui
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import AgentReply, GatewayError, RunState
from eng_ui.screens.thread_cards import pending_cards, result_messages, run_progress, run_reply

pytestmark = pytest.mark.anyio


@pytest.fixture
def gateway() -> DemoGateway:
    return DemoGateway()


def _first(gateway: DemoGateway, wanted: Callable[[str], bool]) -> str:
    return next(r.run_id for r in gateway.runs() if wanted(r.run_id))


async def _thread(gateway: DemoGateway, run_id: str) -> AsyncIterator[User]:
    ctx = UiContext(gateway=gateway, lang="en")
    ctx.engineer = "Test Engineer"
    answered: list[int] = []

    def root() -> None:
        run_progress(ctx, run_id)
        pending_cards(ctx, run_id, on_done=lambda: answered.append(1))
        result_messages(ctx, run_id)

    async with user_simulation(root=root) as user:
        await user.open("/")
        yield user


async def test_the_activity_is_one_line_that_opens_to_thin_step_lines(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.steps))
    detail = gateway.run(run_id)
    assert detail is not None
    first = detail.steps[0]
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-progress-count-{run_id}")
        await user.should_not_see(marker=f"thread-step-{run_id}-{first.step_id}")  # collapsed until opened
        user.find(marker=f"thread-progress-toggle-{run_id}").click()
        await user.should_see(marker=f"thread-step-{run_id}-{first.step_id}")
        await user.should_see(marker=f"thread-open-run-{run_id}")


async def test_a_waiting_run_names_the_step_it_stopped_at(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-live-{run_id}")
        await user.should_see("I need your approval before I write to the model:")


async def test_the_whole_reply_says_what_it_runs_first(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-{run_id}")
        await user.should_see(marker=f"reply-intro-{run_id}")
        await user.should_see(marker=f"thread-checks-{run_id}-0")


async def test_the_intro_names_the_workflow_in_the_interfaces_language(gateway: DemoGateway) -> None:
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert detail.summary.title_ar
    assert detail.summary.title_en
    ctx = UiContext(gateway=gateway, lang="ar")
    async with user_simulation(root=lambda: run_reply(ctx, "run-demo-1")) as user:
        await user.open("/")
        await user.should_see(marker="reply-intro-run-demo-1")  # the reply draws once its reads are in
        intro = user.find(marker="reply-intro-run-demo-1").elements.pop()
        assert isinstance(intro, ui.label)
        assert detail.summary.title_ar in intro.text
        assert detail.summary.title_en not in intro.text


async def test_an_approval_is_answered_in_place_bound_to_the_shown_hash(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-approval-{request_id}")
        user.find(marker=f"approve-{request_id}").click()
        await user.should_not_see(marker=f"thread-approval-{request_id}")  # answered: the card is gone
    after = gateway.run(run_id)
    assert after is not None
    assert request_id not in after.approvals


async def test_a_data_request_is_answered_in_place_in_its_compact_form(gateway: DemoGateway) -> None:
    async for user in _thread(gateway, "run-demo-1"):
        await user.should_see(marker="thread-input-inp-demo-1")
        await user.should_see(marker="ask-inp-demo-1-demo_drawing-attach")  # a small attach chip, no drop zone
        await user.should_see("Answering as Test Engineer")
        number = user.find(marker="ask-inp-demo-1-demo_value").elements.pop()
        assert isinstance(number, ui.input)
        number.value = "3"
        user.find(marker="ask-inp-demo-1-demo_choice-demo-option-b").click()
        user.find(marker="ask-inp-demo-1-submit").click()
        await user.should_not_see(marker="thread-input-inp-demo-1")
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert "inp-demo-1" not in detail.inputs


def test_the_name_question_in_arabic() -> None:
    ctx = UiContext(gateway=DemoGateway(), lang="ar")
    assert ctx.tr("answer.who") == "باسم من أجيب؟"


async def test_an_empty_profile_name_is_asked_once_in_the_thread(gateway: DemoGateway) -> None:
    assert gateway.profile().name == ""
    ctx = UiContext(gateway=gateway, lang="en")
    assert ctx.engineer == ""
    answered: list[int] = []

    def root() -> None:
        pending_cards(ctx, "run-demo-1", on_done=lambda: answered.append(1))

    async with user_simulation(root=root) as user:
        await user.open("/")
        await user.should_see(marker="answer-name-card")
        await user.should_see("Who should I answer as?")
        await user.should_not_see("Answering as")
        await user.should_not_see(marker="thread-input-inp-demo-1")
        name = user.find(marker="answer-name-input").elements.pop()
        assert isinstance(name, ui.input)
        name.value = "New Engineer"
        user.find(marker="answer-name-submit").click()
        await user.should_not_see(marker="answer-name-card")
        await user.should_see(marker="thread-input-inp-demo-1")
        await user.should_see("Answering as New Engineer")
        number = user.find(marker="ask-inp-demo-1-demo_value").elements.pop()
        assert isinstance(number, ui.input)
        number.value = "3"
        user.find(marker="ask-inp-demo-1-demo_choice-demo-option-b").click()
        user.find(marker="ask-inp-demo-1-submit").click()
        await user.should_not_see(marker="thread-input-inp-demo-1")
    assert gateway.profile().name == "New Engineer"
    assert ctx.engineer == "New Engineer"
    detail = gateway.run("run-demo-1")
    assert detail is not None
    assert "inp-demo-1" not in detail.inputs


async def test_reject_in_the_reply_asks_for_the_reason_first(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    async for user in _thread(gateway, run_id):
        await user.should_not_see(marker=f"approval-reason-{request_id}")  # a prompt: Approve and Reject only
        user.find(marker=f"reject-{request_id}").click()
        await user.should_see(marker=f"approval-reason-{request_id}")
    after = gateway.run(run_id)
    assert after is not None
    assert request_id in after.approvals  # nothing was answered by the first click


async def test_the_sign_off_card_signs_in_place(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.awaiting_sign_off))
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-sign-off-{run_id}")
        await user.should_see(marker=f"sign-off-form-{run_id}")
        await user.should_see(marker="sign")


async def test_the_result_is_prose_with_the_harnesss_counts_and_files_as_chips(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    e = gateway.run_engineering(run_id)
    counts = e.check_counts[0]
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-checks-{run_id}-0")
        await user.should_see(f"{counts.total} checks, as the harness counted them:")
        await user.should_see(marker=f"thread-attention-{run_id}")  # what needs the engineer, first, by name
        await user.should_see(marker=f"thread-file-calc-note-{run_id}")
        user.find(marker=f"thread-file-calc-note-{run_id}-download").click()


async def test_a_run_with_nothing_to_show_draws_no_result(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: not gateway.run_engineering(r).verdicts)
    async for user in _thread(gateway, run_id):
        await user.should_not_see(marker=f"thread-checks-{run_id}-0")
        await user.should_not_see(marker=f"thread-file-calc-note-{run_id}")


async def test_the_runs_summary_from_the_gateway_is_the_replys_prose(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    summary = AgentReply(
        understood="شغّلت تصميم الأعمدة على النموذج.",
        result="13 تحققًا: 9 يحقق، 1 لا يحقق، 3 يحتاج المهندس.",
        needs=("demo-CA1-S3: التسليح الطولي",),
        next_step="راجع العمود demo-CA1-S3؟",
    )
    monkeypatch.setattr(gateway, "run_summary", lambda _run_id, _lang="": summary)
    ctx = UiContext(gateway=gateway, lang="ar")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-summary-{run_id}")
        await user.should_see(summary.result)
        await user.should_see(marker="agent-needs")
        await user.should_see(marker="agent-next")
        await user.should_see(marker=f"thread-progress-{run_id}")  # the activity stays below the prose
        await user.should_not_see(marker=f"reply-intro-{run_id}")  # no fixed sentence beside the model's words


async def test_without_a_summary_the_fixed_sentences_stand_in(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    ctx = UiContext(gateway=gateway, lang="en")  # the demo refuses run_summary as not linked
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-intro-{run_id}")
        await user.should_see(marker=f"thread-checks-{run_id}-0")
        await user.should_not_see(marker=f"reply-summary-refused-{run_id}")  # not linked is no refusal


async def test_a_refused_summary_says_why_and_keeps_the_fixed_sentences(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))

    def refuse(_run_id: str, _lang: str = "") -> AgentReply:
        raise GatewayError("the reply quoted a number the stored results do not hold")

    monkeypatch.setattr(gateway, "run_summary", refuse)
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-intro-{run_id}")
        await user.should_see("the stored results do not hold")


async def test_a_paused_run_with_nothing_open_offers_to_resume(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 24, found in a walk: after the app closed mid-run, the run shows paused with no open request; its reply
    offers one Resume, which asks the gateway to resume it."""
    run_id = "run-demo-5"
    detail = gateway.run(run_id)
    assert detail is not None
    paused = replace(detail, summary=replace(detail.summary, state=RunState.PAUSED), reconcile=(), approvals=(),
                     inputs=(), awaiting_sign_off=False)  # fmt: skip
    resumed: list[str] = []
    monkeypatch.setattr(gateway, "run", lambda r: paused if r == run_id else None)
    monkeypatch.setattr(gateway, "resume", resumed.append)
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-resume-{run_id}")
        user.find(marker=f"thread-resume-go-{run_id}").click()
        await asyncio.sleep(0.2)
    assert resumed == [run_id]


async def test_a_second_draw_of_the_cards_replaces_never_adds(gateway: DemoGateway) -> None:
    """Lane 7's walk: the change-set request was once drawn twice (two redraws racing). Cards are keyed by request
    id on the page, so drawing the same run's cards again leaves one card per request."""
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    ctx = UiContext(gateway=gateway, lang="en")
    ctx.engineer = "Test Engineer"

    def root() -> None:
        pending_cards(ctx, run_id)
        pending_cards(ctx, run_id)  # a second draw racing the first

    async with user_simulation(root=root) as user:
        await user.open("/")
        await user.should_see(marker=f"thread-approval-{request_id}")
        shown = [e for e in user.find(marker=f"thread-approval-{request_id}").elements if not e.is_deleted]
        assert len(shown) == 1


async def test_one_string_given_as_title_reason_and_label_is_said_once(gateway: DemoGateway) -> None:
    """Lane 7's walk: the engineer-turn card repeated one harness string as its title, reason and field label."""
    from eng_ui.gateway import FieldKind, InputField, InputRequestView
    from eng_ui.screens.ask import ask_inline

    said = "Engineer turn after the cycle"
    view = InputRequestView(
        request_id="inp-turn", run_id="run-x", title=said, reason=said,
        fields=(InputField(name="turn", label=said, choices=("accept", "change"), kind=FieldKind.CHOICE),),
    )  # fmt: skip
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: ask_inline(ctx, view, lambda: None)) as user:
        await user.open("/")
        await user.should_see(marker="ask-inp-turn")
        card = user.find(marker="ask-inp-turn").elements.pop()
        texts = [e.text for e in card.descendants() if isinstance(e, ui.label)]
        assert texts.count(said) == 1
        await user.should_see(marker="ask-inp-turn-turn-accept")  # the choice itself is still offered


async def test_a_name_changed_on_a_card_is_saved_to_the_profile(gateway: DemoGateway) -> None:
    """The name typed through 'change' on a card signs the answer and becomes the profile's, so the side bar and the
    next card agree."""
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    async for user in _thread(gateway, run_id):
        user.find(marker="engineer-change").click()
        field = user.find(marker="engineer").elements.pop()
        assert isinstance(field, ui.input)
        field.value = "م. عبدالكريم"
        user.find(marker=f"approve-{request_id}").click()
        await user.should_not_see(marker=f"thread-approval-{request_id}")
    assert gateway.profile().name == "م. عبدالكريم"


async def test_the_replys_gateway_reads_run_off_the_event_loop(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 7's walk4: slow gateway reads in the reply stalled the page and dropped its connection, so answers did not
    take. The reply fetches what it reads (here run_summary, which may ask the language model) off the event loop."""
    import threading

    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    threads: list[str] = []
    real = gateway.run_summary

    def summary(r: str, lang: str = "") -> AgentReply:
        threads.append(threading.current_thread().name)
        return real(r, lang)

    monkeypatch.setattr(gateway, "run_summary", summary)
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-{run_id}")
        loop_thread = threading.current_thread().name
    assert threads
    assert loop_thread not in threads


async def test_one_step_and_one_check_are_said_in_the_singular(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 7 walk4: a run held at one step with one check counted read "1 steps" / "1 checks" (Arabic: "1 خطوات")."""
    from eng_ui.engineering import CheckCounts, CheckStatus
    from eng_ui.gateway import StepState
    from eng_ui.screens.run_engineering import checks_summary

    run_id = _first(
        gateway,
        lambda r: (
            bool(gateway.run_engineering(r).verdicts)
            and bool((d := gateway.run(r)) and any(s.state is StepState.DONE for s in d.steps))
        ),
    )
    detail = gateway.run(run_id)
    assert detail is not None
    done_step = next(s for s in detail.steps if s.state is StepState.DONE)
    one = replace(detail, steps=(done_step,))
    running = replace(detail, steps=(replace(done_step, state=StepState.RUNNING),))
    engineering = replace(gateway.run_engineering(run_id), check_counts=(CheckCounts(((CheckStatus.PASSED, 1),)),))
    orig_run, orig_eng = gateway.run, gateway.run_engineering
    monkeypatch.setattr(gateway, "run", lambda r: one if r == run_id else orig_run(r))
    monkeypatch.setattr(gateway, "run_engineering", lambda r: engineering if r == run_id else orig_eng(r))

    async def shown(lang: str) -> tuple[str, str]:
        ctx = UiContext(gateway=gateway, lang=lang)  # type: ignore[arg-type]
        ctx.engineer = "Test Engineer"

        def root() -> None:
            run_progress(ctx, run_id)
            result_messages(ctx, run_id)
            checks_summary(ctx, engineering)

        async with user_simulation(root=root) as user:
            await user.open("/")
            await user.should_see(marker=f"thread-progress-count-{run_id}")
            await user.should_see(marker=f"thread-checks-{run_id}-0")
            count = user.find(marker=f"thread-progress-count-{run_id}").elements.pop()
            checks = user.find(marker=f"thread-checks-{run_id}-0").elements.pop()
            assert isinstance(count, ui.label)
            assert isinstance(checks, ui.label)
            return count.text, checks.text

    en_count, en_checks = await shown("en")
    assert en_count == "1 step"
    assert en_checks.startswith("1 check,")
    ar_count, ar_checks = await shown("ar")
    assert ar_count == "خطوة واحدة"  # the shared plural helper (i18n.counted)
    assert ar_checks.startswith("فحص واحد")
    monkeypatch.setattr(gateway, "run", lambda r: running if r == run_id else orig_run(r))
    en_of, _ = await shown("en")
    assert en_of == "0 of 1 step"


async def test_a_summary_that_does_not_come_leaves_the_reply_drawn_with_the_fixed_sentences(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 7's recheck: with the run waiting, the thread showed nothing under 'I started the work'. A summary that
    does not answer in time no longer holds the reply back: the fixed sentences and the cards are drawn."""
    import time

    from eng_ui.screens import thread_cards

    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None

    def slow(_run_id: str, _lang: str = "") -> AgentReply:
        time.sleep(2.0)
        raise GatewayError("too late")

    monkeypatch.setattr(gateway, "run_summary", slow)
    monkeypatch.setattr(thread_cards, "_SUMMARY_S", 0.3)
    ctx = UiContext(gateway=gateway, lang="en")
    ctx.engineer = "Test Engineer"
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-intro-{run_id}", retries=40)  # once the summary's time is up
        await user.should_see(marker=f"thread-approval-{detail.approvals[0]}")


async def test_a_read_that_fails_unexpectedly_does_not_hide_the_reply(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))

    def broken(_run_id: str) -> object:
        raise RuntimeError("the store is busy")

    monkeypatch.setattr(gateway, "report_html", broken)
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-{run_id}")
        await user.should_see(marker=f"thread-checks-{run_id}-0")


async def test_a_finished_run_is_read_once_and_drawn_again_from_memory(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread redraws on every change; a run that has ended draws again from what was read, without asking the
    gateway (its summary may ask the language model) each time."""
    from eng_ui.screens import thread_cards

    run_id = _first(gateway, lambda r: (d := gateway.run(r)) is not None and d.summary.state is RunState.DONE)
    calls: list[str] = []
    real = gateway.run_summary

    def counted(r: str, lang: str = "") -> AgentReply:
        calls.append(r)
        return real(r, lang)

    monkeypatch.setattr(gateway, "run_summary", counted)
    monkeypatch.setattr(thread_cards, "_ENDED", {})
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-{run_id}")
        await user.open("/")  # drawn again
        await user.should_see(marker=f"reply-{run_id}")
    assert calls == [run_id]


async def test_a_run_not_readable_at_first_is_read_again_and_drawn(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane 7's walk under load: the thread stayed empty after Start, with nothing logged. A failed read of the run
    (a busy journal) drew nothing and was never tried again. Now the reply says it is reading, logs why, reads again
    shortly and draws."""
    from eng_ui.screens import thread_cards

    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    real = gateway.run
    failures = {"left": 1}

    def busy_once(r: str) -> object:
        if r == run_id and failures["left"]:
            failures["left"] -= 1
            raise GatewayError("database is locked")
        return real(r)

    monkeypatch.setattr(gateway, "run", busy_once)
    monkeypatch.setattr(thread_cards, "_RETRY_S", 0.2)
    ctx = UiContext(gateway=gateway, lang="en")
    ctx.engineer = "Test Engineer"
    async with user_simulation(root=lambda: run_reply(ctx, run_id)) as user:
        await user.open("/")
        await user.should_see(marker=f"reply-intro-{run_id}", retries=40)  # drawn after the second read
        await user.should_see(marker=f"thread-approval-{detail.approvals[0]}")
        await user.should_not_see(marker=f"reply-pending-{run_id}")
    assert failures["left"] == 0


# ---- lane 15's column_revit_update walk ---------------------------------------------------------------------------
async def test_an_approval_card_lists_each_item_and_its_changes_on_their_own_lines(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The items were joined into one line, and an assignment did not say which type a column goes to: each item is
    a line, and the first change rows say element, field, before and after as the harness lists them."""
    from eng_ui.gateway import ChangeRow, ShownItem

    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    real = gateway.approval

    def approval(rid: str) -> object:
        view = real(rid)
        assert view is not None
        return replace(
            view,
            shown_items=(ShownItem("a", "Assign the new types", ()), ShownItem("b", "Create C50x50", ())),
            changes=(ChangeRow("col-3005", "column", "type", "C40x40", "C50x50"),),
            changes_given=True,
        )

    monkeypatch.setattr(gateway, "approval", approval)
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-approval-item-{request_id}-a")
        await user.should_see(marker=f"thread-approval-item-{request_id}-b")
        [row] = user.find(marker=f"thread-approval-row-{request_id}").elements
        assert isinstance(row, ui.label)
        assert "col-3005" in row.text
        assert "C40x40" in row.text
        assert "C50x50" in row.text


async def test_an_escalated_run_says_why_below_with_the_detail_as_written(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'Review the escalation reason below' had no reason below it: the reason in words and the detail are shown."""
    run_id = _first(gateway, lambda r: bool(gateway.run(r)))
    real = gateway.run

    def escalated(rid: str) -> object:
        d = real(rid)
        assert d is not None
        return replace(d, escalation_reason="block_escalation", escalation_detail="CALC_NOT_APPROVED: col-3005")

    monkeypatch.setattr(gateway, "run", escalated)
    shown = (
        (UiContext(gateway=gateway, lang="en"), "block escalation"),
        (UiContext(gateway=gateway, lang="ar"), "خطوة طلبت قرارك"),
    )
    for ctx, words in shown:
        async with user_simulation(root=lambda ctx=ctx: run_reply(ctx, run_id)) as user:
            await user.open("/")
            await user.should_see(marker=f"reply-escalation-{run_id}", retries=50)
            await user.should_see(ctx.tr("reply.escalated", reason=words))
            await user.should_see("CALC_NOT_APPROVED: col-3005")


async def test_steps_of_one_name_are_named_once_with_their_count(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step line repeated 'Read a stored result' many times: each name is said once, with how many steps."""
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.steps))
    real = gateway.run

    def repeated(rid: str) -> object:
        d = real(rid)
        assert d is not None
        first = replace(d.steps[0], title="read_result", title_en="Read a stored result", title_ar="")
        steps = (first, replace(first, step_id="s2"), replace(first, step_id="s3"), *d.steps[1:2])
        return replace(d, steps=steps)

    monkeypatch.setattr(gateway, "run", repeated)
    async for user in _thread(gateway, run_id):
        [titles] = user.find(marker=f"thread-progress-titles-{run_id}").elements
        assert isinstance(titles, ui.label)
        assert titles.text.count("Read a stored result") == 1
        assert "(3 times)" in titles.text


async def test_a_bare_option_name_reads_as_a_word_in_english_and_answers_as_given(gateway: DemoGateway) -> None:
    """The read-back decision offered 'accept' and 'abandon' as raw lower-case names in English."""
    from eng_ui.gateway import FieldKind, InputField, InputRequestView
    from eng_ui.screens.ask import ask_card

    view = InputRequestView(
        request_id="req-1",
        run_id="run-1",
        title="Read-back of the Revit column types",
        reason="",
        fields=(InputField(name="decision", label="decision", kind=FieldKind.CHOICE, choices=("accept", "abandon")),),
    )
    ctx = UiContext(gateway=gateway, lang="en")
    async with user_simulation(root=lambda: ask_card(ctx, view, lambda: None, compact=True)) as user:
        await user.open("/")
        await user.should_see("Accept")
        await user.should_see("Abandon")
        await user.should_see(marker="ask-req-1-decision-accept")  # the answer stays the option as given


async def test_the_sign_off_card_shows_the_outputs_and_the_outcome_it_signs(
    gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-off card showed no outcome although the workflow passes one in the sign-off preview."""
    from eng_ui.gateway import ApprovalView, ShownItem

    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.awaiting_sign_off))
    real_run, real_approval = gateway.run, gateway.approval
    outcome = "Read-back FAIL; 2 changes written; the Revit model is not saved"

    def run(rid: str) -> object:
        d = real_run(rid)
        assert d is not None
        return replace(d, sign_off_request="req-sign") if rid == run_id else d

    def approval(rid: str) -> object:
        if rid != "req-sign":
            return real_approval(rid)
        items = (
            ShownItem("out_0", "Revit column update plan", ("res_1",)),
            ShownItem("outcome", outcome, ("res_2",)),
            ShownItem("exc_1", "column col-3005 readback FAIL", ("res_2",)),
        )
        return ApprovalView("req-sign", run_id, "Sign off", "sha", "", (), shown_items=items)

    monkeypatch.setattr(gateway, "run", run)
    monkeypatch.setattr(gateway, "approval", approval)
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-sign-off-item-{run_id}-out_0")
        await user.should_see(marker=f"thread-sign-off-item-{run_id}-outcome")
        await user.should_see(outcome)
        await user.should_not_see(marker=f"thread-sign-off-item-{run_id}-exc_1")  # asked for a reason in the form
        await user.should_see(marker=f"sign-off-form-{run_id}")
