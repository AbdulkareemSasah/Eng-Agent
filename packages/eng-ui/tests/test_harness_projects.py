"""The linked gateway's projects (item 20): any folder opened as a project, `eng-project.json` in its `.eng`
working folder and `projects.json` in this app's own data folder. Every folder here is a tmp_path; `ENG_UI_HOME`
always points at one too, so the real app data folder is never touched and no `harness.toml` is ever written
into a project folder (the app's own lives in the app data folder)."""

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from eng_ui.gateway import GatewayError
from eng_ui.harness_link import LinkedGateway
from eng_ui.projects import FileKind, file_kind


class MemoryStore:
    """A credential store in memory (the real one is the system keyring), as in test_harness_settings."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.keys.pop(key_ref, None) is not None


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "ui-home"


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def gateway(workspace: Path, home: Path, store: MemoryStore) -> LinkedGateway:
    return LinkedGateway({"ENG_WORKSPACE": str(workspace), "ENG_UI_HOME": str(home)}, credentials=store)


def _gateway(workspace: Path, home: Path, store: MemoryStore) -> LinkedGateway:
    return LinkedGateway({"ENG_WORKSPACE": str(workspace), "ENG_UI_HOME": str(home)}, credentials=store)


def test_the_current_workspace_is_listed_as_the_workspace_project(gateway: LinkedGateway, workspace: Path) -> None:
    found = gateway.projects()
    assert [project.project_id for project in found] == ["workspace"]
    active = gateway.active_project()
    assert active is not None
    assert active.project_id == "workspace"
    assert active.folder == str(workspace)
    assert Path(gateway.workspace()).resolve() == (workspace / ".eng").resolve()
    assert active.name == workspace.name
    assert active.active
    by_id = gateway.project("workspace")
    assert by_id is not None
    assert by_id.project_id == active.project_id
    assert gateway.project("nope") is None


def test_create_project_refuses_the_demo_case_with_the_demo_messages(gateway: LinkedGateway, tmp_path: Path) -> None:
    with pytest.raises(GatewayError, match="enter the project name"):
        gateway.create_project(" ", str(tmp_path / "x"))
    with pytest.raises(GatewayError, match="longer than 80 characters"):
        gateway.create_project("x" * 81, str(tmp_path / "x"))
    with pytest.raises(GatewayError, match="give the full path of the project folder"):
        gateway.create_project("X", "relative")
    folder = tmp_path / "clinic"
    gateway.create_project("Clinic", str(folder))
    with pytest.raises(GatewayError, match="a project already uses this folder: open it instead"):
        gateway.create_project("Again", str(folder))


def test_create_project_opens_the_folder_and_writes_eng_project_json_not_harness_toml(
    gateway: LinkedGateway, tmp_path: Path
) -> None:
    folder = tmp_path / "jobs" / "clinic"
    project_id = gateway.create_project("Clinic", str(folder))
    assert project_id.startswith("prj-")
    assert len(project_id) == len("prj-") + 12
    active = gateway.active_project()
    assert active is not None
    assert active.project_id == project_id
    assert active.name == "Clinic"
    assert Path(gateway.workspace()).resolve() == (folder / ".eng").resolve()
    data = json.loads((folder / ".eng" / "eng-project.json").read_text(encoding="utf-8"))
    assert data["name"] == "Clinic"
    assert data["description"] == ""
    assert data["files"] == []
    assert data["created_at"]
    assert not (folder / "harness.toml").exists()


def test_create_project_keeps_an_existing_eng_project_json(gateway: LinkedGateway, tmp_path: Path) -> None:
    folder = tmp_path / "existing"
    folder.mkdir()
    kept_file = str(folder / "model.EDB")
    (folder / "eng-project.json").write_text(
        json.dumps(
            {
                "name": "Old name",
                "created_at": "2026-01-01T00:00:00+00:00",
                "description": "",
                "files": [{"path": kept_file, "added_at": "2026-01-01T00:00:00+00:00", "copied": False}],
            }
        ),
        encoding="utf-8",
    )
    legacy_bytes = (folder / "eng-project.json").read_bytes()
    project_id = gateway.create_project("New name", str(folder))
    view = gateway.project(project_id)
    assert view is not None
    assert view.name == "Old name"
    assert [file.path for file in view.files] == [kept_file]
    # The old file is read and copied to the working folder, and left untouched where it is.
    assert (folder / ".eng" / "eng-project.json").read_bytes() == legacy_bytes
    assert (folder / "eng-project.json").read_bytes() == legacy_bytes


def test_link_add_and_unlink_project_files(gateway: LinkedGateway, tmp_path: Path) -> None:
    folder = tmp_path / "clinic"
    project_id = gateway.create_project("Clinic", str(folder))

    linked = tmp_path / "elsewhere" / "clinic.EDB"  # need not exist yet; it stays where it is
    gateway.link_project_file(project_id, str(linked))
    with pytest.raises(GatewayError, match="is already linked"):
        gateway.link_project_file(project_id, str(linked))
    with pytest.raises(GatewayError, match="give the full path of the file"):
        gateway.link_project_file(project_id, "clinic.EDB")
    view = gateway.project(project_id)
    assert view is not None
    [linked_file] = view.files
    assert (linked_file.path, linked_file.copied, linked_file.size) == (str(linked), False, None)
    assert (linked_file.kind, linked_file.program) == file_kind(str(linked))

    added = gateway.add_project_file(project_id, "plan.dxf", b"0\nSECTION\n")
    assert (folder / "plan.dxf").read_bytes() == b"0\nSECTION\n"
    assert added.copied
    assert added.kind is FileKind.DRAWING
    assert added.kind is file_kind("plan.dxf")[0]
    assert added.size == len(b"0\nSECTION\n")
    with pytest.raises(GatewayError, match="already in the project folder"):
        gateway.add_project_file(project_id, "plan.dxf", b"0\n")
    with pytest.raises(GatewayError, match="a Windows folder does not allow"):
        gateway.add_project_file(project_id, "bad?.dxf", b"0\n")

    gateway.unlink_project_file(project_id, str(linked))
    gateway.unlink_project_file(project_id, added.path)
    assert (folder / "plan.dxf").is_file()  # unlinking never deletes the file
    view = gateway.project(project_id)
    assert view is not None
    assert view.files == ()
    with pytest.raises(GatewayError, match="is not linked to this project"):
        gateway.unlink_project_file(project_id, added.path)


def test_forget_is_refused_for_the_open_project_and_keeps_the_folder(gateway: LinkedGateway, tmp_path: Path) -> None:
    folder = tmp_path / "clinic"
    project_id = gateway.create_project("Clinic", str(folder))
    with pytest.raises(GatewayError, match="open"):
        gateway.forget_project(project_id)
    gateway.create_project("Other", str(tmp_path / "other"))  # opening another first
    gateway.forget_project(project_id)
    assert gateway.project(project_id) is None
    assert (folder / ".eng" / "eng-project.json").is_file()


def test_open_project_refuses_an_unknown_id(gateway: LinkedGateway) -> None:
    with pytest.raises(GatewayError, match="no project prj-nope"):
        gateway.open_project("prj-nope")


def test_projects_json_survives_a_new_gateway_most_recent_first(
    gateway: LinkedGateway, workspace: Path, home: Path, store: MemoryStore, tmp_path: Path
) -> None:
    first_folder, second_folder = tmp_path / "first", tmp_path / "second"
    first = gateway.create_project("First", str(first_folder))
    second = gateway.create_project("Second", str(second_folder))
    gateway.open_project(first)  # first is the most recently opened now

    known = json.loads((home / "projects.json").read_text(encoding="utf-8"))["projects"]
    assert [entry["id"] for entry in known] == [first, second]
    assert known[0]["folder"] == str(first_folder)

    reopened = _gateway(first_folder, home, store)
    assert [project.project_id for project in reopened.projects()] == [first, second]
    active = reopened.active_project()
    assert active is not None
    assert active.project_id == first


def test_open_workspace_refuses_a_relative_or_missing_path_and_opens_an_existing_folder(
    gateway: LinkedGateway, tmp_path: Path
) -> None:
    with pytest.raises(GatewayError, match="give the full path of the project folder"):
        gateway.open_workspace("relative/path")
    with pytest.raises(GatewayError, match="the folder does not exist"):
        gateway.open_workspace(str(tmp_path / "nope"))

    folder = tmp_path / "opened"
    folder.mkdir()
    gateway.open_workspace(str(folder))
    assert Path(gateway.workspace()).resolve() == (folder / ".eng").resolve()
    active = gateway.active_project()
    assert active is not None
    assert active.folder == str(folder) or Path(active.folder).resolve() == folder.resolve()
    assert active.name == folder.name


def test_finish_setup_returns_none(gateway: LinkedGateway, home: Path, workspace: Path) -> None:
    gateway.finish_setup()  # returns None (a -> None call's value cannot be asserted under mypy strict)
    assert not (home / "projects.json").exists()  # and finishing setup stores nothing
    assert not (workspace / ".eng" / "eng-project.json").exists()


def test_add_never_overwrites_a_file_already_in_the_folder(gateway: LinkedGateway, tmp_path: Path) -> None:
    """A file of that name already in the folder (listed or not) is refused, never overwritten."""
    gw = gateway
    folder = tmp_path / "jobs" / "tower"
    project_id = gw.create_project("Tower", str(folder))
    (folder / "model.EDB").write_bytes(b"engineer's model")
    with pytest.raises(GatewayError, match="already in the project folder"):
        gw.add_project_file(project_id, "model.EDB", b"other bytes")
    assert (folder / "model.EDB").read_bytes() == b"engineer's model"
