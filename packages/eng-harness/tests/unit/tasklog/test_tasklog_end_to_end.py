"""End-to-end task-log slice: open to pushed bare remote (plan 0015; spec 0015 AC14, AC24 to AC30, AC38).

One task is driven through the module entry point in a temporary repository with a sparse log worktree
and a local bare remote: open, said, note, search, missing, close, check, commit, a harness-derived
run fact planted after the check, withhold, a triage line committed with `commit --need`, and a push
through the installed hook. The bare remote must end with exactly those log-only commits.
"""

import hashlib
import json
import os
import shutil
import stat
import sys
from collections.abc import Callable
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
make_push_repo = cast(Callable[[Path], tuple[Path, Path, Path]], _GIT_HELPERS.make_push_repo)

_BRANCH = "build/v1"
_ZERO_SHA = "0" * 64
_CLOCK = FixedClock(1_700_000_000_000, 1_000)
_RECORDS = TypeAdapter(TaskRecord)
_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
_RUN_ID = "run_01KDVDNA00EEHMW00B9ZA4ZDSH"
_ARABIC = "من فضلك نفذ المطلوب كاملا"


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically (spec 0015 4.5.1)."""
    return import_module("eng_harness.tasklog._cli")


def _hook_module() -> ModuleType:
    """Import eng_harness.tasklog._hook dynamically (spec 0015 4.7)."""
    return import_module("eng_harness.tasklog._hook")


def _scope_module() -> ModuleType:
    """Import eng_harness.tasklog._scope dynamically (ADR-0034 D5)."""
    return import_module("eng_harness.tasklog._scope")


def _sha(data: bytes) -> str:
    """The SHA-256 of `data` as lowercase hex."""
    return hashlib.sha256(data).hexdigest()


def _json_last(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """The last JSON line printed to stdout, as an object."""
    payload: dict[str, Any] = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    return payload


def _write_push_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: Path) -> None:
    """Write the user-level push file outside any git tree and point APPDATA at it (spec 0015 4.6)."""
    conf = tmp_path / "userconf"
    push_file = conf / "eng-harness" / "tasklog-push.toml"
    push_file.parent.mkdir(parents=True, exist_ok=True)
    push_file.write_text(
        f"push = true\nintegration_branch = '{_BRANCH}'\nremote = '{remote.as_posix()}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(conf))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(conf))


def _python3_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the running interpreter first on PATH as `python3`, for the shipped hook's shebang (spec 0015 4.7).

    The same trick as the T8b push tests: on Windows the shim is a mini venv, because a copied venv
    launcher only finds its home beside a `pyvenv.cfg`.
    """
    if os.name == "nt":
        shimbin = tmp_path / "shimvenv" / "Scripts"
        shimbin.mkdir(parents=True, exist_ok=True)
        target = shimbin / "python3.exe"
        if not target.exists():
            shutil.copy(sys.executable, target)
            shutil.copy(Path(sys.prefix) / "pyvenv.cfg", shimbin.parent / "pyvenv.cfg")
    else:
        shimbin = tmp_path / "shimbin"
        shimbin.mkdir(parents=True, exist_ok=True)
        target = shimbin / "python3"
        if not target.exists():
            try:
                target.symlink_to(sys.executable)
            except OSError:
                shutil.copy(sys.executable, target)
        target.chmod(target.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(shimbin) + os.pathsep + os.environ.get("PATH", ""))


def _render_into(folder: Path) -> None:
    """Write STORY.md from the folder's current records, as `render` would (spec 0015 4.9)."""
    records = [_RECORDS.validate_json(line) for line in (folder / "records.jsonl").read_bytes().split(b"\n") if line]
    (folder / "STORY.md").write_bytes(render_story(records).encode("utf-8"))


def _common(task_id: str, kind: str, by: str, **fields: Any) -> dict[str, Any]:
    """One record payload with the common fields of spec 0015 4.3; the store assigns seq and prev_sha256."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": "2026-11-14T10:00:00Z",
        "kind": kind,
        "by": by,
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        **fields,
    }


def _run_attached(task_id: str) -> dict[str, Any]:
    """A clean harness `run_attached` payload for the planted run (spec 0015 4.3)."""
    return _common(
        task_id,
        "run_attached",
        "harness",
        run_id=_RUN_ID,
        workflow="model_edit_cycle",
        status="RUNNING",
        event_count=3,
        last_seq=3,
        chain_sha256="b" * 64,
        report=f"runs/{_RUN_ID}/report/report.html",
        unreleased_tools={},
        timings={"machine_ms": 1, "waiting_ms": 0, "resumes": 0},
        model_files=[],
    )


def _run_fact_with_secret(task_id: str) -> dict[str, Any]:
    """A harness `run_fact` whose summary holds one AWS-shaped span (spec 0015 4.4, 4.8)."""
    return _common(
        task_id,
        "run_fact",
        "harness",
        run_id=_RUN_ID,
        journal_seq=9,
        event="run_completed",
        summary_en=f"Run completed after reading {_AWS_KEY} from the host.",
    )


def test_tasklog_end_to_end_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One task travels open to a pushed bare remote as exactly three log-only commits (AC25 to AC30, AC38)."""
    isolate_git_env(monkeypatch)
    cli = _cli_module()
    scope = _scope_module()
    repo, worktree, bare = make_push_repo(tmp_path)
    locks = repo / ".eng" / "tasklog" / "locks"
    seed = git(repo, "rev-parse", "HEAD").strip()
    _hook_module().install_hook(worktree)
    _python3_shim(tmp_path, monkeypatch)
    _write_push_file(tmp_path, monkeypatch, bare)

    in_dir = repo / ".eng" / "tasklog" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)
    request = in_dir / "request.txt"
    request.write_text(_ARABIC, encoding="utf-8")
    clarification = in_dir / "clarification.txt"
    clarification.write_text("أكمل العمل المطلوب بالتسلسل نفسه", encoding="utf-8")

    assert (
        cli.main(
            [
                "open",
                "--said-file",
                str(request),
                "--lang",
                "ar",
                "--title",
                "Build the model from the drawings.",
                "--json",
            ],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    task_id = str(_json_last(capsys)["task_id"])
    folders = list((worktree / "tasklog" / "tasks").glob(f"*/*/{task_id}"))
    assert len(folders) == 1
    folder = folders[0]
    records_file = folder / "records.jsonl"

    assert (
        cli.main(
            ["said", "--role", "clarification", "--said-file", str(clarification), "--lang", "ar"],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    assert (
        cli.main(
            ["note", "--text", "Started by reading the drawings and the available workflows."],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    assert (
        cli.main(
            [
                "search",
                "--for",
                "a workflow that starts from DXF",
                "--where",
                "workflow_registry",
                "--result",
                "not_found",
                "--detail",
                "No workflow registry in this build.",
            ],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    searched_seq = _RECORDS.validate_json(records_file.read_bytes().split(b"\n")[4]).seq
    assert (
        cli.main(
            [
                "missing",
                "--category",
                "no_workflow",
                "--need",
                "One workflow from DXF drawings to a complete model.",
                "--target",
                "dxf_to_etabs_model",
                "--evidence",
                f"#{searched_seq}",
                "--blocking",
                "--json",
            ],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    need_id = str(_json_last(capsys)["need_id"])

    append_record(records_file, locks, _RECORDS.validate_python(_run_attached(task_id)))
    assert (
        cli.main(
            ["close", "--status", "DONE_WITH_CONCERNS", "--summary", "Model work paused at the missing workflow."],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    _render_into(folder)
    assert cli.main(["check", "--task", task_id], workspace=repo, clock=_CLOCK) == ExitCode.OK
    capsys.readouterr()

    # The run finishes after the close: a harness fact with a secret-shaped span joins the log.
    stored = append_record(records_file, locks, _RECORDS.validate_python(_run_fact_with_secret(task_id)))
    _render_into(folder)
    assert cli.main(["commit", "--task", task_id, "--json"], workspace=repo, clock=_CLOCK) == ExitCode.OK
    task_commit = str(_json_last(capsys)["commits"][0]["commit"])

    assert (
        cli.main(
            [
                "withhold",
                "--task",
                task_id,
                "--seq",
                str(stored.seq),
                "--field",
                "summary_en",
                "--rule",
                "aws-access-key-id",
                "--reason",
                "A credential reached the log; the owner rotates it at once.",
                "--json",
            ],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    withhold_commit = str(_json_last(capsys)["commit"])

    assert (
        cli.main(
            [
                "triage",
                need_id,
                "--outcome",
                "new_spec",
                "--public-en",
                "A workflow that builds a model from drawings.",
                "--as",
                "dev-session:B-1000",
                "--json",
            ],
            workspace=repo,
            clock=_CLOCK,
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    assert cli.main(["commit", "--need", need_id, "--json"], workspace=repo, clock=_CLOCK) == ExitCode.OK
    triage_commit = str(_json_last(capsys)["commits"][0]["commit"])

    assert cli.main(["check", "--unpushed"], workspace=repo, clock=_CLOCK) == ExitCode.OK
    capsys.readouterr()
    assert cli.main(["push", "--json"], workspace=repo, clock=_CLOCK) == ExitCode.OK
    capsys.readouterr()

    # The bare remote holds exactly the three log-only commits, each with the log identity and its subject.
    bare_tip = git(bare, "rev-parse", f"refs/heads/{_BRANCH}").strip()
    assert bare_tip == triage_commit
    pushed = [
        line.strip() for line in git(bare, "rev-list", "--reverse", f"{seed}..{_BRANCH}").splitlines() if line.strip()
    ]
    assert pushed == [task_commit, withhold_commit, triage_commit]
    assert git(bare, "log", "-1", "--format=%s", task_commit).strip() == f"docs(tasklog): {task_id} DONE_WITH_CONCERNS"
    assert git(bare, "log", "-1", "--format=%s", withhold_commit).strip() == f"docs(tasklog): withhold {task_id}"
    assert git(bare, "log", "-1", "--format=%s", triage_commit).strip() == f"docs(tasklog): triage {need_id}"
    for commit in pushed:
        assert scope.inspect_commit_scope(worktree, commit) is None
        assert git(bare, "log", "-1", "--format=%an", commit).strip() == "eng-agent task log"
        assert git(bare, "log", "-1", "--format=%ae", commit).strip() == "tasklog@localhost"
        assert git(bare, "log", "-1", "--format=%cn", commit).strip() == "eng-agent task log"
        assert git(bare, "log", "-1", "--format=%ce", commit).strip() == "tasklog@localhost"
    task_rel = folder.relative_to(worktree).as_posix()
    for commit in (task_commit, withhold_commit):
        names = [
            line for line in git(bare, "diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines() if line
        ]
        assert names == [f"{task_rel}/STORY.md", f"{task_rel}/records.jsonl"]
    triage_names = [
        line
        for line in git(bare, "diff-tree", "--no-commit-id", "--name-only", "-r", triage_commit).splitlines()
        if line
    ]
    assert triage_names == [f"tasklog/triage/{need_id}.jsonl"]

    # The current log no longer holds the span, and nothing remains unpushed.
    current = records_file.read_text(encoding="utf-8")
    assert _AWS_KEY not in current
    assert "<withheld:aws-access-key-id:" in current
    assert cli.main(["check", "--unpushed"], workspace=repo, clock=_CLOCK) == ExitCode.OK
