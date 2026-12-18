"""Run modes (ADR-0007 of eng-harness, Proposed): the gateway states which run modes it supports and run setup offers
only those. The demo offers dry run, trial and production; the harness cannot honour dry run, since each of its
permission modes writes."""

import pytest
from nicegui import ui
from nicegui.testing.user import User

from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode

pytestmark = pytest.mark.anyio


class NoDryRun(DemoGateway):
    """The demo, as a gateway whose engine has no dry run."""

    def run_modes(self) -> tuple[PermissionMode, ...]:
        return (PermissionMode.TRIAL, PermissionMode.PRODUCTION)


@pytest.fixture
def gateway() -> DemoGateway:
    return NoDryRun()


def test_the_demo_offers_every_mode() -> None:
    assert DemoGateway().run_modes() == (PermissionMode.DRY_RUN, PermissionMode.TRIAL, PermissionMode.PRODUCTION)


async def test_run_setup_offers_only_the_supported_modes(user: User) -> None:
    await user.open("/runs/new")
    select = user.find(marker="setup-mode").elements.pop()
    assert isinstance(select, ui.radio)
    assert set(select.options) == {"trial", "production"}
    assert select.value in {"trial", "production"}  # the default falls back to a mode the gateway supports
    await user.should_see(marker="setup-dry-run-unavailable")  # shown as not available, with why
    await user.should_see("every mode of the harness writes")


async def test_settings_offer_only_the_supported_modes_as_the_default(user: User, gateway: DemoGateway) -> None:
    gateway.set_default_mode(PermissionMode.DRY_RUN)  # saved before; this gateway cannot run it
    await user.open("/settings")
    await user.should_not_see(marker="screen-error")
    select = user.find(marker="default-mode").elements.pop()
    assert isinstance(select, ui.radio)
    assert set(select.options) == {"trial", "production"}
    assert select.value is None  # an unsupported default is shown as none chosen, never swapped silently
    await user.should_see(marker="default-mode-dry-run")  # shown as not available, with why


async def test_run_setup_with_an_unsupported_saved_default_starts_from_a_supported_mode(
    user: User, gateway: DemoGateway
) -> None:
    gateway.set_default_mode(PermissionMode.DRY_RUN)
    await user.open("/runs/new")
    select = user.find(marker="setup-mode").elements.pop()
    assert isinstance(select, ui.radio)
    assert select.value == "trial"
