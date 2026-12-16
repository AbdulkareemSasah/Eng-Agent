"""Shared `hosts/left_open.json` listing update (spec 0002 section 4.4.2).

One disk behavior for every `close_started` that records hosts left open in the
shared run listing: normal merges keep other programs' rows; a malformed,
non-list or mixed listing is quarantined to a unique sibling backup holding the
exact original bytes before the listing is atomically replaced (valid rows of a
mixed list are kept, newly open hosts recorded); unreadable input or a failed
backup never overwrites the listing -- it warns explicitly and retains the
current records in a separate sibling file when possible.
"""

import contextlib
import json
import logging
import os
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

RowKey = tuple[Any, Any, str]

logger = logging.getLogger(__name__)


def row_key(pid: Any, started_at: Any, program: Any) -> RowKey:
    """The shared `hosts/left_open.json` identity of a row: pid, start time and program without case.

    A missing or non-string `program` keys as the empty string, so such a row matches only a
    likewise program-less row, never another program sharing pid and start time.
    """
    return (pid, started_at, program.casefold() if isinstance(program, str) else "")


def _is_valid_row(row: Any) -> bool:
    """A usable listing row: a mapping with an int pid and string start time and program."""
    return (
        isinstance(row, dict)
        and isinstance(row.get("pid"), int)
        and not isinstance(row.get("pid"), bool)
        and isinstance(row.get("started_at"), str)
        and isinstance(row.get("program"), str)
    )


def _unique_sibling(path: Path, marker: str) -> Path:
    """A not-yet-existing sibling of `path` named with `marker`, this process and a random token."""
    return path.with_name(f"{path.name}.{marker}-{os.getpid()}-{uuid.uuid4().hex}")


def _retain_separately(path: Path, rows: list[dict[str, Any]], log: logging.Logger) -> Path | None:
    """Persist `rows` beside `path` when the listing itself must be left untouched; warn either way."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        retained = _unique_sibling(path, "unapplied")
        retained.write_bytes(json.dumps(rows).encode("utf-8"))
    except OSError as error:
        log.warning(
            "left_open listing %s could not be updated and its records could not be retained separately (%s); "
            "existing listing preserved, current records kept only in memory",
            path,
            error,
        )
        return None
    log.warning(
        "left_open listing %s preserved unchanged; current records retained separately in %s",
        path,
        retained,
    )
    return retained


def _quarantine(path: Path, original: bytes, reason: str, log: logging.Logger) -> Path | None:
    """Write the exact original `bytes` to a unique sibling backup; `None` (warned) when that fails."""
    backup = _unique_sibling(path, "bak")
    try:
        backup.write_bytes(original)
    except OSError as error:
        log.warning(
            "left_open listing %s is %s and could not be backed up to %s (%s); existing file preserved, "
            "listing not overwritten",
            path,
            reason,
            backup,
            error,
        )
        return None
    log.warning("left_open listing %s is %s; original bytes backed up to %s", path, reason, backup)
    return backup


def _atomic_replace(path: Path, rows: list[dict[str, Any]]) -> None:
    """Replace `path` with `rows` via a unique sibling temp file and `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = _unique_sibling(path, "tmp")
    try:
        temp.write_bytes(json.dumps(rows).encode("utf-8"))
        os.replace(temp, path)
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise


def update_left_open(
    path: Path,
    mine: Iterable[Mapping[str, Any]],
    *,
    drop: Iterable[RowKey] = (),
    log: logging.Logger | None = None,
) -> list[dict[str, Any]] | None:
    """Merge `mine` into the listing at `path`, dropping rows whose key is in `drop`, on disk.

    Valid existing rows keep their order and content; `mine` follows. A missing listing
    reads as empty. Malformed JSON, a non-list document or a list holding any invalid row
    is quarantined first (exact bytes in a unique sibling `.bak-` file) and only then
    replaced atomically -- valid rows of a mixed list survive, newly open hosts in `mine`
    are recorded. Unreadable input, a failed backup or a failed replace never overwrites
    the listing: it warns explicitly, retains the records it would have written in a
    separate sibling file when possible, and returns `None`. Returns the written rows.
    """
    log = log or logger
    mine_rows: list[dict[str, Any]] = [dict(row) for row in mine]
    own: set[RowKey] = {row_key(row.get("pid"), row.get("started_at"), row.get("program")) for row in mine_rows}
    own |= set(drop)

    try:
        original = path.read_bytes()
    except FileNotFoundError:
        original = None
    except OSError as error:
        log.warning("left_open listing %s could not be read (%s); existing file preserved", path, error)
        _retain_separately(path, mine_rows, log)
        return None

    backup: bytes | None = None
    reason: str | None = None
    kept: list[dict[str, Any]] = []
    if original is None:
        pass  # missing: reads as empty, nothing to quarantine
    else:
        try:
            raw = json.loads(original.decode("utf-8"))
        except ValueError as error:
            backup, reason = original, f"malformed ({error})"
            raw = []
        if reason is None and not isinstance(raw, list):
            backup, reason = original, "not a list"
            raw = []
        if reason is None:
            mixed = any(not _is_valid_row(row) for row in raw)
            if mixed:
                backup, reason = original, "mixed (contains invalid rows)"
            kept = [
                row
                for row in raw
                if _is_valid_row(row) and row_key(row.get("pid"), row.get("started_at"), row.get("program")) not in own
            ]

    listed = [*kept, *mine_rows]
    if backup is not None and _quarantine(path, backup, reason or "malformed", log) is None:
        _retain_separately(path, listed, log)
        return None
    try:
        _atomic_replace(path, listed)
    except OSError as error:
        log.warning(
            "left_open listing %s could not be replaced (%s); existing file preserved, listing not overwritten",
            path,
            error,
        )
        _retain_separately(path, listed, log)
        return None
    return listed
