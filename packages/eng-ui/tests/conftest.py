from collections.abc import AsyncIterator, Callable

import pytest
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode

SECTIONS = ("code", "model", "run")
Starter = Callable[..., str]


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


def _start(
    gateway: DemoGateway,
    mode: PermissionMode,
    *,
    workflow: str = "model_edit_cycle",
    template: str = "blank@0.1.0",
    model: str = "demo-model.EDB",
    basis: dict[str, str] | None = None,
    confirmed: tuple[str, ...] = SECTIONS,
) -> str:
    return gateway.start_run(
        workflow, template, model, mode, {"demo_cover": "40"} if basis is None else basis, confirmed
    )


@pytest.fixture
def start() -> Starter:
    """Starts a demo run with a complete, confirmed design basis unless told otherwise."""
    return _start
