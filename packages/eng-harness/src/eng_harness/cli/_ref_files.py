"""Model files given as stored file records (`harness.file_input/1`), for workflows whose input takes references.

`column_revit_update` takes its ETABS and Revit models as references to file records (name, sha256, size; the record
keeps no path, spec 0002 section 4.7), not as paths. A start names each such field's file by its path
(`StartRequest.ref_files`): the checks made before a start validate the input with a placeholder reference and store
nothing; `execute` stores the records only when the run really starts. The paths are not recorded, so a resume finds
each file again by its base name and sha256 in the project folder (the folder that holds the `.eng` working folder,
else the workspace folder). The earlier accepted `column_design` run whose design record the update applies is read
from that run's journal and output (`accepted_column_designs`, `design_record_of`).

Errors: `RunRefusedError` (USAGE) for a field that takes no reference, a path that is not an absolute path to an
existing file, two files with one base name, or a run that is not an accepted `column_design` run.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from eng_contract.envelope import Provenance
from eng_contract.errors import ContractError
from eng_contract.ids import Clock
from eng_contract.refs import Ref
from eng_contract.store import ResultStore, Workspace
from pydantic import BaseModel, JsonValue

from eng_harness import __version__
from eng_harness.cli._options import _unwrap
from eng_harness.journal import JournalReader
from eng_harness.journal import _events as ev

FILE_KIND = "harness.file_input/1"
PLACEHOLDER_REF = "res_0" + "0" * 25
"""A well-formed reference that names no record: the checks before a start validate the input with it."""
DESIGN_WORKFLOW = "column_design"
type RefSetupKey = Literal["second_model_file", "from_run"]
REF_SETUP_KEYS: Mapping[str, tuple[RefSetupKey, ...]] = {"column_revit_update": ("second_model_file", "from_run")}
"""The setup questions a workflow asks beyond workflow, model file, basis and mode, in their order."""
_SKIP_DIRS = frozenset({"runs", ".eng", ".eng-ui", ".git", "__pycache__"})
_MAX_DEPTH = 3


@dataclass(frozen=True)
class AcceptedDesign:
    """An accepted `column_design` run: its id, when it ended, and the reference of its stored design record."""

    run_id: str
    ended_at: str
    design_record: str


def ref_fields(model: type[BaseModel]) -> tuple[str, ...]:
    """The top-level input fields that take a stored-result reference (`Ref`), in declaration order."""
    return tuple(name for name, info in model.model_fields.items() if _unwrap(info.annotation) is Ref)


def checked_ref_files(
    model: type[BaseModel], ref_files: Mapping[str, Path], taken: Mapping[str, Path]
) -> dict[str, Path]:
    """`ref_files` as base name to path, checked: each field takes a reference, each path is an existing absolute
    file, and no two files (these or the input's own model files in `taken`) share a base name."""
    from eng_harness.cli._runlayer import RefusalKind, RunRefusedError  # _runlayer imports this module

    fields = set(ref_fields(model))
    files: dict[str, Path] = {}
    for name, given in ref_files.items():
        if name not in fields:
            raise RunRefusedError(RefusalKind.USAGE, f"input field {name} does not take a file")
        path = Path(given)
        if not path.is_absolute():
            raise RunRefusedError(RefusalKind.USAGE, f"{path} is not an absolute path (input field {name})")
        if not path.is_file():
            raise RunRefusedError(RefusalKind.USAGE, f"{path} is not an existing file (input field {name})")
        if path.name in files or path.name in taken:
            raise RunRefusedError(RefusalKind.USAGE, f"two model files have the same base name {path.name}")
        files[path.name] = path
    return files


def with_placeholders(given: Mapping[str, JsonValue], ref_files: Mapping[str, Path]) -> dict[str, JsonValue]:
    """The input as the checks validate it: each file field holds the placeholder reference."""
    return {**given, **{name: {"$ref": PLACEHOLDER_REF} for name in ref_files}}


def stored_input(
    given: Mapping[str, JsonValue], ref_files: Mapping[str, Path], store: ResultStore, clock: Clock
) -> dict[str, JsonValue]:
    """The input with a file record stored for each file field (name, sha256, size of the file now)."""
    producer = Provenance(tool="harness", tool_version=__version__, inputs={}, started_at=clock.now(), duration_ms=0)
    values: dict[str, JsonValue] = dict(given)
    for name, given_path in ref_files.items():
        path = Path(given_path)
        record = store.put(
            FILE_KIND,
            {"name": path.name, "sha256": _sha256(path), "size_bytes": path.stat().st_size},
            producer,
        )
        values[name] = {"$ref": record.result_id}
    return values


def resumed_files(model: BaseModel, store: ResultStore, workspace: Workspace) -> dict[str, Path]:
    """The file records of a stored input found again by base name and sha256 in the project folder; a file not
    found is left out (the run then reports the missing model at its first use)."""
    wanted: dict[str, str] = {}
    for name in ref_fields(type(model)):
        ref = getattr(model, name)
        try:
            kind = store.get(ref.ref).kind
            payload = store.payload(ref.ref)
        except ContractError, KeyError, ValueError:
            continue
        if kind == FILE_KIND:
            wanted[str(payload.get("name"))] = str(payload.get("sha256"))
    found: dict[str, Path] = {}
    if not wanted:
        return found
    root = project_folder_of(workspace)
    base_depth = len(root.parts)
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and len(Path(folder).parts) - base_depth < _MAX_DEPTH]
        for file_name in files:
            path = Path(folder) / file_name
            if file_name in wanted and file_name not in found and _sha256(path) == wanted[file_name]:
                found[file_name] = path
    return found


def project_folder_of(workspace: Workspace) -> Path:
    """The folder that holds the engineer's files: the parent of a `.eng` working folder, else the workspace."""
    root = Path(workspace.root)
    return root.parent if root.name == ".eng" else root


def accepted_column_designs(workspace: Workspace, store: ResultStore) -> list[AcceptedDesign]:
    """The completed `column_design` runs with a stored design record, newest first."""
    from eng_harness.cli._runlayer import list_runs  # _runlayer imports this module

    accepted: list[AcceptedDesign] = []
    for listing in list_runs(workspace):
        view = listing.view
        if view is None or view.workflow != DESIGN_WORKFLOW:
            continue
        record = _record_of(workspace, store, listing.run_id)
        if record:
            accepted.append(AcceptedDesign(listing.run_id, view.ended_at or "", record))
    return accepted


def design_record_of(workspace: Workspace, store: ResultStore, run_id: str) -> str:
    """The design record reference of the accepted `column_design` run `run_id`.

    Raises:
        RunRefusedError: USAGE when the run is not a completed `column_design` run with a stored design record.
    """
    from eng_harness.cli._runlayer import RefusalKind, RunRefusedError  # _runlayer imports this module

    record = _record_of(workspace, store, run_id)
    if not record:
        raise RunRefusedError(
            RefusalKind.USAGE, f"run {run_id} is not an accepted column design (no stored design record)"
        )
    return record


def revit_update_input(
    workspace: Workspace, store: ResultStore, etabs_file: str, revit_file: str, from_run: str
) -> tuple[dict[str, JsonValue], dict[str, Path]]:
    """The input and `ref_files` of a `column_revit_update` start: the design record of the accepted column design
    `from_run`, and the ETABS and Revit files by path (their records are stored when the run starts).

    Raises:
        RunRefusedError: USAGE when a file or the column design is not given, or `from_run` is not an accepted one.
    """
    from eng_harness.cli._runlayer import RefusalKind, RunRefusedError  # _runlayer imports this module

    if not etabs_file:
        raise RunRefusedError(RefusalKind.USAGE, "give the ETABS model file")
    if not revit_file:
        raise RunRefusedError(RefusalKind.USAGE, "give the Revit model file")
    if not from_run:
        raise RunRefusedError(RefusalKind.USAGE, "choose the column design to update")
    record = design_record_of(workspace, store, from_run)
    return {"design_record": {"$ref": record}}, {"etabs_model": Path(etabs_file), "revit_model": Path(revit_file)}


def _record_of(workspace: Workspace, store: ResultStore, run_id: str) -> str:
    """The `record` reference of a completed `column_design` run's output, or ""."""
    run_dir = Path(workspace.root) / "runs" / run_id
    if not (run_dir / "journal.sqlite").is_file():
        return ""
    try:
        with closing(JournalReader(run_dir)) as reader:
            if reader.header().workflow != DESIGN_WORKFLOW:
                return ""
            completed = next(
                (e.payload for e in reversed(reader.events()) if isinstance(e.payload, ev.RunCompleted)), None
            )
        if completed is None or completed.draft:
            return ""
        output: Any = store.payload(completed.output_ref)
    except Exception:  # an unreadable run is not offered; the run list shows it on its own
        return ""
    value = output.get("value", output) if isinstance(output, dict) else None
    record = value.get("record") if isinstance(value, dict) else None
    ref = record.get("$ref") if isinstance(record, dict) else None
    return ref if isinstance(ref, str) and ref else ""


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


__all__ = [
    "DESIGN_WORKFLOW",
    "PLACEHOLDER_REF",
    "REF_SETUP_KEYS",
    "AcceptedDesign",
    "accepted_column_designs",
    "checked_ref_files",
    "design_record_of",
    "project_folder_of",
    "ref_fields",
    "resumed_files",
    "revit_update_input",
    "stored_input",
    "with_placeholders",
]
