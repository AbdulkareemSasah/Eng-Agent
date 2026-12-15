"""Temporary Git repositories and worktrees for task-log tests."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

INTEGRATION_BRANCH = "build/v1"
LOG_BRANCH = "eng-tasklog"


def git(directory: Path, *args: str) -> str:
    """Run Git in a fixture directory and return stdout."""
    executable = shutil.which("git")
    assert executable is not None, "Git is required for task-log tests"
    result = subprocess.run(  # noqa: S603  # B-626: resolved executable, fixture arguments, no shell
        [executable, *args],
        cwd=directory,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, f"git {args!r} in {directory}: {result.stderr}"
    return result.stdout


def make_repository(root: Path, branch: str = INTEGRATION_BRANCH) -> Path:
    """Create a checkout whose tracked files distinguish sparse and full worktrees."""
    root.mkdir(parents=True)
    git(root, "init", "--initial-branch", branch)
    git(root, "config", "--local", "user.name", "Task Log Fixture")
    git(root, "config", "--local", "user.email", "tasklog-fixture@example.invalid")
    for relative_path, content in {
        ".gitignore": "/.eng/\n/runs/\n",
        ".gate/README.md": "Gate fixture\n",
        "tasklog/README.md": "Task log fixture\n",
        "src/example.txt": "Source fixture\n",
    }.items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "-m", "Seed worktree fixture")
    return root


def isolate_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop inherited GIT_* variables and fix the commit dates so fixture commits are reproducible."""
    for name in os.environ.copy():
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-01T00:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")


def commit_bytes(repo: Path, relative_path: str, data: bytes, message: str) -> str:
    """Write `data` to `relative_path` in `repo`, commit exactly that file and return the new commit SHA."""
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    git(repo, "add", relative_path)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def blob_oid(repo: Path, commit: str, relative_path: str) -> str:
    """Return the blob object name of `relative_path` in `commit`."""
    return git(repo, "rev-parse", f"{commit}:{relative_path}").strip()


def make_bare_remote(tmp_path: Path, name: str = "origin.git") -> Path:
    """Create a local bare repository usable as a task-log remote (plan 0015 T8b)."""
    bare = tmp_path / name
    git(tmp_path, "init", "--bare", str(bare))
    return bare


def make_push_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A valid log worktree whose `origin` is a local bare remote holding the integration branch (T8b)."""
    repo, worktree = make_commit_repo(tmp_path)
    return repo, worktree, tmp_path / "origin.git"


def make_commit_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A valid log worktree plus a `[tasklog]` harness.toml naming it (plan 0015 T8)."""
    repo, worktree = make_log_worktree(tmp_path, "valid")
    (repo / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n",
        encoding="utf-8",
    )
    return repo, worktree


def main_checkout_state(repo: Path) -> tuple[str, str, bytes, str]:
    """HEAD, branch, main index bytes and porcelain status of the owner's checkout (spec 0015 AC14)."""
    index = Path(git(repo, "rev-parse", "--git-path", "index").strip())
    if not index.is_absolute():
        index = repo / index
    return (
        git(repo, "rev-parse", "HEAD"),
        git(repo, "symbolic-ref", "HEAD"),
        index.read_bytes(),
        git(repo, "--no-optional-locks", "status", "--porcelain"),
    )


def remove_loose_object(repo: Path, oid: str) -> None:
    """Delete the loose object `oid` of a non-bare repository so Git can no longer read its content.

    Git creates loose objects read-only, so the read-only attribute is cleared first (Windows unlink).
    """
    path = repo / ".git" / "objects" / oid[:2] / oid[2:]
    path.chmod(stat.S_IWRITE | stat.S_IREAD)
    path.unlink()


def add_log_worktree(repo: Path, path: Path, *, sparse: bool = True) -> Path:
    """Create the local log branch and a linked checkout at the given path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", LOG_BRANCH, str(path))
    if sparse:
        git(path, "sparse-checkout", "set", "--no-cone", "/tasklog/", "/.gate/")
    return path


def make_log_worktree(tmp_path: Path, case: str) -> tuple[Path, Path]:
    """Build an owner checkout with a bare origin and the candidate for one validation case."""
    repo = make_repository(tmp_path / "repo")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    integration_ref = f"refs/heads/{INTEGRATION_BRANCH}"
    source = INTEGRATION_BRANCH
    if case == "unrelated_history":
        source = git(repo, "commit-tree", "HEAD^{tree}", "-m", "Unrelated integration history").strip()
    git(repo, "push", "origin", f"{source}:{integration_ref}")

    suggested = repo / ".eng" / "tasklog" / "worktree"
    match case:
        case "main_checkout":
            return repo, repo
        case "foreign_repository":
            foreign = make_repository(suggested, LOG_BRANCH)
            git(foreign, "sparse-checkout", "set", "--no-cone", "/tasklog/", "/.gate/")
            return repo, foreign
        case "plain_directory":
            suggested.mkdir(parents=True)
            return repo, suggested
        case "outside_repository":
            return repo, add_log_worktree(repo, tmp_path / "worktree")
        case "under_runs":
            return repo, add_log_worktree(repo, repo / "runs" / "worktree")

    worktree = add_log_worktree(repo, suggested, sparse=case != "full_checkout")
    match case:
        case "extra_sparse_path":
            git(worktree, "sparse-checkout", "add", "/src/")
        case "detached_head":
            git(worktree, "switch", "--detach")
        case "wrong_branch":
            git(worktree, "switch", "-c", "another-branch")
        case "has_upstream":
            git(worktree, "branch", "--set-upstream-to", f"origin/{INTEGRATION_BRANCH}")
        case "remote_advanced":
            git(worktree, "commit", "--allow-empty", "-m", "Local log commit")
            git(repo, "commit", "--allow-empty", "-m", "Advance integration branch")
            git(repo, "push", "origin", f"HEAD:{integration_ref}")
    return repo, worktree
