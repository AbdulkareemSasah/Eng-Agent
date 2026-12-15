"""The task-log commit helper: staging, the fixed log identity and the commit message (spec 0015 4.7, AC25).

Purpose: `stage_paths`, `unstage_paths` and `create_commit` run git only inside the validated log worktree;
`task_subject`, `withhold_subject`, `triage_subject` and `build_commit_message` are pure, so later commands
(`withhold`, T7b; `commit --need`, T12b) reuse this one helper for their log-only commits. The identity is set
through `-c user.name` / `-c user.email` on the commit subprocess, never by writing git configuration.
Git is run as a subprocess with an explicit argument list, never a shell, through the read-only runner of
`_worktree` so no second subprocess call site (and suppression) is added.
Errors: `CommitError` names the failed git step and its exit code, never file contents.
Limit: the helper never fetches and never pushes (spec 0015 4.7); callers validate the worktree first.
"""

from collections.abc import Sequence
from pathlib import Path

from eng_harness.tasklog._worktree import _git

__all__ = [
    "ASSISTED_BY",
    "LOG_EMAIL",
    "LOG_NAME",
    "CommitError",
    "build_commit_message",
    "create_commit",
    "stage_paths",
    "staged_paths",
    "task_subject",
    "triage_subject",
    "unstage_paths",
    "withhold_subject",
]

LOG_NAME = "eng-agent task log"
"""Author and committer name of every log-only commit (spec 0015 4.7, ADR-0034 D5)."""

LOG_EMAIL = "tasklog@localhost"
"""Author and committer email of every log-only commit (spec 0015 4.7, ADR-0034 D5)."""

ASSISTED_BY = "anthropic/claude"
"""Value of the `Assisted-by:` trailer of a log commit: the repository form of process/04 section 3 (D-3)."""

_OPEN_STATUS = "OPEN"
"""Subject status of a task that is not yet closed (spec 0015 4.7)."""

_GIT_OK = 0
"""Exit code of a successful git invocation."""


class CommitError(Exception):
    """A git step of the commit helper failed; the message names the step, never file contents."""

    def __init__(self, step: str, returncode: int) -> None:
        """Build the refusal naming `step` and git's exit `returncode`."""
        super().__init__(f"git {step} failed with exit code {returncode}")
        self.step = step
        self.returncode = returncode


def task_subject(task_id: str, status: str | None) -> str:
    """The subject of a task's log commit: `docs(tasklog): <task_id> <status>`, OPEN when not closed (4.7)."""
    return f"docs(tasklog): {task_id} {status or _OPEN_STATUS}"


def withhold_subject(task_id: str) -> str:
    """The subject of a withholding commit of a task (spec 0015 4.4, 4.7), reused by `withhold` (T7b)."""
    return f"docs(tasklog): withhold {task_id}"


def triage_subject(need_id: str) -> str:
    """The subject of a triage commit of one need (spec 0015 4.7), reused by `commit --need` (T12b)."""
    return f"docs(tasklog): triage {need_id}"


def build_commit_message(subject: str, assisted_by: str = ASSISTED_BY) -> str:
    """The whole commit message: the subject, one blank line and the `Assisted-by:` trailer, no log text (4.7)."""
    return f"{subject}\n\nAssisted-by: {assisted_by}\n"


def staged_paths(worktree: Path) -> tuple[str, ...]:
    """The repository-relative paths staged in the log worktree's index, in git's order.

    Raises:
        CommitError: git could not read the index.
    """
    result = _git(worktree, "diff", "--cached", "--name-only", "-z")
    if result.returncode != _GIT_OK:
        raise CommitError("diff --cached", result.returncode)
    return tuple(path for path in result.stdout.split("\0") if path)


def stage_paths(worktree: Path, paths: Sequence[str]) -> None:
    """Stage exactly `paths` (repository-relative) in the log worktree; nothing else is added (spec 0015 4.7).

    Raises:
        CommitError: `git add` refused a path.
    """
    result = _git(worktree, "add", "--", *paths)
    if result.returncode != _GIT_OK:
        raise CommitError("add", result.returncode)


def unstage_paths(worktree: Path, paths: Sequence[str]) -> None:
    """Remove `paths` from the log worktree's index again, keeping their working-tree bytes (spec 0015 4.7).

    Raises:
        CommitError: `git restore --staged` refused a path.
    """
    result = _git(worktree, "restore", "--staged", "--", *paths)
    if result.returncode != _GIT_OK:
        raise CommitError("restore --staged", result.returncode)


def create_commit(worktree: Path, message: str) -> str:
    """Commit the staged paths with the fixed log identity as author and committer; returns the new HEAD.

    The identity is passed with `-c user.name` / `-c user.email` on this subprocess only; git config is
    never written, and nothing is fetched or pushed (spec 0015 4.7, AC25).

    Raises:
        CommitError: `git commit` or the HEAD read-back failed.
    """
    result = _git(
        worktree,
        "-c",
        f"user.name={LOG_NAME}",
        "-c",
        f"user.email={LOG_EMAIL}",
        "commit",
        "-m",
        message,
    )
    if result.returncode != _GIT_OK:
        raise CommitError("commit", result.returncode)
    head = _git(worktree, "rev-parse", "HEAD")
    if head.returncode != _GIT_OK:
        raise CommitError("rev-parse HEAD", head.returncode)
    return head.stdout.strip()
