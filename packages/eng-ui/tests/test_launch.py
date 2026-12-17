"""Starting the way an engineer would (lane 15): automatic gateway choice (`eng_ui.launch.choose_start`) and the
first screen (route /start). Every folder here is under ``tmp_path`` and every environ passes ``ENG_UI_HOME``
under ``tmp_path`` too, so the owner's real app data folder is never read. These tests run with eng_harness
unimportable (conftest), so the harness switch itself belongs in a harness test file."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui import app
from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.launch import choose_start
from eng_ui.project_folders import KnownProject, project_id_for, save_known_projects

pytestmark = pytest.mark.anyio


def _environ(tmp_path: Path) -> dict[str, str]:
    return {"ENG_UI_HOME": str(tmp_path / "ui-home")}


def _workspace(tmp_path: Path, name: str, *, harness: bool) -> Path:
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    if harness:
        (folder / "harness.toml").write_text('name = "test"\n', encoding="utf-8")
    return folder


def _remember(environ: dict[str, str], folder: Path, at: datetime) -> None:
    entry = KnownProject(project_id_for(str(folder)), str(folder), at)
    save_known_projects(environ, (entry,))


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


@pytest.fixture
async def start_user(tmp_path: Path) -> AsyncIterator[tuple[User, UiContext]]:
    """The app as `main` leaves it when the plan is ask: demo gateway behind the first screen, ENG_UI_HOME in tmp."""
    ctx = UiContext(
        gateway=DemoGateway(),
        lang="en",
        demo=True,
        environ=_environ(tmp_path),
        start_pending=True,
    )
    async with user_simulation(root=build_root(ctx)) as simulated:
        yield simulated, ctx


# ---- choose_start ---------------------------------------------------------------------------------------------------


def test_gateway_option_is_automatic_by_default() -> None:
    assert app.parse_args([]).gateway is None
    assert app.parse_args(["--gateway", "demo"]).gateway == "demo"
    assert app.parse_args(["--gateway", "harness"]).gateway == "harness"


def test_eng_workspace_with_harness_toml_starts_the_harness(tmp_path: Path) -> None:
    folder = _workspace(tmp_path, "job", harness=True)
    plan = choose_start(None, {**_environ(tmp_path), "ENG_WORKSPACE": str(folder)})
    assert plan.gateway == "harness"
    assert plan.workspace == str(folder)
    assert plan.reason


def test_eng_workspace_without_harness_toml_starts_the_harness(tmp_path: Path) -> None:
    # Any folder is a project folder: no harness.toml is needed (or created) in it beforehand.
    folder = _workspace(tmp_path, "job", harness=False)
    plan = choose_start(None, {**_environ(tmp_path), "ENG_WORKSPACE": str(folder)})
    assert plan.gateway == "harness"
    assert plan.workspace == str(folder)


def test_remembered_project_with_harness_toml_starts_the_harness(tmp_path: Path) -> None:
    folder = _workspace(tmp_path, "job", harness=True)
    environ = _environ(tmp_path)
    _remember(environ, folder, datetime(2026, 1, 2, tzinfo=UTC))
    plan = choose_start(None, environ)
    assert plan.gateway == "harness"
    assert plan.workspace == str(folder)


def test_a_remembered_folder_that_no_longer_exists_is_skipped(tmp_path: Path) -> None:
    gone = tmp_path / "gone"  # never created, so it no longer exists
    existing = _workspace(tmp_path, "job", harness=True)
    environ = _environ(tmp_path)
    save_known_projects(
        environ,
        (
            KnownProject(project_id_for(str(gone)), str(gone), datetime(2026, 2, 1, tzinfo=UTC)),
            KnownProject(project_id_for(str(existing)), str(existing), datetime(2026, 1, 1, tzinfo=UTC)),
        ),
    )
    plan = choose_start(None, environ)
    assert plan.gateway == "harness"
    assert plan.workspace == str(existing)


def test_explicit_demo_starts_the_demo(tmp_path: Path) -> None:
    folder = _workspace(tmp_path, "job", harness=True)
    plan = choose_start("demo", {**_environ(tmp_path), "ENG_WORKSPACE": str(folder)})
    assert plan.gateway == "demo"
    assert plan.workspace is None


def test_explicit_harness_with_no_workspace_asks(tmp_path: Path) -> None:
    plan = choose_start("harness", _environ(tmp_path))
    assert plan.gateway == "ask"
    assert plan.workspace is None


def test_automatic_with_no_workspace_asks(tmp_path: Path) -> None:
    plan = choose_start(None, _environ(tmp_path))
    assert plan.gateway == "ask"
    assert plan.workspace is None


def test_explicit_harness_with_a_workspace_holding_harness_toml_starts_the_harness(tmp_path: Path) -> None:
    folder = _workspace(tmp_path, "job", harness=True)
    plan = choose_start("harness", {**_environ(tmp_path), "ENG_WORKSPACE": str(folder)})
    assert plan.gateway == "harness"
    assert plan.workspace == str(folder)


# ---- the first screen ------------------------------------------------------------------------------------------------


async def test_slash_goes_to_the_start_screen_until_a_choice_is_made(start_user: tuple[User, UiContext]) -> None:
    user, _ctx = start_user
    await user.open("/")
    await user.should_see(marker="start-screen")
    await user.should_see("Open the project folder")


async def test_the_start_screen_offers_no_demo_choice(start_user: tuple[User, UiContext]) -> None:
    # Nothing is shown as demo by choice: no demo button on the first screen (the developer flag is the only way).
    user, ctx = start_user
    await user.open("/start")
    await user.should_see(marker="start-screen")
    await user.should_not_see(marker="start-demo")
    await user.should_not_see("Open demo data")
    assert ctx.start_pending


async def test_a_folder_without_harness_toml_is_not_refused_for_lack_of_one(
    start_user: tuple[User, UiContext], tmp_path: Path
) -> None:
    # With eng_harness unimportable (this file's conftest) opening any folder reaches the harness choice itself
    # and fails only there, never with the old "holds no harness.toml" refusal.
    user, ctx = start_user
    plain = _workspace(tmp_path, "plain", harness=False)
    await user.open("/start")
    _set(user, "start-folder", str(plain))
    user.find(marker="start-open").click()
    await _settle()
    await user.should_see(marker="start-message")
    await user.should_not_see("holds no harness.toml")
    await user.should_not_see(marker="start-demo")
    assert ctx.start_pending
