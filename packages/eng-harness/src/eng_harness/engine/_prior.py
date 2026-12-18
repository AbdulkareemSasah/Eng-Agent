"""A verified copy of the last recorded save, kept before an in-place save overwrites it (spec 0001 4.6; lane 7m).

Purpose: `keep` copies each file of `HostPort.model_files(key)`, in order, to a `.prior.tmp` name in
`runs/<run_id>/prior/<path_key(key)>/`, renames it to `<file_sha256>.<i>.prior` and verifies the copy hashes to the
`file_sha256` of the key's last recorded `model_saved` (read from the journal, never the disk); the save must not
start unless it does. `put_back` puts such a copy back over the working files before a dead-host restore re-hashes
them, through a `.restore.tmp` beside each target, hash-checking the staged file again; it is re-drivable, so a
death inside it is completed by the next resume. `drop` removes a key's copies once its next save is journaled.
Nothing under `prior/` ends in a model extension, so a leftover is never mistaken for a model. Units: none.
Errors: `OSError` from the file operations (the caller fails the save step closed, before anything is written);
`ContractError` `CONFLICT` when a kept copy does not hash to the record. A key with no recorded `model_saved` yet
has no copy: restore is not offered for it (`_resolve` needs `key in f.saved`), so there is nothing to protect.
"""

import hashlib
import re
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

from eng_contract.errors import ContractError, ErrorCode

from eng_harness.engine._promote import FileOps
from eng_harness.journal import Event
from eng_harness.journal import _events as ev

_KEY = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")  # spec 4.3.1 grammar of a path key, as in _invariants.path_key


def path_key(model: str) -> str:
    """Itself when it fits the path grammar, else `h` plus 12 hex digits of its SHA-256 (spec 4.3.1)."""
    if _KEY.fullmatch(model):
        return model
    return "h" + hashlib.sha256(model.encode()).hexdigest()[:12]


def folder(run_dir: Path, key: str) -> Path:
    """The folder of `key`'s prior copies: `prior/<path_key(key)>` in the run folder."""
    return run_dir / "prior" / path_key(key)


def recorded_sha256(events: Sequence[Event], key: str) -> str | None:
    """The `file_sha256` of `key`'s last `model_saved` outside every restore's cut, or None (as `Fold.saved`)."""
    cuts = [(r.restored_to_seq or e.seq, e.seq) for e in events if isinstance(r := e.payload, ev.RunResumed)]
    found = None
    for event in events:
        if (
            isinstance(p := event.payload, ev.ModelSaved)
            and p.model_key == key
            and not any(a < event.seq < b for a, b in cuts)
        ):
            found = p.file_sha256
    return found


def _gone(files: FileOps, paths: Sequence[Path]) -> None:
    """Remove `paths` as far as they exist; a cleanup failure never hides the error that prompted it."""
    for path in paths:
        with suppress(OSError):
            files.unlink(path)


def keep(files: FileOps, run_dir: Path, key: str, sources: Sequence[Path], expected: str) -> None:
    """Copy `sources` (the model files of `key`, in order) to their `.prior` finals and verify their hash.

    Each file is written to a `.prior.tmp` name and atomically renamed to `<expected>.<i>.prior`; then the SHA-256
    of the finals' bytes in order must equal `expected`, the last recorded save's `file_sha256`.

    Raises:
        ContractError: `CONFLICT` when the model has no file, or the copy does not hash to `expected`; nothing is
            left under a final name.
        OSError: a copy or rename failed (a full disk); no final name is left either.
    """
    if not sources:
        raise ContractError(ErrorCode.CONFLICT, f"the model {key} has no file to keep a prior copy of")
    place = folder(run_dir, key)
    finals = [place / f"{expected}.{i}.prior" for i in range(len(sources))]
    staged = [final.with_name(final.name + ".tmp") for final in finals]
    try:
        for source, temporary in zip(sources, staged, strict=True):
            files.copy(source, temporary)
        for temporary, final in zip(staged, finals, strict=True):
            files.replace(temporary, final)
    except BaseException:
        _gone(files, [*staged, *finals])
        raise
    try:
        verified = files.sha256(finals) == expected
    except OSError:
        _gone(files, finals)
        raise
    if not verified:
        _gone(files, finals)
        raise ContractError(ErrorCode.CONFLICT, f"the prior copy of {key} does not match its last recorded save")


def put_back(files: FileOps, run_dir: Path, key: str, targets: Sequence[Path], expected: str) -> bool:
    """Put `key`'s verified copy back over `targets` (the model files, in order); whether it was or already was.

    A missing copy, a copy whose hash is not `expected` (tampered, or an older save's), leaves every target
    untouched and returns False, so the normal restore ends in `CONFLICT` exactly as without a copy. A target set
    that already hashes to `expected` is left as it is (idempotent). Otherwise each file goes through a
    `.restore.tmp` in the target's own folder, hash-checked again before it replaces the target, so a death at any
    point is completed by driving this again.
    """
    if not targets:
        return False
    copies = [folder(run_dir, key) / f"{expected}.{i}.prior" for i in range(len(targets))]
    present = {path.name for path in files.entries(copies[0].parent)}
    if any(copy.name not in present for copy in copies):
        return False
    try:
        if files.sha256(copies) != expected:
            return False
        if files.sha256(targets) == expected:
            return True
    except OSError:
        return False
    for copy, target in zip(copies, targets, strict=True):
        staged = target.with_name(target.name + ".restore.tmp")
        files.copy(copy, staged)
        if files.sha256([staged]) != files.sha256([copy]):
            _gone(files, [staged])
            return False
        files.replace(staged, target)
    return True


def drop(files: FileOps, run_dir: Path, key: str) -> None:
    """Remove `key`'s prior copies and any `.prior.tmp` leftovers of it, never another key's (best effort)."""
    for path in files.entries(folder(run_dir, key)):
        if path.name.endswith(".prior") or path.name.endswith(".prior.tmp"):
            with suppress(OSError):
                files.unlink(path)
