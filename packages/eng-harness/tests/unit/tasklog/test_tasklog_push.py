"""The log-only push helper and TLC011/TLW004 (plan 0015 T8b; spec 0015 AC26, AC24, 4.6, 4.7, 4.10).

Remotes are local bare repositories only. The push file lives in a temp folder outside any git working tree
and is passed through APPDATA / XDG_CONFIG_HOME, the mechanism the hook tests use (spec 0015 4.6).
"""

import datetime
import hashlib
import json
import os
import shutil
import stat
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from eng_contract.ids import FixedClock
from pydantic import TypeAdapter

from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._records import TaskRecord
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._store import append_record

_GIT_HELPERS = import_module("helpers.tasklog_git")
git = cast(Callable[..., str], _GIT_HELPERS.git)
isolate_git_env = cast(Callable[[pytest.MonkeyPatch], None], _GIT_HELPERS.isolate_git_env)
make_push_repo = cast(Callable[[Path], tuple[Path, Path, Path]], _GIT_HELPERS.make_push_repo)

_AT = "2026-11-14T10:00:00Z"
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_TASK_B = "task_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_ARABIC = "من فضلك نفذ المطلوب"
_BRANCH = "build/v1"
_CLOCK = FixedClock(1_700_000_000_000, 1_000)
_RECORDS = TypeAdapter(TaskRecord)


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically (spec 0015 4.5.1)."""
    return import_module("eng_harness.tasklog._cli")


def _check_module() -> ModuleType:
    """Import eng_harness.tasklog._check dynamically (spec 0015 4.10)."""
    return import_module("eng_harness.tasklog._check")


def _git_module() -> ModuleType:
    """Import eng_harness.tasklog._git dynamically (spec 0015 4.7)."""
    return import_module("eng_harness.tasklog._git")


def _hook_module() -> ModuleType:
    """Import eng_harness.tasklog._hook dynamically (spec 0015 4.7)."""
    return import_module("eng_harness.tasklog._hook")


def _sha(data: bytes) -> str:
    """The SHA-256 of `data` as lowercase hex."""
    return hashlib.sha256(data).hexdigest()


def _payload(task_id: str, kind: str, **fields: Any) -> dict[str, Any]:
    """One record payload with the common fields of spec 0015 4.3; the store assigns seq and prev_sha256."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": _AT,
        "kind": kind,
        "by": _AGENT,
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        **fields,
    }


def _opened(task_id: str) -> dict[str, Any]:
    """A task_opened payload (spec 0015 4.3)."""
    return _payload(
        task_id,
        "task_opened",
        title_en="Build the model from the drawings.",
        agent={"tool": "test-tool"},
        session={"place": "local"},
        repo_commit="a" * 40,
        integration_branch=_BRANCH,
        harness_version="0.1.0",
    )


def _owner(task_id: str, text: str) -> dict[str, Any]:
    """An owner_words request payload whose text_sha256 hashes the input bytes (spec 0015 4.3)."""
    return _payload(
        task_id,
        "owner_words",
        role="request",
        lang="ar",
        text=text,
        text_sha256=_sha(text.encode("utf-8")),
    )


def _task_folder(worktree: Path, task_id: str) -> Path:
    """The folder `tasklog/tasks/2026/11/<task_id>` of a checkout (spec 0015 4.2)."""
    return worktree / "tasklog" / "tasks" / "2026" / "11" / task_id


def _write_task(worktree: Path, locks: Path, task_id: str) -> Path:
    """Write an open task (opened plus the owner's request) with its STORY.md; returns its folder."""
    folder = _task_folder(worktree, task_id)
    records = folder / "records.jsonl"
    stored = [
        append_record(records, locks, _RECORDS.validate_python(p)) for p in (_opened(task_id), _owner(task_id, _ARABIC))
    ]
    (folder / "STORY.md").write_bytes(render_story(stored).encode("utf-8"))
    return folder


def _write_push_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    push: bool = True,
    branch: str = _BRANCH,
    remote: str,
) -> Path:
    """Write the user-level push file outside any git tree and point APPDATA at it (spec 0015 4.6, AC26)."""
    conf = tmp_path / "userconf"
    push_file = conf / "eng-harness" / "tasklog-push.toml"
    push_file.parent.mkdir(parents=True, exist_ok=True)
    push_file.write_text(
        f"push = {str(push).lower()}\nintegration_branch = '{branch}'\nremote = '{remote}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(conf))
    return push_file


def _python3_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the running interpreter first on PATH as `python3`, for the shipped hook's shebang (spec 0015 4.7).

    The hook starts through `#!/usr/bin/env python3` under Git's `sh`; whether that resolves on the owner's
    machine is the T14 local-testing item, so a test that really pushes supplies a working `python3`.
    """
    if os.name == "nt":
        # A copied venv launcher only finds its home beside a `pyvenv.cfg`, so the shim is a mini venv.
        shimbin = tmp_path / "shimvenv" / "Scripts"
        shimbin.mkdir(parents=True, exist_ok=True)
        target = shimbin / "python3.exe"
        if not target.exists():
            shutil.copy(sys.executable, target)
            shutil.copy(Path(sys.prefix) / "pyvenv.cfg", shimbin.parent / "pyvenv.cfg")
    else:
        shimbin = tmp_path / "shimbin"
        shimbin.mkdir(parents=True, exist_ok=True)
        target = shimbin / "python3"
        if not target.exists():
            try:
                target.symlink_to(sys.executable)
            except OSError:
                shutil.copy(sys.executable, target)
        target.chmod(target.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(shimbin) + os.pathsep + os.environ.get("PATH", ""))


def _install_hook(worktree: Path) -> None:
    """Install the shipped pre-push hook (spec 0015 4.7)."""
    _hook_module().install_hook(worktree)


def _log_commit(cli: ModuleType, repo: Path, worktree: Path, locks: Path, task_id: str = _TASK) -> str:
    """Write one open task in the log worktree and commit it through the `commit` command; returns HEAD."""
    _write_task(worktree, locks, task_id)
    assert cli.main(["commit", "--task", task_id], workspace=repo, clock=_CLOCK) == ExitCode.OK
    return git(worktree, "rev-parse", "HEAD").strip()


def _bare_tip(bare: Path) -> str:
    """The tip of the integration branch in the bare remote."""
    return git(bare, "rev-parse", f"refs/heads/{_BRANCH}").strip()


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path]:
    """A push repo, its bare remote, and the lock folder (plan 0015 T8b)."""
    isolate_git_env(monkeypatch)
    repo, worktree, bare = make_push_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    return repo, worktree, bare, locks


def test_push_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """`push = false` in the user-level push file refuses, pushing nothing and printing no command (AC26)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    _install_hook(worktree)
    _write_push_file(tmp_path, monkeypatch, push=False, remote=bare.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert "push = false" in captured.err
    assert "git push" not in captured.err + captured.out
    assert _bare_tip(bare) == tip_before


def test_push_requires_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing pre-push hook refuses the push and prints no push command to run instead (AC26, 4.7)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    _write_push_file(tmp_path, monkeypatch, remote=bare.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert "hook is not in place" in captured.err
    assert "git push" not in captured.err + captured.out
    assert _bare_tip(bare) == tip_before


def test_push_branch_mismatch_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A push-file branch differing from `[tasklog] integration_branch` refuses, pushing nothing (AC26)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    _install_hook(worktree)
    _write_push_file(tmp_path, monkeypatch, branch="main", remote=bare.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.REFUSED
    assert _bare_tip(bare) == tip_before


def test_push_remote_mismatch_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An `origin` URL differing from the push file's remote refuses, pushing nothing (AC26)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    _install_hook(worktree)
    other = tmp_path / "other.git"
    git(tmp_path, "init", "--bare", str(other))
    _write_push_file(tmp_path, monkeypatch, remote=other.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.REFUSED
    assert _bare_tip(bare) == tip_before


def test_push_exact_refspec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only `fetch origin <branch>` and `push origin HEAD:refs/heads/<branch>` run, never force (AC26, 4.7)."""
    cli = _cli_module()
    gitmod = _git_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    head = _log_commit(cli, repo, worktree, locks)
    _install_hook(worktree)
    _python3_shim(tmp_path, monkeypatch)
    _write_push_file(tmp_path, monkeypatch, remote=bare.as_posix())
    recorded: list[tuple[str, ...]] = []
    original = gitmod._run_git

    def recording(directory: Path, *args: str, identity: bool = False) -> Any:
        """Record one git argv, then run it as the real runner would."""
        recorded.append(tuple(args))
        return original(directory, *args, identity=identity)

    monkeypatch.setattr(gitmod, "_run_git", recording)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    fetches = [args for args in recorded if args[:1] == ("fetch",)]
    pushes = [args for args in recorded if args[:1] == ("push",)]
    assert fetches == [("fetch", "origin", _BRANCH)]
    assert pushes == [("push", "origin", f"HEAD:refs/heads/{_BRANCH}")]
    assert "--force" not in {arg for args in recorded for arg in args}
    assert "--no-verify" not in {arg for args in recorded for arg in args}
    assert _bare_tip(bare) == git(worktree, "rev-parse", "HEAD").strip()
    assert head in capsys.readouterr().out


def test_push_refuses_mixed_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unpushed non-log-only commit refuses the push, naming the commit and the path (AC26)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    src = worktree / "src" / "example.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("Code change\n", encoding="utf-8")
    git(worktree, "add", "--sparse", "--", "src/example.txt")
    git(worktree, "commit", "-m", "Code change")
    bad = git(worktree, "rev-parse", "HEAD").strip()
    # The sparse worktree check must not be the refusal: the `src` folder leaves the checkout again.
    shutil.rmtree(worktree / "src")
    _install_hook(worktree)
    _write_push_file(tmp_path, monkeypatch, remote=bare.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert bad in captured.err
    assert "src/example.txt" in captured.err
    assert _bare_tip(bare) == tip_before


def test_push_refuses_rename_into_tasklog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rename of a source file into `tasklog/` is not log-only and refuses the push (AC26, ADR D5)."""
    cli = _cli_module()
    repo, worktree, bare, _locks = _setup(tmp_path, monkeypatch)
    git(worktree, "sparse-checkout", "set", "--no-cone", "/tasklog/", "/.gate/", "/src/")
    destination = _task_folder(worktree, _TASK) / "records.jsonl"
    destination.parent.mkdir(parents=True, exist_ok=True)
    (worktree / "src" / "example.txt").rename(destination)
    git(worktree, "add", "-A", "--", "src/example.txt", destination.relative_to(worktree).as_posix())
    git(worktree, "commit", "-m", "Rename source into the log")
    rename_commit = git(worktree, "rev-parse", "HEAD").strip()
    git(worktree, "sparse-checkout", "set", "--no-cone", "/tasklog/", "/.gate/")
    src_dir = worktree / "src"
    if src_dir.is_dir() and not any(src_dir.iterdir()):
        src_dir.rmdir()
    _install_hook(worktree)
    _write_push_file(tmp_path, monkeypatch, remote=bare.as_posix())
    tip_before = _bare_tip(bare)

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.REFUSED
    assert _bare_tip(bare) == tip_before
    assert rename_commit


def test_push_rebase_retry_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the remote advances, the next push fetch, rebase and push succeeds on the retry (AC26, 4.7)."""
    cli = _cli_module()
    repo, worktree, bare, locks = _setup(tmp_path, monkeypatch)
    local_head = _log_commit(cli, repo, worktree, locks)
    _write_task(repo, locks, _TASK_B)
    git(repo, "add", "--", f"tasklog/tasks/2026/11/{_TASK_B}")
    git(repo, "commit", "-m", "Advance the integration branch")
    advanced = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "push", "origin", f"HEAD:refs/heads/{_BRANCH}")
    _install_hook(worktree)
    _python3_shim(tmp_path, monkeypatch)
    _write_push_file(tmp_path, monkeypatch, remote=bare.as_posix())

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    tip = _bare_tip(bare)
    assert tip == git(worktree, "rev-parse", "HEAD").strip()
    assert tip != local_head
    assert git(bare, "rev-parse", f"{tip}^").strip() == advanced
    assert git(worktree, "log", "-1", "--format=%an", tip).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%cn", tip).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ce", tip).strip() == "tasklog@localhost"


def test_push_offline_keeps_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline (the remote path is missing) the commits stay local with exit 3, and `status` lists them (AC26)."""
    cli = _cli_module()
    repo, worktree, _bare, locks = _setup(tmp_path, monkeypatch)
    head = _log_commit(cli, repo, worktree, locks)
    missing = tmp_path / "missing-origin.git"
    git(worktree, "remote", "set-url", "origin", str(missing))
    _install_hook(worktree)
    _write_push_file(tmp_path, monkeypatch, remote=missing.as_posix())

    code = cli.main(["push"], workspace=repo, clock=_CLOCK)

    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert "offline" in captured.err
    assert head in captured.err
    assert git(worktree, "rev-parse", "HEAD").strip() == head
    assert cli.main(["status", "--json"], workspace=repo, clock=_CLOCK) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["unpushed"] == [head]


def test_check_tlc011(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TLC011 passes the `commit` form and fails a hand commit's identity and subject, and a mixed commit (AC24)."""
    cli = _cli_module()
    check = _check_module()
    repo, worktree, _bare, locks = _setup(tmp_path, monkeypatch)
    _log_commit(cli, repo, worktree, locks)
    now = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)
    assert "TLC011" not in {f.code for f in check.check_unpushed(worktree, _BRANCH, now=now)}
    assert cli.main(["check", "--unpushed"], workspace=repo, clock=_CLOCK) == ExitCode.OK

    folder_b = _write_task(worktree, locks, _TASK_B)
    git(worktree, "add", "--", folder_b.relative_to(worktree).as_posix())
    git(worktree, "commit", "-m", "Hand log commit")
    hand = git(worktree, "rev-parse", "HEAD").strip()
    findings = check.check_unpushed(worktree, _BRANCH, now=now)
    assert "TLC011" in {f.code for f in findings}
    assert any(hand in f.detail for f in findings if f.code == "TLC011")
    assert cli.main(["check", "--unpushed"], workspace=repo, clock=_CLOCK) == ExitCode.REFUSED

    src = worktree / "src" / "example.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("Code change\n", encoding="utf-8")
    git(worktree, "add", "--sparse", "--", "src/example.txt")
    git(worktree, "commit", "-m", "Code change")
    findings = check.check_unpushed(worktree, _BRANCH, now=now)
    assert any("src/example.txt" in f.detail for f in findings if f.code == "TLC011")


def test_check_tlw004(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TLW004 warns on a log-only commit unpushed for more than seven days, and not before (AC24, 4.10)."""
    cli = _cli_module()
    check = _check_module()
    gitmod = _git_module()
    repo, worktree, _bare, locks = _setup(tmp_path, monkeypatch)
    head = _log_commit(cli, repo, worktree, locks)
    meta = gitmod.commit_meta(worktree, head)
    assert meta is not None
    committed_at = datetime.datetime.fromtimestamp(meta[5], tz=datetime.UTC)

    fresh = check.check_unpushed(worktree, _BRANCH, now=committed_at + datetime.timedelta(days=1))
    aged = check.check_unpushed(worktree, _BRANCH, now=committed_at + datetime.timedelta(days=8))

    assert "TLW004" not in {f.code for f in fresh}
    assert "TLW004" in {f.code for f in aged}
    assert any(head in f.detail for f in aged if f.code == "TLW004")
    assert "TLC011" not in {f.code for f in aged}
