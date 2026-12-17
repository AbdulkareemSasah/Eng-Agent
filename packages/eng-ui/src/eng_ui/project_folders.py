"""Project folders for the linked gateway: a project is a folder opened as the harness workspace.

A project's own data (its name and linked files) lives in ``eng-project.json`` in its folder. The list of known
projects lives in ``projects.json`` in this app's own data folder, never in ``harness.toml``. Opening a project
makes its folder the workspace (``ENG_WORKSPACE``); nothing here writes harness configuration.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from eng_ui.gateway import GatewayError
from eng_ui.projects import MAX_UPLOAD_BYTES, ProjectFile, ProjectView, file_kind, file_name

PROJECT_FILENAME = "eng-project.json"
KNOWN_FILENAME = "projects.json"
_NAME_LIMIT = 80
_BAD_FILE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class KnownProject:
    """One entry of the app's own ``projects.json``: a folder the engineer opened, and when."""

    project_id: str
    folder: str
    opened_at: datetime


@dataclass(frozen=True)
class ProjectFileEntry:
    """One file of a project's ``eng-project.json``: where it is, when linked, and whether it was copied in."""

    path: str
    added_at: datetime
    copied: bool


@dataclass(frozen=True)
class ProjectData:
    """A project's ``eng-project.json`` as read: name, creation moment, description and its files."""

    name: str
    created_at: datetime | None
    description: str
    files: tuple[ProjectFileEntry, ...]


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def _parse_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def same_folder(first: str, second: str) -> bool:
    """The same folder, compared as an absolute path without case (what one folder is written as may vary)."""
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def project_id_for(folder: str) -> str:
    """A known project's id: ``prj-`` and the first 12 hex characters of the folder path's sha256."""
    digest = hashlib.sha256(os.path.normcase(os.path.abspath(folder)).encode("utf-8")).hexdigest()
    return f"prj-{digest[:12]}"


def app_data_folder(environ: Mapping[str, str]) -> Path:
    """This app's own data folder: ``ENG_UI_HOME``, else ``LOCALAPPDATA`` on Windows, else the XDG state folder."""
    home = environ.get("ENG_UI_HOME")
    if home:
        return Path(home)
    if os.name == "nt":
        local = environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "eng-ui"
    state = environ.get("XDG_STATE_HOME")
    if state:
        return Path(state) / "eng-ui"
    return Path.home() / ".local" / "state" / "eng-ui"


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    """Write `payload` as UTF-8 JSON to `path` through a temp file in the same folder, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent), suffix=".tmp", delete=False
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def load_known_projects(environ: Mapping[str, str]) -> tuple[KnownProject, ...]:
    """The known projects of ``projects.json``, in file order; a missing or unreadable file means none."""
    try:
        raw = json.loads((app_data_folder(environ) / KNOWN_FILENAME).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return ()
    if not isinstance(raw, dict):
        return ()
    entries_raw = raw.get("projects")
    if not isinstance(entries_raw, list):
        return ()
    entries: list[KnownProject] = []
    for item in entries_raw:
        if not isinstance(item, dict):
            continue
        project_id, folder = item.get("id"), item.get("folder")
        opened_at = _parse_at(item.get("opened_at"))
        if not isinstance(project_id, str) or not project_id:
            continue
        if not isinstance(folder, str) or not folder or opened_at is None:
            continue
        entries.append(KnownProject(project_id, folder, opened_at))
    return tuple(entries)


def save_known_projects(environ: Mapping[str, str], entries: Sequence[KnownProject]) -> None:
    """Write the known projects list, creating the app's data folder when it is missing."""
    payload: dict[str, object] = {
        "projects": [
            {"id": entry.project_id, "folder": entry.folder, "opened_at": _iso(entry.opened_at)} for entry in entries
        ]
    }
    _write_json_atomic(app_data_folder(environ) / KNOWN_FILENAME, payload)


def _project_path(folder: str) -> Path:
    return Path(folder) / PROJECT_FILENAME


def _folder_created_at(folder: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(Path(folder).stat().st_ctime, UTC)
    except OSError:
        return None


def _folder_name(folder: str) -> str:
    trimmed = folder.rstrip("\\/")
    return file_name(trimmed) or trimmed or folder


def read_project_data(folder: str) -> ProjectData | None:
    """A folder's ``eng-project.json``; None when it is missing or cannot be read as one."""
    try:
        raw = json.loads(_project_path(folder).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    description = raw.get("description")
    created_at = _parse_at(raw.get("created_at"))
    files: list[ProjectFileEntry] = []
    raw_files = raw.get("files")
    if isinstance(raw_files, list):
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if not isinstance(path, str) or not path:
                continue
            added_at = _parse_at(item.get("added_at")) or created_at or _folder_created_at(folder) or _now()
            files.append(ProjectFileEntry(path, added_at, item.get("copied") is True))
    return ProjectData(
        name if isinstance(name, str) else "",
        created_at,
        description if isinstance(description, str) else "",
        tuple(files),
    )


def write_project_data(folder: str, data: ProjectData) -> None:
    """Write a folder's ``eng-project.json`` atomically; a missing creation moment becomes the folder's."""
    created_at = data.created_at or _folder_created_at(folder) or _now()
    payload: dict[str, object] = {
        "name": data.name,
        "created_at": _iso(created_at),
        "description": data.description,
        "files": [
            {"path": entry.path, "added_at": _iso(entry.added_at), "copied": entry.copied} for entry in data.files
        ],
    }
    _write_json_atomic(_project_path(folder), payload)


def _data_or_new(folder: str) -> ProjectData:
    """The folder's project data, or a blank one named after the folder when it has none yet."""
    found = read_project_data(folder)
    return found if found is not None else ProjectData(_folder_name(folder), None, "", ())


def ensure_project_data(folder: str, name: str) -> None:
    """Write ``eng-project.json`` with `name` when the folder has none; an existing one's files stay as they are."""
    if _project_path(folder).exists():
        return
    write_project_data(folder, ProjectData(name.strip() or _folder_name(folder), None, "", ()))


def project_view(
    *, project_id: str, folder: str, opened_at: datetime, active: bool, run_ids: tuple[str, ...]
) -> ProjectView:
    """One project as the screens show it: name and files from its ``eng-project.json``, sizes from disk."""
    data = read_project_data(folder)
    files: list[ProjectFile] = []
    for entry in data.files if data is not None else ():
        kind, program = file_kind(entry.path)
        try:
            size: int | None = Path(entry.path).stat().st_size
        except OSError:
            size = None
        files.append(ProjectFile(entry.path, kind, program, size, entry.added_at, entry.copied))
    created_at = (data.created_at if data is not None else None) or _folder_created_at(folder) or opened_at
    name = data.name.strip() if data is not None and data.name.strip() else _folder_name(folder)
    return ProjectView(
        project_id=project_id,
        name=name,
        folder=folder,
        created_at=created_at,
        opened_at=opened_at,
        files=tuple(files),
        run_ids=run_ids,
        active=active,
        description=data.description if data is not None else "",
    )


def list_project_views(
    environ: Mapping[str, str], current_workspace: str, active_run_ids: tuple[str, ...]
) -> tuple[ProjectView, ...]:
    """Every known project, most recently opened first, plus the current workspace as ``workspace`` when unknown."""
    known = load_known_projects(environ)
    views: list[ProjectView] = []
    for entry in sorted(known, key=lambda known_entry: known_entry.opened_at, reverse=True):
        active = same_folder(entry.folder, current_workspace)
        views.append(
            project_view(
                project_id=entry.project_id,
                folder=entry.folder,
                opened_at=entry.opened_at,
                active=active,
                run_ids=active_run_ids if active else (),
            )
        )
    if not any(same_folder(entry.folder, current_workspace) for entry in known):
        views.insert(
            0,
            project_view(
                project_id="workspace",
                folder=current_workspace,
                opened_at=_now(),
                active=True,
                run_ids=active_run_ids,
            ),
        )
    return tuple(views)


def resolve_project_folder(environ: Mapping[str, str], current_workspace: str, project_id: str) -> str:
    """The folder a project id names: a known project, or the current workspace for the id ``workspace``."""
    for entry in load_known_projects(environ):
        if entry.project_id == project_id:
            return entry.folder
    if project_id == "workspace":
        return current_workspace
    raise GatewayError(f"no project {project_id}")


def _record_opened(environ: Mapping[str, str], folder: str) -> KnownProject:
    """Make `folder` the most recently opened known project in ``projects.json`` and return its entry."""
    entry = KnownProject(project_id_for(folder), folder, _now())
    rest = tuple(
        known
        for known in load_known_projects(environ)
        if known.project_id != entry.project_id and not same_folder(known.folder, folder)
    )
    save_known_projects(environ, (entry, *rest))
    return entry


def create_project(environ: Mapping[str, str], name: str, folder: str) -> tuple[str, str]:
    """Create (or adopt) the project in `folder`, record it as most recently opened, and return its id and folder."""
    name, folder = name.strip(), folder.strip()
    if not name:
        raise GatewayError("enter the project name")
    if len(name) > _NAME_LIMIT:
        raise GatewayError(f"the name is longer than {_NAME_LIMIT} characters")
    if not folder or not _absolute(folder):
        raise GatewayError("give the full path of the project folder")
    if any(same_folder(known.folder, folder) for known in load_known_projects(environ)):
        raise GatewayError("a project already uses this folder: open it instead")
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GatewayError(str(exc)) from exc
    ensure_project_data(folder, name)
    return _record_opened(environ, folder).project_id, folder


def open_known_project(environ: Mapping[str, str], current_workspace: str, project_id: str) -> str | None:
    """The folder `open_project` makes the workspace, recording it as most recently opened.

    None when `project_id` is the already-open workspace shown as ``workspace``: opening it changes nothing.
    """
    known = load_known_projects(environ)
    if project_id == "workspace" and not any(same_folder(entry.folder, current_workspace) for entry in known):
        return None
    folder = resolve_project_folder(environ, current_workspace, project_id)
    _record_opened(environ, folder)
    return folder


def open_workspace_folder(environ: Mapping[str, str], path: str) -> str:
    """Record an existing absolute folder as a known project and return it, for opening as the workspace."""
    folder = path.strip()
    if not folder or not _absolute(folder):
        raise GatewayError("give the full path of the project folder")
    if not Path(folder).is_dir():
        raise GatewayError(f"the folder does not exist: {folder}")
    _record_opened(environ, folder)
    return folder


def link_project_file(environ: Mapping[str, str], current_workspace: str, project_id: str, path: str) -> None:
    """Link an absolute file path to a project, in place; the file stays where it is and need not exist yet."""
    folder = resolve_project_folder(environ, current_workspace, project_id)
    linked = path.strip().strip('"')
    if not linked or not _absolute(linked):
        raise GatewayError("give the full path of the file")
    record = _data_or_new(folder)
    if any(entry.path.lower() == linked.lower() for entry in record.files):
        raise GatewayError(f"{file_name(linked)} is already linked")
    entry = ProjectFileEntry(linked, _now(), False)
    write_project_data(folder, ProjectData(record.name, record.created_at, record.description, (*record.files, entry)))


def add_project_file(
    environ: Mapping[str, str], current_workspace: str, project_id: str, name: str, data: bytes
) -> ProjectFile:
    """Copy `data` into the project folder under `name`, list it as copied there, and return its file view."""
    folder = resolve_project_folder(environ, current_workspace, project_id)
    cleaned = file_name(name.strip())
    if not cleaned or _BAD_FILE.search(cleaned) or cleaned in (".", ".."):
        raise GatewayError("the file name has characters a Windows folder does not allow")
    if len(data) > MAX_UPLOAD_BYTES:
        raise GatewayError("the file is too large to copy: link it by its path instead")
    destination = os.path.join(folder, cleaned)
    record = _data_or_new(folder)
    if any(entry.path.lower() == destination.lower() for entry in record.files) or Path(destination).exists():
        raise GatewayError(f"{cleaned} is already in the project folder")
    Path(folder).mkdir(parents=True, exist_ok=True)
    Path(destination).write_bytes(data)
    added_at = _now()
    entry = ProjectFileEntry(destination, added_at, True)
    write_project_data(folder, ProjectData(record.name, record.created_at, record.description, (*record.files, entry)))
    kind, program = file_kind(destination)
    return ProjectFile(destination, kind, program, len(data), added_at, True)


def unlink_project_file(environ: Mapping[str, str], current_workspace: str, project_id: str, path: str) -> None:
    """Remove a file from a project's list; the file itself stays on disk, as unlinking promises."""
    folder = resolve_project_folder(environ, current_workspace, project_id)
    record = _data_or_new(folder)
    if all(entry.path != path for entry in record.files):
        raise GatewayError(f"{file_name(path)} is not linked to this project")
    remaining = tuple(entry for entry in record.files if entry.path != path)
    write_project_data(folder, ProjectData(record.name, record.created_at, record.description, remaining))


def forget_project(environ: Mapping[str, str], current_workspace: str, project_id: str) -> None:
    """Drop a project from the known list; its folder and files stay. The open project cannot be forgotten."""
    folder = resolve_project_folder(environ, current_workspace, project_id)
    if same_folder(folder, current_workspace):
        raise GatewayError("open another project first: this one is open")
    remaining = tuple(
        entry
        for entry in load_known_projects(environ)
        if entry.project_id != project_id and not same_folder(entry.folder, folder)
    )
    save_known_projects(environ, remaining)
