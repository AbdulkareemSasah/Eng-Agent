import sys
from collections.abc import AsyncIterator, Callable

import pytest
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import PermissionMode

SECTIONS = ("code", "model", "run")
# the only tests that may import eng_harness (ADR-0002)
HARNESS_TESTS = frozenset(
    {
        "test_harness_link.py",
        "test_harness_runs.py",
        "test_harness_screens.py",
        "test_harness_settings.py",
        "test_harness_engineering.py",
        "test_harness_run_actions.py",
        "test_harness_skills.py",
        "test_harness_providers_v1.py",
        "test_harness_providers_anthropic.py",
        "test_harness_providers_preset.py",
        "test_harness_projects.py",
        "test_harness_desktop_start.py",
        "test_harness_revit_update.py",
    }
)
Starter = Callable[..., str]


@pytest.fixture(autouse=True)
def _no_harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test but the harness link's runs with eng_harness unimportable: the demo app must not need it."""
    if request.node.path.name in HARNESS_TESTS:
        return
    monkeypatch.setitem(sys.modules, "eng_harness", None)
    monkeypatch.setitem(sys.modules, "eng_ui.harness_link", None)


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
