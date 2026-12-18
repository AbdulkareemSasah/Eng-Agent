"""Tests for `python -m eng_harness.tasklog` open, said, close and approval surface (spec 0015 AC3, AC15, AC31)."""

import hashlib
import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.cli._exit import ExitCode

_ARABIC_REQUEST = "من فضلك نفذ المطلوب"
_ARABIC_CORRECTION = "تصحيح: يرجى التحقق من الأرقام أولاً"
_TASKLOG_SUBCOMMANDS = [
    "status",
    "open",
    "said",
    "note",
    "search",
    "missing",
    "refused",
    "instead",
    "problem",
    "handoff",
    "add",
    "attach-run",
    "close",
    "render",
    "check",
    "commit",
    "install-hook",
    "push",
    "withhold",
    "needs",
    "triage",
    "release-public",
    "answered",
    "digest",
    "export",
]
_DISALLOWED_APPROVAL_TERMS = [
    "approve",
    "approval",
    "reject",
    "rejection",
    "signoff",
    "sign-off",
    "engineer",
]


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically so pytest collects tests before implementation exists."""
    module_name = "eng_harness.tasklog._cli"
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name:
            raise
        pytest.fail(f"Missing task-log CLI module: {module_name}", pytrace=False)


def _setup_repo(tmp_path: Path) -> Path:
    """Create a workspace root with minimal harness.toml containing [tasklog]."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    worktree = repo / ".eng" / "tasklog" / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    harness_toml = repo / "harness.toml"
    harness_toml.write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n",
        encoding="utf-8",
    )
    return repo


def test_said_file_strict_utf8(tmp_path: Path) -> None:
    """A said-file with invalid UTF-8 or U+FFFD exits 3; leading BOM is stripped and recorded (spec 0015 AC3, 4.5.2)."""
    cli = _cli_module()
    repo = _setup_repo(tmp_path)
    in_dir = repo / ".eng" / "tasklog" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)

    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-test-seed", clock)

    # 1. Invalid UTF-8 bytes (e.g. invalid continuation byte 0xFF) -> ExitCode.REFUSED (3)
    invalid_utf8_file = in_dir / "invalid.txt"
    invalid_utf8_file.write_bytes(b"\xff\xfe\x00\x12invalid")
    code_invalid = cli.main(
        ["open", "--said-file", str(invalid_utf8_file), "--lang", "ar", "--title", "Test invalid utf8"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_invalid == ExitCode.REFUSED

    # 2. U+FFFD (Unicode replacement character) present in file -> ExitCode.REFUSED (3)
    fffd_file = in_dir / "replacement.txt"
    fffd_file.write_text("Hello \ufffd world", encoding="utf-8")
    code_fffd = cli.main(
        ["open", "--said-file", str(fffd_file), "--lang", "en", "--title", "Test U+FFFD"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_fffd == ExitCode.REFUSED

    # 3. Leading BOM (b"\xef\xbb\xbf") is stripped from text and recorded -> ExitCode.OK (0)
    bom_file = in_dir / "with_bom.txt"
    raw_arabic = _ARABIC_REQUEST.encode("utf-8")
    bom_file.write_bytes(b"\xef\xbb\xbf" + raw_arabic)
    code_bom = cli.main(
        ["open", "--said-file", str(bom_file), "--lang", "ar", "--title", "Arabic request with BOM"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_bom == ExitCode.OK

    # 4. Strict UTF-8 verification for said sub-command
    invalid_said_file = in_dir / "said_invalid.txt"
    invalid_said_file.write_bytes(b"\x80\x81invalid")
    code_said_invalid = cli.main(
        ["said", "--role", "correction", "--said-file", str(invalid_said_file), "--lang", "ar"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_said_invalid == ExitCode.REFUSED


def test_open_echo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """open prints the task id and echoes the stored text and its hash (spec 0015 AC15, 4.5.1)."""
    cli = _cli_module()
    repo = _setup_repo(tmp_path)
    in_dir = repo / ".eng" / "tasklog" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)

    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-test-seed", clock)

    said_file = in_dir / "request.txt"
    text = _ARABIC_REQUEST
    text_bytes = text.encode("utf-8")
    expected_hash = hashlib.sha256(text_bytes).hexdigest()
    said_file.write_bytes(text_bytes)

    # Human-readable / text output check
    code_text = cli.main(
        ["open", "--said-file", str(said_file), "--lang", "ar", "--title", "Initial request"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_text == ExitCode.OK
    captured = capsys.readouterr()
    assert "task_" in captured.out
    assert text in captured.out
    assert expected_hash in captured.out

    # JSON output check (--json)
    said_file2 = in_dir / "request2.txt"
    said_file2.write_bytes(text_bytes)
    code_json = cli.main(
        ["open", "--said-file", str(said_file2), "--lang", "ar", "--title", "Second request", "--json"],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_json == ExitCode.OK
    captured_json = capsys.readouterr()
    data = json.loads(captured_json.out.strip())
    assert data["task_id"].startswith("task_")
    assert data["text"] == text
    assert data["text_sha256"] == expected_hash


def test_no_approval_surface() -> None:
    """No sub-command or option accepts an approval, rejection, sign-off or engineer name (spec 0015 AC31, 4.5.1)."""
    cli = _cli_module()

    # 1. Check top-level parser help
    parser = cli.build_parser()
    top_help = parser.format_help().lower()
    for term in _DISALLOWED_APPROVAL_TERMS:
        assert term not in top_help, f"disallowed approval term {term!r} found in top-level --help"

    # 2. Check each sub-command parser help
    subparsers_actions = [action for action in parser._actions if isinstance(action, cli.argparse._SubParsersAction)]
    assert subparsers_actions, "no subparsers found in tasklog parser"
    subparsers_map = subparsers_actions[0].choices

    for sub in _TASKLOG_SUBCOMMANDS:
        assert sub in subparsers_map, f"missing sub-command {sub} in tasklog parser"
        sub_parser = subparsers_map[sub]
        sub_help = sub_parser.format_help().lower()
        for term in _DISALLOWED_APPROVAL_TERMS:
            assert term not in sub_help, f"disallowed approval term {term!r} found in {sub} --help"
