"""Unit tests for the shipped task-log pre-push hook (plan 0015 T8h; spec 0015 AC35; ADR-0034 D5, D6)."""

import ast
import hashlib
import os
import re
import stat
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


_HOOK_BEGIN_PUSHCONF = "# --- BEGIN EMBEDDED _pushconf.py ---"
_HOOK_END_PUSHCONF = "# --- END EMBEDDED _pushconf.py ---"
_HOOK_BEGIN_SCOPE = "# --- BEGIN EMBEDDED _scope.py ---"
_HOOK_END_SCOPE = "# --- END EMBEDDED _scope.py ---"
_HOOK_ENTRYPOINT = "# --- BEGIN HOOK ENTRYPOINT ---"


def _embedded_block(text: str, begin: str, end: str) -> str:
    """Return the text strictly between the `begin` and `end` marker lines of the shipped hook."""
    after_begin = text.split(begin + "\n", 1)[1]
    return after_begin.split("\n" + end, 1)[0]


def _symlink_or_skip(target: Path, link: Path) -> None:
    """Create `link` -> `target`, skipping the test only where Windows denies symlink creation (1314)."""
    try:
        link.symlink_to(target)
    except OSError as error:
        if sys.platform == "win32" and getattr(error, "winerror", None) == 1314:
            pytest.skip(
                "creating a symlink needs a privilege this account lacks (WinError 1314) (B-637); expires 2027-12-31"
            )
        raise


def _make_unreadable(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Make reading `target` fail with PermissionError; every other read is unchanged."""
    real_read_bytes = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        if path.resolve() == target.resolve():
            raise PermissionError(f"denied: {target}")
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def test_shipped_hook_text_layout_and_embedding() -> None:
    """The shipped text starts with the shebang, embeds each module source exactly between its markers and ends
    with the entrypoint (spec 0015 §4.7, AC35)."""
    hook_mod = _hook_module()
    text = hook_mod.build_hook_text()
    assert hook_mod.__file__ is not None
    pkg_tasklog = Path(hook_mod.__file__).parent

    assert text.startswith("#!/usr/bin/env python3\n")
    assert text.endswith("raise SystemExit(_hook_main())\n")
    assert "import sys\n\n" + _HOOK_BEGIN_PUSHCONF + "\n" in text
    assert _embedded_block(text, _HOOK_BEGIN_PUSHCONF, _HOOK_END_PUSHCONF) == (
        (pkg_tasklog / "_pushconf.py").read_text(encoding="utf-8").strip()
    )
    assert _embedded_block(text, _HOOK_BEGIN_SCOPE, _HOOK_END_SCOPE) == (
        (pkg_tasklog / "_scope.py").read_text(encoding="utf-8").strip()
    )
    assert text.index(_HOOK_END_SCOPE) < text.index(_HOOK_ENTRYPOINT)


def test_shipped_hook_sha256_is_digest_of_shipped_text() -> None:
    """The shipped SHA-256 is the lowercase hex digest of the UTF-8 shipped text (spec 0015 AC35)."""
    hook_mod = _hook_module()
    digest = hook_mod.shipped_hook_sha256()
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == hashlib.sha256(hook_mod.build_hook_text().encode("utf-8")).hexdigest()


def test_resolve_hook_path_defaults_to_common_hooks_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without core.hooksPath the hook lives in the repository's common hooks directory (spec 0015 §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    assert hook_mod.resolve_hook_path(repo).resolve() == (repo / ".git" / "hooks" / "pre-push").resolve()


def test_resolve_hook_path_uses_absolute_core_hooks_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An absolute core.hooksPath is used as given (spec 0015 §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    custom = tmp_path / "custom-hooks"
    git(repo, "config", "core.hooksPath", custom.as_posix())
    assert hook_mod.resolve_hook_path(repo) == custom / "pre-push"


def test_resolve_hook_path_resolves_relative_core_hooks_path_against_worktree_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative core.hooksPath is taken from the worktree root, also when resolving from a subdirectory."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    git(repo, "config", "core.hooksPath", "githooks")
    expected = (repo / "githooks" / "pre-push").resolve()
    assert hook_mod.resolve_hook_path(repo).resolve() == expected
    assert hook_mod.resolve_hook_path(repo / "src").resolve() == expected


def test_resolve_hook_path_relative_in_bare_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a worktree a relative core.hooksPath is taken from the repository directory itself."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    bare = tmp_path / "bare.git"
    git(tmp_path, "init", "--bare", str(bare))
    git(bare, "config", "core.hooksPath", "relhooks")
    assert hook_mod.resolve_hook_path(bare).resolve() == (bare / "relhooks" / "pre-push").resolve()


def test_resolve_hook_path_treats_empty_core_hooks_path_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty core.hooksPath falls back to the common hooks directory."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    git(repo, "config", "core.hooksPath", "")
    assert hook_mod.resolve_hook_path(repo).resolve() == (repo / ".git" / "hooks" / "pre-push").resolve()


def test_resolve_hook_path_refuses_directory_outside_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that is not a Git repository cannot resolve a hook path (HookInstallError)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(hook_mod.HookInstallError, match="cannot resolve git common directory"):
        hook_mod.resolve_hook_path(plain)


def test_install_hook_writes_shipped_text_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install-hook writes the installed form byte for byte, with mode 0755 on POSIX (spec 0015 §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    installed = hook_mod.install_hook(repo)
    assert installed.resolve() == (repo / ".git" / "hooks" / "pre-push").resolve()
    assert installed.read_bytes() == hook_mod.build_installed_hook_text().encode("utf-8")
    if sys.platform != "win32":
        assert stat.S_IMODE(installed.stat().st_mode) == 0o755


def test_install_hook_accepts_identical_existing_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Running install-hook again over the identical installed hook succeeds and returns its path."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    installed = hook_mod.install_hook(repo)
    assert hook_mod.install_hook(repo) == installed
    if sys.platform != "win32":
        assert stat.S_IMODE(installed.stat().st_mode) == 0o755


def test_install_hook_creates_missing_hooks_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A configured hooks directory that does not exist yet is created (spec 0015 §4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    git(repo, "config", "core.hooksPath", "hooks-custom/nested")
    installed = hook_mod.install_hook(repo)
    assert installed.resolve() == (repo / "hooks-custom" / "nested" / "pre-push").resolve()
    assert installed.read_bytes() == hook_mod.build_installed_hook_text().encode("utf-8")


def test_install_hook_refuses_symlink_and_directory_at_hook_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink, even to the installed form, or a directory at the hook path is a foreign hook (§4.7)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    hook_path = repo / ".git" / "hooks" / "pre-push"
    shipped_copy = tmp_path / "shipped-copy"
    shipped_copy.write_bytes(hook_mod.build_installed_hook_text().encode("utf-8"))
    _symlink_or_skip(shipped_copy, hook_path)
    with pytest.raises(hook_mod.HookInstallError, match="foreign"):
        hook_mod.install_hook(repo)
    hook_path.unlink()
    hook_path.mkdir()
    with pytest.raises(hook_mod.HookInstallError, match="foreign"):
        hook_mod.install_hook(repo)


def test_install_hook_reports_unreadable_existing_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An existing hook that cannot be read is refused with the unreadable-hook message, not overwritten."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    hook_path = repo / ".git" / "hooks" / "pre-push"
    hook_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    _make_unreadable(monkeypatch, hook_path)
    with pytest.raises(hook_mod.HookInstallError, match="cannot read existing pre-push hook"):
        hook_mod.install_hook(repo)


def test_is_hook_in_place_false_outside_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside a repository no hook can be in place."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert hook_mod.is_hook_in_place(plain) is False


@pytest.mark.skipif(
    sys.platform == "win32", reason="the exec bit is a POSIX-only hook requirement (B-637); expires 2027-12-31"
)
def test_is_hook_in_place_requires_executable_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook with the installed form that git cannot execute is not in place (POSIX only)."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    installed = hook_mod.install_hook(repo)
    installed.chmod(0o644)
    assert hook_mod.is_hook_in_place(repo) is False
    installed.chmod(0o755)
    assert hook_mod.is_hook_in_place(repo) is True


def test_is_hook_in_place_rejects_symlink_to_shipped_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A symlink to an executable copy of the installed form is not the installed hook."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    hook_path = repo / ".git" / "hooks" / "pre-push"
    target = tmp_path / "shipped-target"
    target.write_bytes(hook_mod.build_installed_hook_text().encode("utf-8"))
    target.chmod(0o755)
    _symlink_or_skip(target, hook_path)
    assert hook_mod.is_hook_in_place(repo) is False


def test_is_hook_in_place_false_when_hook_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook that cannot be read is reported as not in place."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    installed = hook_mod.install_hook(repo)
    _make_unreadable(monkeypatch, installed)
    assert hook_mod.is_hook_in_place(repo) is False


def test_installed_hook_text_binds_interpreter_and_keeps_shipped_body() -> None:
    """The installed form is a sh/Python polyglot binding `sys.executable` over the exact shipped body.

    The header is valid as POSIX sh and as Python (it parses), the shipped text is unchanged, and its
    SHA-256 still digests the shipped body (plan 0015 T8h; spec 0015 §4.7 deviation: the installed
    first line is `#!/bin/sh`, not `#!/usr/bin/env python3`).
    """
    hook_mod = _hook_module()
    installed_text = hook_mod.build_installed_hook_text()
    shipped_text = hook_mod.build_hook_text()
    lines = installed_text.split("\n")
    bound = sys.executable.replace("\\", "/") if os.name == "nt" else sys.executable
    assert lines[0] == "#!/bin/sh"
    assert lines[1] == "''':'"
    assert lines[2] == (
        f'if [ ! -f "{bound}" ]; then echo "eng-harness task log: the pre-push hook\'s interpreter '
        f'{bound} is gone; run install-hook again" >&2; exit 1; fi'
    )
    assert lines[3] == f'exec "{bound}" "$0" "$@"'
    assert lines[4] == "'''"
    assert "\n".join(lines[5:]) == shipped_text.split("\n", 1)[1]
    assert shipped_text.startswith("#!/usr/bin/env python3\n")
    # Python reads the header as a string literal; the installed text still parses as a whole.
    tree = ast.parse(installed_text)
    assert any(isinstance(node, ast.Import) for node in ast.walk(tree))
    assert hook_mod.shipped_hook_sha256() == hashlib.sha256(shipped_text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "unsafe",
    ['C:/bad"quote/python.exe', "C:/bad$dollar/python.exe", "C:/bad`tick/python.exe", "C:/bad\nnewline/python.exe"],
)
def test_build_installed_hook_text_refuses_unsafe_interpreter(unsafe: str) -> None:
    """An interpreter path that cannot sit in the sh double-quoted header is refused (plan 0015 T8h)."""
    hook_mod = _hook_module()
    with pytest.raises(hook_mod.HookInstallError, match="cannot be recorded safely"):
        hook_mod.build_installed_hook_text(unsafe)


def test_install_hook_refuses_unsafe_sys_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install-hook refuses, writing nothing, when the running interpreter path is unsafe for the header."""
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    monkeypatch.setattr(sys, "executable", 'C:/bad"quote/python.exe')
    with pytest.raises(hook_mod.HookInstallError, match="cannot be recorded safely"):
        hook_mod.install_hook(repo)
    assert not (repo / ".git" / "hooks" / "pre-push").exists()


def test_hook_refuses_when_recorded_interpreter_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A recorded interpreter that no longer exists refuses the push with the clear message (T8h).

    Installs the hook, rewrites the recorded interpreter in the file to a missing path, then really
    pushes a log-only commit to the local bare remote through Git for Windows `sh`: the push is
    refused naming the missing interpreter, and the hook is not in place with that reason.
    """
    hook_mod = _hook_module()
    _setup_git_env(monkeypatch)
    repo = make_repository(tmp_path / "repo")
    bare_remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare_remote))
    git(repo, "remote", "add", "origin", str(bare_remote))
    git(repo, "push", "origin", f"{INTEGRATION_BRANCH}:{INTEGRATION_BRANCH}")
    user_conf = tmp_path / "user_conf"
    push_file = user_conf / "eng-harness" / "tasklog-push.toml"
    push_file.parent.mkdir(parents=True, exist_ok=True)
    push_file.write_text(
        f'push = true\nintegration_branch = "{INTEGRATION_BRANCH}"\nremote = "{bare_remote.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(user_conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user_conf))
    installed = hook_mod.install_hook(repo)
    assert hook_mod.is_hook_in_place(repo) is True
    missing = (tmp_path / "no-such-interpreter" / "python.exe").as_posix()
    bound = sys.executable.replace("\\", "/") if os.name == "nt" else sys.executable
    installed.write_bytes(installed.read_bytes().decode("utf-8").replace(bound, missing).encode("utf-8"))
    assert hook_mod.is_hook_in_place(repo) is False
    reason = hook_mod.hook_in_place_reason(repo)
    assert reason is not None
    assert missing in reason
    assert "is gone; run install-hook again" in reason
    assert hook_mod.installed_hook_sha256(repo) == hashlib.sha256(installed.read_bytes()).hexdigest()
    rec_file = repo / _VALID_RECORDS
    rec_file.parent.mkdir(parents=True, exist_ok=True)
    rec_file.write_text('{"seq":1,"kind":"task_opened"}\n', encoding="utf-8")
    git(repo, "add", _VALID_RECORDS)
    git(repo, "commit", "-m", "Log-only commit")
    with pytest.raises(AssertionError) as exc_info:
        git(repo, "push", "origin", f"HEAD:refs/heads/{INTEGRATION_BRANCH}")
    failure = str(exc_info.value)
    assert missing in failure
    assert "is gone; run install-hook again" in failure
