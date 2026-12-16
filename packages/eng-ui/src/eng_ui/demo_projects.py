"""Demo projects: two folders with the demo runs' model files, drawings and outputs, in memory.

File names and sizes are demo placeholders. A dropped file keeps only its name and size here; the harness copies it
into the project folder once linked (docs/linking.md).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import PurePosixPath, PureWindowsPath

from eng_ui.gateway import GatewayError, PreviewSummary, RunSummary
from eng_ui.projects import (
    MAX_UPLOAD_BYTES,
    OutputKind,
    ProjectFile,
    ProjectOutput,
    ProjectView,
    file_kind,
    file_name,
)

_NAME_LIMIT = 80
_BAD_FILE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def _join(folder: str, name: str) -> str:
    sep = "\\" if "\\" in folder or PureWindowsPath(folder).drive else "/"
    return folder.rstrip("\\/") + sep + name


class ProjectStore:
    def __init__(
        self,
        now: datetime,
        runs: Callable[[], Sequence[RunSummary]],
        previews: Callable[[], Sequence[PreviewSummary]],
        has_calc_note: Callable[[str], bool],
        is_draft: Callable[[str], bool],
        log: Callable[[str, str, str, str], None],
    ) -> None:
        self._now = now
        self._runs = runs
        self._previews = previews
        self._has_calc_note = has_calc_note
        self._is_draft = is_draft
        self._log = log
        self._ids = 3
        self._projects: dict[str, ProjectView] = {}
        self._run_project: dict[str, str] = {}
        self._active = ""
        self._seed()

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _file(self, folder: str, name: str, size: int | None, days: int) -> ProjectFile:
        path = _join(folder, name)
        kind, program = file_kind(path)
        return ProjectFile(path, kind, program, size, self._now - timedelta(days=days))

    def _seed(self) -> None:
        tower = r"C:\demo\workspace"
        villa = r"C:\demo\workspace-old"
        self._projects = {
            "prj-demo-tower": ProjectView(
                "prj-demo-tower",
                "Demo tower (demo)",
                tower,
                self._now - timedelta(days=20),
                self._now - timedelta(minutes=15),
                (
                    self._file(tower, "demo-model.EDB", 18_874_368, 20),
                    self._file(tower, "demo-model-2.EDB", 19_922_944, 6),
                    self._file(tower, "demo-model.FDB", 7_340_032, 14),
                    self._file(tower, "demo-tower.rvt", 96_468_992, 20),
                    self._file(tower, "demo-plan.dxf", 2_202_009, 9),
                    self._file(tower, "demo-base-plate.ideaCon", 1_153_434, 4),
                    self._file(tower, "demo-design-basis.pdf", 845_312, 19),
                    self._file(tower, r"old\demo-model-v0.EDB", None, 18),
                ),
                description="demo: a reinforced concrete tower; ETABS for the frame, SAFE for the raft, Revit for "
                "the drawings",
            ),
            "prj-demo-villa": ProjectView(
                "prj-demo-villa",
                "Demo villa footings (demo)",
                villa,
                self._now - timedelta(days=40),
                self._now - timedelta(days=6),
                (
                    self._file(villa, "demo-foundation.FDB", 5_242_880, 40),
                    self._file(villa, "demo-foundation.EDB", 9_437_184, 40),
                    self._file(villa, "demo-footings.dxf", 1_048_576, 12),
                ),
                description="demo: isolated footings of a two-storey villa",
            ),
        }
        self._run_project = {
            "run-demo-1": "prj-demo-tower",
            "run-demo-2": "prj-demo-tower",
            "run-demo-3": "prj-demo-tower",
            "run-demo-4": "prj-demo-tower",
            "run-demo-5": "prj-demo-tower",
            "run-demo-6": "prj-demo-villa",
        }
        self._active = "prj-demo-tower"

    # ---- reads ------------------------------------------------------------------------------------------------------
    def project_of(self, run_id: str) -> str:
        return self._run_project.get(run_id, "")

    def _outputs(self, project_id: str) -> tuple[ProjectOutput, ...]:
        runs = {r.run_id: r for r in self._runs() if self._run_project.get(r.run_id) == project_id}
        out: list[ProjectOutput] = []
        for run_id, summary in runs.items():
            draft = self._is_draft(run_id)
            if self._has_calc_note(run_id):
                out.append(
                    ProjectOutput(
                        f"{run_id}-calc-note.html",
                        OutputKind.CALC_NOTE,
                        run_id,
                        summary.started_at,
                        draft,
                        f"/runs/{run_id}/calc-note",
                    )
                )
            if summary.state.value in ("done", "waiting"):
                out.append(
                    ProjectOutput(
                        f"{run_id}-report.html", OutputKind.REPORT, run_id, summary.started_at, draft, f"/runs/{run_id}"
                    )
                )
        for p in self._previews():
            if p.run_id in runs:
                kind = OutputKind.MODEL_VIEW if p.kind.value == "model" else OutputKind.DRAWING
                out.append(
                    ProjectOutput(
                        p.file_name,
                        kind,
                        p.run_id,
                        p.at or self._now,
                        self._is_draft(p.run_id),
                        f"/previews/{p.preview_id}",
                    )
                )
        if project_id == "prj-demo-tower":
            # demo: what the calculation note builder (sasaah-calc-note) leaves in calcnote-out, outside any run
            at = self._now - timedelta(days=2)
            for name, kind in (
                (r"calcnote-out\Calculation Note.docx", OutputKind.CALC_NOTE),
                (r"calcnote-out\Calculation Note.pdf", OutputKind.CALC_NOTE),
                (r"calcnote-out\values.json", OutputKind.DATA),
                (r"calcnote-out\run-report.ar.md", OutputKind.REPORT),
            ):
                out.append(ProjectOutput(name, kind, "sasaah-calc-note", at, True))
        return tuple(sorted(out, key=lambda o: o.at, reverse=True))

    def _view(self, project: ProjectView) -> ProjectView:
        runs = tuple(r.run_id for r in self._runs() if self._run_project.get(r.run_id) == project.project_id)
        return replace(
            project,
            run_ids=runs,
            outputs=self._outputs(project.project_id),
            active=project.project_id == self._active,
        )

    def projects(self) -> Sequence[ProjectView]:
        found = [self._view(p) for p in self._projects.values()]
        return sorted(found, key=lambda p: p.opened_at, reverse=True)

    def project(self, project_id: str) -> ProjectView | None:
        found = self._projects.get(project_id)
        return None if found is None else self._view(found)

    def active(self) -> ProjectView | None:
        return self.project(self._active) if self._active else None

    def _get(self, project_id: str) -> ProjectView:
        found = self._projects.get(project_id)
        if found is None:
            raise GatewayError(f"no project {project_id}")
        return found

    # ---- changes ----------------------------------------------------------------------------------------------------
    def create(self, name: str, folder: str) -> str:
        name, folder = name.strip(), folder.strip()
        if not name:
            raise GatewayError("enter the project name")
        if len(name) > _NAME_LIMIT:
            raise GatewayError(f"the name is longer than {_NAME_LIMIT} characters")
        if not folder or not _absolute(folder):
            raise GatewayError("give the full path of the project folder")
        if any(p.folder.lower() == folder.lower() for p in self._projects.values()):
            raise GatewayError("a project already uses this folder: open it instead")
        project_id = f"prj-{self._ids}"
        self._ids += 1
        at = self._tick()
        self._projects[project_id] = ProjectView(project_id, name, folder, at, at)
        self._active = project_id
        self._log("", "settings", "event", f"project created: {name} ({folder})")
        return project_id

    def _tick(self) -> datetime:
        """A moment after the last one, so the most recently opened project sorts first."""
        self._now += timedelta(seconds=1)
        return self._now

    def open(self, project_id: str) -> None:
        found = self._get(project_id)
        self._projects[project_id] = replace(found, opened_at=self._tick())
        self._active = project_id
        self._log("", "settings", "event", f"project opened: {found.name}")

    def open_folder(self, folder: str) -> str:
        """Open the project in this folder, or start one there named after the folder."""
        found = next((p for p in self._projects.values() if p.folder.lower() == folder.strip().lower()), None)
        if found is not None:
            self.open(found.project_id)
            return found.project_id
        return self.create(file_name(folder.strip().rstrip("\\/")) or folder.strip(), folder)

    def link(self, project_id: str, path: str) -> None:
        found = self._get(project_id)
        path = path.strip().strip('"')
        if not path or not _absolute(path):
            raise GatewayError("give the full path of the file")
        if any(f.path.lower() == path.lower() for f in found.files):
            raise GatewayError(f"{file_name(path)} is already linked")
        kind, program = file_kind(path)
        added = ProjectFile(path, kind, program, 0, self._now)  # demo: the harness reads the real size
        self._projects[project_id] = replace(found, files=(*found.files, added))
        self._log("", "settings", "event", f"{found.name}: linked {path}")

    def add(self, project_id: str, name: str, data: bytes) -> ProjectFile:
        found = self._get(project_id)
        name = file_name(name.strip())
        if not name or _BAD_FILE.search(name) or name in (".", ".."):
            raise GatewayError("the file name has characters a Windows folder does not allow")
        if len(data) > MAX_UPLOAD_BYTES:
            raise GatewayError("the file is too large to copy: link it by its path instead")
        path = _join(found.folder, name)
        if any(f.path.lower() == path.lower() for f in found.files):
            raise GatewayError(f"{name} is already in the project folder")
        kind, program = file_kind(path)
        added = ProjectFile(path, kind, program, len(data), self._now, copied=True)
        self._projects[project_id] = replace(found, files=(*found.files, added))
        self._log("", "settings", "event", f"{found.name}: copied {name} into the project folder")
        return added

    def unlink(self, project_id: str, path: str) -> None:
        found = self._get(project_id)
        if all(f.path != path for f in found.files):
            raise GatewayError(f"{file_name(path)} is not linked to this project")
        self._projects[project_id] = replace(found, files=tuple(f for f in found.files if f.path != path))
        self._log("", "settings", "event", f"{found.name}: unlinked {path} (the file stays on disk)")

    def forget(self, project_id: str) -> None:
        found = self._get(project_id)
        if project_id == self._active:
            raise GatewayError("open another project first: this one is open")
        del self._projects[project_id]
        for run_id in [r for r, p in self._run_project.items() if p == project_id]:
            del self._run_project[run_id]
        self._log("", "settings", "event", f"project removed from the list: {found.name} (its folder stays)")

    def assign(self, run_id: str) -> None:
        if self._active:
            self._run_project[run_id] = self._active
