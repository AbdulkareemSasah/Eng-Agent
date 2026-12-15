"""Post-push withholding and the TLC001 `withheld_after` branch (plan 0015 T7b; spec 0015 AC27, 4.4, 4.10)."""

import datetime
import hashlib
import json
from collections.abc import Callable, Iterable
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
make_commit_repo = cast(Callable[[Path], tuple[Path, Path]], _GIT_HELPERS.make_commit_repo)

_AT = "2026-11-14T10:00:00Z"
_NOW = datetime.datetime(2026, 11, 14, 12, 0, 0, tzinfo=datetime.UTC)
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_ARABIC = "من فضلك نفذ المطلوب"
_AWS_KEY = "AKIA1234567890ABCDEF"
_RULE = "aws-access-key-id"
_REASON = "A credential reached the log; the owner rotates it at once."
_CLOCK = FixedClock(1_700_000_000_000, 1_000)
_RECORDS = TypeAdapter(TaskRecord)


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically (spec 0015 4.5.1)."""
    return import_module("eng_harness.tasklog._cli")


def _check_module() -> ModuleType:
    """Import eng_harness.tasklog._check dynamically (spec 0015 4.10)."""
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


def _opened(task_id: str) -> dict[str, Any]:
    """A task_opened payload (spec 0015 4.3)."""
    return _payload(
        task_id,
        "task_opened",
        title_en="Build the model from the drawings.",
        agent={"tool": "test-tool"},
        session={"place": "local"},
        repo_commit="a" * 40,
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


def _closed(task_id: str) -> dict[str, Any]:
    """A task_closed payload (spec 0015 4.3)."""
    return _payload(task_id, "task_closed", status="DONE", summary_en="Finished.", open_needs=[])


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


def _secret_task(worktree: Path, locks: Path) -> tuple[Path, str]:
    """A closed task whose owner words hold one AWS-shaped span; returns its folder and those words."""
    words = f"Use key {_AWS_KEY} for the run {_ARABIC}"
    folder = _write_task(worktree, locks, _TASK, [_opened(_TASK), _owner(_TASK, words), _closed(_TASK)])
    return folder, words


def _lines(folder: Path) -> list[bytes]:
    """The non-empty lines of the task's records file."""
    return [line for line in (folder / "records.jsonl").read_bytes().split(b"\n") if line]


def _marker() -> str:
    """The exact marker replacing the fixture span (spec 0015 4.4)."""
    return f"<withheld:{_RULE}:{_sha(_AWS_KEY.encode('utf-8'))[:12]}>"


def _withhold_args(task_id: str, seq: int, field: str, rule: str) -> list[str]:
    """The `withhold` argv of one span (spec 0015 4.5.1)."""
    return [
        "withhold",
        "--task",
        task_id,
        "--seq",
        str(seq),
        "--field",
        field,
        "--rule",
        rule,
        "--reason",
        _REASON,
    ]


def _commit_count(worktree: Path) -> str:
    """The commit count of the log branch."""
    return git(worktree, "rev-list", "--count", "HEAD").strip()


def test_withhold_after_push(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exactly the named span is replaced, `withheld_after` appended, one log-only commit, TLC001 passes (AC27)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder, words = _secret_task(worktree, locks)
    assert cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK
    before_lines = _lines(folder)
    before_count = _commit_count(worktree)
    before_original_hash = json.loads(before_lines[1])["text_sha256"]

    code = cli.main(_withhold_args(_TASK, 2, "text", _RULE), workspace=repo, clock=_CLOCK)

    assert code == ExitCode.OK
    assert _commit_count(worktree) == str(int(before_count) + 1)
    head = git(worktree, "rev-parse", "HEAD").strip()
    assert git(worktree, "log", "-1", "--format=%s", head).strip() == f"docs(tasklog): withhold {_TASK}"
    assert git(worktree, "log", "-1", "--format=%an", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ae", head).strip() == "tasklog@localhost"
    assert git(worktree, "log", "-1", "--format=%cn", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ce", head).strip() == "tasklog@localhost"
    names = git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", head).splitlines()
    assert names == [
        f"tasklog/tasks/2026/11/{_TASK}/STORY.md",
        f"tasklog/tasks/2026/11/{_TASK}/records.jsonl",
    ]
    after_lines = _lines(folder)
    assert len(after_lines) == len(before_lines) + 1
    assert after_lines[0] == before_lines[0]
    assert after_lines[2] == before_lines[2]
    changed = json.loads(after_lines[1])
    assert changed["text"] == words.replace(_AWS_KEY, _marker())
    assert _AWS_KEY not in after_lines[1].decode("utf-8")
    assert changed["text_sha256"] == before_original_hash
    assert changed["seq"] == 2
    assert changed["prev_sha256"] == json.loads(before_lines[1])["prev_sha256"]
    withheld = json.loads(after_lines[3])
    assert withheld["kind"] == "withheld_after"
    assert withheld["by"] == "harness"
    assert withheld["target_seq"] == 2
    assert withheld["field"] == "text"
    assert withheld["rule"] == _RULE
    assert withheld["span_sha256"] == _sha(_AWS_KEY.encode("utf-8"))
    assert withheld["line_sha256_before"] == _sha(before_lines[1] + b"\n")
    story = (folder / "STORY.md").read_text(encoding="utf-8")
    assert _marker() in story
    assert _AWS_KEY not in story
    codes = {finding.code for finding in check.check_task_file(worktree, folder / "records.jsonl", now=_NOW)}
    assert "TLC001" not in codes
    assert cli.main(["check", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK


def test_withhold_unknown_seq_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A seq past the end is refused with exit 3 and writes and commits nothing (AC27, spec 0015 6)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder, _words = _secret_task(worktree, locks)
    before = (folder / "records.jsonl").read_bytes()
    before_story = (folder / "STORY.md").read_bytes()
    count = _commit_count(worktree)

    code = cli.main(_withhold_args(_TASK, 99, "text", _RULE), workspace=repo, clock=_CLOCK)

    assert code == ExitCode.REFUSED
    assert (folder / "records.jsonl").read_bytes() == before
    assert (folder / "STORY.md").read_bytes() == before_story
    assert _commit_count(worktree) == count


def test_withhold_rule_not_found_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule with no span in the named field, and an unknown rule name, are refused writing nothing (AC27)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder, _words = _secret_task(worktree, locks)
    before = (folder / "records.jsonl").read_bytes()
    count = _commit_count(worktree)

    assert cli.main(_withhold_args(_TASK, 2, "text", "github-token"), workspace=repo, clock=_CLOCK) == (
        ExitCode.REFUSED
    )
    assert cli.main(_withhold_args(_TASK, 2, "text", "no-such-rule"), workspace=repo, clock=_CLOCK) == (
        ExitCode.REFUSED
    )
    assert (folder / "records.jsonl").read_bytes() == before
    assert _commit_count(worktree) == count


def test_withhold_unknown_field_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A field the line does not hold as text is refused with exit 3 and writes nothing (AC27)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder, _words = _secret_task(worktree, locks)
    before = (folder / "records.jsonl").read_bytes()
    count = _commit_count(worktree)

    assert cli.main(_withhold_args(_TASK, 2, "no_such_field", _RULE), workspace=repo, clock=_CLOCK) == (
        ExitCode.REFUSED
    )
    assert cli.main(_withhold_args(_TASK, 2, "seq", _RULE), workspace=repo, clock=_CLOCK) == ExitCode.REFUSED
    assert (folder / "records.jsonl").read_bytes() == before
    assert _commit_count(worktree) == count


def test_withhold_missing_task_and_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown task exits NOT_FOUND; missing options exit USAGE; neither writes nor commits (spec 0015 6)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    repo, worktree = make_commit_repo(tmp_path)
    count = _commit_count(worktree)

    assert cli.main(_withhold_args(_TASK, 2, "text", _RULE), workspace=repo, clock=_CLOCK) == ExitCode.NOT_FOUND
    assert cli.main(["withhold", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.USAGE
    assert _commit_count(worktree) == count


def test_withhold_other_change_fails_tlc001(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Any other change to an earlier line after a withhold fails TLC001 (AC27, spec 0015 4.10)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    folder, _words = _secret_task(worktree, locks)
    assert cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK
    assert cli.main(_withhold_args(_TASK, 2, "text", _RULE), workspace=repo, clock=_CLOCK) == ExitCode.OK
    records = folder / "records.jsonl"
    assert "TLC001" not in {f.code for f in check.check_task_file(worktree, records, now=_NOW)}

    records.write_bytes(records.read_bytes().replace(b"Finished.", b"Finished!"))
    assert "TLC001" in {f.code for f in check.check_task_file(worktree, records, now=_NOW)}


def test_withhold_last_line_and_second_span(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Withholding the last line chains, and a second span of the same line withholds under a new record (AC27)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    other_key = "AKIA0987654321FEDCBA"
    narration = f"Saw {_AWS_KEY} and then {other_key}."
    folder = _write_task(worktree, locks, _TASK, [_opened(_TASK), _owner(_TASK, _ARABIC), _narration(_TASK, narration)])
    assert cli.main(["commit", "--task", _TASK], workspace=repo, clock=_CLOCK) == ExitCode.OK

    assert cli.main(_withhold_args(_TASK, 3, "text_en", _RULE), workspace=repo, clock=_CLOCK) == ExitCode.OK
    assert cli.main(_withhold_args(_TASK, 3, "text_en", _RULE), workspace=repo, clock=_CLOCK) == ExitCode.OK

    lines = _lines(folder)
    held = json.loads(lines[2])
    assert held["text_en"] == (
        f"Saw <withheld:{_RULE}:{_sha(_AWS_KEY.encode('utf-8'))[:12]}> and then "
        f"<withheld:{_RULE}:{_sha(other_key.encode('utf-8'))[:12]}>."
    )
    assert [json.loads(line)["kind"] for line in lines[3:]] == ["withheld_after", "withheld_after"]
    codes = {finding.code for finding in check.check_task_file(worktree, folder / "records.jsonl", now=_NOW)}
    assert "TLC001" not in codes
