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
    assert isinstance(select, ui.select)
    assert set(select.options) == {"trial", "production"}
    assert select.value in {"trial", "production"}  # the default falls back to a mode the gateway supports
