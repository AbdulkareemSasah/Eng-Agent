"""Unit tests for the log-only commit definition (plan 0015 T8h; spec 0015 AC34; ADR-0034 D5)."""

import os
from collections.abc import Callable
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType

import pytest
from helpers.tasklog_git import (
    INTEGRATION_BRANCH,
    blob_oid,
    commit_bytes,
    git,
    isolate_git_env,
    make_repository,
    remove_loose_object,
)

_TASK_DIR = "tasklog/tasks/2026/11/task_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_VALID_RECORDS = f"{_TASK_DIR}/records.jsonl"
_VALID_STORY = f"{_TASK_DIR}/STORY.md"
_VALID_TRIAGE = "tasklog/triage/need_01ARZ3NDEKTSV4RRFFQ69G5FAV_1.jsonl"


def _scope_module() -> ModuleType:
    """Import eng_harness.tasklog._scope dynamically so pytest collects tests before implementation exists."""
    module_name = "eng_harness.tasklog._scope"
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name:
            raise
        pytest.fail(f"Missing task-log scope module: {module_name}", pytrace=False)


def test_log_only_definition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The log-only test follows ADR-0034 D5 exactly (spec 0015 AC34, §4.7; ADR-0034 D5).

    Accepted:
      - A or M of a log path (records.jsonl, STORY.md, triage/*.jsonl), mode 100644, UTF-8, within 900 000 bytes.
    Refused:
      - Rename of src/code.py into tasklog/
      - Deletion under tasklog/
      - tasklog/POLICY.json, tasklog/README.md, tasklog/.gitattributes
      - Symlink, executable bit, gitlink (submodule)
      - File over 900 000 bytes
      - NUL byte, invalid UTF-8
      - Commit with two parents (merge commit)
    """
    scope = _scope_module()

    for name in os.environ.copy():
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-01T00:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")

    repo = make_repository(tmp_path / "repo")

    # 1. Accepted: addition of records.jsonl, STORY.md, triage/*.jsonl (mode 100644, valid UTF-8, <= 900 000 bytes)
    rec_file = repo / _VALID_RECORDS
    rec_file.parent.mkdir(parents=True, exist_ok=True)
    rec_file.write_text('{"seq":1,"kind":"task_opened"}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Add records.jsonl")
    c_records = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_records) is True

    story_file = repo / _VALID_STORY
    story_file.write_text("# Task Story\n", encoding="utf-8")
    git(repo, "add", _VALID_STORY)
    git(repo, "commit", "-m", "Add STORY.md")
    c_story = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_story) is True

    triage_file = repo / _VALID_TRIAGE
    triage_file.parent.mkdir(parents=True, exist_ok=True)
    triage_file.write_text('{"seq":1,"kind":"triaged"}\n', encoding="utf-8")
    git(repo, "add", _VALID_TRIAGE)
    git(repo, "commit", "-m", "Add triage line")
    c_triage = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_triage) is True

    # Accepted: modification (M) of a log path
    rec_file.write_text('{"seq":1,"kind":"task_opened"}\n{"seq":2,"kind":"task_closed"}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Modify records.jsonl")
    c_mod = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_mod) is True

    # 2. Refused: rename of src/code.py into tasklog/ (shows as D src/code.py + A tasklog/...)
    src_file = repo / "src" / "code.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text("print('hello')\n", encoding="utf-8")
    git(repo, "add", "src/code.py")
    git(repo, "commit", "-m", "Add src/code.py")
    git(repo, "mv", "src/code.py", _TASK_DIR + "/renamed.jsonl")
    git(repo, "commit", "-m", "Rename src/code.py into tasklog")
    c_rename = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_rename) is False

    # 3. Refused: deletion under tasklog/
    git(repo, "rm", _VALID_TRIAGE)
    git(repo, "commit", "-m", "Delete triage file")
    c_del = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_del) is False

    # 4. Refused non-log paths under tasklog/ (POLICY.json, README.md, .gitattributes, arbitrary other files)
    for bad_name in ("POLICY.json", "README.md", ".gitattributes", "notes.txt"):
        bad_path = repo / "tasklog" / bad_name
        bad_path.write_text("not allowed\n", encoding="utf-8")
        git(repo, "add", f"tasklog/{bad_name}")
        git(repo, "commit", "-m", f"Add tasklog/{bad_name}")
        c_bad_name = git(repo, "rev-parse", "HEAD").strip()
        assert scope.is_log_only_commit(repo, c_bad_name) is False

    # 5. Refused: executable bit (mode 100755)
    rec_exe = repo / _VALID_RECORDS
    rec_exe.write_text('{"seq":3,"kind":"narration"}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "update-index", "--chmod=+x", _VALID_RECORDS)
    git(repo, "commit", "-m", "Make records.jsonl executable")
    c_exe = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_exe) is False

    # 6. Refused: file over 900 000 bytes
    rec_big = repo / _VALID_RECORDS
    git(repo, "update-index", "--chmod=-x", _VALID_RECORDS)  # restore normal mode
    rec_big.write_bytes(b"x" * 900_001)
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Make records.jsonl exceed 900 000 bytes")
    c_big = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_big) is False

    # 7. Refused: NUL byte
    rec_nul = repo / _VALID_RECORDS
    rec_nul.write_bytes(b'{"seq":1}\x00{"seq":2}\n')
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Add NUL byte to records.jsonl")
    c_nul = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_nul) is False

    # 8. Refused: invalid UTF-8
    rec_inv = repo / _VALID_RECORDS
    rec_inv.write_bytes(b"\xff\xfe\x00\x12invalid_utf8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Invalid UTF-8 in records.jsonl")
    c_inv = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_inv) is False

    # 9. Refused: commit with two parents (merge commit)
    # Create branch1 with a valid log commit
    rec_valid = repo / _VALID_RECORDS
    rec_valid.write_text('{"seq":10}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Reset to valid records.jsonl")

    git(repo, "checkout", "-b", "branch1")
    rec_valid.write_text('{"seq":11}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Branch1 commit")

    git(repo, "checkout", "build/v1")
    triage_file.parent.mkdir(parents=True, exist_ok=True)
    triage_file.write_text('{"seq":10}\n', encoding="utf-8")
    git(repo, "add", _VALID_TRIAGE)
    git(repo, "commit", "-m", "Main branch commit")

    git(repo, "merge", "--no-ff", "branch1", "-m", "Merge branch1 into build/v1")
    c_merge = git(repo, "rev-parse", "HEAD").strip()
    assert scope.is_log_only_commit(repo, c_merge) is False


_OID_ZERO = "0" * 40
_OID_ONE = "1" * 40
_OID_TWO = "2" * 40


def _stub(stdout: bytes, returncode: int = 0) -> CompletedProcess[bytes]:
    """Build the result of a replaced Git call."""
    return CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=b"")


def _patch_git(
    monkeypatch: pytest.MonkeyPatch, scope: ModuleType, leading: tuple[str, ...], result: CompletedProcess[bytes]
) -> None:
    """Make `scope._run_git` return `result` when its Git arguments start with `leading`; others run real Git."""
    real_run_git: Callable[..., CompletedProcess[bytes]] = scope._run_git

    def fake_run_git(repo: Path, *args: str) -> CompletedProcess[bytes]:
        if args[: len(leading)] == leading:
            return result
        return real_run_git(repo, *args)

    monkeypatch.setattr(scope, "_run_git", fake_run_git)


def test_check_diff_entry_refusal_reasons() -> None:
    """Each ADR-0034 D5 refusal of one diff entry carries its exact reason; a satisfying entry has none."""
    scope = _scope_module()
    accepted = scope.DiffEntry(
        src_mode="000000",
        dst_mode="100644",
        src_oid=_OID_ZERO,
        dst_oid=_OID_ONE,
        status="A",
        path=_VALID_RECORDS,
    )
    assert scope.check_diff_entry(accepted) is None
    assert scope.check_diff_entry(replace(accepted, status="M")) is None
    assert scope.check_diff_entry(replace(accepted, status="D")) == "disallowed_status"
    assert scope.check_diff_entry(replace(accepted, status="R")) == "disallowed_status"
    assert scope.check_diff_entry(replace(accepted, status="D", path="src/code.py")) == "disallowed_status"
    assert scope.check_diff_entry(replace(accepted, path="src/code.py")) == "non_log_path"
    assert scope.check_diff_entry(replace(accepted, path="tasklog/POLICY.json")) == "non_log_path"
    assert scope.check_diff_entry(replace(accepted, dst_mode="100755")) == "disallowed_mode"
    assert scope.check_diff_entry(replace(accepted, dst_mode="120000")) == "disallowed_mode"


def test_check_log_blob_refusal_reasons_and_size_cap() -> None:
    """A blob is refused exactly for its size over the module cap, a NUL byte or invalid UTF-8 (ADR-0034 D5)."""
    scope = _scope_module()
    cap = scope.MAX_BLOB_BYTES
    assert scope.check_log_blob(b"") is None
    assert scope.check_log_blob(b"x" * cap) is None
    assert scope.check_log_blob(b"x" * (cap + 1)) == "blob_too_large"
    assert scope.check_log_blob(b'{"seq":1}\x00') == "nul_byte"
    assert scope.check_log_blob(b"\xff\xfe") == "invalid_utf8"


def test_parse_diff_tree_raw_keeps_fields_and_path_of_each_entry() -> None:
    """Each raw entry yields its own modes, object names, status and path, in order."""
    scope = _scope_module()
    raw = (
        f":100644 100644 {_OID_ONE} {_OID_TWO} M\x00{_VALID_TRIAGE}\x00"
        f":000000 100644 {_OID_ZERO} {_OID_TWO} A\x00{_VALID_RECORDS}\x00"
    ).encode("ascii")
    assert scope.parse_diff_tree_raw(raw) == (
        scope.DiffEntry(
            src_mode="100644",
            dst_mode="100644",
            src_oid=_OID_ONE,
            dst_oid=_OID_TWO,
            status="M",
            path=_VALID_TRIAGE,
        ),
        scope.DiffEntry(
            src_mode="000000",
            dst_mode="100644",
            src_oid=_OID_ZERO,
            dst_oid=_OID_TWO,
            status="A",
            path=_VALID_RECORDS,
        ),
    )
    assert scope.parse_diff_tree_raw(b"") == ()
    assert scope.parse_diff_tree_raw(raw[:-1]) is None


def test_parse_diff_tree_raw_rejects_header_without_exactly_five_fields() -> None:
    """A header with a doubled separator or a missing status field is invalid output, not an entry."""
    scope = _scope_module()
    doubled = f":100644  100644 {_OID_ONE} {_OID_TWO} M\x00{_VALID_RECORDS}\x00".encode("ascii")
    assert scope.parse_diff_tree_raw(doubled) is None
    missing_status = f":100644 100644 {_OID_ONE} {_OID_TWO}\x00{_VALID_RECORDS}\x00".encode("ascii")
    assert scope.parse_diff_tree_raw(missing_status) is None


def test_inspect_refuses_invalid_and_unreadable_commit_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty or option-like commit is `invalid_commit`; a name git cannot resolve is `commit_unreadable`."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    assert scope.inspect_commit_scope(repo, "") == scope.ScopeViolation(commit="", path=None, reason="invalid_commit")
    assert scope.inspect_commit_scope(repo, "--all") == scope.ScopeViolation(
        commit="--all", path=None, reason="invalid_commit"
    )
    assert scope.inspect_commit_scope(repo, "no-such-commit") == scope.ScopeViolation(
        commit="no-such-commit", path=None, reason="commit_unreadable"
    )


def test_inspect_refuses_root_and_merge_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit without exactly one parent is refused as `parent_count` (ADR-0034 D5)."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    root = git(repo, "rev-list", "--max-parents=0", "HEAD").strip()
    assert scope.inspect_commit_scope(repo, root) == scope.ScopeViolation(commit=root, path=None, reason="parent_count")
    git(repo, "checkout", "-q", "-b", "side")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Side commit")
    git(repo, "checkout", "-q", INTEGRATION_BRANCH)
    git(repo, "commit", "-q", "--allow-empty", "-m", "Main commit")
    git(repo, "merge", "-q", "--no-ff", "side", "-m", "Merge side")
    merge = git(repo, "rev-parse", "HEAD").strip()
    assert scope.inspect_commit_scope(repo, merge) == scope.ScopeViolation(
        commit=merge, path=None, reason="parent_count"
    )


def test_inspect_refuses_empty_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit with no changed entries is refused as `empty_commit`."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Empty commit")
    empty = git(repo, "rev-parse", "HEAD").strip()
    assert scope.inspect_commit_scope(repo, empty) == scope.ScopeViolation(
        commit=empty, path=None, reason="empty_commit"
    )


def test_inspect_names_the_path_of_a_refused_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The violation names the commit, the refused path and the refusal reason of the first failing entry."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    readme = commit_bytes(repo, "tasklog/README.md", b"Changed\n", "Change tasklog README")
    assert scope.inspect_commit_scope(repo, readme) == scope.ScopeViolation(
        commit=readme, path="tasklog/README.md", reason="non_log_path"
    )
    source = commit_bytes(repo, "src/example.txt", b"Changed\n", "Change source")
    assert scope.inspect_commit_scope(repo, source) == scope.ScopeViolation(
        commit=source, path="src/example.txt", reason="non_log_path"
    )


def test_inspect_blob_size_cap_boundary_through_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A log blob of exactly the cap is log-only; one byte more is refused as `blob_too_large` (ADR-0034 D5)."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    cap = scope.MAX_BLOB_BYTES
    at_cap = commit_bytes(repo, _VALID_RECORDS, b"x" * cap, "Records at the cap")
    assert scope.is_log_only_commit(repo, at_cap) is True
    over_cap = commit_bytes(repo, _VALID_RECORDS, b"x" * (cap + 1), "Records over the cap")
    assert scope.inspect_commit_scope(repo, over_cap) == scope.ScopeViolation(
        commit=over_cap, path=_VALID_RECORDS, reason="blob_too_large"
    )


def test_inspect_refuses_blob_git_cannot_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A log blob whose content git cannot read is refused as `blob_unavailable` with its path."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Records")
    remove_loose_object(repo, blob_oid(repo, commit, _VALID_RECORDS))
    assert scope.inspect_commit_scope(repo, commit) == scope.ScopeViolation(
        commit=commit, path=_VALID_RECORDS, reason="blob_unavailable"
    )


def test_inspect_refuses_nul_and_invalid_utf8_log_blobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A log blob with a NUL byte or invalid UTF-8 is refused with its reason, commit and path (ADR-0034 D5)."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    nul = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\x00\n', "Records with NUL")
    assert scope.inspect_commit_scope(repo, nul) == scope.ScopeViolation(
        commit=nul, path=_VALID_RECORDS, reason="nul_byte"
    )
    invalid = commit_bytes(repo, _VALID_RECORDS, b"\xff\xfe\n", "Records with invalid UTF-8")
    assert scope.inspect_commit_scope(repo, invalid) == scope.ScopeViolation(
        commit=invalid, path=_VALID_RECORDS, reason="invalid_utf8"
    )


def test_read_blob_within_cap_returns_content_or_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The blob reader returns content within the cap, `blob_too_large` above it, `blob_unavailable` if unreadable."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    cap = scope.MAX_BLOB_BYTES
    small_commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Small records")
    small = blob_oid(repo, small_commit, _VALID_RECORDS)
    assert scope._read_blob_within_cap(repo, small) == (b'{"seq":1}\n', None)
    at_cap_commit = commit_bytes(repo, _VALID_STORY, b"x" * cap, "Story at the cap")
    assert scope._read_blob_within_cap(repo, blob_oid(repo, at_cap_commit, _VALID_STORY)) == (b"x" * cap, None)
    over_commit = commit_bytes(repo, _VALID_TRIAGE, b"x" * (cap + 1), "Triage over the cap")
    assert scope._read_blob_within_cap(repo, blob_oid(repo, over_commit, _VALID_TRIAGE)) == (None, "blob_too_large")
    remove_loose_object(repo, small)
    assert scope._read_blob_within_cap(repo, small) == (None, "blob_unavailable")


def test_read_blob_within_cap_reports_unreadable_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A size answer that is not an integer is `blob_unavailable`, never a size."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Records")
    oid = blob_oid(repo, commit, _VALID_RECORDS)
    _patch_git(monkeypatch, scope, ("cat-file", "-s"), _stub(b"not-a-size"))
    assert scope._read_blob_within_cap(repo, oid) == (None, "blob_unavailable")


def test_read_blob_within_cap_reports_failed_content_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A content read that fails after a valid size is `blob_unavailable`."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Records")
    oid = blob_oid(repo, commit, _VALID_RECORDS)
    _patch_git(monkeypatch, scope, ("cat-file", "blob"), _stub(b"", returncode=1))
    assert scope._read_blob_within_cap(repo, oid) == (None, "blob_unavailable")


def test_inspect_reports_failed_diff_as_diff_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A diff that Git cannot produce is refused as `diff_failed` for the commit."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Records")
    _patch_git(monkeypatch, scope, ("diff-tree",), _stub(b"", returncode=128))
    assert scope.inspect_commit_scope(repo, commit) == scope.ScopeViolation(
        commit=commit, path=None, reason="diff_failed"
    )


def test_inspect_reports_garbled_diff_as_invalid_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Diff output that is not NUL-terminated raw entries is refused as `invalid_diff` for the commit."""
    scope = _scope_module()
    isolate_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    commit = commit_bytes(repo, _VALID_RECORDS, b'{"seq":1}\n', "Records")
    _patch_git(monkeypatch, scope, ("diff-tree",), _stub(b"garbled"))
    assert scope.inspect_commit_scope(repo, commit) == scope.ScopeViolation(
        commit=commit, path=None, reason="invalid_diff"
    )
