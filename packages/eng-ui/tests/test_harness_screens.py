"""End to end through the screens: the real gateway over the harness's test kit (eng_harness.testing, ADR-0008
Proposed), no host program and no network. The engineer starts the run on the setup screen, approves the change,
answers the data request and an in-flight choice on the ask card, and signs off; the journal is the oracle."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from pathlib import Path

import pytest
from eng_harness import runs
from eng_harness.ports import InputAnswer
from eng_harness.testing import KIT_WORKFLOW, kit_choice_request, kit_services, write_kit_config
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.gateway import RunDetail, RunState
from eng_ui.harness_link import LinkedGateway

pytestmark = pytest.mark.anyio

ENGINEER = "Test Engineer"
TIMEOUT_S = 30.0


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


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


async def _until(gw: LinkedGateway, run_id: str, ready: Callable[[RunDetail], bool]) -> RunDetail:
    for _ in range(int(TIMEOUT_S / 0.05)):
        detail = gw.run(run_id)
        if detail is not None and ready(detail):
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} did not reach the state: {gw.run(run_id)}")


async def test_a_whole_run_through_the_screens(user: User, linked: LinkedGateway, environ: dict[str, str]) -> None:
    await user.open("/runs/new")
    _set(user, "setup-workflow", KIT_WORKFLOW)
    _set(user, "setup-mode", "trial")
    user.find(marker="setup-start").click()
    await user.should_see(marker="run-tabs")
    [run_id] = [r.run_id for r in linked.runs()]

    detail = await _until(linked, run_id, lambda d: bool(d.approvals))
    await user.open(f"/runs/{run_id}")
    await user.should_see("Open approval")
    await user.open(f"/approvals/{detail.approvals[0]}")
    _set(user, "engineer", ENGINEER)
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
    _set(user, "engineer", ENGINEER)
    user.find(marker="sign").click()

    await _until(linked, run_id, lambda d: d.summary.state is RunState.DONE)
    await user.open(f"/runs/{run_id}")
    await user.should_see("This part is not linked to the harness yet")  # a neutral note, not a broken page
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
