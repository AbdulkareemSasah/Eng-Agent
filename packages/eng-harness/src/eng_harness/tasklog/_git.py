"""The task-log commit helper: staging, the fixed log identity and the commit message (spec 0015 4.7, AC25).

Purpose: `stage_paths`, `unstage_paths` and `create_commit` run git only inside the validated log worktree;
`task_subject`, `withhold_subject`, `triage_subject` and `build_commit_message` are pure, so later commands
(`withhold`, T7b; `commit --need`, T12b) reuse this one helper for their log-only commits. The identity is set
through `-c user.name` / `-c user.email` and the author and committer environment variables on the commit
subprocess, never by writing git configuration. Git is run as a subprocess with an explicit argument list,
never a shell, through this module's own runner, whose environment has every `GIT_*` variable removed, so an
inherited `GIT_DIR`, `GIT_INDEX_FILE` or identity variable can never redirect staging or committing to another
repository or index, or replace the log identity (AC14, AC25).
Errors: `CommitError` names the failed git step and its exit code, never file contents.
Limit: `create_commit` never fetches and never pushes (spec 0015 4.7); the fetch, rebase, push and read
helpers below exist for `_push.py` (T8b) alone, and callers validate the worktree first.
"""

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

__all__ = [
    "ASSISTED_BY",
    "LOG_EMAIL",
    "LOG_NAME",
    "CommitError",
    "build_commit_message",
    "commit_meta",
    "create_commit",
    "fetch_branch",
    "push_head",
    "rebase_abort",
    "rebase_onto",
    "remote_url",
    "stage_paths",
    "staged_paths",
    "task_subject",
    "triage_subject",
    "unpushed_commits",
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

_GIT_EXECUTABLE = shutil.which("git") or "git"
"""The git executable resolved once at import; the fallback name is resolved by the operating system."""

_PRESERVED_GIT_CONFIG_ENV = frozenset({"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"})
"""Configuration-file selectors to preserve while dropping Git variables that inject or redirect settings."""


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


def _run_git(worktree: Path, *args: str, identity: bool = False) -> subprocess.CompletedProcess[str]:
    """Run one git command in `worktree` with every inherited `GIT_*` variable removed (AC14, AC25).

    With `identity`, the four author and committer variables are set to the log identity, so they are
    authoritative over any inherited value and over local git configuration.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith("GIT_") or name in _PRESERVED_GIT_CONFIG_ENV
    }
    if identity:
        env["GIT_AUTHOR_NAME"] = LOG_NAME
        env["GIT_AUTHOR_EMAIL"] = LOG_EMAIL
        env["GIT_COMMITTER_NAME"] = LOG_NAME
        env["GIT_COMMITTER_EMAIL"] = LOG_EMAIL
    argv = [_GIT_EXECUTABLE, "-C", str(worktree), *args]
    return subprocess.run(  # noqa: S603  # B-845: explicit argv, cleared GIT_* env, no shell
        argv,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def staged_paths(worktree: Path) -> tuple[str, ...]:
    """The repository-relative paths staged in the log worktree's index, in git's order.

    Raises:
        CommitError: git could not read the index.
    """
    result = _run_git(worktree, "diff", "--cached", "--name-only", "-z")
    if result.returncode != _GIT_OK:
        raise CommitError("diff --cached", result.returncode)
    return tuple(path for path in result.stdout.split("\0") if path)


def stage_paths(worktree: Path, paths: Sequence[str]) -> None:
    """Stage exactly `paths` (repository-relative) in the log worktree; nothing else is added (spec 0015 4.7).

    Raises:
        CommitError: `git add` refused a path.
    """
    result = _run_git(worktree, "add", "--", *paths)
    if result.returncode != _GIT_OK:
        raise CommitError("add", result.returncode)


def unstage_paths(worktree: Path, paths: Sequence[str]) -> None:
    """Remove `paths` from the log worktree's index again, keeping their working-tree bytes (spec 0015 4.7).

    Raises:
        CommitError: `git restore --staged` refused a path.
    """
    result = _run_git(worktree, "restore", "--staged", "--", *paths)
    if result.returncode != _GIT_OK:
        raise CommitError("restore --staged", result.returncode)


def create_commit(worktree: Path, message: str) -> str:
    """Commit the staged paths with the fixed log identity as author and committer; returns the new HEAD.

    The identity is passed with `-c user.name` / `-c user.email` and the author and committer environment
    variables on this subprocess only, with every other inherited `GIT_*` variable removed; git config is
    never written, and nothing is fetched or pushed (spec 0015 4.7, AC25).

    Raises:
        CommitError: `git commit` or the HEAD read-back failed.
    """
    result = _run_git(
        worktree,
        "-c",
        f"user.name={LOG_NAME}",
        "-c",
        f"user.email={LOG_EMAIL}",
        "commit",
        "-m",
        message,
        identity=True,
    )
    if result.returncode != _GIT_OK:
        raise CommitError("commit", result.returncode)
    head = _run_git(worktree, "rev-parse", "HEAD")
    if head.returncode != _GIT_OK:
        raise CommitError("rev-parse HEAD", head.returncode)
    return head.stdout.strip()


def remote_url(worktree: Path, remote: str = "origin") -> str | None:
    """The URL of `remote` in `worktree`, or None when the remote is not configured."""
    result = _run_git(worktree, "remote", "get-url", remote)
    if result.returncode != _GIT_OK:
        return None
    return result.stdout.strip() or None


def fetch_branch(worktree: Path, branch: str, remote: str = "origin") -> subprocess.CompletedProcess[str]:
    """Fetch exactly `branch` from `remote` and nothing else: `git fetch origin <branch>` (spec 0015 4.7)."""
    return _run_git(worktree, "fetch", remote, branch)


def unpushed_commits(worktree: Path, branch: str, remote: str = "origin") -> tuple[str, ...]:
    """The commits of `<remote>/<branch>..HEAD`, oldest first (spec 0015 4.10, TLC011).

    Raises:
        CommitError: the remote-tracking ref cannot be read.
    """
    result = _run_git(worktree, "rev-list", "--reverse", f"{remote}/{branch}..HEAD")
    if result.returncode != _GIT_OK:
        raise CommitError("rev-list unpushed", result.returncode)
    return tuple(line.strip() for line in result.stdout.splitlines() if line.strip())


def rebase_onto(worktree: Path, upstream: str) -> subprocess.CompletedProcess[str]:
    """Rebase HEAD onto `upstream` with the log identity as committer; authors are preserved (spec 0015 4.7)."""
    return _run_git(worktree, "rebase", upstream, identity=True)


def rebase_abort(worktree: Path) -> subprocess.CompletedProcess[str]:
    """Abort an interrupted rebase in `worktree`, restoring the pre-rebase HEAD."""
    return _run_git(worktree, "rebase", "--abort")


def push_head(worktree: Path, branch: str, remote: str = "origin") -> subprocess.CompletedProcess[str]:
    """Push HEAD to exactly `refs/heads/<branch>` of `remote` (spec 0015 4.7): never `--force`, never `--no-verify`."""
    return _run_git(worktree, "push", remote, f"HEAD:refs/heads/{branch}")


def _parse_ident(value: str) -> tuple[str, str, int] | None:
    """`(name, email, epoch)` of one raw author or committer header value, or None when malformed.

    The value has the form `Name <email> <epoch> <tz>`; the name may hold spaces and unicode.
    """
    lt = value.find("<")
    gt = value.find(">", lt + 1) if lt >= 0 else -1
    if lt < 0 or gt < 0:
        return None
    tail = value[gt + 1 :].split()
    if len(tail) != 2:
        return None
    try:
        epoch = int(tail[0])
    except ValueError:
        return None
    return value[:lt].strip(), value[lt + 1 : gt], epoch


def _subject_from_message(message: str) -> str:
    """The commit subject: the first paragraph of `message`, its lines joined by single spaces.

    Leading blank lines are skipped, a blank (empty or whitespace-only) line ends the paragraph,
    and each kept line loses its trailing whitespace, as git's subject formatting does. This is
    the subject git reports for a commit, derived here from the raw message instead of asking
    git for it through a pretty-format placeholder (spec 0006 AC58).
    """
    parts: list[str] = []
    for line in message.split("\n"):
        kept = line.rstrip(" \t\r\f\v")
        if not kept.strip(" \t\r\f\v"):
            if parts:
                break
            continue
        parts.append(kept)
    return " ".join(parts)


def _parse_raw_commit(raw: str) -> tuple[str, str, str, str, str, int] | None:
    """`(author name, author email, committer name, committer email, subject, committer epoch)`.

    Parses the raw commit object text: the `author` and `committer` headers and the subject of
    the message after the blank line. Header continuation lines (starting with a space) are
    skipped, and an `encoding` header is ignored, so the text stays the UTF-8 text it was read
    as, exactly as before. Returns None when the header/message separator or either identity
    header is missing or malformed.
    """
    headers, separator, message = raw.replace("\r\n", "\n").partition("\n\n")
    if not separator:
        return None
    author: str | None = None
    committer: str | None = None
    for line in headers.splitlines():
        if line.startswith(" "):
            continue
        key, sep, value = line.partition(" ")
        if not sep:
            continue
        if key == "author":
            author = value
        elif key == "committer":
            committer = value
    if author is None or committer is None:
        return None
    parsed_author = _parse_ident(author)
    parsed_committer = _parse_ident(committer)
    if parsed_author is None or parsed_committer is None:
        return None
    return (
        parsed_author[0],
        parsed_author[1],
        parsed_committer[0],
        parsed_committer[1],
        _subject_from_message(message),
        parsed_committer[2],
    )


def commit_meta(worktree: Path, commit: str) -> tuple[str, str, str, str, str, int] | None:
    """`(author name, author email, committer name, committer email, subject, committer epoch)` of `commit`.

    Reads the raw commit object and parses its headers (see `_parse_raw_commit`), so no
    pretty-format placeholder string is needed (spec 0006 AC58). Returns None when git cannot
    read the commit or the headers are malformed.
    """
    result = _run_git(worktree, "cat-file", "commit", commit)
    if result.returncode != _GIT_OK:
        return None
    return _parse_raw_commit(result.stdout)
