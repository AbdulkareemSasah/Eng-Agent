from collections.abc import AsyncIterator

import pytest
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def gateway() -> DemoGateway:
    return DemoGateway()


@pytest.fixture
def ctx(gateway: DemoGateway) -> UiContext:
    return UiContext(gateway=gateway, lang="en")


@pytest.fixture
async def user(ctx: UiContext) -> AsyncIterator[User]:
    async with user_simulation(root=build_root(ctx)) as simulated:
        yield simulated
