"""Triage commits, withholding in triage files and TLC001/TLC008/TLC009 over them (plan 0015 T12b; spec AC38)."""

import hashlib
import json
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from eng_contract.canonical import canonical_json
from eng_contract.ids import FixedClock
from pydantic import TypeAdapter

from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._records import TaskRecord, TriageLine
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._store import append_record, append_triage

_GIT_HELPERS = import_module("helpers.tasklog_git")
git = cast(Callable[..., str], _GIT_HELPERS.git)
isolate_git_env = cast(Callable[[pytest.MonkeyPatch], None], _GIT_HELPERS.isolate_git_env)
make_commit_repo = cast(Callable[[Path], tuple[Path, Path]], _GIT_HELPERS.make_commit_repo)

_AT = "2026-11-14T10:00:00Z"
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_TASK_B = "task_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_NEED = "need_01KDVDNA00EEHMW00B9ZA4ZDSH_1"
_NEED_B = "need_01KDVDNA00EEHMW00B9ZA4ZDSJ_1"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_DEV = "dev-session:B-478"
_ARABIC = "من فضلك نفذ المطلوب"
_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
_RULE = "aws-access-key-id"
_REASON = "A credential reached the log; the owner rotates it at once."
_CLOCK = FixedClock(1_700_000_000_000, 1_000)
_RECORDS = TypeAdapter(TaskRecord)
_TRIAGE = TypeAdapter(TriageLine)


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


def _task_with_need(worktree: Path, locks: Path, task_id: str, need_id: str) -> Path:
    """Write one open task holding `need_id`, with STORY.md; returns its folder."""
    folder = worktree / "tasklog" / "tasks" / "2026" / "11" / task_id
    payloads = [
        _payload(
            task_id,
            "task_opened",
            title_en="Build the model from the drawings.",
            agent={"tool": "test-tool"},
            session={"place": "local"},
            repo_commit="a" * 40,
            integration_branch="build/v1",
            harness_version="0.1.0",
        ),
        _payload(
            task_id,
            "owner_words",
            role="request",
            lang="ar",
            text=_ARABIC,
            text_sha256=_sha(_ARABIC.encode("utf-8")),
        ),
        _payload(
            task_id,
            "not_found",
            need_id=need_id,
            category="no_workflow",
            need_en="One workflow from drawings to a complete model.",
            target="dxf_to_etabs_model",
            evidence=["#2"],
            blocking=True,
        ),
    ]
    stored = [append_record(folder / "records.jsonl", locks, _RECORDS.validate_python(p)) for p in payloads]
    (folder / "STORY.md").write_bytes(render_story(stored).encode("utf-8"))
    return folder


def _triaged(need_id: str, public_en: str) -> TriageLine:
    """One `triaged` payload for `need_id` (spec 0015 4.3.1); the store assigns seq and prev_sha256."""
    return _TRIAGE.validate_python(
        {
            "schema": "harness.tasklog_triage/1",
            "need_id": need_id,
            "seq": 1,
            "at": _AT,
            "kind": "triaged",
            "by": _DEV,
            "redactions": [],
            "prev_sha256": _ZERO_SHA,
            "outcome": "new_spec",
            "public_en": public_en,
            "public_en_sha256": _sha(public_en.encode("utf-8")),
        }
    )


def _write_triage(worktree: Path, locks: Path, need_id: str, public_en: str) -> Path:
    """Append one triaged line through the store; returns the triage file."""
    triage_file = worktree / "tasklog" / "triage" / f"{need_id}.jsonl"
    append_triage(triage_file, locks, _triaged(need_id, public_en))
    return triage_file


def _head(worktree: Path) -> str:
    """The current HEAD of the log worktree."""
    return git(worktree, "rev-parse", "HEAD").strip()


def _subject(worktree: Path, commit: str) -> str:
    """The subject of `commit`."""
    return git(worktree, "log", "-1", "--format=%s", commit).strip()


def _names(worktree: Path, commit: str) -> list[str]:
    """The paths `commit` changed against its parent, in git's order."""
    return [
        line for line in git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines() if line
    ]


def test_commit_need_only_triage_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC38: `commit --need` stages only the named triage file, with the triage subject and log identity."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _task_with_need(worktree, locks, _TASK, _NEED)
    _task_with_need(worktree, locks, _TASK_B, _NEED_B)
    _write_triage(worktree, locks, _NEED, "A workflow that builds a model from drawings.")
    second = _write_triage(worktree, locks, _NEED_B, "A workflow that prepares drawings for a model.")

    code = cli.main(["commit", "--need", _NEED], workspace=repo, clock=_CLOCK)
    assert code == ExitCode.OK
    head = _head(worktree)
    assert _subject(worktree, head) == f"docs(tasklog): triage {_NEED}"
    assert _names(worktree, head) == [f"tasklog/triage/{_NEED}.jsonl"]
    assert git(worktree, "log", "-1", "--format=%an", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ae", head).strip() == "tasklog@localhost"
    assert git(worktree, "log", "-1", "--format=%cn", head).strip() == "eng-agent task log"
    assert git(worktree, "log", "-1", "--format=%ce", head).strip() == "tasklog@localhost"

    # A second commit of the unchanged file is refused with exit 3 and no new commit.
    assert cli.main(["commit", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.REFUSED
    assert _head(worktree) == head

    # TLC008 widened: staging the second need's file by hand passes for that need and fails for the first.
    git(worktree, "add", "--", second.relative_to(worktree).as_posix())
    assert cli.main(["check", "--staged", "--need", _NEED_B], workspace=repo, clock=_CLOCK) == ExitCode.OK
    assert {f.code for f in check.check_staged(worktree, [], [_NEED])} == {"TLC008"}
    git(worktree, "restore", "--staged", "--", second.relative_to(worktree).as_posix())

    # A staged stray refuses the commit and leaves HEAD unchanged.
    (worktree / "tasklog" / "README.md").write_text("Staged by hand\n", encoding="utf-8")
    git(worktree, "add", "--", "tasklog/README.md")
    assert cli.main(["commit", "--need", _NEED_B], workspace=repo, clock=_CLOCK) == ExitCode.REFUSED
    assert _head(worktree) == head
    git(worktree, "restore", "--staged", "--", "tasklog/README.md")

    # An unknown need exits NOT_FOUND and commits nothing.
    assert cli.main(["commit", "--need", "need_01NOWHERE_1"], workspace=repo, clock=_CLOCK) == ExitCode.NOT_FOUND
    assert _head(worktree) == head


def test_withhold_need_in_triage_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC38: the span is replaced in the triage line, `withheld_after` appended, one triage-subject commit."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _task_with_need(worktree, locks, _TASK, _NEED)
    public_en = f"A workflow using {_AWS_KEY} for access to drawings."
    triage_file = _write_triage(worktree, locks, _NEED, public_en)
    assert cli.main(["commit", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.OK
    before_lines = [line for line in triage_file.read_bytes().split(b"\n") if line]

    code = cli.main(
        ["withhold", "--need", _NEED, "--seq", "1", "--field", "public_en", "--rule", _RULE, "--reason", _REASON],
        workspace=repo,
        clock=_CLOCK,
    )
    assert code == ExitCode.OK
    head = _head(worktree)
    assert _subject(worktree, head) == f"docs(tasklog): triage {_NEED}"
    assert _names(worktree, head) == [f"tasklog/triage/{_NEED}.jsonl"]
    marker = f"<withheld:{_RULE}:{_sha(_AWS_KEY.encode('utf-8'))[:12]}>"
    after_lines = [line for line in triage_file.read_bytes().split(b"\n") if line]
    assert len(after_lines) == len(before_lines) + 1
    changed = json.loads(after_lines[0])
    assert changed["public_en"] == public_en.replace(_AWS_KEY, marker)
    assert _AWS_KEY not in after_lines[0].decode("utf-8")
    assert changed["public_en_sha256"] == json.loads(before_lines[0])["public_en_sha256"]
    assert changed["seq"] == 1
    assert changed["prev_sha256"] == json.loads(before_lines[0])["prev_sha256"]
    withheld = json.loads(after_lines[1])
    assert withheld["kind"] == "withheld_after"
    assert withheld["schema"] == "harness.tasklog_triage/1"
    assert withheld["by"] == "harness"
    assert withheld["target_seq"] == 1
    assert withheld["field"] == "public_en"
    assert withheld["rule"] == _RULE
    assert withheld["span_sha256"] == _sha(_AWS_KEY.encode("utf-8"))
    assert withheld["line_sha256_before"] == _sha(before_lines[0] + b"\n")
    codes = {f.code for f in check.check_triage_file(worktree, triage_file)}
    assert "TLC001" not in codes
    assert cli.main(["check", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.OK

    # A second withhold of a missing seq is refused writing nothing; any other edit breaks TLC001.
    before = triage_file.read_bytes()
    assert (
        cli.main(
            ["withhold", "--need", _NEED, "--seq", "9", "--field", "public_en", "--rule", _RULE, "--reason", _REASON],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.REFUSED
    )
    assert triage_file.read_bytes() == before
    assert _head(worktree) == head
    triage_file.write_bytes(before.replace(b"drawings", b"drawings!", 1))
    assert "TLC001" in {f.code for f in check.check_triage_file(worktree, triage_file)}


def test_check_tlc001_triage_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC38: TLC001 checks the triage chain and seq, and an invalid line, as it checks `records.jsonl`."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _task_with_need(worktree, locks, _TASK, _NEED)
    triage_file = _write_triage(worktree, locks, _NEED, "A workflow that builds a model from drawings.")
    reply = tmp_path / "reply.txt"
    reply.write_text("Release approved.\n", encoding="utf-8")
    assert cli.main(["release-public", _NEED, "--reply-file", str(reply)], workspace=repo, clock=_CLOCK) == ExitCode.OK

    findings = check.check_triage_file(worktree, triage_file)
    assert "TLC001" not in {f.code for f in findings}
    assert cli.main(["check", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.OK

    # A broken link to the line before is one TLC001 finding.
    raw = triage_file.read_bytes()
    lines = [line for line in raw.split(b"\n") if line]
    second = json.loads(lines[1])
    second["prev_sha256"] = _ZERO_SHA
    broken = lines[0] + b"\n" + canonical_json(second) + b"\n"
    triage_file.write_bytes(broken)
    findings = check.check_triage_file(worktree, triage_file)
    assert "TLC001" in {f.code for f in findings}
    assert cli.main(["check", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.JOURNAL_INTEGRITY

    # A line that is not a triage line is one TLC001 finding.
    triage_file.write_bytes(raw + b"{}\n")
    assert "TLC001" in {f.code for f in check.check_triage_file(worktree, triage_file)}


def test_check_tlc009_triage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC38: TLC009 re-runs the guard over triage lines, naming field and rule without echoing the span."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    check = _check_module()
    repo, worktree = make_commit_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    _task_with_need(worktree, locks, _TASK, _NEED)
    public_en = f"A workflow using {_AWS_KEY} for access to drawings."
    triage_file = _write_triage(worktree, locks, _NEED, public_en)

    findings = check.check_triage_file(worktree, triage_file)
    codes = {f.code for f in findings}
    assert "TLC009" in codes
    assert "TLC001" not in codes
    detail = " ".join(f.detail for f in findings if f.code == "TLC009")
    assert "public_en" in detail
    assert _RULE in detail
    assert _AWS_KEY not in detail
    assert cli.main(["check", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.REFUSED

    # Withholding the span makes the guard re-run clean.
    assert (
        cli.main(
            ["withhold", "--need", _NEED, "--seq", "1", "--field", "public_en", "--rule", _RULE, "--reason", _REASON],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    findings = check.check_triage_file(worktree, triage_file)
    assert "TLC009" not in {f.code for f in findings}
    assert cli.main(["check", "--need", _NEED], workspace=repo, clock=_CLOCK) == ExitCode.OK
