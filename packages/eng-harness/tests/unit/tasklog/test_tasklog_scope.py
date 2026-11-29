"""Unit tests for the log-only commit definition (plan 0015 T8h; spec 0015 AC34; ADR-0034 D5)."""

import os
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest
from helpers.tasklog_git import git, make_repository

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
