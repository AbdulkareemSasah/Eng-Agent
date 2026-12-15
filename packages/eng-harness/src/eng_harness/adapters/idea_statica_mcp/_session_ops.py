"""IDEA StatiCa session file operations (plan 0020 T6; spec 0020 AC4, AC5, AC6, AC12, section 4.10).

Purpose: the working-copy and path discipline of spec 0014 carried to the new server: a model is
copied into the run folder with equal SHA-256 before and after, its harness identity is
`derived_from` the original (ADR-0032), every path handed to the server lies inside the run
folder, and an `out_path` is always a new file distinct from its input `path`. The open/close
session rules and the `IdeaHostPort` file methods build on these helpers.

Units: none (paths and hashes). Errors: `ContractError` `NOT_FOUND` (missing model file),
`CONFLICT` (working copy already present, copy hash differs), `INVALID_ARGUMENT` (`path` or
`out_path` outside the run folder or not distinct).
"""

import hashlib
from pathlib import Path

from eng_contract.errors import ContractError, ErrorCode

from eng_harness.adapters._identity import IdentityStore, Resolution

__all__ = [
    "file_sha256",
    "make_working_copy",
    "new_out_path",
    "require_inside_run",
    "server_path",
]

_IDEA_CON = ".ideaCon"


def require_inside_run(path: Path, run_dir: Path) -> Path:
    """Return `path` resolved when it lies under `run_dir`; else `INVALID_ARGUMENT` (`path`)."""
    resolved = path.resolve()
    root = run_dir.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            "path must lie inside the run folder",
            field="path",
            received=str(path),
        )
    return resolved


def new_out_path(path: Path, run_dir: Path) -> Path:
    """A new `.ideaCon` path under `run_dir`, distinct from `path` and not yet existing (AC4)."""
    source = require_inside_run(path, run_dir)
    root = run_dir.resolve()
    stem = source.stem or "model"
    candidate = root / f"{stem}.out{_IDEA_CON}"
    counter = 0
    while candidate.resolve() == source or candidate.exists():
        counter += 1
        digest = hashlib.sha256(f"{source}:{counter}".encode()).hexdigest()[:12]
        candidate = root / f"{stem}.{digest}.out{_IDEA_CON}"
    return candidate


def file_sha256(path: Path) -> str:
    """The SHA-256 of `path`, read in chunks; `NOT_FOUND` when the file is gone."""
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=path.name) from None


def server_path(path: Path, run_dir: Path) -> str:
    """The path handed to the server: `path` resolved, required inside the run folder (AC4)."""
    return str(require_inside_run(path, run_dir))


def make_working_copy(
    identity: IdentityStore,
    source: Path,
    folder: Path,
    run_dir: Path,
) -> tuple[Path, Resolution]:
    """Copy `source` into `folder` (inside `run_dir`) with hash equality; identity derives (AC4).

    Returns the copy path and its resolution, whose `derived_from` is the original's model id
    (ADR-0032: same content at a new path derives a new identity from the known content owner).
    Raises `CONFLICT` when the destination already exists or the copy's hash differs.
    """
    source = source.resolve()
    if not source.is_file():
        raise ContractError(ErrorCode.NOT_FOUND, "the model file is not there", received=source.name)
    original = identity.resolve(source)
    require_inside_run(folder, run_dir)
    dest = folder.resolve() / source.name
    require_inside_run(dest, run_dir)
    if dest.exists():
        raise ContractError(ErrorCode.CONFLICT, "the working copy already exists", received=dest.name)
    folder.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    dest.write_bytes(data)
    if file_sha256(dest) != hashlib.sha256(data).hexdigest() or file_sha256(dest) != file_sha256(source):
        dest.unlink(missing_ok=True)
        raise ContractError(ErrorCode.CONFLICT, "the copy's hash differs from the original")
    resolution = identity.resolve(dest)
    if resolution.derived_from is not None and resolution.derived_from != original.model_id:
        raise ContractError(ErrorCode.CONFLICT, "the copy does not derive from the original")
    return dest.resolve(), resolution
