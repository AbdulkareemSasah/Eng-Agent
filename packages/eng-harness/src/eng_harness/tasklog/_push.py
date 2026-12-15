"""The log-only push helper, the ADR-0034 D6 exception (spec 0015 4.6, 4.7, AC26).

Purpose: `push_log_commits` refuses unless the user-level push file says `push = true`, its branch equals the
configured integration branch, its remote URL equals the log worktree's `origin` URL, and the shipped pre-push
hook is in place; it then fetches only `origin <integration_branch>`, refuses a range holding a non-log-only
commit, rebases the unpushed log-only commits onto the fetched branch with the log identity as committer,
proves the rebased range with TLC011 (`_check.check_unpushed` without its age warning), and pushes only
`HEAD:refs/heads/<integration_branch>`, never `--force` or `--no-verify`. After a rejection it repeats the
fetch, rebase and push once; offline or after a second rejection the commits stay local. Every git call goes
through `_git.py`; this module prints no command it would run, with or without a credential (AC26).
Errors: `PushRefusedError` carries a machine-readable `kind` and names any commits left local, never a URL.
Limit: never run in a cloud session (ADR-0034 D6); the caller validates the log worktree first.
"""

import datetime
from dataclasses import dataclass
from pathlib import Path

from eng_harness.tasklog import _check
from eng_harness.tasklog._git import (
    CommitError,
    fetch_branch,
    push_head,
    rebase_abort,
    rebase_onto,
    remote_url,
    unpushed_commits,
)
from eng_harness.tasklog._hook import hook_in_place_reason
from eng_harness.tasklog._pushconf import PushConfig
from eng_harness.tasklog._scope import inspect_commit_scope

__all__ = ["PushRefusedError", "PushResult", "push_log_commits"]

_MAX_ATTEMPTS = 2
"""Push attempts: the first try and the one repeat after a rejection (spec 0015 4.7)."""
_REMOTE_NAME = "origin"
"""The only remote `push` uses (spec 0015 4.6, 4.7)."""


class PushRefusedError(Exception):
    """A refused push: `.kind` names the rule, `.commits` the commits left local, never a URL (spec 0015 6)."""

    def __init__(self, kind: str, detail: str, commits: tuple[str, ...] = ()) -> None:
        """Build the refusal from its `kind`, a short `detail` and the commits left local."""
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.commits = commits


@dataclass(frozen=True)
class PushResult:
    """A completed push: the commits pushed, the branch, the attempts used and whether a rebase ran."""

    commits: tuple[str, ...]
    branch: str
    attempts: int
    rebased: bool


def _normalised_url(url: str) -> str:
    """A remote URL with separator style and a trailing slash removed, for comparison only (spec 0015 4.6)."""
    return url.strip().replace("\\", "/").rstrip("/")


def _local_commits(worktree: Path, branch: str) -> tuple[str, ...]:
    """The unpushed commits known locally, or empty when the remote-tracking ref cannot be read."""
    try:
        return unpushed_commits(worktree, branch, _REMOTE_NAME)
    except CommitError:
        return ()


def _refuse_range(worktree: Path, commits: tuple[str, ...]) -> None:
    """Raise `PushRefusedError` naming the first non-log-only commit of `commits`, if any (AC26)."""
    for commit in commits:
        violation = inspect_commit_scope(worktree, commit)
        if violation is not None:
            path_part = f" path {violation.path}" if violation.path else ""
            raise PushRefusedError(
                "not_log_only",
                f"commit {commit} is not log-only ({violation.reason}{path_part})",
                commits,
            )


def _rebase(worktree: Path, branch: str, commits: tuple[str, ...]) -> None:
    """Rebase the unpushed commits onto `origin/<branch>`; a conflict aborts and refuses (spec 0015 4.7)."""
    result = rebase_onto(worktree, f"{_REMOTE_NAME}/{branch}")
    if result.returncode != 0:  # plan 0015 T8b: git exit code of a failed rebase
        rebase_abort(worktree)
        raise PushRefusedError("rebase_failed", "rebasing the unpushed log commits failed; they stay local", commits)


def push_log_commits(
    worktree: Path,
    *,
    integration_branch: str,
    push_config: PushConfig,
    now: datetime.datetime,
) -> PushResult:
    """Push the unpushed log-only commits of `worktree` to the integration branch (spec 0015 4.7, AC26).

    Raises:
        PushRefusedError: push disabled, hook missing, branch or remote mismatch, a non-log-only commit in
            the range, a failed rebase, offline, or a second rejection; `.commits` names what stayed local.
    """
    if not push_config.push:
        raise PushRefusedError("disabled", "the user-level push file does not allow pushing (push = false)")
    if push_config.integration_branch != integration_branch:
        raise PushRefusedError(
            "branch_mismatch",
            f"integration branch {integration_branch!r} differs from the push file branch "
            f"{push_config.integration_branch!r}",
        )
    actual_remote = remote_url(worktree, _REMOTE_NAME)
    if actual_remote is None or _normalised_url(actual_remote) != _normalised_url(push_config.remote):
        raise PushRefusedError("remote_mismatch", "the log worktree origin URL differs from the push file remote")
    if (reason := hook_in_place_reason(worktree)) is not None:
        raise PushRefusedError("hook_missing", f"the shipped pre-push hook is not in place: {reason}")

    branch = push_config.integration_branch
    rebased = False
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        fetched = fetch_branch(worktree, branch, _REMOTE_NAME)
        if fetched.returncode != 0:  # plan 0015 T8b: git exit code of a failed fetch (offline)
            local = _local_commits(worktree, branch)
            names = ", ".join(local) if local else "none known"
            raise PushRefusedError("offline", f"offline: fetch failed; commits stay local: {names}", local)
        commits = _local_commits(worktree, branch)
        if not commits:
            return PushResult(commits=(), branch=branch, attempts=attempt, rebased=rebased)
        _refuse_range(worktree, commits)
        _rebase(worktree, branch, commits)
        rebased = True
        commits = _local_commits(worktree, branch)
        _refuse_range(worktree, commits)
        findings = [f for f in _check.check_unpushed(worktree, branch, now=now) if f.code == "TLC011"]
        if findings:
            first = findings[0]
            raise PushRefusedError("not_log_only", f"{first.code} {first.detail}", commits)
        pushed = push_head(worktree, branch, _REMOTE_NAME)
        if pushed.returncode == 0:  # plan 0015 T8b: git exit code of a successful push
            return PushResult(commits=commits, branch=branch, attempts=attempt, rebased=rebased)
        if attempt == _MAX_ATTEMPTS:
            names = ", ".join(commits) if commits else "none known"
            raise PushRefusedError("rejected", f"push rejected twice; commits stay local: {names}", commits)
    raise PushRefusedError("rejected", "push rejected; commits stay local")  # pragma: no cover
