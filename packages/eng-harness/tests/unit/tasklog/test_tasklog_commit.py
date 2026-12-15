"""The `commit` command and TLC008 (plan 0015 T8, spec 0015 AC14, AC24, AC25, sections 4.7 and 4.10)."""

import hashlib
from collections.abc import Callable, Iterable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from eng_contract.ids import FixedClock
from pydantic import TypeAdapter

from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._git import CommitError, build_commit_message, create_commit, stage_paths, task_subject
from eng_harness.tasklog._records import TaskRecord
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._store import append_record

_GIT_HELPERS = import_module("helpers.tasklog_git")
git = cast(Callable[..., str], _GIT_HELPERS.git)
isolate_git_env = cast(Callable[[pytest.MonkeyPatch], None], _GIT_HELPERS.isolate_git_env)
main_checkout_state = cast(Callable[[Path], tuple[str, str, bytes, str]], _GIT_HELPERS.main_checkout_state)
make_commit_repo = cast(Callable[[Path], tuple[Path, Path]], _GIT_HELPERS.make_commit_repo)

_AT = "2026-11-14T10:00:00Z"
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_TASK_B = "task_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_ARABIC = "من فضلك نفذ المطلوب"
_MARKER = "zxqownerwordmarker"
_REPO_COMMIT = "a" * 40
_CLOCK = FixedClock(1_700_000_000_000, 1_000)
_RECORDS = TypeAdapter(TaskRecord)


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically (spec 0015 4.5.1)."""
    return import_module("eng_harness.tasklog._cli")


def _check_module() -> ModuleType:
    """Import eng_harness.tasklog._check dynamically so the missing TLC008 entry fails per test (AC24)."""
    return import_module("eng_harness.tasklog._check")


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


def _opened(task_id: str, title_en: str = "Build the model from the drawings.") -> dict[str, Any]:
    """A task_opened payload (spec 0015 4.3)."""
    return _payload(
        task_id,
        "task_opened",
        title_en=title_en,
        agent={"tool": "test-tool"},
        session={"place": "local"},
        repo_commit=_REPO_COMMIT,
        integration_branch="build/v1",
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


def _narration(task_id: str, text_en: str) -> dict[str, Any]:
    """A narration payload (spec 0015 4.3)."""
    return _payload(task_id, "narration", text_en=text_en)


def _closed(task_id: str, status: str) -> dict[str, Any]:
    """A task_closed payload (spec 0015 4.3)."""
    return _payload(task_id, "task_closed", status=status, summary_en="Finished.", open_needs=[])


def _task_folder(worktree: Path, task_id: str) -> Path:
    """The folder `tasklog/tasks/2026/11/<task_id>` of the log worktree (spec 0015 4.2)."""
    return worktree / "tasklog" / "tasks" / "2026" / "11" / task_id


def _write_task(worktree: Path, locks: Path, task_id: str, payloads: Iterable[dict[str, Any]]) -> Path:
    """Append `payloads` through the store and render STORY.md beside them; returns the task folder."""
    folder = _task_folder(worktree, task_id)
    records = folder / "records.jsonl"
    stored = [append_record(records, locks, _RECORDS.validate_python(payload)) for payload in payloads]
    (folder / "STORY.md").write_bytes(render_story(stored).encode("utf-8"))
    return folder


def _open_task(worktree: Path, locks: Path, task_id: str) -> Path:
    """Write an open task (opened plus the owner's request) with its STORY.md; returns its folder."""
    return _write_task(worktree, locks, task_id, [_opened(task_id), _owner(task_id, _ARABIC)])


def _commit_names(worktree: Path, commit: str) -> list[str]:
    """The paths changed by `commit` against its parent, in git's order (spec 0015 4.7)."""
    out = git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", commit)
    return [line for line in out.splitlines() if line]


def _worktree_status(worktree: Path) -> str:
    """The porcelain status of the log worktree, untracked files listed individually (spec 0015 4.7)."""
    return git(worktree, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")


def test_commit_only_log_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`commit --task A` commits only A's records.jsonl and STORY.md, leaving B, README and strays (AC25, 4.7)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder_a = _open_task(worktree, locks, _TASK)
    _open_task(worktree, locks, _TASK_B)
    (folder_a / "notes.txt").write_text("stray\n", encoding="utf-8")
    (worktree / "tasklog" / "README.md").write_text("Changed by hand\n", encoding="utf-8")
    before_count = git(worktree, "rev-list", "--count", "HEAD").strip()
    before_main = main_checkout_state(repo)

    code = cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    assert git(worktree, "rev-list", "--count", "HEAD").strip() == str(int(before_count) + 1)
    head = git(worktree, "rev-parse", "HEAD").strip()
    assert _commit_names(worktree, head) == [
        f"tasklog/tasks/2026/11/{_TASK}/STORY.md",
        f"tasklog/tasks/2026/11/{_TASK}/records.jsonl",
    ]
    assert git(worktree, "log", "-1", "--format=%s", head).strip() == f"docs(tasklog): {_TASK} OPEN"
    status = _worktree_status(worktree)
    assert f"tasklog/tasks/2026/11/{_TASK_B}/records.jsonl" in status
    assert f"tasklog/tasks/2026/11/{_TASK_B}/STORY.md" in status
    assert f"tasklog/tasks/2026/11/{_TASK}/notes.txt" in status
    assert "tasklog/README.md" in status
    assert f"tasklog/tasks/2026/11/{_TASK}/records.jsonl" not in status
    assert f"tasklog/tasks/2026/11/{_TASK}/STORY.md" not in status
    assert main_checkout_state(repo) == before_main


def test_commit_message_has_no_log_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit message is the subject, a blank line and the trailer only; identity is the log identity (AC25)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _write_task(
        worktree,
        locks,
        _TASK,
        [
            _opened(_TASK, title_en=f"Title holding {_MARKER}."),
            _owner(_TASK, f"Words holding {_MARKER} verbatim."),
            _narration(_TASK, f"Narration holding {_MARKER}."),
            _closed(_TASK, "BLOCKED"),
        ],
    )

    code = cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    head = git(worktree, "rev-parse", "HEAD").strip()
    message = git(worktree, "log", "-1", "--format=%B", head)
    assert message.rstrip("\n") == f"docs(tasklog): {_TASK} BLOCKED\n\nAssisted-by: anthropic/claude"
    assert _MARKER not in message
    assert git(worktree, "log", "-1", "--format=%an", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ae", head).strip() == "tasklog@localhost"
    assert git(worktree, "log", "-1", "--format=%cn", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ce", head).strip() == "tasklog@localhost"


def test_main_checkout_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit, and a refused commit, never switch, stage or change the owner's main checkout (AC14, 4.7)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _open_task(worktree, locks, _TASK)
    _open_task(worktree, locks, _TASK_B)
    source = repo / "src" / "example.txt"
    source.write_text("Owner's staged changes\n", encoding="utf-8")
    git(repo, "add", "--", "src/example.txt")
    source.write_text("Owner's later unstaged changes\n", encoding="utf-8")
    before = main_checkout_state(repo)
    worktree_head = git(worktree, "rev-parse", "HEAD").strip()

    code = cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    assert main_checkout_state(repo) == before
    assert git(repo, "symbolic-ref", "HEAD").strip() == "refs/heads/build/v1"
    assert git(repo, "rev-parse", "HEAD") != git(worktree, "rev-parse", "HEAD")
    assert git(worktree, "symbolic-ref", "HEAD").strip() == "refs/heads/eng-tasklog"

    (worktree / "tasklog" / "README.md").write_text("Staged by hand\n", encoding="utf-8")
    git(worktree, "add", "--", "tasklog/README.md")
    refused_head = git(worktree, "rev-parse", "HEAD").strip()
    code = cli.main(["commit", "--task", _TASK_B], workspace=repo, clock=_CLOCK)
    assert code == ExitCode.REFUSED
    assert git(worktree, "rev-parse", "HEAD").strip() == refused_head
    assert refused_head != worktree_head
    assert main_checkout_state(repo) == before


def test_commit_ignores_inherited_git_dir_and_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An inherited GIT_DIR and GIT_INDEX_FILE naming the main checkout never redirect stage or commit (AC14)."""
    isolate_git_env(monkeypatch)
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _open_task(worktree, locks, _TASK)
    rel_files = [
        f"tasklog/tasks/2026/11/{_TASK}/STORY.md",
        f"tasklog/tasks/2026/11/{_TASK}/records.jsonl",
    ]
    before_main = main_checkout_state(repo)
    before_head = git(worktree, "rev-parse", "HEAD").strip()
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo / ".git" / "index"))

    stage_paths(worktree, rel_files)
    sha = create_commit(worktree, build_commit_message(task_subject(_TASK, None)))

    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert sha != before_head
    assert git(worktree, "rev-parse", "HEAD").strip() == sha
    assert git(worktree, "symbolic-ref", "HEAD").strip() == "refs/heads/eng-tasklog"
    assert _commit_names(worktree, sha) == rel_files
    assert _worktree_status(worktree) == ""
    assert main_checkout_state(repo) == before_main


def test_commit_identity_ignores_inherited_identity_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inherited GIT_AUTHOR_ and GIT_COMMITTER_ identity variables never replace the fixed log identity (AC25)."""
    isolate_git_env(monkeypatch)
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _open_task(worktree, locks, _TASK)
    rel_files = [
        f"tasklog/tasks/2026/11/{_TASK}/STORY.md",
        f"tasklog/tasks/2026/11/{_TASK}/records.jsonl",
    ]
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Other Author")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "other-author@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Other Committer")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "other-committer@example.invalid")

    stage_paths(worktree, rel_files)
    sha = create_commit(worktree, build_commit_message(task_subject(_TASK, None)))

    assert git(worktree, "log", "-1", "--format=%an", sha).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ae", sha).strip() == "tasklog@localhost"
    assert git(worktree, "log", "-1", "--format=%cn", sha).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ce", sha).strip() == "tasklog@localhost"


def test_commit_preserves_config_file_selectors_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The selected global config applies, but GIT_CONFIG_PARAMETERS and GIT_DIR cannot override or redirect it."""
    isolate_git_env(monkeypatch)
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _open_task(worktree, locks, _TASK)
    rel_files = [
        f"tasklog/tasks/2026/11/{_TASK}/STORY.md",
        f"tasklog/tasks/2026/11/{_TASK}/records.jsonl",
    ]
    config = tmp_path / "selected-global-config"
    config.write_text("[commit]\n    gpgsign = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'commit.gpgsign'='false'")
    before_head = git(worktree, "rev-parse", "HEAD").strip()
    before_main = main_checkout_state(repo)

    stage_paths(worktree, rel_files)
    with pytest.raises(CommitError, match="git commit failed"):
        create_commit(worktree, build_commit_message(task_subject(_TASK, None)))

    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS")
    assert git(worktree, "rev-parse", "HEAD").strip() == before_head
    assert git(worktree, "symbolic-ref", "HEAD").strip() == "refs/heads/eng-tasklog"
    assert _worktree_status(worktree)
    assert main_checkout_state(repo) == before_main


def test_check_tlc008(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TLC008 passes only the named task's staged log files and fails any other staged path (AC24, 4.10)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder_a = _open_task(worktree, locks, _TASK)
    _open_task(worktree, locks, _TASK_B)
    rel_a = f"tasklog/tasks/2026/11/{_TASK}"
    rel_b = f"tasklog/tasks/2026/11/{_TASK_B}"

    def codes() -> set[str]:
        """The codes of the TLC008 findings for the named task A."""
        return {finding.code for finding in check.check_staged(worktree, [_TASK])}

    assert codes() == set()
    git(worktree, "add", "--", rel_a)
    assert codes() == set()
    assert cli.main(["check", "--staged", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK
    git(worktree, "restore", "--staged", "--", rel_a)
    git(worktree, "add", "--", rel_b)
    assert codes() == {"TLC008"}
    assert cli.main(["check", "--staged", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.REFUSED
    git(worktree, "restore", "--staged", "--", rel_b)
    git(worktree, "add", "--", rel_a)
    (worktree / "tasklog" / "README.md").write_text("Changed by hand\n", encoding="utf-8")
    git(worktree, "add", "--", "tasklog/README.md")
    assert codes() == {"TLC008"}
    git(worktree, "restore", "--staged", "--", rel_a, "tasklog/README.md")
    (folder_a / "notes.txt").write_text("stray\n", encoding="utf-8")
    git(worktree, "add", "--", f"{rel_a}/notes.txt")
    assert codes() == {"TLC008"}
    git(worktree, "restore", "--staged", "--", f"{rel_a}/notes.txt")
    (worktree / ".gate" / "README.md").write_text("Changed by hand\n", encoding="utf-8")
    git(worktree, "add", "--", ".gate/README.md")
    assert codes() == {"TLC008"}
    git(worktree, "restore", "--staged", "--", ".gate/README.md")
    assert codes() == set()


def test_commit_unknown_task_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`commit --task` for a task without a folder exits NOT_FOUND and commits nothing (spec 0015 6)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    before = git(worktree, "rev-parse", "HEAD").strip()

    code = cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.NOT_FOUND
    assert git(worktree, "rev-parse", "HEAD").strip() == before


def test_commit_second_run_has_no_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Committing an unchanged task again is refused with exit 3 and no new commit (spec 0015 4.7, 6)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _open_task(worktree, locks, _TASK)
    assert cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK
    head = git(worktree, "rev-parse", "HEAD").strip()

    code = cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK)

    assert code == ExitCode.REFUSED
    assert "has no changes to commit" in capsys.readouterr().err
    assert git(worktree, "rev-parse", "HEAD").strip() == head
    assert _worktree_status(worktree) == ""
