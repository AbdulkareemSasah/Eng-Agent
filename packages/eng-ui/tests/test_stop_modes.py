"""Stop choices (coordinator's decision for the owner, 2026-12-16): the gateway states which stop modes it supports and
the run screen offers only those. The demo supports pause and cancel; the harness only pauses at a safe point."""

from collections.abc import Callable

import pytest
from nicegui import ui
from nicegui.testing.user import User

from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode, StopMode

pytestmark = pytest.mark.anyio


class PauseOnly(DemoGateway):
    """The demo, as a gateway whose engine can only pause."""

    def stop_modes(self) -> tuple[StopMode, ...]:
        return (StopMode.PAUSE,)


@pytest.fixture
def gateway() -> DemoGateway:
    return PauseOnly()


def test_the_demo_supports_pause_and_cancel() -> None:
    assert DemoGateway().stop_modes() == (StopMode.PAUSE, StopMode.CANCEL)


async def test_the_run_screen_offers_only_what_the_gateway_supports(
    user: User, gateway: DemoGateway, start: Callable[..., str]
) -> None:
    run_id = start(gateway, PermissionMode.DRY_RUN)
    await user.open(f"/runs/{run_id}")
    await user.should_see("Pause at a safe point")
    buttons = [b.text for b in user.find(kind=ui.button).elements if isinstance(b, ui.button)]
    assert "Cancel" not in buttons
