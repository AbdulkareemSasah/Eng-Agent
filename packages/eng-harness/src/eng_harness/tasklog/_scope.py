"""The single log-only commit definition (spec 0015 §4.7, AC34; ADR-0034 D5).

Standard library only: the shipped pre-push hook embeds this file's source (plan 0015 T8h), so it imports nothing
from `eng_harness` or third-party packages. The log-only rules are pure functions over git output; one small git
runner reads parents, `diff-tree -r -z --no-renames --raw`, and blobs for `inspect_commit_scope` /
`is_log_only_commit`.
"""

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "ALLOWED_STATUSES",
    "LOG_PATH_PATTERN",
    "MAX_BLOB_BYTES",
    "REQUIRED_MODE",
    "DiffEntry",
    "ScopeViolation",
    "check_diff_entry",
    "check_log_blob",
    "inspect_commit_scope",
    "is_log_only_commit",
    "is_log_path",
    "parse_commit_parents",
    "parse_diff_tree_raw",
]

LOG_PATH_PATTERN = re.compile(
    r"tasklog/(tasks/[0-9]{4}/[0-9]{2}/task_[0-9A-Z]+/(records\.jsonl|STORY\.md)|triage/need_[0-9A-Za-z_]+\.jsonl)",
    re.ASCII,
)
"""Exact log path pattern of ADR-0034 D5: task `records.jsonl` / `STORY.md` and triage `need_*.jsonl` only."""

ALLOWED_STATUSES = frozenset({"A", "M"})
"""The only `diff-tree --no-renames` statuses a log-only commit may carry (ADR-0034 D5)."""

REQUIRED_MODE = "100644"
"""The only destination file mode accepted in a log-only commit: regular non-executable file (ADR-0034 D5)."""

MAX_BLOB_BYTES = 900_000
"""Largest blob size accepted in a log-only commit, keeping every file below the 1 MiB scan limit (ADR-0034 D5)."""

_GIT_SUCCESS_CODE = 0
_ZERO = 0
_REQUIRED_PARENT_COUNT = 1
_PARENT_LINE_COUNT = 1
_COMMIT_TOKEN_COUNT = 1
_FIRST_INDEX = 0
_DIFF_PAIR_STRIDE = 2
_DIFF_PATH_OFFSET = 1
_DIFF_HEADER_PREFIX = b":"
_DIFF_HEADER_PREFIX_LEN = 1
_DIFF_FIELD_COUNT = 5
_IDX_SRC_MODE = 0
_IDX_DST_MODE = 1
_IDX_SRC_OID = 2
_IDX_DST_OID = 3
_IDX_STATUS = 4
_NUL_BYTE = b"\x00"
_NUL_LEN = 1
_SINGLE_COMMIT_LIMIT = "1"
_OPTION_PREFIX = "-"


@dataclass(frozen=True)
class DiffEntry:
    """One file entry parsed from `git diff-tree -r -z --no-renames --raw` output."""

    src_mode: str
    dst_mode: str
    src_oid: str
    dst_oid: str
    status: str
    path: str


@dataclass(frozen=True)
class ScopeViolation:
    """Why a commit failed the ADR-0034 D5 log-only check; never holds file contents."""

    commit: str
    path: str | None
    reason: str


def is_log_path(path: str) -> bool:
    """Return whether `path` fully matches the ADR-0034 D5 log path pattern."""
    return LOG_PATH_PATTERN.fullmatch(path) is not None


def parse_commit_parents(raw: bytes) -> tuple[str, ...] | None:
    """Parse parent commit SHAs from `git rev-list --parents -n 1 <commit>` output."""
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    lines = text.splitlines()
    if len(lines) != _PARENT_LINE_COUNT:
        return None
    tokens = lines[_FIRST_INDEX].split()
    if not tokens:
        return None
    return tuple(tokens[_COMMIT_TOKEN_COUNT:])


def parse_diff_tree_raw(raw: bytes) -> tuple[DiffEntry, ...] | None:
    """Parse NUL-delimited entries from `git diff-tree -r -z --no-renames --raw` output."""
    if not raw:
        return ()
    if not raw.endswith(_NUL_BYTE):
        return None
    parts = raw[:-_NUL_LEN].split(_NUL_BYTE)
    if len(parts) % _DIFF_PAIR_STRIDE != _ZERO:
        return None
    entries: list[DiffEntry] = []
    for index in range(_ZERO, len(parts), _DIFF_PAIR_STRIDE):
        header_raw = parts[index]
        path_raw = parts[index + _DIFF_PATH_OFFSET]
        if not header_raw.startswith(_DIFF_HEADER_PREFIX):
            return None
        try:
            header_text = header_raw[_DIFF_HEADER_PREFIX_LEN:].decode("ascii")
            path_text = path_raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        fields = header_text.split(" ")
        if len(fields) != _DIFF_FIELD_COUNT:
            return None
        entries.append(
            DiffEntry(
                src_mode=fields[_IDX_SRC_MODE],
                dst_mode=fields[_IDX_DST_MODE],
                src_oid=fields[_IDX_SRC_OID],
                dst_oid=fields[_IDX_DST_OID],
                status=fields[_IDX_STATUS],
                path=path_text,
            )
        )
    return tuple(entries)


def check_diff_entry(entry: DiffEntry) -> str | None:
    """Return a refusal reason for `entry`, or `None` when it satisfies ADR-0034 D5."""
    if entry.status not in ALLOWED_STATUSES:
        return "disallowed_status"
    if not is_log_path(entry.path):
        return "non_log_path"
    if entry.dst_mode != REQUIRED_MODE:
        return "disallowed_mode"
    return None


def check_log_blob(blob: bytes) -> str | None:
    """Return a refusal reason for a destination blob, or `None` when it satisfies ADR-0034 D5."""
    if len(blob) > MAX_BLOB_BYTES:
        return "blob_too_large"
    if _NUL_BYTE in blob:
        return "nul_byte"
    try:
        blob.decode("utf-8")
    except UnicodeDecodeError:
        return "invalid_utf8"
    return None


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run one read-only git command in `repo` and return raw bytes output."""
    argv = ["git", "-C", str(repo), *args]
    return subprocess.run(  # noqa: S603  # B-637: spec 0015 §4.7, read-only git diff-tree and cat-file for the log-only check
        argv,
        capture_output=True,
        check=False,
    )


def _read_blob_within_cap(repo: Path, oid: str) -> tuple[bytes | None, str | None]:
    """Read blob `oid` only when its size is at most `MAX_BLOB_BYTES`."""
    size_proc = _run_git(repo, "cat-file", "-s", oid)
    if size_proc.returncode != _GIT_SUCCESS_CODE:
        return None, "blob_unavailable"
    try:
        size = int(size_proc.stdout.decode("ascii").strip())
    except ValueError, UnicodeDecodeError:
        return None, "blob_unavailable"
    if size > MAX_BLOB_BYTES:
        return None, "blob_too_large"
    blob_proc = _run_git(repo, "cat-file", "blob", oid)
    if blob_proc.returncode != _GIT_SUCCESS_CODE:
        return None, "blob_unavailable"
    return blob_proc.stdout, None


def inspect_commit_scope(repo: Path, commit: str) -> ScopeViolation | None:
    """Inspect `commit` in `repo` against ADR-0034 D5, returning a `ScopeViolation` or `None`."""
    if not commit or commit.startswith(_OPTION_PREFIX):
        return ScopeViolation(commit=commit, path=None, reason="invalid_commit")
    parents_proc = _run_git(repo, "rev-list", "--parents", "-n", _SINGLE_COMMIT_LIMIT, commit)
    if parents_proc.returncode != _GIT_SUCCESS_CODE:
        return ScopeViolation(commit=commit, path=None, reason="commit_unreadable")
    parents = parse_commit_parents(parents_proc.stdout)
    if parents is None or len(parents) != _REQUIRED_PARENT_COUNT:
        return ScopeViolation(commit=commit, path=None, reason="parent_count")
    parent = parents[_FIRST_INDEX]
    diff_proc = _run_git(repo, "diff-tree", "-r", "-z", "--no-renames", "--raw", parent, commit)
    if diff_proc.returncode != _GIT_SUCCESS_CODE:
        return ScopeViolation(commit=commit, path=None, reason="diff_failed")
    entries = parse_diff_tree_raw(diff_proc.stdout)
    if entries is None:
        return ScopeViolation(commit=commit, path=None, reason="invalid_diff")
    if not entries:
        return ScopeViolation(commit=commit, path=None, reason="empty_commit")
    checked_oids: set[str] = set()
    for entry in entries:
        entry_reason = check_diff_entry(entry)
        if entry_reason is not None:
            return ScopeViolation(commit=commit, path=entry.path, reason=entry_reason)
        if entry.dst_oid not in checked_oids:
            blob, read_reason = _read_blob_within_cap(repo, entry.dst_oid)
            if read_reason is not None or blob is None:
                return ScopeViolation(commit=commit, path=entry.path, reason=read_reason or "blob_unavailable")
            blob_reason = check_log_blob(blob)
            if blob_reason is not None:
                return ScopeViolation(commit=commit, path=entry.path, reason=blob_reason)
            checked_oids.add(entry.dst_oid)
    return None


def is_log_only_commit(repo: Path, commit: str) -> bool:
    """Return whether `commit` in `repo` is a log-only commit under ADR-0034 D5."""
    return inspect_commit_scope(repo, commit) is None
