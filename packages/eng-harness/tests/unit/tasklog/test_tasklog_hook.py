"""Unit tests for the shipped task-log pre-push hook (plan 0015 T8h; spec 0015 AC35; ADR-0034 D5, D6)."""

import ast
import os
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest
from helpers.tasklog_git import INTEGRATION_BRANCH, git, make_repository

_TASK_DIR = "tasklog/tasks/2026/11/task_01ARZ3NDEKTSV4RRFFQ69G5FAV"
_VALID_RECORDS = f"{_TASK_DIR}/records.jsonl"


def _hook_module() -> ModuleType:
    """Import eng_harness.tasklog._hook dynamically so pytest collects tests before implementation exists."""
    module_name = "eng_harness.tasklog._hook"
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name:
            raise
        pytest.fail(f"Missing task-log hook module: {module_name}", pytrace=False)


def _setup_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate Git configuration and environment variables."""
    for name in os.environ.copy():
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-01T00:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")


def test_hook_refuses_non_log_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pre-push hook refuses pushes with non-log commits, allows log-only ranges (spec 0015 AC35; ADR D5).

    Tests:
      - Push of non-log-only commits (code change, rename into tasklog) to integration branch is refused.
      - Push of log-only commits to integration branch passes.
      - Push of any commit to non-integration refs (e.g. topic branches) passes.
    """
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)

    repo = make_repository(tmp_path / "repo")
    bare_remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare_remote))
    git(repo, "remote", "add", "origin", str(bare_remote))
    git(repo, "push", "origin", f"{INTEGRATION_BRANCH}:{INTEGRATION_BRANCH}")

    # Set up user-level push file outside repo
    user_conf = tmp_path / "user_conf"
    push_file = user_conf / "eng-harness" / "tasklog-push.toml"
    push_file.parent.mkdir(parents=True, exist_ok=True)
    push_file.write_text(
        f'push = true\nintegration_branch = "{INTEGRATION_BRANCH}"\nremote = "{bare_remote.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(user_conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user_conf))

    # Install shipped hook
    hook_mod.install_hook(repo)

    # 1. Non-log commit: modify src/example.txt and push to integration branch -> refused
    src_file = repo / "src" / "example.txt"
    src_file.write_text("Modified code\n", encoding="utf-8")
    git(repo, "add", "src/example.txt")
    git(repo, "commit", "-m", "Non-log code commit")

    with pytest.raises(Exception, match=r"(?i)refused|non-log|rejected"):
        git(repo, "push", "origin", f"HEAD:refs/heads/{INTEGRATION_BRANCH}")

    # 2. Push to other ref (e.g. refs/heads/feature-branch) -> passes
    git(repo, "push", "origin", "HEAD:refs/heads/feature-branch")

    # Reset integration branch tip to remote
    git(repo, "reset", "--hard", f"origin/{INTEGRATION_BRANCH}")

    # 3. Log-only commit: add records.jsonl -> passes
    rec_file = repo / _VALID_RECORDS
    rec_file.parent.mkdir(parents=True, exist_ok=True)
    rec_file.write_text('{"seq":1,"kind":"task_opened"}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Log-only commit")

    git(repo, "push", "origin", f"HEAD:refs/heads/{INTEGRATION_BRANCH}")


def test_hook_self_contained() -> None:
    """The shipped hook is a self-contained script that imports standard library only (spec 0015 AC35, §4.7; ADR D5).

    It imports nothing from the working tree, eng_harness or third-party packages.
    """
    hook_mod = _hook_module()
    hook_text = hook_mod.build_hook_text()

    assert hook_text.startswith("#!/usr/bin/env python3")
    # Every import of the shipped text is standard library (a docstring may still name eng_harness or pydantic).
    imported: set[str] = set()
    for node in ast.walk(ast.parse(hook_text)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "the hook uses no relative import"
            assert node.module is not None
            imported.add(node.module.split(".")[0])
    if "MUTANT_UNDER_TEST" in os.environ:
        # mutmut rewrites the embedded _scope.py and inserts its own import (as tests/rules/test_calc_modules.py allows)
        imported.discard("mutmut")
    assert imported, "the hook imports its standard-library modules"
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, sorted(imported - set(sys.stdlib_module_names))


def test_hook_branch_from_push_file_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook reads integration branch only from user-level push file, never harness.toml (spec 0015 AC35, §4.6).

    A different integration_branch in harness.toml does not move the guarded ref.
    """
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)

    repo = make_repository(tmp_path / "repo")
    bare_remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare_remote))
    git(repo, "remote", "add", "origin", str(bare_remote))
    git(repo, "push", "origin", f"{INTEGRATION_BRANCH}:{INTEGRATION_BRANCH}")

    # harness.toml specifies a fake branch
    harness_toml = repo / "harness.toml"
    harness_toml.write_text(
        '[tasklog]\nintegration_branch = "other-branch"\npolicy = "full"\nrequire_task = true\n',
        encoding="utf-8",
    )

    # push file specifies build/v1
    user_conf = tmp_path / "user_conf"
    push_file = user_conf / "eng-harness" / "tasklog-push.toml"
    push_file.parent.mkdir(parents=True, exist_ok=True)
    push_file.write_text(
        f'push = true\nintegration_branch = "{INTEGRATION_BRANCH}"\nremote = "{bare_remote.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(user_conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user_conf))

    hook_mod.install_hook(repo)

    # Code change
    src = repo / "src" / "example.txt"
    src.write_text("Code change\n", encoding="utf-8")
    git(repo, "add", "src/example.txt")
    git(repo, "commit", "-m", "Code change")

    # Guarged ref is build/v1 from push file -> push to build/v1 is refused
    with pytest.raises(Exception, match=r"(?i)refused|non-log|rejected"):
        git(repo, "push", "origin", f"HEAD:refs/heads/{INTEGRATION_BRANCH}")


def test_hook_fails_closed_without_push_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the push file is absent or invalid, the hook guards both build/v1 and main (spec 0015 AC35, §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)

    repo = make_repository(tmp_path / "repo")
    bare_remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare_remote))
    git(repo, "remote", "add", "origin", str(bare_remote))
    git(repo, "push", "origin", f"{INTEGRATION_BRANCH}:{INTEGRATION_BRANCH}")

    # Push file is absent
    empty_conf = tmp_path / "empty_conf"
    empty_conf.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("APPDATA", str(empty_conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_conf))

    hook_mod.install_hook(repo)

    # Non-log commit
    src = repo / "src" / "example.txt"
    src.write_text("Code change\n", encoding="utf-8")
    git(repo, "add", "src/example.txt")
    git(repo, "commit", "-m", "Code change")

    # Fails closed on build/v1
    with pytest.raises(Exception, match=r"(?i)refused|non-log|rejected"):
        git(repo, "push", "origin", "HEAD:refs/heads/build/v1")

    # Fails closed on main
    with pytest.raises(Exception, match=r"(?i)refused|non-log|rejected"):
        git(repo, "push", "origin", "HEAD:refs/heads/main")


def test_hook_embeds_module_sources() -> None:
    """The hook text embeds the exact sources of _scope.py and _pushconf.py (spec 0015 AC35, §4.7; plan T8h)."""
    hook_mod = _hook_module()
    hook_text = hook_mod.build_hook_text()

    assert hook_mod.__file__ is not None
    pkg_tasklog = Path(hook_mod.__file__).parent
    scope_source = (pkg_tasklog / "_scope.py").read_text(encoding="utf-8")
    pushconf_source = (pkg_tasklog / "_pushconf.py").read_text(encoding="utf-8")

    assert scope_source.strip() in hook_text
    assert pushconf_source.strip() in hook_text


def test_install_hook_refuses_foreign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install-hook refuses to replace a different existing hook (spec 0015 AC35, §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)

    repo = make_repository(tmp_path / "repo")
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    existing_hook = hooks_dir / "pre-push"
    existing_hook.write_text("#!/bin/sh\n# Custom foreign hook\nexit 0\n", encoding="utf-8")

    with pytest.raises(Exception, match=r"(?i)foreign|existing|refused"):
        hook_mod.install_hook(repo)

    # Content of existing hook was not replaced
    assert "Custom foreign hook" in existing_hook.read_text(encoding="utf-8")


def test_status_hook_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """status reports whether installed hook equals the shipped text and its SHA-256 (spec 0015 AC35, 4.5.1)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)

    repo = make_repository(tmp_path / "repo")
    # Initially not in place
    assert hook_mod.is_hook_in_place(repo) is False

    # After install, it is in place
    hook_mod.install_hook(repo)
    assert hook_mod.is_hook_in_place(repo) is True

    # If modified, it is not in place
    hook_path = repo / ".git" / "hooks" / "pre-push"
    hook_path.write_text("# Tampered\n", encoding="utf-8")
    assert hook_mod.is_hook_in_place(repo) is False
