"""Projects: a folder the engineer works in, the model and drawing files linked to it, its runs and what they produced.

A project is the harness workspace (``harness.toml`` and ``.eng/`` live in its folder). A file is linked by its path
and stays where it is; a dropped file is copied into the project folder. Nothing here opens a program.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PureWindowsPath


class FileKind(StrEnum):
    MODEL = "model"  # an analysis or BIM model a server opens
    DRAWING = "drawing"
    CONNECTION = "connection"  # an IDEA StatiCa connection project
    DOCUMENT = "document"
    DATA = "data"  # tables and contracts (csv, json, toml)
    OTHER = "other"


class OutputKind(StrEnum):
    CALC_NOTE = "calc_note"
    REPORT = "report"
    DRAWING = "drawing"
    MODEL_VIEW = "model_view"
    DATA = "data"


# extension -> (kind, program); the extension decides, never the file's content
EXTENSIONS: dict[str, tuple[FileKind, str]] = {
    ".edb": (FileKind.MODEL, "ETABS"),
    ".e2k": (FileKind.MODEL, "ETABS"),
    ".fdb": (FileKind.MODEL, "SAFE"),
    ".f2k": (FileKind.MODEL, "SAFE"),
    ".sdb": (FileKind.MODEL, "SAP2000"),
    ".s2k": (FileKind.MODEL, "SAP2000"),
    ".rvt": (FileKind.MODEL, "Revit"),
    ".ideacon": (FileKind.CONNECTION, "IDEA StatiCa"),
    ".dxf": (FileKind.DRAWING, "AutoCAD"),
    ".dwg": (FileKind.DRAWING, "AutoCAD"),
    ".pdf": (FileKind.DOCUMENT, ""),
    ".docx": (FileKind.DOCUMENT, ""),
    ".xlsx": (FileKind.DATA, ""),
    ".csv": (FileKind.DATA, ""),
    ".json": (FileKind.DATA, ""),
    ".toml": (FileKind.DATA, ""),
}

MAX_UPLOAD_BYTES = 512 * 1024 * 1024  # a dropped file larger than this is linked by path instead


def file_kind(path: str) -> tuple[FileKind, str]:
    return EXTENSIONS.get(PureWindowsPath(path).suffix.lower(), (FileKind.OTHER, ""))


def file_name(path: str) -> str:
    return PureWindowsPath(path).name or path


@dataclass(frozen=True)
class ProjectFile:
    path: str
    kind: FileKind
    program: str
    size: int | None  # bytes; None when the file was not there at the last look
    added_at: datetime
    copied: bool = False  # dropped into the project folder rather than linked where it is

    @property
    def name(self) -> str:
        return file_name(self.path)

    @property
    def missing(self) -> bool:
        return self.size is None


@dataclass(frozen=True)
class ProjectOutput:
    name: str
    kind: OutputKind
    source: str  # the run id, or the tool that made it (such as sasaah-calc-note)
    at: datetime
    draft: bool  # outputs stay draft until the engineer signs the run off
    link: str = ""  # where the interface opens it


@dataclass(frozen=True)
class ProjectView:
    project_id: str
    name: str
    folder: str
    created_at: datetime
    opened_at: datetime
    files: tuple[ProjectFile, ...] = ()
    run_ids: tuple[str, ...] = ()
    outputs: tuple[ProjectOutput, ...] = ()
    active: bool = False
    description: str = ""

    def models(self) -> tuple[ProjectFile, ...]:
        return tuple(f for f in self.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION) and not f.missing)


def size_text(size: int | None) -> str:
    if size is None:
        return "-"
    if size < 1024:
        return f"{size} B"
    value = size / 1024
    for unit in ("KB", "MB"):
        if value < 1024:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
