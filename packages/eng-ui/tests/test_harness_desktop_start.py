"""Starting the desktop app the owner's way (lane 15): any folder is a project, the app owns one configuration
in its data folder, runs live in the project's ``.eng`` working folder, and nothing is shown as demo by
choice. Every folder is under ``tmp_path`` and ``ENG_UI_HOME`` points at one too, so the real app data folder
and the owner's own ``harness.toml`` files are never touched. This file imports eng_harness (see conftest's
HARNESS_TESTS)."""

import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest
from eng_contract.store._workspace import LocalWorkspaceError
from eng_harness import runs
from nicegui.testing.user_simulation import user_simulation
from pydantic import SecretStr

from eng_ui import project_folders
from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateways import select_gateway
from eng_ui.harness_link import LinkedGateway
from eng_ui.launch import choose_start
from eng_ui.project_folders import project_id_for

pytestmark = pytest.mark.anyio


class MemoryStore:
    """A credential store in memory (the real one is the system keyring), as in test_harness_projects."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.keys.pop(key_ref, None) is not None


def _environ(tmp_path: Path, folder: Path | None = None) -> dict[str, str]:
    environ = {"ENG_UI_HOME": str(tmp_path / "ui-home")}
    if folder is not None:
        environ["ENG_WORKSPACE"] = str(folder)
    return environ


def _gateway(environ: Mapping[str, str]) -> LinkedGateway:
    return LinkedGateway(environ, credentials=MemoryStore())


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0.02)


# ---- the app's own configuration


def test_first_start_creates_the_apps_harness_toml_with_defaults_that_load(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    environ = _environ(tmp_path, folder)
    gateway = _gateway(environ)
    app_config = tmp_path / "ui-home" / "harness.toml"
    assert app_config.is_file()
    config = runs.load_config(app_config)  # the harness's own defaults, validated by the harness itself
    assert config.servers == {}
    assert config.providers == {}
    assert gateway._environ["ENG_HARNESS_CONFIG"] == str(app_config)
    assert gateway.settings().config_path == str(app_config.resolve())
    assert not (folder / "harness.toml").exists()  # never created in the project folder


def test_a_folder_without_harness_toml_opens_as_a_project_on_the_harness_gateway(tmp_path: Path) -> None:
    folder = tmp_path / "empty-job"
    folder.mkdir()
    environ = _environ(tmp_path, folder)
    plan = choose_start(None, environ)
    assert (plan.gateway, plan.workspace) == ("harness", str(folder))
    gateway = _gateway(environ)
    active = gateway.active_project()
    assert active is not None
    assert active.folder == str(folder)
    assert Path(gateway.workspace()).resolve() == (folder / ".eng").resolve()
    assert gateway.workspace_fallback_reason() == ""


def test_a_settings_write_lands_in_the_apps_file_and_not_in_the_project_folder(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    gateway = _gateway(_environ(tmp_path, folder))
    gateway.save_profile("Engineer Name", "")
    app_config = tmp_path / "ui-home" / "harness.toml"
    assert "Engineer Name" in app_config.read_text(encoding="utf-8")
    assert gateway.profile().name == "Engineer Name"
    assert not (folder / "harness.toml").exists()
    # After opening the project and changing a setting, the main folder holds no new file except `.eng`.
    assert {path.name for path in folder.iterdir()} == {".eng"}


def test_a_folder_with_arabic_letters_in_its_path_opens(tmp_path: Path) -> None:
    folder = tmp_path / "مشروع تجريبي"
    folder.mkdir()
    gateway = _gateway(_environ(tmp_path, folder))
    active = gateway.active_project()
    assert active is not None
    assert active.folder == str(folder)
    assert Path(gateway.workspace()).resolve() == (folder / ".eng").resolve()
    assert gateway.workspace_fallback_reason() == ""


# ---- the `.eng` working folder


def test_an_empty_folder_opens_and_nothing_is_written_until_the_first_save(tmp_path: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    environ = _environ(tmp_path)
    project_folders.open_workspace_folder(environ, str(folder))
    assert list(folder.iterdir()) == []  # opening records the project; it writes nothing in the folder
    gateway = _gateway({**environ, "ENG_WORKSPACE": str(folder)})
    active = gateway.active_project()
    assert active is not None
    gateway.link_project_file(active.project_id, str(tmp_path / "model.EDB"))  # the first save
    assert (folder / ".eng" / "eng-project.json").is_file()
    assert not (folder / "eng-project.json").exists()
    assert {path.name for path in folder.iterdir()} == {".eng"}


def test_conversations_path_is_in_the_working_folder(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    assert project_folders.conversations_path(str(folder)) == folder / ".eng" / "conversations.json"


def test_an_old_eng_project_json_is_read_copied_to_eng_and_left_untouched(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    legacy = b'{"name": "Old", "created_at": "2026-01-01T00:00:00+00:00", "description": "", "files": []}\n'
    (folder / "eng-project.json").write_bytes(legacy)
    data = project_folders.read_project_data(str(folder))
    assert data is not None
    assert data.name == "Old"
    assert (folder / ".eng" / "eng-project.json").read_bytes() == legacy
    assert (folder / "eng-project.json").read_bytes() == legacy


# ---- a refused workspace


def _refusing_eng(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for a synced folder: the harness refuses any workspace whose last part is `.eng`."""
    real_open = runs.open_workspace

    def refusing(environ: Mapping[str, str]) -> object:
        if Path(environ.get("ENG_WORKSPACE", "")).name == ".eng":
            raise LocalWorkspaceError(
                "the workspace is cloud_synced, not local",
                "cloud_synced: set ENG_WORKSPACE to a local drive",
                "cloud_synced",
            )
        return real_open(environ)

    monkeypatch.setattr(runs, "open_workspace", refusing)


async def test_a_refused_workspace_falls_back_to_the_app_data_workspace_with_the_line_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "synced-job"
    folder.mkdir()
    _refusing_eng(monkeypatch)
    environ = _environ(tmp_path, folder)
    gateway = _gateway(environ)
    fallback = tmp_path / "ui-home" / "workspaces" / project_id_for(str(folder))
    assert Path(gateway.workspace()).resolve() == fallback.resolve()
    assert "cloud_synced" in gateway.workspace_fallback_reason()
    assert not (folder / ".eng").exists()  # the refused probe left nothing in the engineer's folder
    ctx = UiContext(gateway=gateway, lang="en", demo=False, environ=environ)
    async with user_simulation(root=build_root(ctx)) as user:
        await user.open("/")
        await user.should_see(marker="home-workspace-fallback")
        await user.should_see("cloud_synced")
        active = gateway.active_project()
        assert active is not None
        await user.open(f"/projects/{active.project_id}")
        await user.should_see(marker="project-workspace-fallback")
        await user.should_see("cloud_synced")


# ---- importing an existing harness.toml


def _source_config(folder: Path) -> bytes:
    source = b'[engine]\nengineer = "Source Engineer"\n'
    (folder / "harness.toml").write_bytes(source)
    return source


def test_pending_import_also_looks_in_the_remembered_workspace(tmp_path: Path) -> None:
    remembered = tmp_path / "remembered"
    remembered.mkdir()
    _source_config(remembered)
    environ = _environ(tmp_path)
    project_folders.open_workspace_folder(environ, str(remembered))
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    assert project_folders.pending_import(environ, str(chosen)) == remembered / "harness.toml"


async def test_the_import_card_copies_once_and_leaves_the_source_byte_identical(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    source = _source_config(folder)
    environ = _environ(tmp_path, folder)
    gateway = _gateway(environ)  # first start: the app's own file is created with defaults
    app_config = tmp_path / "ui-home" / "harness.toml"
    defaults = app_config.read_bytes()
    ctx = UiContext(gateway=gateway, lang="en", demo=False, environ=environ)
    async with user_simulation(root=build_root(ctx)) as user:
        await user.open("/")
        await user.should_see(marker="home-import-card")
        user.find(marker="home-import").click()
        await _settle()
        await user.should_not_see(marker="home-import-card")
    assert app_config.read_bytes() == source
    assert (tmp_path / "ui-home" / "harness.toml.bak").read_bytes() == defaults
    assert (folder / "harness.toml").read_bytes() == source  # the source is never written
    assert gateway.profile().name == "Source Engineer"
    assert project_folders.pending_import(environ, str(folder)) is None  # answered: never offered again


async def test_the_import_card_is_not_offered_again_after_not_now(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    source = _source_config(folder)
    environ = _environ(tmp_path, folder)
    gateway = _gateway(environ)
    app_config = tmp_path / "ui-home" / "harness.toml"
    defaults = app_config.read_bytes()
    ctx = UiContext(gateway=gateway, lang="en", demo=False, environ=environ)
    async with user_simulation(root=build_root(ctx)) as user:
        await user.open("/")
        await user.should_see(marker="home-import-card")
        user.find(marker="home-import-dismiss").click()
        await _settle()
        await user.should_not_see(marker="home-import-card")
    assert app_config.read_bytes() == defaults
    assert (folder / "harness.toml").read_bytes() == source
    assert project_folders.pending_import(environ, str(folder)) is None


# ---- no automatic demo


async def test_no_demo_choice_on_the_first_screen_or_in_settings(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    environ = _environ(tmp_path, folder)
    ctx = UiContext(gateway=_gateway(environ), lang="en", demo=False, environ=environ)
    async with user_simulation(root=build_root(ctx)) as user:
        await user.open("/start")
        await user.should_see(marker="start-screen")
        await user.should_not_see(marker="start-demo")
        await user.should_not_see("Open demo data")
        await user.open("/settings")
        await user.should_not_see("Open demo data")
        await user.should_not_see(marker="start-demo")


def test_the_demo_gateway_is_reachable_only_by_the_explicit_flag(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    environ = _environ(tmp_path, folder)
    assert choose_start("demo", environ).gateway == "demo"
    assert choose_start(None, environ).gateway == "harness"  # automatic never chooses the demo by itself
    assert choose_start(None, _environ(tmp_path)).gateway == "ask"
    assert isinstance(select_gateway("demo"), DemoGateway)
