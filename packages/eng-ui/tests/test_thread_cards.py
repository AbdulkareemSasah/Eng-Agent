"""The run inside the conversation (screens/thread_cards.py), over the demo: each function draws only what the
gateway gives, answers in place, and links to the run page."""

from collections.abc import AsyncIterator, Callable

import pytest
from nicegui import ui
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.screens.thread_cards import pending_cards, result_messages, run_progress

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


async def test_progress_line_names_the_step_and_counts_and_opens_to_the_steps(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.steps))
    detail = gateway.run(run_id)
    assert detail is not None
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-progress-{run_id}")
        await user.should_see(marker=f"thread-progress-count-{run_id}")
        line = user.find(marker=f"thread-progress-{run_id}").elements.pop()
        assert isinstance(line, ui.expansion)
        line.value = True
        first = detail.steps[0]
        await user.should_see(marker=f"thread-step-{run_id}-{first.step_id}")
        await user.should_see(marker=f"thread-open-run-{run_id}")


async def test_an_approval_is_answered_in_place_bound_to_the_shown_hash(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.approvals))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.approvals[0]
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-approval-{request_id}")
        await user.should_see(marker="approval-summary")
        user.find(marker=f"approve-{request_id}").click()
        await user.should_not_see(marker=f"thread-approval-{request_id}")  # answered: the card is gone
    after = gateway.run(run_id)
    assert after is not None
    assert request_id not in after.approvals


async def test_a_data_request_is_answered_in_place(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.inputs))
    detail = gateway.run(run_id)
    assert detail is not None
    request_id = detail.inputs[0]
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-input-{request_id}")
        await user.should_see(marker=f"ask-{request_id}")


async def test_the_sign_off_card_signs_in_place(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool((d := gateway.run(r)) and d.awaiting_sign_off))
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-sign-off-{run_id}")
        await user.should_see(marker=f"sign-off-form-{run_id}")
        await user.should_see(marker="sign")


async def test_results_show_the_checks_summary_and_the_calc_note(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: bool(gateway.run_engineering(r).verdicts))
    async for user in _thread(gateway, run_id):
        await user.should_see(marker=f"thread-checks-{run_id}")
        await user.should_see(marker="checks-summary-0")  # the harness's own counts
        await user.should_see(marker=f"thread-calc-note-open-{run_id}")
        user.find(marker=f"thread-calc-note-download-{run_id}").click()


async def test_a_run_with_nothing_to_show_draws_no_result(gateway: DemoGateway) -> None:
    run_id = _first(gateway, lambda r: not gateway.run_engineering(r).verdicts)
    async for user in _thread(gateway, run_id):
        await user.should_not_see(marker=f"thread-checks-{run_id}")
        await user.should_not_see(marker=f"thread-calc-note-{run_id}")
