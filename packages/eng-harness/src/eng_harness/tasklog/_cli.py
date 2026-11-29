"""Task-log command module, part 1: status, open, said, note, close, render stub (spec 0015 4.5.1, AC3, AC15, AC31)."""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eng_contract.canonical import canonical_json
from eng_contract.ids import Clock, IdSource, SystemClock, SystemIdSource
from pydantic import TypeAdapter

from eng_harness import __version__
from eng_harness.cli._config import TasklogSection, load_config, resolve_config_path
from eng_harness.cli._exit import ExitCode
from eng_harness.errors import RunLocked
from eng_harness.tasklog._guard import GuardRefusalError, guard_record
from eng_harness.tasklog._hook import HookInstallError, install_hook, is_hook_in_place, shipped_hook_sha256
from eng_harness.tasklog._ids import new_task_id
from eng_harness.tasklog._pushconf import PushFileError, default_push_file, read_push_file
from eng_harness.tasklog._records import (
    AgentInfo,
    Narration,
    OwnerWords,
    SessionInfo,
    TaskClosed,
    TaskOpened,
    TaskRecord,
)
from eng_harness.tasklog._store import (
    ClosedTaskError,
    TasklogFullError,
    append_record,
)
from eng_harness.tasklog._worktree import _git

__all__ = ["build_parser", "main"]

_TASKLOG_SUBCOMMANDS = (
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
)

_ZERO_SHA256 = "0" * 64
_BOM_BYTES = b"\xef\xbb\xbf"
_RECORDS_ADAPTER = TypeAdapter(TaskRecord)
_DEFAULT_AGENT_TOOL = "agent"


def _now_utc_str(clock: Clock) -> str:
    """Format current UTC time as YYYY-MM-DDTHH:MM:SSZ for task records."""
    ms = clock.now_ms()
    seconds = ms // 1000
    dt = datetime.datetime.fromtimestamp(seconds, tz=datetime.UTC)
    return dt.isoformat().replace("+00:00", "Z")  # culture-invariant: no strftime (tests/rules)


def _resolve_repo_commit(repo_root: Path) -> str:
    """Resolve HEAD commit SHA of repo_root, or 40 zeros if unavailable."""
    res = _git(repo_root, "rev-parse", "HEAD")  # the one read-only git helper of the task log (spec 0015 §2)
    out = res.stdout.strip()
    if res.returncode == 0 and len(out) == 40:
        return out
    return "0" * 40


def _read_said_input(said_file: str | None, said_stdin: bool) -> str:
    """Read said input with strict UTF-8 checking, stripping leading BOM (spec 0015 AC3, 4.5.2)."""
    if said_file is not None:
        raw_bytes = Path(said_file).read_bytes()
    elif said_stdin:
        raw_bytes = sys.stdin.buffer.read()
    else:
        raise ValueError("Either said_file or said_stdin must be provided")

    if raw_bytes.startswith(_BOM_BYTES):
        raw_bytes = raw_bytes[len(_BOM_BYTES) :]

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as err:
        raise ValueError("Invalid UTF-8 encoding in input") from err

    if "\ufffd" in text:
        raise ValueError("Unicode replacement character U+FFFD present in input")

    return text


def _records_path(worktree: Path, task_id: str, at_str: str) -> Path:
    """Resolve path to tasklog/tasks/<yyyy>/<mm>/<task_id>/records.jsonl."""
    dt = datetime.datetime.strptime(at_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    yyyy = f"{dt.year:04d}"
    mm = f"{dt.month:02d}"
    return worktree / "tasklog" / "tasks" / yyyy / mm / task_id / "records.jsonl"


def _current_json_path(workspace: Path) -> Path:
    """Path to .eng/tasklog/current.json."""
    return workspace / ".eng" / "tasklog" / "current.json"


def _locks_dir_path(workspace: Path) -> Path:
    """Path to .eng/tasklog/locks/."""
    return workspace / ".eng" / "tasklog" / "locks"


def _resolve_task_id(explicit: str | None, workspace: Path) -> str:
    """Resolve task ID: --task, else ENG_TASK_ID, else current.json."""
    if explicit:
        return explicit
    from_env = os.environ.get("ENG_TASK_ID")
    if from_env:
        return from_env
    curr = _current_json_path(workspace)
    if curr.is_file():
        try:
            data = json.loads(curr.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "task_id" in data:
                return str(data["task_id"])
        except OSError, json.JSONDecodeError:
            pass
    raise ValueError("No open task: specify --task, ENG_TASK_ID, or open a task")


def _read_task_records(records_file: Path) -> list[TaskRecord]:
    """Read all records from a records.jsonl file."""
    if not records_file.is_file():
        return []
    records: list[TaskRecord] = []
    for line in records_file.read_bytes().split(b"\n"):
        if line.strip():
            records.append(_RECORDS_ADAPTER.validate_json(line))
    return records


def _find_task_file(worktree: Path, task_id: str) -> Path | None:
    """Find records.jsonl for task_id under worktree/tasklog/tasks."""
    tasks_dir = worktree / "tasklog" / "tasks"
    if not tasks_dir.is_dir():
        return None
    matches = list(tasks_dir.glob(f"*/*/{task_id}/records.jsonl"))
    if matches:
        return matches[0]
    return None


def _add_common_options(subparser: argparse.ArgumentParser) -> None:
    """Add options common across subcommands, such as --json."""
    subparser.add_argument("--json", action="store_true", default=False, help="Output one JSON line")


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for eng_harness.tasklog (spec 0015 section 4.5.1, AC31)."""
    parser = argparse.ArgumentParser(
        prog="python -m eng_harness.tasklog",
        description="The task log: records and triage for runs (spec 0015).",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to harness.toml")
    parser.add_argument("--json", action="store_true", default=False, help="Output one JSON line")

    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # 1. status
    p_status = subparsers.add_parser("status", help="Show task log status")
    _add_common_options(p_status)

    # 2. open
    p_open = subparsers.add_parser("open", help="Open a new task log")
    _add_common_options(p_open)
    g_open = p_open.add_mutually_exclusive_group(required=True)
    g_open.add_argument("--said-file", type=str, default=None, help="Input file path for request")
    g_open.add_argument("--said-stdin", action="store_true", default=False, help="Read request from stdin")
    p_open.add_argument("--lang", type=str, required=True, help="Language code (e.g. ar, en)")
    p_open.add_argument("--title", type=str, required=True, help="Title in English")
    p_open.add_argument("--continues", type=str, default=None, help="Task ID this continues")
    p_open.add_argument("--project-label", type=str, default=None, help="Optional project label")
    p_open.add_argument("--transcript-sha256", type=str, default=None, help="Optional transcript hash")
    p_open.add_argument("--tool-session-id", type=str, default=None, help="Optional session id")

    # 3. said
    p_said = subparsers.add_parser("said", help="Record owner words")
    _add_common_options(p_said)
    p_said.add_argument("--task", type=str, default=None, help="Task ID")
    p_said.add_argument(
        "--role",
        type=str,
        required=True,
        choices=["request", "correction", "clarification", "answer"],
        help="Owner role",
    )
    g_said = p_said.add_mutually_exclusive_group(required=True)
    g_said.add_argument("--said-file", type=str, default=None, help="Input file path")
    g_said.add_argument("--said-stdin", action="store_true", default=False, help="Read from stdin")
    p_said.add_argument("--lang", type=str, required=True, help="Language code")
    p_said.add_argument("--gloss", type=str, default=None, help="Optional English gloss")

    # 4. note
    p_note = subparsers.add_parser("note", help="Record narration")
    _add_common_options(p_note)
    p_note.add_argument("--task", type=str, default=None, help="Task ID")
    p_note.add_argument("--text", type=str, required=True, help="Narration text in English")

    # 5. search
    p_search = subparsers.add_parser("search", help="Record search")
    _add_common_options(p_search)
    p_search.add_argument("--task", type=str, default=None, help="Task ID")
    p_search.add_argument("--for", dest="for_en", type=str, default=None, help="What was searched for")
    p_search.add_argument("--where", type=str, default=None, help="Where searched")
    p_search.add_argument("--result", type=str, default=None, help="Result")
    p_search.add_argument("--detail", type=str, default=None, help="Detail in English")
    p_search.add_argument("--ref", action="append", default=[], help="References")

    # 6. missing
    p_missing = subparsers.add_parser("missing", help="Record missing capability")
    _add_common_options(p_missing)
    p_missing.add_argument("--task", type=str, default=None, help="Task ID")
    p_missing.add_argument("--category", type=str, default=None, help="Need category")
    p_missing.add_argument("--need", type=str, default=None, help="Need description in English")
    p_missing.add_argument("--target", type=str, default=None, help="Target")
    p_missing.add_argument("--gap-id", type=str, default=None, help="Gap ID")
    p_missing.add_argument("--code", type=str, default=None, help="Error code")
    p_missing.add_argument("--evidence", action="append", default=[], help="Evidence items")
    p_missing.add_argument("--blocking", action="store_true", default=False, help="Whether need is blocking")
    p_missing.add_argument("--words-ref", type=str, default=None, help="Words reference")

    # 7. refused
    p_refused = subparsers.add_parser("refused", help="Record run refusal")
    _add_common_options(p_refused)
    p_refused.add_argument("--task", type=str, default=None, help="Task ID")
    p_refused.add_argument("--workflow", type=str, default=None, help="Workflow")
    p_refused.add_argument("--exit-code", type=int, default=None, help="Exit code")
    p_refused.add_argument("--code", type=str, default=None, help="Contract code")
    p_refused.add_argument("--missing", action="append", default=[], help="Missing basis paths")

    # 8. instead
    p_instead = subparsers.add_parser("instead", help="Record did instead")
    _add_common_options(p_instead)
    p_instead.add_argument("--task", type=str, default=None, help="Task ID")
    p_instead.add_argument("--way", type=str, default=None, help="Way")
    p_instead.add_argument("--text", type=str, default=None, help="Text in English")
    p_instead.add_argument("--ref", action="append", default=[], help="References")

    # 9. problem
    p_problem = subparsers.add_parser("problem", help="Record problem defect")
    _add_common_options(p_problem)
    p_problem.add_argument("--task", type=str, default=None, help="Task ID")
    p_problem.add_argument("--text", type=str, default=None, help="Problem text in English")
    p_problem.add_argument("--evidence", action="append", default=[], help="Evidence items")

    # 10. handoff
    p_handoff = subparsers.add_parser("handoff", help="Record session handoff")
    _add_common_options(p_handoff)
    p_handoff.add_argument("--task", type=str, default=None, help="Task ID")
    p_handoff.add_argument("--to", type=str, default=None, help="Handoff destination")
    p_handoff.add_argument("--done", type=str, default=None, help="Done in English")
    p_handoff.add_argument("--left", type=str, default=None, help="Left in English")
    p_handoff.add_argument("--why", type=str, default=None, help="Why in English")

    # 11. add
    p_add = subparsers.add_parser("add", help="Add batch records")
    _add_common_options(p_add)
    p_add.add_argument("--task", type=str, default=None, help="Task ID")
    p_add.add_argument("--batch", type=str, default=None, help="Batch JSON lines file or -")

    # 12. attach-run
    p_attach = subparsers.add_parser("attach-run", help="Attach completed run to task")
    _add_common_options(p_attach)
    p_attach.add_argument("--task", type=str, default=None, help="Task ID")
    p_attach.add_argument("--run", type=str, default=None, help="Run ID")

    # 13. close
    p_close = subparsers.add_parser("close", help="Close a task")
    _add_common_options(p_close)
    p_close.add_argument("--task", type=str, default=None, help="Task ID")
    p_close.add_argument(
        "--status",
        type=str,
        required=True,
        choices=["DONE", "DONE_WITH_CONCERNS", "BLOCKED", "NEEDS_CONTEXT", "WITHDRAWN"],
        help="Task close status",
    )
    p_close.add_argument("--summary", type=str, required=True, help="Summary in English")
    p_close.add_argument("--next", dest="next_en", type=str, default=None, help="Next in English")

    # 14. render
    p_render = subparsers.add_parser("render", help="Render STORY.md")
    _add_common_options(p_render)
    p_render.add_argument("--task", type=str, default=None, help="Task ID")
    p_render.add_argument("--all", action="store_true", default=False, help="Render all tasks")

    # 15. check
    p_check = subparsers.add_parser("check", help="Run completeness checks")
    _add_common_options(p_check)
    p_check.add_argument("--task", type=str, default=None, help="Task ID")
    p_check.add_argument("--all", action="store_true", default=False, help="Check all tasks")
    p_check.add_argument("--session", type=str, default=None, help="Session since")
    p_check.add_argument("--staged", action="store_true", default=False, help="Check staged changes")
    p_check.add_argument("--unpushed", action="store_true", default=False, help="Check unpushed commits")

    # 16. commit
    p_commit = subparsers.add_parser("commit", help="Commit log records")
    _add_common_options(p_commit)
    p_commit.add_argument("--task", action="append", default=[], help="Task ID")
    p_commit.add_argument("--need", action="append", default=[], help="Need ID")

    # 17. install-hook
    p_install = subparsers.add_parser("install-hook", help="Install pre-push hook")
    _add_common_options(p_install)

    # 18. push
    p_push = subparsers.add_parser("push", help="Push log commits")
    _add_common_options(p_push)

    # 19. withhold
    p_withhold = subparsers.add_parser("withhold", help="Withhold sensitive span")
    _add_common_options(p_withhold)
    p_withhold.add_argument("--task", type=str, default=None, help="Task ID")
    p_withhold.add_argument("--need", type=str, default=None, help="Need ID")
    p_withhold.add_argument("--seq", type=int, default=None, help="Sequence number")
    p_withhold.add_argument("--field", type=str, default=None, help="Field name")
    p_withhold.add_argument("--rule", type=str, default=None, help="Rule name")
    p_withhold.add_argument("--reason", type=str, default=None, help="Reason in English")

    # 20. needs
    p_needs = subparsers.add_parser("needs", help="List needs")
    _add_common_options(p_needs)
    p_needs.add_argument("--state", type=str, choices=["untriaged", "triaged", "answered"], default=None)

    # 21. triage
    p_triage = subparsers.add_parser("triage", help="Triage a need")
    _add_common_options(p_triage)
    p_triage.add_argument("need_id", metavar="NEED", nargs="?", default=None, help="Need ID")
    p_triage.add_argument(
        "--outcome",
        type=str,
        choices=["new_spec", "covered", "host_limitation", "out_of_scope", "duplicate", "defect"],
        default=None,
    )
    p_triage.add_argument("--public-en", type=str, default=None, help="Public description in English")
    p_triage.add_argument("--work-item", type=str, default=None, help="Work item B-n")
    p_triage.add_argument("--issue", type=str, default=None, help="Issue number")
    p_triage.add_argument("--spec", type=str, default=None, help="Spec path")
    p_triage.add_argument("--plan", type=str, default=None, help="Plan path")
    p_triage.add_argument("--duplicate-of", type=str, default=None, help="Duplicate of need ID")

    # 22. release-public
    p_release = subparsers.add_parser("release-public", help="Release public need description")
    _add_common_options(p_release)
    p_release.add_argument("need_id", metavar="NEED", nargs="?", default=None, help="Need ID")
    p_release.add_argument("--reply-file", type=str, default=None, help="Reply file path")

    # 23. answered
    p_answered = subparsers.add_parser("answered", help="Mark need answered")
    _add_common_options(p_answered)
    p_answered.add_argument("need_id", metavar="NEED", nargs="?", default=None, help="Need ID")
    p_answered.add_argument("--release", type=str, default=None, help="Release DIST==VER")
    p_answered.add_argument("--commit", type=str, default=None, help="Commit SHA")

    # 24. digest
    p_digest = subparsers.add_parser("digest", help="Digest of released needs")
    _add_common_options(p_digest)
    p_digest.add_argument("--since", type=str, default=None, help="Since date")

    # 25. export
    p_export = subparsers.add_parser("export", help="Export sanitized task logs")
    _add_common_options(p_export)
    p_export.add_argument("--policy", type=str, default=None, help="Policy")
    p_export.add_argument("--out", type=str, default=None, help="Output directory")

    return parser


def _cmd_status(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle status command (spec 0015 section 4.5.1)."""
    curr = _current_json_path(workspace)
    curr_task: str | None = None
    if curr.is_file():
        try:
            data = json.loads(curr.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                curr_task = data.get("task_id")
        except OSError, json.JSONDecodeError:
            pass

    push_allowed = False
    try:
        push_conf = read_push_file(default_push_file())
        push_allowed = push_conf.push
    except PushFileError:
        push_allowed = False

    hook_in_place = is_hook_in_place(workspace)
    hook_sha256 = shipped_hook_sha256()

    payload: dict[str, Any] = {
        "open_task": curr_task,
        "policy": cfg.policy,
        "push_allowed": push_allowed,
        "integration_branch": cfg.integration_branch,
        "hook_in_place": hook_in_place,
        "hook_sha256": hook_sha256,
    }

    if args.json:
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        open_desc = curr_task or "none"
        sys.stdout.write(
            f"tasklog: open={open_desc} policy={cfg.policy} push={push_allowed}"
            f" branch={cfg.integration_branch} hook_in_place={hook_in_place} hook_sha256={hook_sha256}\n"
        )
    return ExitCode.OK


def _cmd_open(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
    ids: IdSource,
) -> int:
    """Handle open command (spec 0015 AC3, AC15, 4.5.1)."""
    try:
        raw_text = _read_said_input(args.said_file, args.said_stdin)
    except ValueError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    task_id = new_task_id(ids)
    at_str = _now_utc_str(clock)
    worktree = Path(cfg.worktree) if cfg.worktree else workspace / ".eng" / "tasklog" / "worktree"
    records_file = _records_path(worktree, task_id, at_str)
    locks_dir = _locks_dir_path(workspace)
    repo_commit = _resolve_repo_commit(workspace)

    tool_name = cfg.agent or _DEFAULT_AGENT_TOOL
    agent_info = AgentInfo(tool=tool_name)
    session_info = SessionInfo(
        place="local",
        tool_session_id=args.tool_session_id,
        transcript_sha256=args.transcript_sha256,
    )

    t_opened = TaskOpened(
        schema="harness.tasklog_record/1",
        task_id=task_id,
        seq=1,
        at=at_str,
        by=f"agent:{tool_name}",
        policy=cfg.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="task_opened",
        title_en=args.title,
        agent=agent_info,
        session=session_info,
        repo_commit=repo_commit,
        integration_branch=cfg.integration_branch,
        harness_version=__version__,
        continues=args.continues,
        project_label=args.project_label,
    )

    text_bytes = raw_text.encode("utf-8")
    text_hash = hashlib.sha256(text_bytes).hexdigest()

    ow_words = OwnerWords(
        schema="harness.tasklog_record/1",
        task_id=task_id,
        seq=2,
        at=at_str,
        by=f"agent:{tool_name}",
        policy=cfg.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="owner_words",
        role="request",
        lang=args.lang,
        text=raw_text,
        text_sha256=text_hash,
    )

    try:
        guarded_topened = guard_record(t_opened)
        guarded_ow = guard_record(ow_words)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    try:
        append_record(records_file, locks_dir, guarded_topened)
        stored_ow = append_record(records_file, locks_dir, guarded_ow)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except TasklogFullError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except ClosedTaskError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    curr = _current_json_path(workspace)
    curr.parent.mkdir(parents=True, exist_ok=True)
    curr.write_bytes(canonical_json({"task_id": task_id, "opened_at": at_str}) + b"\n")

    if not isinstance(stored_ow, OwnerWords):
        raise TypeError("the store returned a record that is not owner words")
    stored_text = stored_ow.text
    stored_hash = stored_ow.text_sha256

    if args.json:
        payload = {
            "task_id": task_id,
            "text": stored_text,
            "text_sha256": stored_hash,
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{task_id} {stored_hash} {stored_text}\n")

    return ExitCode.OK


def _cmd_said(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle said command (spec 0015 AC3, 4.5.1)."""
    try:
        raw_text = _read_said_input(args.said_file, args.said_stdin)
    except ValueError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    try:
        task_id = _resolve_task_id(args.task, workspace)
    except ValueError as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE

    worktree = Path(cfg.worktree) if cfg.worktree else workspace / ".eng" / "tasklog" / "worktree"
    task_file = _find_task_file(worktree, task_id)
    if task_file is None:
        sys.stderr.write(f"not found: task {task_id}\n")
        return ExitCode.NOT_FOUND

    at_str = _now_utc_str(clock)
    tool_name = cfg.agent or _DEFAULT_AGENT_TOOL
    text_bytes = raw_text.encode("utf-8")
    text_hash = hashlib.sha256(text_bytes).hexdigest()

    ow_words = OwnerWords(
        schema="harness.tasklog_record/1",
        task_id=task_id,
        seq=1,
        at=at_str,
        by=f"agent:{tool_name}",
        policy=cfg.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="owner_words",
        role=args.role,
        lang=args.lang,
        text=raw_text,
        text_sha256=text_hash,
        gloss_en=args.gloss,
    )

    try:
        guarded_words = guard_record(ow_words)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    locks_dir = _locks_dir_path(workspace)
    try:
        stored = append_record(task_file, locks_dir, guarded_words)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except ClosedTaskError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except TasklogFullError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    if not isinstance(stored, OwnerWords):
        raise TypeError("the store returned a record that is not owner words")
    if args.json:
        payload = {
            "task_id": task_id,
            "seq": stored.seq,
            "text": stored.text,
            "text_sha256": stored.text_sha256,
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{task_id} #{stored.seq} {stored.text_sha256}\n")

    return ExitCode.OK


def _cmd_note(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle note command (spec 0015 4.5.1)."""
    try:
        task_id = _resolve_task_id(args.task, workspace)
    except ValueError as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE

    worktree = Path(cfg.worktree) if cfg.worktree else workspace / ".eng" / "tasklog" / "worktree"
    task_file = _find_task_file(worktree, task_id)
    if task_file is None:
        sys.stderr.write(f"not found: task {task_id}\n")
        return ExitCode.NOT_FOUND

    at_str = _now_utc_str(clock)
    tool_name = cfg.agent or _DEFAULT_AGENT_TOOL

    narration = Narration(
        schema="harness.tasklog_record/1",
        task_id=task_id,
        seq=1,
        at=at_str,
        by=f"agent:{tool_name}",
        policy=cfg.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="narration",
        text_en=args.text,
    )

    try:
        guarded_narration = guard_record(narration)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    locks_dir = _locks_dir_path(workspace)
    try:
        stored = append_record(task_file, locks_dir, guarded_narration)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except ClosedTaskError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except TasklogFullError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    if args.json:
        payload = {"task_id": task_id, "seq": stored.seq}
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{task_id} #{stored.seq}\n")

    return ExitCode.OK


def _cmd_close(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle close command (spec 0015 4.5.1)."""
    try:
        task_id = _resolve_task_id(args.task, workspace)
    except ValueError as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE

    worktree = Path(cfg.worktree) if cfg.worktree else workspace / ".eng" / "tasklog" / "worktree"
    task_file = _find_task_file(worktree, task_id)
    if task_file is None:
        sys.stderr.write(f"not found: task {task_id}\n")
        return ExitCode.NOT_FOUND

    at_str = _now_utc_str(clock)
    tool_name = cfg.agent or _DEFAULT_AGENT_TOOL

    t_closed = TaskClosed(
        schema="harness.tasklog_record/1",
        task_id=task_id,
        seq=1,
        at=at_str,
        by=f"agent:{tool_name}",
        policy=cfg.policy,
        redactions=[],
        prev_sha256=_ZERO_SHA256,
        kind="task_closed",
        status=args.status,
        summary_en=args.summary,
        open_needs=[],
        next_en=args.next_en,
    )

    try:
        guarded_closed = guard_record(t_closed)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    locks_dir = _locks_dir_path(workspace)
    try:
        append_record(task_file, locks_dir, guarded_closed)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except ClosedTaskError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except TasklogFullError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    curr = _current_json_path(workspace)
    if curr.is_file():
        try:
            curr_data = json.loads(curr.read_text(encoding="utf-8"))
            if isinstance(curr_data, dict) and curr_data.get("task_id") == task_id:
                curr.unlink()
        except OSError, json.JSONDecodeError:
            pass

    if args.json:
        payload = {"task_id": task_id, "status": args.status}
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{task_id} closed {args.status}\n")

    return ExitCode.OK


def _cmd_render(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Stub for render command (plan T4b stub, T6 will implement)."""
    sys.stdout.write("render stub: STORY.md\n")
    return ExitCode.OK


def _cmd_install_hook(
    args: argparse.Namespace,
    workspace: Path,
) -> int:
    """Handle install-hook command (spec 0015 section 4.5.1, 4.7, AC35)."""
    try:
        hook_path = install_hook(workspace)
    except HookInstallError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    hook_sha256 = shipped_hook_sha256()
    if args.json:
        payload = {"hook_path": str(hook_path), "hook_sha256": hook_sha256}
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"installed pre-push hook at {hook_path} sha256={hook_sha256}\n")
    return ExitCode.OK


def main(
    argv: Sequence[str] | None = None,
    *,
    workspace: Path | None = None,
    clock: Clock | None = None,
    ids: IdSource | None = None,
) -> int:
    """CLI entry point for eng_harness.tasklog (spec 0015 section 4.5.1)."""
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as err:
        return ExitCode.USAGE if err.code != 0 else ExitCode.OK

    effective_ws = workspace or Path.cwd()
    effective_clock = clock or SystemClock()
    effective_ids = ids or SystemIdSource(effective_clock)

    config_path = resolve_config_path(args.config, os.environ, effective_ws)
    config = load_config(config_path)
    cfg = config.tasklog
    if cfg is None:
        sys.stderr.write("no [tasklog] section in harness.toml\n")
        return ExitCode.USAGE

    sub = args.subcommand
    if sub == "status":
        return _cmd_status(args, effective_ws, cfg, effective_clock)
    if sub == "open":
        return _cmd_open(args, effective_ws, cfg, effective_clock, effective_ids)
    if sub == "said":
        return _cmd_said(args, effective_ws, cfg, effective_clock)
    if sub == "note":
        return _cmd_note(args, effective_ws, cfg, effective_clock)
    if sub == "close":
        return _cmd_close(args, effective_ws, cfg, effective_clock)
    if sub == "render":
        return _cmd_render(args, effective_ws, cfg, effective_clock)
    if sub == "install-hook":
        return _cmd_install_hook(args, effective_ws)

    sys.stderr.write(f"subcommand {sub} not yet implemented\n")
    return ExitCode.USAGE
