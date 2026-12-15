"""Task-log command module, parts 1 and 2: status, open, said, note, search, missing, refused, instead, problem.

Also handoff, add --batch, close and the render stub (spec 0015 4.5.1, AC3, AC15 to AC19, AC31).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eng_contract.canonical import canonical_json
from eng_contract.errors import ContractError
from eng_contract.ids import Clock, IdSource, SystemClock, SystemIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import TypeAdapter, ValidationError

from eng_harness import __version__
from eng_harness._kinds import HARNESS_KINDS
from eng_harness._runlock import RunLock
from eng_harness.cli._config import TasklogSection, load_config, resolve_config_path
from eng_harness.cli._exit import ExitCode
from eng_harness.errors import JournalIntegrityError, RunLocked
from eng_harness.journal import JournalReader
from eng_harness.tasklog import _check
from eng_harness.tasklog._catalog import catalog_status
from eng_harness.tasklog._git import (
    _OPEN_STATUS,
    CommitError,
    build_commit_message,
    create_commit,
    stage_paths,
    staged_paths,
    task_subject,
    triage_subject,
    unpushed_commits,
    unstage_paths,
    withhold_subject,
)
from eng_harness.tasklog._guard import GuardRefusalError, guard_record, guard_triage_line
from eng_harness.tasklog._hook import (
    HookInstallError,
    hook_in_place_reason,
    install_hook,
    installed_hook_sha256,
    shipped_hook_sha256,
)
from eng_harness.tasklog._ids import new_need_id, new_task_id
from eng_harness.tasklog._needs import (
    NeedSummary,
    find_need,
    forbidden_terms,
    needs_inventory,
    read_triage_lines,
    task_records_for_need,
    triage_file_for,
)
from eng_harness.tasklog._push import PushRefusedError, push_log_commits
from eng_harness.tasklog._pushconf import PushFileError, default_push_file, read_push_file
from eng_harness.tasklog._records import (
    SEQ_MIN,
    AgentInfo,
    Answered,
    Narration,
    NotFound,
    OwnerWords,
    SessionInfo,
    TaskClosed,
    TaskOpened,
    TaskRecord,
    Triaged,
    TriageLine,
)
from eng_harness.tasklog._runfacts import derive_run_records, stored_last_seq
from eng_harness.tasklog._runneeds import derive_needs
from eng_harness.tasklog._store import (
    MAX_FILE_BYTES,
    ClosedTaskError,
    TasklogFullError,
    append_record,
    append_triage,
)
from eng_harness.tasklog._withhold import WithholdError, apply_withhold, apply_withhold_need
from eng_harness.tasklog._worktree import WorktreeRefusedError, _git, check_log_worktree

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
_RECORD_SCHEMA = "harness.tasklog_record/1"
"""Schema of a stored task record (spec 0015 4.3)."""
_COMMON_KEYS = frozenset({"schema", "task_id", "seq", "at", "by", "policy", "redactions", "prev_sha256"})
"""Fields the command fills itself; a batch line may not set them (spec 0015 4.5.1)."""
_BATCH_KINDS = frozenset({"narration", "searched", "not_found", "did_instead", "problem", "handoff"})
"""Kinds an agent may write through `add --batch` (spec 0015 4.5.1)."""
_TRIAGE_ADAPTER = TypeAdapter(TriageLine)
_NOT_AVAILABLE_CODE = "not available in this build"
"""Refusal code of a workflow this build lacks (spec 0015 4.3, AC18)."""
_REFUSAL_CATEGORIES = {
    "UNKNOWN_WORKFLOW": "no_workflow",
    "BASIS_INCOMPLETE": "value_without_source",
    _NOT_AVAILABLE_CODE: "harness_unavailable",
}
"""Refusal code to `not_found` category (spec 0015 4.5.1, AC18)."""
_DEFECT_EXIT_CODES = frozenset({int(ExitCode.JOURNAL_INTEGRITY), int(ExitCode.INTERNAL)})
"""Exit codes of a harness defect, recorded as `harness_defect` (spec 0015 4.3)."""
_FIRST_LINE = 1
"""Number of the first line of a batch file, used in usage messages."""
_ORDINAL_STEP = 1
"""Step between consecutive seq numbers and need ordinals (spec 0015 4.2)."""
_DEV_SESSION_PATTERN = re.compile(r"dev-session:.+")
"""A development-session identity: `dev-session:<work item>` (spec 0015 4.5.1)."""
_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
"""A UTC date, for `digest --since` and the `released_on` day (spec 0015 4.5.1)."""
_NEED_STATES = ("untriaged", "triaged", "answered")
"""The states `needs --state` filters by, in report order (spec 0015 4.5.1)."""
_LF = b"\n"
_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
"""Format of the `at` field of a record (spec 0015 4.3)."""
_SINCE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?")
"""A `check --session` date, or a full UTC time, compared with `at` as text (spec 0015 4.5.1)."""
_JOURNAL_CHECK = "TLC001"
"""The check whose failure exits with JOURNAL_INTEGRITY (spec 0015 6)."""
"""Line terminator of the log files: LF only (spec 0015 4.2)."""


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
    p_search.add_argument("--for", dest="for_en", type=str, required=True, help="What was searched for")
    p_search.add_argument("--where", type=str, required=True, help="Where searched")
    p_search.add_argument("--result", type=str, required=True, help="Result")
    p_search.add_argument("--detail", type=str, required=True, help="Detail in English")
    p_search.add_argument("--ref", action="append", default=[], help="References")

    # 6. missing
    p_missing = subparsers.add_parser("missing", help="Record missing capability")
    _add_common_options(p_missing)
    p_missing.add_argument("--task", type=str, default=None, help="Task ID")
    p_missing.add_argument("--category", type=str, required=True, help="Need category")
    p_missing.add_argument("--need", type=str, required=True, help="Need description in English")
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
    p_refused.add_argument("--workflow", type=str, required=True, help="Workflow")
    p_refused.add_argument("--exit-code", type=int, required=True, help="Exit code")
    p_refused.add_argument("--code", type=str, required=True, help="Contract code")
    p_refused.add_argument("--missing", action="append", default=[], help="Missing basis paths")

    # 8. instead
    p_instead = subparsers.add_parser("instead", help="Record did instead")
    _add_common_options(p_instead)
    p_instead.add_argument("--task", type=str, default=None, help="Task ID")
    p_instead.add_argument("--way", type=str, required=True, help="Way")
    p_instead.add_argument("--text", type=str, required=True, help="Text in English")
    p_instead.add_argument("--ref", action="append", default=[], help="References")

    # 9. problem
    p_problem = subparsers.add_parser("problem", help="Record problem defect")
    _add_common_options(p_problem)
    p_problem.add_argument("--task", type=str, default=None, help="Task ID")
    p_problem.add_argument("--text", type=str, required=True, help="Problem text in English")
    p_problem.add_argument("--evidence", action="append", default=[], help="Evidence items")

    # 10. handoff
    p_handoff = subparsers.add_parser("handoff", help="Record session handoff")
    _add_common_options(p_handoff)
    p_handoff.add_argument("--task", type=str, default=None, help="Task ID")
    p_handoff.add_argument("--to", type=str, required=True, help="Handoff destination")
    p_handoff.add_argument("--done", type=str, required=True, help="Done in English")
    p_handoff.add_argument("--left", type=str, required=True, help="Left in English")
    p_handoff.add_argument("--why", type=str, required=True, help="Why in English")

    # 11. add
    p_add = subparsers.add_parser("add", help="Add batch records")
    _add_common_options(p_add)
    p_add.add_argument("--task", type=str, default=None, help="Task ID")
    p_add.add_argument("--batch", type=str, required=True, help="Batch JSON lines file or -")

    # 12. attach-run
    p_attach = subparsers.add_parser("attach-run", help="Attach completed run to task")
    _add_common_options(p_attach)
    p_attach.add_argument("--task", type=str, default=None, help="Task ID")
    p_attach.add_argument("--run", type=str, required=True, help="Run ID")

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
    p_check.add_argument("--need", action="append", default=[], help="Need ID")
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
    p_triage.add_argument(
        "--as",
        dest="dev_as",
        type=str,
        default=None,
        help="Development-session identity (dev-session:<work item>)",
    )

    # 22. release-public
    p_release = subparsers.add_parser("release-public", help="Release public need description")
    _add_common_options(p_release)
    p_release.add_argument("need_id", metavar="NEED", nargs="?", default=None, help="Need ID")
    p_release.add_argument("--reply-file", type=str, default=None, help="Reply file path")
    p_release.add_argument(
        "--as",
        dest="dev_as",
        type=str,
        default=None,
        help="Development-session identity (dev-session:<work item>)",
    )

    # 23. answered
    p_answered = subparsers.add_parser("answered", help="Mark need answered")
    _add_common_options(p_answered)
    p_answered.add_argument("need_id", metavar="NEED", nargs="?", default=None, help="Need ID")
    p_answered.add_argument("--release", type=str, default=None, help="Release DIST==VER")
    p_answered.add_argument("--commit", type=str, default=None, help="Commit SHA")
    p_answered.add_argument(
        "--as",
        dest="dev_as",
        type=str,
        default=None,
        help="Development-session identity (dev-session:<work item>)",
    )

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

    hook_reason = hook_in_place_reason(workspace)
    hook_in_place = hook_reason is None
    hook_sha256 = shipped_hook_sha256()
    installed_sha256 = installed_hook_sha256(workspace)
    try:
        unpushed = list(unpushed_commits(_worktree_of(cfg, workspace), cfg.integration_branch))
    except CommitError:
        unpushed = []
    unattached = _check.unattached_run_ids(_worktree_of(cfg, workspace), workspace / "runs", cfg.since)

    payload: dict[str, Any] = {
        "open_task": curr_task,
        "policy": cfg.policy,
        "push_allowed": push_allowed,
        "integration_branch": cfg.integration_branch,
        "hook_in_place": hook_in_place,
        "hook_sha256": hook_sha256,
        "installed_hook_sha256": installed_sha256,
        "hook_reason": hook_reason,
        "unpushed": unpushed,
        "unattached_runs": unattached,
    }

    if args.json:
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        open_desc = curr_task or "none"
        listing = ",".join(unpushed) if unpushed else "none"
        orphans = ",".join(unattached) if unattached else "none"
        sys.stdout.write(
            f"tasklog: open={open_desc} policy={cfg.policy} push={push_allowed}"
            f" branch={cfg.integration_branch} hook_in_place={hook_in_place} hook_sha256={hook_sha256}"
            f" installed_hook_sha256={installed_sha256 or 'none'}"
            f" unattached_runs={orphans}\n"
        )
        if hook_reason is not None:
            sys.stdout.write(f"hook: {hook_reason}\n")
        sys.stdout.write(f"unpushed: {listing}\n")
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

    try:
        existing = _read_task_records(task_file)
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 task {task_id}: a line is not a valid task record\n")
        return ExitCode.JOURNAL_INTEGRITY

    at_str = _now_utc_str(clock)
    tool_name = cfg.agent or _DEFAULT_AGENT_TOOL
    open_needs = list(dict.fromkeys(record.need_id for record in existing if isinstance(record, NotFound)))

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
        open_needs=open_needs,
        next_en=args.next_en,
    )

    try:
        guarded_closed = guard_record(t_closed)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED

    refusals = _check.close_refusals([*existing, guarded_closed])
    if refusals:
        for finding in refusals:
            sys.stderr.write(f"refused: {finding.code} task {task_id}: {finding.detail}\n")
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


def _worktree_of(cfg: TasklogSection, workspace: Path) -> Path:
    """The log worktree: `[tasklog] worktree`, else `.eng/tasklog/worktree` (spec 0015 4.6)."""
    return Path(cfg.worktree) if cfg.worktree else workspace / ".eng" / "tasklog" / "worktree"


def _prepare_task(explicit: str | None, workspace: Path, cfg: TasklogSection) -> tuple[str, Path] | int:
    """Resolve the task and its records file, or the exit code after naming the reason (spec 0015 6)."""
    try:
        task_id = _resolve_task_id(explicit, workspace)
    except ValueError as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE
    task_file = _find_task_file(_worktree_of(cfg, workspace), task_id)
    if task_file is None:
        sys.stderr.write(f"not found: task {task_id}\n")
        return ExitCode.NOT_FOUND
    return task_id, task_file


def _base_fields(task_id: str, cfg: TasklogSection, clock: Clock) -> dict[str, Any]:
    """The common fields of an agent record; `seq` and `prev_sha256` are assigned at commit (spec 0015 4.3)."""
    return {
        "schema": _RECORD_SCHEMA,
        "task_id": task_id,
        "seq": SEQ_MIN,
        "at": _now_utc_str(clock),
        "by": f"agent:{cfg.agent or _DEFAULT_AGENT_TOOL}",
        "policy": cfg.policy,
        "redactions": [],
        "prev_sha256": _ZERO_SHA256,
    }


def _build_record(payload: dict[str, Any]) -> TaskRecord | None:
    """Validate `payload` as a task record; a refusal names failing fields, never their values (spec 0015 6)."""
    try:
        return _RECORDS_ADAPTER.validate_python(payload)
    except ValidationError as err:
        fields = ", ".join(".".join(str(part) for part in item["loc"]) or "record" for item in err.errors())
        sys.stderr.write(f"usage: invalid record field(s): {fields}\n")
        return None


def _append_all(task_file: Path, locks_dir: Path, task_id: str, records: list[TaskRecord]) -> list[TaskRecord]:
    """Append `records` under one task lock, chained as `append_record` chains them; all or none (spec 0015 4.2, AC19).

    The whole batch is sealed in memory and checked against the closed-task rule and the file cap before the one
    write, so a refusal leaves the file untouched.

    Raises:
        RunLocked: another writer holds the task's lock.
        ClosedTaskError: the task is closed.
        TasklogFullError: the batch would take the file past the cap.
    """
    lock_dir = locks_dir / task_id
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = RunLock(lock_dir)
    lock.acquire()
    try:
        raw = task_file.read_bytes() if task_file.is_file() else b""
        blobs = [blob for blob in raw.split(_LF) if blob]
        parsed = [_RECORDS_ADAPTER.validate_json(blob) for blob in blobs]
        if any(isinstance(past, TaskClosed) for past in parsed):
            raise ClosedTaskError(task_id, records[0].kind)
        if parsed:
            seq = parsed[-1].seq + _ORDINAL_STEP
            prev = hashlib.sha256(blobs[-1] + _LF).hexdigest()
        else:
            seq, prev = SEQ_MIN, _ZERO_SHA256
        stored: list[TaskRecord] = []
        lines: list[bytes] = []
        for record in records:
            sealed = record.model_copy(update={"seq": seq, "prev_sha256": prev})
            line = canonical_json(_RECORDS_ADAPTER.dump_python(sealed, mode="json")) + _LF
            stored.append(sealed)
            lines.append(line)
            prev = hashlib.sha256(line).hexdigest()
            seq += _ORDINAL_STEP
        if len(raw) + sum(len(line) for line in lines) > MAX_FILE_BYTES:
            raise TasklogFullError(task_file)
        task_file.parent.mkdir(parents=True, exist_ok=True)
        with task_file.open("ab") as handle:
            handle.write(b"".join(lines))
            handle.flush()
            os.fsync(handle.fileno())
        return stored
    finally:
        lock.release()


def _commit(task_id: str, task_file: Path, workspace: Path, records: list[TaskRecord]) -> list[TaskRecord] | int:
    """Guard every record, then append them all or none; the exit code on refusal (spec 0015 4.4, 6)."""
    try:
        guarded = [guard_record(record) for record in records]
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    try:
        return _append_all(task_file, _locks_dir_path(workspace), task_id, guarded)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except (ClosedTaskError, TasklogFullError) as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED


def _emit_seq(args: argparse.Namespace, task_id: str, seq: int) -> None:
    """Print the one-line result of a single-record command, or its JSON form with `--json`."""
    if args.json:
        sys.stdout.write(json.dumps({"task_id": task_id, "seq": seq}) + "\n")
    else:
        sys.stdout.write(f"{task_id} #{seq}\n")


def _append_single(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
    fields: dict[str, Any],
) -> int:
    """Append one agent record of the given fields to the task named by `--task` or the default (spec 0015 4.5.1)."""
    resolved = _prepare_task(args.task, workspace, cfg)
    if isinstance(resolved, int):
        return resolved
    task_id, task_file = resolved
    record = _build_record({**_base_fields(task_id, cfg, clock), **fields})
    if record is None:
        return ExitCode.USAGE
    stored = _commit(task_id, task_file, workspace, [record])
    if isinstance(stored, int):
        return stored
    _emit_seq(args, task_id, stored[0].seq)
    return ExitCode.OK


def _cmd_search(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle search: a `searched` record, with `catalog` read from this build (spec 0015 4.5.1, AC16)."""
    fields = {
        "kind": "searched",
        "for_en": args.for_en,
        "where": args.where,
        "result": args.result,
        "detail_en": args.detail,
        "refs": args.ref,
        "catalog": catalog_status(),
    }
    return _append_single(args, workspace, cfg, clock, fields)


def _next_need_id(task_file: Path, task_id: str) -> str:
    """The id of the task's next need: its ordinal follows the `not_found` records already written (spec 0015 4.2)."""
    existing = sum(1 for record in _read_task_records(task_file) if isinstance(record, NotFound))
    return new_need_id(task_id, existing + _ORDINAL_STEP)


def _release_of_need(triage_file: Path) -> str | None:
    """The release of the last `answered` line of a triage file, or None if unanswered (spec 0015 4.3.1)."""
    if not triage_file.is_file():
        return None
    release: str | None = None
    for blob in triage_file.read_bytes().split(_LF):
        if blob.strip():
            line = _TRIAGE_ADAPTER.validate_json(blob)
            if isinstance(line, Answered):
                release = line.release
    return release


def _matching_release(worktree: Path, category: str, target: str | None, gap_id: str | None) -> str | None:
    """The release of an answered need with the same category and the same target or gap id (spec 0015 4.5.1, AC17)."""
    tasks_dir = worktree / "tasklog" / "tasks"
    if not tasks_dir.is_dir():
        return None
    triage_dir = worktree / "tasklog" / "triage"
    for records_file in sorted(tasks_dir.glob("*/*/*/records.jsonl")):
        for past in _read_task_records(records_file):
            if not isinstance(past, NotFound) or past.category != category:
                continue
            same_target = target is not None and past.target == target
            same_gap = gap_id is not None and past.gap_id == gap_id
            if not (same_target or same_gap):
                continue
            release = _release_of_need(triage_dir / f"{past.need_id}.jsonl")
            if release is not None:
                return release
    return None


def _cmd_missing(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle missing: a `not_found` record, and the release of an answered match if one exists (spec 0015 AC17)."""
    resolved = _prepare_task(args.task, workspace, cfg)
    if isinstance(resolved, int):
        return resolved
    task_id, task_file = resolved
    need_id = _next_need_id(task_file, task_id)
    release = _matching_release(_worktree_of(cfg, workspace), args.category, args.target, args.gap_id)
    fields = {
        "kind": "not_found",
        "need_id": need_id,
        "category": args.category,
        "need_en": args.need,
        "target": args.target,
        "gap_id": args.gap_id,
        "code": args.code,
        "evidence": args.evidence,
        "blocking": args.blocking,
        "words_ref": args.words_ref,
    }
    record = _build_record({**_base_fields(task_id, cfg, clock), **fields})
    if record is None:
        return ExitCode.USAGE
    stored = _commit(task_id, task_file, workspace, [record])
    if isinstance(stored, int):
        return stored
    seq = stored[0].seq
    if args.json:
        payload = {"task_id": task_id, "seq": seq, "need_id": need_id, "answered_by": release}
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        hint = f" answered by {release}" if release is not None else ""
        sys.stdout.write(f"{task_id} #{seq} {need_id}{hint}\n")
    return ExitCode.OK


def _cmd_refused(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle refused: a `run_refused` record and the `not_found` it maps to, in one batch (spec 0015 AC18)."""
    resolved = _prepare_task(args.task, workspace, cfg)
    if isinstance(resolved, int):
        return resolved
    task_id, task_file = resolved
    if args.code in _REFUSAL_CATEGORIES:
        category = _REFUSAL_CATEGORIES[args.code]
    elif args.exit_code in _DEFECT_EXIT_CODES:
        category = "harness_defect"
    else:
        sys.stderr.write("usage: this refusal has no category (spec 0015 4.5.1)\n")
        return ExitCode.USAGE
    base = _base_fields(task_id, cfg, clock)
    run = _build_record(
        {
            **base,
            "kind": "run_refused",
            "workflow": args.workflow,
            "exit_code": args.exit_code,
            "code": args.code,
            "missing": args.missing,
            "message_en": f"Run of {args.workflow} refused with exit code {args.exit_code}.",
        }
    )
    need_id = _next_need_id(task_file, task_id)
    need = _build_record(
        {
            **base,
            "kind": "not_found",
            "need_id": need_id,
            "category": category,
            "need_en": f"Run of {args.workflow} refused: {category}.",
            "target": args.workflow,
            "code": args.code,
            "evidence": [],
            "blocking": True,
        }
    )
    if run is None or need is None:
        return ExitCode.USAGE
    stored = _commit(task_id, task_file, workspace, [run, need])
    if isinstance(stored, int):
        return stored
    if args.json:
        sys.stdout.write(json.dumps({"task_id": task_id, "seq": stored[0].seq, "need_id": need_id}) + "\n")
    else:
        sys.stdout.write(f"{task_id} #{stored[0].seq} {need_id}\n")
    return ExitCode.OK


def _cmd_instead(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle instead: a `did_instead` record (spec 0015 4.5.1)."""
    fields = {"kind": "did_instead", "way": args.way, "text_en": args.text, "refs": args.ref}
    return _append_single(args, workspace, cfg, clock, fields)


def _cmd_problem(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle problem: a `problem` record for a defect, not a missing capability (spec 0015 4.5.1)."""
    fields = {"kind": "problem", "text_en": args.text, "evidence": args.evidence}
    return _append_single(args, workspace, cfg, clock, fields)


def _cmd_handoff(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle handoff: a `handoff` record of what is done, left and why (spec 0015 4.5.1)."""
    fields = {"kind": "handoff", "to": args.to, "done_en": args.done, "left_en": args.left, "why_en": args.why}
    return _append_single(args, workspace, cfg, clock, fields)


def _cmd_add(args: argparse.Namespace, workspace: Path, cfg: TasklogSection, clock: Clock) -> int:
    """Handle add --batch: every JSON line becomes a record, all under one lock, or none (spec 0015 4.5.1, AC19)."""
    resolved = _prepare_task(args.task, workspace, cfg)
    if isinstance(resolved, int):
        return resolved
    task_id, task_file = resolved
    from_stdin = args.batch == "-"
    try:
        raw_text = _read_said_input(None if from_stdin else args.batch, from_stdin)
    except (OSError, ValueError) as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE
    base = _base_fields(task_id, cfg, clock)
    records: list[TaskRecord] = []
    for number, text in enumerate(raw_text.split("\n"), start=_FIRST_LINE):
        if not text.strip():
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            sys.stderr.write(f"usage: line {number} is not JSON\n")
            return ExitCode.USAGE
        kind = payload.get("kind") if isinstance(payload, dict) else None
        if not isinstance(kind, str) or kind not in _BATCH_KINDS:
            sys.stderr.write(f"usage: line {number} is not an allowed agent record\n")
            return ExitCode.USAGE
        if not _COMMON_KEYS.isdisjoint(payload):
            sys.stderr.write(f"usage: line {number} sets a field the command fills\n")
            return ExitCode.USAGE
        record = _build_record({**base, **payload})
        if record is None:
            return ExitCode.USAGE
        records.append(record)
    if not records:
        sys.stderr.write("usage: the batch holds no records\n")
        return ExitCode.USAGE
    stored = _commit(task_id, task_file, workspace, records)
    if isinstance(stored, int):
        return stored
    seqs = [record.seq for record in stored]
    if args.json:
        sys.stdout.write(json.dumps({"task_id": task_id, "seqs": seqs}) + "\n")
    else:
        sys.stdout.write(f"{task_id} added {len(seqs)} records #{seqs[0]} to #{seqs[-1]}\n")
    return ExitCode.OK


def _cmd_attach_run(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
    ids: IdSource,
) -> int:
    """Handle attach-run: derived run records appended read-only from the journal, incremental (4.8, AC21)."""
    resolved = _prepare_task(args.task, workspace, cfg)
    if isinstance(resolved, int):
        return resolved
    task_id, task_file = resolved
    run_dir = workspace / "runs" / args.run
    if not (run_dir / "journal.sqlite").is_file():
        sys.stderr.write(f"not found: run {args.run}\n")
        return ExitCode.NOT_FOUND
    try:
        existing = _read_task_records(task_file)
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 task {task_id}: a line is not a valid task record\n")
        return ExitCode.JOURNAL_INTEGRITY
    store = ResultStore(Workspace(root=workspace, classification=LocationClass.LOCAL), HARNESS_KINDS, ids, clock)
    closed = any(isinstance(record, TaskClosed) for record in existing)
    try:
        with contextlib.closing(JournalReader(run_dir)) as reader:
            derived = derive_run_records(task_id, _now_utc_str(clock), cfg.policy, reader, store, existing)
            needs = [] if closed else derive_needs(task_id, _now_utc_str(clock), cfg.policy, reader, store, existing)
    except JournalIntegrityError as err:
        sys.stderr.write(f"refused: journal integrity: {err}\n")
        return ExitCode.JOURNAL_INTEGRITY
    except ContractError as err:
        sys.stderr.write(f"refused: {err.detail.code}: {err.detail.message}\n")
        return ExitCode.REFUSED
    locks_dir = _locks_dir_path(workspace)
    stored: list[TaskRecord] = []
    try:
        for record in [*derived, *needs]:
            stored.append(append_record(task_file, locks_dir, guard_record(record)))
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except (ClosedTaskError, TasklogFullError) as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    last_seq = stored_last_seq([*existing, *stored], args.run)
    if args.json:
        sys.stdout.write(
            json.dumps({"task_id": task_id, "run_id": args.run, "appended": len(stored), "last_seq": last_seq}) + "\n"
        )
    else:
        sys.stdout.write(f"{task_id} run {args.run} appended {len(stored)} record(s) last_seq={last_seq}\n")
    return ExitCode.OK


def _now_utc(clock: Clock) -> datetime.datetime:
    """The current UTC time as an aware datetime, for the open-task age (spec 0015 4.10, TLW003)."""
    return datetime.datetime.strptime(_now_utc_str(clock), _AT_FORMAT).replace(tzinfo=datetime.UTC)


def _report_check(args: argparse.Namespace, findings: Sequence[_check.Finding]) -> int:
    """Print the findings and exit: JOURNAL_INTEGRITY on TLC001, REFUSED on another TLC code, else OK (spec 0015 6)."""
    errors = [finding for finding in findings if finding.is_error]
    warnings = [finding for finding in findings if not finding.is_error]
    if args.json:
        payload = {
            "findings": [{"code": f.code, "task_id": f.task_id, "detail": f.detail} for f in findings],
            "errors": len(errors),
            "warnings": len(warnings),
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        for finding in findings:
            sys.stdout.write(f"{finding.code} {finding.task_id}: {finding.detail}\n")
        sys.stdout.write(f"{len(errors)} error(s), {len(warnings)} warning(s)\n")
    if any(finding.code == _JOURNAL_CHECK for finding in errors):
        return ExitCode.JOURNAL_INTEGRITY
    if errors:
        return ExitCode.REFUSED
    return ExitCode.OK


def _cmd_check(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle check command: read-only completeness checks (spec 0015 4.10, AC24, AC39)."""
    worktree = _worktree_of(cfg, workspace)
    if args.unpushed:
        return _report_check(args, _check.check_unpushed(worktree, cfg.integration_branch, now=_now_utc(clock)))
    now = _now_utc(clock)
    if args.staged:
        if args.need and args.task is None:
            return _report_check(args, _check.check_staged(worktree, [], args.need))
        try:
            staged_task = _resolve_task_id(args.task, workspace)
        except ValueError as err:
            sys.stderr.write(f"usage: {err}\n")
            return ExitCode.USAGE
        return _report_check(args, _check.check_staged(worktree, [staged_task], args.need))
    if args.session is not None:
        if _SINCE_PATTERN.fullmatch(args.session) is None:
            sys.stderr.write("usage: --session takes YYYY-MM-DD or a UTC time\n")
            return ExitCode.USAGE
        return _report_check(args, _check.check_session(worktree, args.session))
    if args.all:
        findings = [f for path in _check.task_files(worktree) for f in _check.check_task_file(worktree, path, now=now)]
        findings += [f for path in _check.triage_files(worktree) for f in _check.check_triage_file(worktree, path)]
        findings += _check.check_orphan_runs(worktree, workspace / "runs", cfg.since)
        findings += _check.check_stale_runs(worktree, workspace / "runs")
        return _report_check(args, findings)
    if args.need:
        findings = []
        for need_id in args.need:
            if _NEED_ID_PATTERN.fullmatch(need_id) is None:
                sys.stderr.write(f"not found: need {need_id}\n")
                return ExitCode.NOT_FOUND
            triage_file = triage_file_for(worktree, need_id)
            if not triage_file.is_file():
                sys.stderr.write(f"not found: need {need_id}\n")
                return ExitCode.NOT_FOUND
            findings += _check.check_triage_file(worktree, triage_file)
        return _report_check(args, findings)
    try:
        task_id = _resolve_task_id(args.task, workspace)
    except ValueError as err:
        sys.stderr.write(f"usage: {err}\n")
        return ExitCode.USAGE
    task_file = _find_task_file(worktree, task_id)
    if task_file is None:
        sys.stderr.write(f"not found: task {task_id}\n")
        return ExitCode.NOT_FOUND
    findings = [*_check.check_task_file(worktree, task_file, now=now)]
    findings += _check.check_stale_runs(worktree, workspace / "runs", task_id)
    return _report_check(args, findings)


_LOG_FILES = ("records.jsonl", "STORY.md")
"""The only files of a task folder `commit` stages, in staging order (spec 0015 4.2, 4.7)."""
_TASK_ID_PATTERN = re.compile(r"task_[0-9A-Z]+")
"""A task id as it appears in a folder name, so it is safe to use in a glob (spec 0015 4.2)."""
_NEED_ID_PATTERN = re.compile(r"need_[0-9A-Za-z_]+")
"""A need id as it appears in a triage file name, so it is safe to use as a path (spec 0015 4.2)."""


def _task_folder(worktree: Path, task_id: str) -> Path | None:
    """The folder `tasklog/tasks/<yyyy>/<mm>/<task_id>` of `task_id`, or None when it does not exist (4.2)."""
    tasks_dir = worktree / "tasklog" / "tasks"
    if not tasks_dir.is_dir():
        return None
    matches = sorted(path for path in tasks_dir.glob(f"*/*/{task_id}") if path.is_dir())
    return matches[0] if matches else None


def _task_status(folder: Path) -> str | None:
    """The `task_closed` status of the task in `folder`, or None while it is open (spec 0015 4.7).

    Raises:
        ValidationError: a stored line is not a valid task record (TLC001).
    """
    records_file = folder / "records.jsonl"
    if not records_file.is_file():
        return None
    status: str | None = None
    for record in _read_task_records(records_file):
        if isinstance(record, TaskClosed):
            status = record.status
    return status


def _report_staged_refusal(findings: Sequence[_check.Finding]) -> None:
    """Write one TLC008 refusal line per finding to stderr (spec 0015 4.10, 6)."""
    for finding in findings:
        sys.stderr.write(f"refused: {finding.code} task {finding.task_id}: {finding.detail}\n")


def _unstage_quietly(worktree: Path, paths: Sequence[str]) -> None:
    """Best-effort removal of the paths this command staged, after a refusal left nothing committed (4.7).

    A failure here is suppressed: the refusal already reported is the outcome, and the index keeps what
    git could not restore.
    """
    with contextlib.suppress(CommitError):
        unstage_paths(worktree, paths)


def _cmd_commit(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
) -> int:
    """Handle commit: one log-only commit per named task or need, in the log worktree only (4.7, AC25, AC38).

    Each task's `records.jsonl` and `STORY.md`, or each need's triage file, are staged, TLC008 proves nothing
    else is staged, and the commit carries the fixed log identity and no log text. Nothing is fetched or
    pushed, and the owner's main checkout is never switched, staged or changed.
    """
    task_ids = list(dict.fromkeys(args.task))
    need_ids = list(dict.fromkeys(args.need))
    if not task_ids and not need_ids:
        sys.stderr.write("usage: commit takes at least one --task or --need\n")
        return ExitCode.USAGE
    worktree = _worktree_of(cfg, workspace)
    try:
        check_log_worktree(workspace, worktree, cfg.integration_branch)
    except WorktreeRefusedError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    prepared: list[tuple[str, str | None, list[str]]] = []
    for task_id in task_ids:
        if _TASK_ID_PATTERN.fullmatch(task_id) is None:
            sys.stderr.write(f"not found: task {task_id}\n")
            return ExitCode.NOT_FOUND
        folder = _task_folder(worktree, task_id)
        if folder is None:
            sys.stderr.write(f"not found: task {task_id}\n")
            return ExitCode.NOT_FOUND
        try:
            status = _task_status(folder)
        except ValidationError:
            sys.stderr.write(f"refused: TLC001 task {task_id}: a line is not a valid task record\n")
            return ExitCode.JOURNAL_INTEGRITY
        rel_files = [
            (folder / name).relative_to(worktree).as_posix() for name in _LOG_FILES if (folder / name).is_file()
        ]
        if not rel_files:
            sys.stderr.write(f"refused: task {task_id} has no log files to commit\n")
            return ExitCode.REFUSED
        prepared.append((task_id, status, rel_files))
    prepared_needs: list[tuple[str, list[str]]] = []
    for need_id in need_ids:
        if _NEED_ID_PATTERN.fullmatch(need_id) is None:
            sys.stderr.write(f"not found: need {need_id}\n")
            return ExitCode.NOT_FOUND
        triage_file = triage_file_for(worktree, need_id)
        if not triage_file.is_file():
            sys.stderr.write(f"not found: need {need_id}\n")
            return ExitCode.NOT_FOUND
        prepared_needs.append((need_id, [triage_file.relative_to(worktree).as_posix()]))
    committed: list[dict[str, str]] = []
    for task_id, status, rel_files in prepared:
        findings: tuple[_check.Finding, ...] = _check.check_staged(worktree, [task_id])
        if findings:
            _report_staged_refusal(findings)
            return ExitCode.REFUSED
        try:
            stage_paths(worktree, rel_files)
            findings = _check.check_staged(worktree, [task_id])
            if findings:
                _unstage_quietly(worktree, rel_files)
                _report_staged_refusal(findings)
                return ExitCode.REFUSED
            if not any(path in rel_files for path in staged_paths(worktree)):
                _unstage_quietly(worktree, rel_files)
                sys.stderr.write(f"refused: task {task_id} has no changes to commit\n")
                return ExitCode.REFUSED
            sha = create_commit(worktree, build_commit_message(task_subject(task_id, status)))
        except CommitError as err:
            _unstage_quietly(worktree, rel_files)
            sys.stderr.write(f"refused: {err}\n")
            return ExitCode.REFUSED
        committed.append({"task_id": task_id, "status": status or _OPEN_STATUS, "commit": sha})
    committed_needs: list[dict[str, str]] = []
    for need_id, rel_files in prepared_needs:
        findings = _check.check_staged(worktree, [], [need_id])
        if findings:
            _report_staged_refusal(findings)
            return ExitCode.REFUSED
        try:
            stage_paths(worktree, rel_files)
            findings = _check.check_staged(worktree, [], [need_id])
            if findings:
                _unstage_quietly(worktree, rel_files)
                _report_staged_refusal(findings)
                return ExitCode.REFUSED
            if not any(path in rel_files for path in staged_paths(worktree)):
                _unstage_quietly(worktree, rel_files)
                sys.stderr.write(f"refused: need {need_id} has no changes to commit\n")
                return ExitCode.REFUSED
            sha = create_commit(worktree, build_commit_message(triage_subject(need_id)))
        except CommitError as err:
            _unstage_quietly(worktree, rel_files)
            sys.stderr.write(f"refused: {err}\n")
            return ExitCode.REFUSED
        committed_needs.append({"need_id": need_id, "commit": sha})
    if args.json:
        sys.stdout.write(json.dumps({"commits": [*committed, *committed_needs]}) + "\n")
    else:
        for entry in committed:
            sys.stdout.write(f"{entry['task_id']} committed {entry['status']} {entry['commit']}\n")
        for entry in committed_needs:
            sys.stdout.write(f"{entry['need_id']} committed triage {entry['commit']}\n")
    return ExitCode.OK


def _cmd_push(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle push: the log-only push of section 4.7 through `_push.py`, the ADR-0034 D6 exception (AC26).

    Refusals exit 3, name the rule and any commits left local, and print no push command, so nothing here can
    be copied out and run with the owner's login while the hook is missing (spec 0015 4.7, "Before the hook").
    """
    worktree = _worktree_of(cfg, workspace)
    try:
        check_log_worktree(workspace, worktree, cfg.integration_branch)
    except WorktreeRefusedError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    try:
        conf = read_push_file(default_push_file())
    except PushFileError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    try:
        result = push_log_commits(
            worktree,
            integration_branch=cfg.integration_branch,
            push_config=conf,
            now=_now_utc(clock),
        )
    except PushRefusedError as err:
        sys.stderr.write(f"refused: {err.detail}\n")
        return ExitCode.REFUSED
    if args.json:
        payload = {
            "branch": result.branch,
            "commits": list(result.commits),
            "attempts": result.attempts,
            "rebased": result.rebased,
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    elif result.commits:
        sys.stdout.write(f"pushed {len(result.commits)} commit(s) to {result.branch}: {','.join(result.commits)}\n")
    else:
        sys.stdout.write(f"nothing to push on {result.branch}\n")
    return ExitCode.OK


def _withhold_need(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle `withhold --need`: withhold one span in a triage file, one triage-subject commit (4.4, AC38)."""
    need_id = args.need
    if need_id is None or args.seq is None or not args.field or not args.rule or args.reason is None:
        sys.stderr.write("usage: withhold takes --need, --seq, --field, --rule and --reason\n")
        return ExitCode.USAGE
    if _NEED_ID_PATTERN.fullmatch(need_id) is None:
        sys.stderr.write(f"not found: need {need_id}\n")
        return ExitCode.NOT_FOUND
    worktree = _worktree_of(cfg, workspace)
    try:
        check_log_worktree(workspace, worktree, cfg.integration_branch)
    except WorktreeRefusedError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    triage_file = triage_file_for(worktree, need_id)
    if not triage_file.is_file():
        sys.stderr.write(f"not found: need {need_id}\n")
        return ExitCode.NOT_FOUND
    findings = _check.check_staged(worktree, [], [need_id])
    if findings:
        for finding in findings:
            sys.stderr.write(f"refused: {finding.code} need {finding.task_id}: {finding.detail}\n")
        return ExitCode.REFUSED
    before = triage_file.read_bytes()
    try:
        stored = apply_withhold_need(
            triage_file,
            _locks_dir_path(workspace),
            seq=args.seq,
            field=args.field,
            rule=args.rule,
            reason_en=args.reason,
            at=_now_utc_str(clock),
        )
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except WithholdError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 need {need_id}: a line is not a valid triage line\n")
        return ExitCode.JOURNAL_INTEGRITY
    rel_files = [triage_file.relative_to(worktree).as_posix()]
    try:
        stage_paths(worktree, rel_files)
        findings = _check.check_staged(worktree, [], [need_id])
        if findings:
            raise CommitError("check --staged", int(ExitCode.REFUSED))
        sha = create_commit(worktree, build_commit_message(triage_subject(need_id)))
    except CommitError as err:
        _unstage_quietly(worktree, rel_files)
        triage_file.write_bytes(before)
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    if args.json:
        sys.stdout.write(
            json.dumps({"need_id": need_id, "seq": stored.seq, "target_seq": args.seq, "commit": sha}) + "\n"
        )
    else:
        sys.stdout.write(f"{need_id} withheld seq {args.seq} field {args.field} rule {args.rule} {sha}\n")
    return ExitCode.OK


def _cmd_withhold(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle withhold: replace one span after the push, append `withheld_after`, one log-only commit (4.4, AC27).

    The owner's consent is asked out of band before this command runs (spec 0015 4.5.1). With `--need` the
    same happens in the need's triage file and the commit carries the triage subject (AC38). A refusal after
    the files were rewritten restores their previous bytes, so a failed withhold commits nothing and leaves
    the working tree as it found it.
    """
    if args.need is not None and args.task is not None:
        sys.stderr.write("usage: withhold takes --task or --need, not both\n")
        return ExitCode.USAGE
    if args.need is not None:
        return _withhold_need(args, workspace, cfg, clock)
    if args.task is None or args.seq is None or not args.field or not args.rule or args.reason is None:
        sys.stderr.write("usage: withhold takes --task, --seq, --field, --rule and --reason\n")
        return ExitCode.USAGE
    if _TASK_ID_PATTERN.fullmatch(args.task) is None:
        sys.stderr.write(f"not found: task {args.task}\n")
        return ExitCode.NOT_FOUND
    worktree = _worktree_of(cfg, workspace)
    try:
        check_log_worktree(workspace, worktree, cfg.integration_branch)
    except WorktreeRefusedError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    folder = _task_folder(worktree, args.task)
    if folder is None:
        sys.stderr.write(f"not found: task {args.task}\n")
        return ExitCode.NOT_FOUND
    findings = _check.check_staged(worktree, [args.task])
    if findings:
        _report_staged_refusal(findings)
        return ExitCode.REFUSED
    records_file = folder / "records.jsonl"
    if not records_file.is_file():
        sys.stderr.write(f"not found: task {args.task}\n")
        return ExitCode.NOT_FOUND
    story_file = folder / "STORY.md"
    before_records = records_file.read_bytes()
    before_story = story_file.read_bytes() if story_file.is_file() else None
    try:
        stored = apply_withhold(
            records_file,
            _locks_dir_path(workspace),
            seq=args.seq,
            field=args.field,
            rule=args.rule,
            reason_en=args.reason,
            at=_now_utc_str(clock),
            policy=cfg.policy,
        )
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except WithholdError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 task {args.task}: a line is not a valid task record\n")
        return ExitCode.JOURNAL_INTEGRITY
    rel_files = [path.relative_to(worktree).as_posix() for path in (records_file, story_file) if path.is_file()]
    try:
        stage_paths(worktree, rel_files)
        findings = _check.check_staged(worktree, [args.task])
        if findings:
            raise CommitError("check --staged", int(ExitCode.REFUSED))
        sha = create_commit(worktree, build_commit_message(withhold_subject(args.task)))
    except CommitError as err:
        _unstage_quietly(worktree, rel_files)
        records_file.write_bytes(before_records)
        if before_story is None:
            story_file.unlink(missing_ok=True)
        else:
            story_file.write_bytes(before_story)
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    if args.json:
        sys.stdout.write(
            json.dumps({"task_id": args.task, "seq": stored.seq, "target_seq": args.seq, "commit": sha}) + "\n"
        )
    else:
        sys.stdout.write(f"{args.task} withheld seq {args.seq} field {args.field} rule {args.rule} {sha}\n")
    return ExitCode.OK


def _need_payload(need: NeedSummary) -> dict[str, Any]:
    """The JSON form of one need: identifiers, category, state and outcomes, never an unreleased text (AC29)."""
    return {
        "need_id": need.need_id,
        "task_id": need.task_id,
        "category": need.category,
        "target": need.target,
        "gap_id": need.gap_id,
        "state": need.state,
        "outcome": need.outcome,
        "release": need.release,
    }


def _cmd_needs(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
) -> int:
    """Handle needs: the inventory grouped by category and target or gap id, by state (spec 0015 4.5.1, AC29)."""
    inventory = needs_inventory(_worktree_of(cfg, workspace))
    if args.state is not None:
        inventory = [need for need in inventory if need.state == args.state]
    counts = {state: sum(1 for need in inventory if need.state == state) for state in _NEED_STATES}
    if args.json:
        payload = {"needs": [_need_payload(need) for need in inventory], "counts": counts}
        sys.stdout.write(json.dumps(payload) + "\n")
        return ExitCode.OK
    sys.stdout.write(
        f"needs: {len(inventory)} (untriaged: {counts['untriaged']},"
        f" triaged: {counts['triaged']}, answered: {counts['answered']})\n"
    )
    groups: dict[tuple[str, str], int] = {}
    for need in inventory:
        key = (need.category, need.key)
        groups[key] = groups.get(key, 0) + 1
    for (category, group), count in sorted(groups.items()):
        sys.stdout.write(f"{category} {group}: {count}\n")
    for need in inventory:
        sys.stdout.write(
            f"{need.need_id} {need.category} state={need.state} target={need.target or '-'} gap={need.gap_id or '-'}\n"
        )
    return ExitCode.OK


def _cmd_digest(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
) -> int:
    """Handle digest: ids, categories, counts and released `public_en` only (spec 0015 4.5.1, AC30)."""
    if args.since is not None and _DATE_PATTERN.fullmatch(args.since) is None:
        sys.stderr.write("usage: --since takes YYYY-MM-DD\n")
        return ExitCode.USAGE
    inventory = needs_inventory(_worktree_of(cfg, workspace))
    if args.since is not None:
        inventory = [need for need in inventory if need.at[:10] >= args.since]
    counts = {state: sum(1 for need in inventory if need.state == state) for state in _NEED_STATES}
    by_category: dict[str, int] = {}
    for need in inventory:
        by_category[need.category] = by_category.get(need.category, 0) + 1
    released = [need for need in inventory if need.released_public_en is not None]
    if args.json:
        payload = {
            "needs": len(inventory),
            "counts": counts,
            "by_category": by_category,
            "released": [
                {
                    "need_id": need.need_id,
                    "category": need.category,
                    "state": need.state,
                    "public_en": need.released_public_en,
                }
                for need in released
            ],
        }
        sys.stdout.write(json.dumps(payload) + "\n")
        return ExitCode.OK
    sys.stdout.write("# Task-log digest\n\n")
    sys.stdout.write(
        f"needs: {len(inventory)} (untriaged: {counts['untriaged']},"
        f" triaged: {counts['triaged']}, answered: {counts['answered']})\n\n"
    )
    sys.stdout.write("## By category\n\n")
    if by_category:
        for category in sorted(by_category):
            sys.stdout.write(f"- {category}: {by_category[category]}\n")
    else:
        sys.stdout.write("- none\n")
    sys.stdout.write("\n## Released needs\n\n")
    if released:
        for need in released:
            text = " ".join((need.released_public_en or "").split())
            sys.stdout.write(f"- {need.need_id} ({need.category}): {text}\n")
    else:
        sys.stdout.write("- none\n")
    return ExitCode.OK


def _dev_identity(explicit: str | None, lines: Sequence[TriageLine]) -> str | None:
    """The development-session identity: `--as` when given, else the last triaged line's `by` (spec 0015 4.5.1)."""
    if explicit is not None:
        return explicit if _DEV_SESSION_PATTERN.fullmatch(explicit) else None
    for line in reversed(lines):
        if isinstance(line, Triaged) and _DEV_SESSION_PATTERN.fullmatch(line.by):
            return line.by
    return None


def _append_triage_line(
    worktree: Path,
    workspace: Path,
    need_id: str,
    line: TriageLine,
) -> TriageLine | int:
    """Guard `line`, then append it to the need's triage file; the exit code on refusal (spec 0015 4.3.1, 6)."""
    try:
        guarded = guard_triage_line(line)
    except GuardRefusalError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    try:
        return append_triage(triage_file_for(worktree, need_id), _locks_dir_path(workspace), guarded)
    except RunLocked as err:
        sys.stderr.write(f"locked: {err}\n")
        return ExitCode.RUN_LOCKED
    except TasklogFullError as err:
        sys.stderr.write(f"refused: {err}\n")
        return ExitCode.REFUSED
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 need {need_id}: a line is not a valid triage line\n")
        return ExitCode.JOURNAL_INTEGRITY


def _triage_base(need_id: str, by: str, clock: Clock) -> dict[str, Any]:
    """The common fields of a triage line; `seq` and `prev_sha256` are assigned at append (spec 0015 4.3.1)."""
    return {
        "schema": "harness.tasklog_triage/1",
        "need_id": need_id,
        "seq": SEQ_MIN,
        "at": _now_utc_str(clock),
        "by": by,
        "redactions": [],
        "prev_sha256": _ZERO_SHA256,
    }


def _build_triage(payload: dict[str, Any]) -> TriageLine | None:
    """Validate `payload` as a triage line; a refusal names failing fields, never their values (spec 0015 6)."""
    try:
        return _TRIAGE_ADAPTER.validate_python(payload)
    except ValidationError as err:
        fields = ", ".join(".".join(str(part) for part in item["loc"]) or "line" for item in err.errors())
        sys.stderr.write(f"usage: invalid triage field(s): {fields}\n")
        return None


def _load_triage(worktree: Path, need_id: str) -> list[TriageLine] | int:
    """The stored triage lines of `need_id`, or the exit code after naming the reason (spec 0015 4.3.1, 6)."""
    try:
        return read_triage_lines(triage_file_for(worktree, need_id))
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 need {need_id}: a line is not a valid triage line\n")
        return ExitCode.JOURNAL_INTEGRITY


def _cmd_triage(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle triage: one `triaged` line in the need's triage file, development session only (4.3.1, AC29).

    Requires `--public-en` and `--as dev-session:<work item>`; a `public_en` holding the need task's
    project label or a model base name is refused, and a guard hit is refused naming field and rule.
    Nothing is written on a refusal, and no other file is touched.
    """
    if not args.need_id or args.outcome is None or not args.public_en:
        sys.stderr.write("usage: triage takes NEED, --outcome, --public-en and --as dev-session:<work item>\n")
        return ExitCode.USAGE
    if args.dev_as is None or _DEV_SESSION_PATTERN.fullmatch(args.dev_as) is None:
        sys.stderr.write("usage: triage requires --as dev-session:<work item>\n")
        return ExitCode.USAGE
    issue: int | None = None
    if args.issue is not None:
        try:
            issue = int(args.issue)
        except ValueError:
            sys.stderr.write("usage: --issue takes an issue number\n")
            return ExitCode.USAGE
    worktree = _worktree_of(cfg, workspace)
    try:
        records = task_records_for_need(worktree, args.need_id)
    except ValidationError:
        sys.stderr.write(f"refused: TLC001 need {args.need_id}: a line is not a valid task record\n")
        return ExitCode.JOURNAL_INTEGRITY
    if records is None:
        sys.stderr.write(f"not found: need {args.need_id}\n")
        return ExitCode.NOT_FOUND
    folded = args.public_en.casefold()
    if any(term and term.casefold() in folded for term in forbidden_terms(records)):
        sys.stderr.write("refused: public_en holds a project label or model name known from the need's task\n")
        return ExitCode.REFUSED
    line = _build_triage(
        {
            **_triage_base(args.need_id, args.dev_as, clock),
            "kind": "triaged",
            "outcome": args.outcome,
            "public_en": args.public_en,
            "public_en_sha256": hashlib.sha256(args.public_en.encode("utf-8")).hexdigest(),
            "work_item": args.work_item,
            "issue": issue,
            "spec": args.spec,
            "plan": args.plan,
            "duplicate_of": args.duplicate_of,
        }
    )
    if line is None:
        return ExitCode.USAGE
    stored = _append_triage_line(worktree, workspace, args.need_id, line)
    if isinstance(stored, int):
        return stored
    if args.json:
        payload = {
            "need_id": args.need_id,
            "seq": stored.seq,
            "outcome": args.outcome,
            "public_en_sha256": stored.public_en_sha256 if isinstance(stored, Triaged) else None,
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{args.need_id} #{stored.seq} triaged {args.outcome}\n")
    return ExitCode.OK


def _cmd_release_public(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle release-public: the owner's release of the exact latest `public_en` (spec 0015 4.3.1, AC29)."""
    if not args.need_id or not args.reply_file:
        sys.stderr.write("usage: release-public takes NEED and --reply-file F\n")
        return ExitCode.USAGE
    worktree = _worktree_of(cfg, workspace)
    if find_need(worktree, args.need_id) is None:
        sys.stderr.write(f"not found: need {args.need_id}\n")
        return ExitCode.NOT_FOUND
    lines = _load_triage(worktree, args.need_id)
    if isinstance(lines, int):
        return lines
    latest: Triaged | None = None
    for line in lines:
        if isinstance(line, Triaged):
            latest = line
    if latest is None:
        sys.stderr.write(f"refused: need {args.need_id} has no triaged public_en to release\n")
        return ExitCode.REFUSED
    by = _dev_identity(args.dev_as, lines)
    if by is None:
        sys.stderr.write("usage: release-public requires --as dev-session:<work item>\n")
        return ExitCode.USAGE
    try:
        reply_sha256 = hashlib.sha256(Path(args.reply_file).read_bytes()).hexdigest()
    except OSError:
        sys.stderr.write(f"usage: cannot read reply file {args.reply_file}\n")
        return ExitCode.USAGE
    at_str = _now_utc_str(clock)
    built = _build_triage(
        {
            **_triage_base(args.need_id, by, clock),
            "kind": "public_released",
            "public_en_sha256": latest.public_en_sha256,
            "public_en_released": "owner",
            "released_on": at_str[:10],
            "reply_sha256": reply_sha256,
        }
    )
    if built is None:
        return ExitCode.USAGE
    stored = _append_triage_line(worktree, workspace, args.need_id, built)
    if isinstance(stored, int):
        return stored
    if args.json:
        payload = {
            "need_id": args.need_id,
            "seq": stored.seq,
            "public_en_sha256": latest.public_en_sha256,
            "released_on": at_str[:10],
        }
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{args.need_id} #{stored.seq} public released\n")
    return ExitCode.OK


def _cmd_answered(
    args: argparse.Namespace,
    workspace: Path,
    cfg: TasklogSection,
    clock: Clock,
) -> int:
    """Handle answered: the release and commit that answered a need (spec 0015 4.3.1)."""
    if not args.need_id or not args.release or not args.commit:
        sys.stderr.write("usage: answered takes NEED, --release DIST==VER and --commit SHA\n")
        return ExitCode.USAGE
    worktree = _worktree_of(cfg, workspace)
    if find_need(worktree, args.need_id) is None:
        sys.stderr.write(f"not found: need {args.need_id}\n")
        return ExitCode.NOT_FOUND
    lines = _load_triage(worktree, args.need_id)
    if isinstance(lines, int):
        return lines
    by = _dev_identity(args.dev_as, lines)
    if by is None:
        sys.stderr.write("usage: answered requires --as dev-session:<work item>\n")
        return ExitCode.USAGE
    line = _build_triage(
        {
            **_triage_base(args.need_id, by, clock),
            "kind": "answered",
            "release": args.release,
            "commit": args.commit,
        }
    )
    if line is None:
        return ExitCode.USAGE
    stored = _append_triage_line(worktree, workspace, args.need_id, line)
    if isinstance(stored, int):
        return stored
    if args.json:
        payload = {"need_id": args.need_id, "seq": stored.seq, "release": args.release}
        sys.stdout.write(json.dumps(payload) + "\n")
    else:
        sys.stdout.write(f"{args.need_id} #{stored.seq} answered by {args.release}\n")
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
    if sub == "search":
        return _cmd_search(args, effective_ws, cfg, effective_clock)
    if sub == "missing":
        return _cmd_missing(args, effective_ws, cfg, effective_clock)
    if sub == "refused":
        return _cmd_refused(args, effective_ws, cfg, effective_clock)
    if sub == "instead":
        return _cmd_instead(args, effective_ws, cfg, effective_clock)
    if sub == "problem":
        return _cmd_problem(args, effective_ws, cfg, effective_clock)
    if sub == "handoff":
        return _cmd_handoff(args, effective_ws, cfg, effective_clock)
    if sub == "add":
        return _cmd_add(args, effective_ws, cfg, effective_clock)
    if sub == "attach-run":
        return _cmd_attach_run(args, effective_ws, cfg, effective_clock, effective_ids)
    if sub == "close":
        return _cmd_close(args, effective_ws, cfg, effective_clock)
    if sub == "check":
        return _cmd_check(args, effective_ws, cfg, effective_clock)
    if sub == "commit":
        return _cmd_commit(args, effective_ws, cfg)
    if sub == "render":
        return _cmd_render(args, effective_ws, cfg, effective_clock)
    if sub == "push":
        return _cmd_push(args, effective_ws, cfg, effective_clock)
    if sub == "withhold":
        return _cmd_withhold(args, effective_ws, cfg, effective_clock)
    if sub == "install-hook":
        return _cmd_install_hook(args, effective_ws)
    if sub == "needs":
        return _cmd_needs(args, effective_ws, cfg)
    if sub == "triage":
        return _cmd_triage(args, effective_ws, cfg, effective_clock)
    if sub == "release-public":
        return _cmd_release_public(args, effective_ws, cfg, effective_clock)
    if sub == "answered":
        return _cmd_answered(args, effective_ws, cfg, effective_clock)
    if sub == "digest":
        return _cmd_digest(args, effective_ws, cfg)

    sys.stderr.write(f"subcommand {sub} not yet implemented\n")
    return ExitCode.USAGE
