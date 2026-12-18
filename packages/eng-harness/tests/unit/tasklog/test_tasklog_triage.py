"""Needs, triage, release-public, answered and digest (plan 0015 T12; spec 0015 AC17, AC29, AC30, 4.3.1, 4.5.1)."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from eng_contract.ids import Clock, FixedClock, IdSource, SeededIdSource
from pydantic import TypeAdapter

from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._cli import main as cli_main
from eng_harness.tasklog._records import Answered, PublicReleased, TaskRecord, Triaged, TriageLine
from eng_harness.tasklog._store import append_record

_AT = "2026-11-14T10:00:00Z"
_ZERO_SHA = "0" * 64
_DEV = "dev-session:B-478"
_COMMIT_SHA = "a1b2c3d4" * 5
_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
_RECORDS = TypeAdapter(TaskRecord)
_TRIAGE = TypeAdapter(TriageLine)


def _sha(data: bytes) -> str:
    """Return the lowercase hex SHA-256 digest of `data`."""
    return hashlib.sha256(data).hexdigest()


def _setup_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a workspace root with a minimal `[tasklog]` harness.toml and log worktree folder."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    worktree = repo / ".eng" / "tasklog" / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    (repo / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n",
        encoding="utf-8",
    )
    return repo, worktree


def _open_task(
    repo: Path,
    worktree: Path,
    clock: Clock,
    ids: IdSource,
    *,
    title: str,
    text: str,
    filename: str,
    project_label: str | None = None,
) -> tuple[str, Path]:
    """Open a task via the CLI and return `(task_id, records_path)`."""
    in_dir = repo / ".eng" / "tasklog" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)
    said_file = in_dir / filename
    said_file.write_text(text, encoding="utf-8")
    argv = ["open", "--said-file", str(said_file), "--lang", "en", "--title", title, "--json"]
    if project_label is not None:
        argv += ["--project-label", project_label]
    code = cli_main(argv, workspace=repo, clock=clock, ids=ids)
    assert code == ExitCode.OK
    current = json.loads((repo / ".eng" / "tasklog" / "current.json").read_text(encoding="utf-8"))
    task_id = str(current["task_id"])
    matches = list((worktree / "tasklog" / "tasks").glob(f"*/*/{task_id}/records.jsonl"))
    assert len(matches) == 1
    return task_id, matches[0]


def _missing_id(
    repo: Path,
    clock: Clock,
    ids: IdSource,
    capsys: pytest.CaptureFixture[str],
    *,
    category: str,
    need_en: str,
    target: str | None = None,
    gap_id: str | None = None,
) -> str:
    """Record one need through the CLI and return its need id from the JSON line."""
    argv = ["missing", "--category", category, "--need", need_en, "--json"]
    if target is not None:
        argv += ["--target", target]
    if gap_id is not None:
        argv += ["--gap-id", gap_id]
    code = cli_main(argv, workspace=repo, clock=clock, ids=ids)
    assert code == ExitCode.OK
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    return str(payload["need_id"])


def _triage_argv(need_id: str, public_en: str, *, outcome: str = "new_spec") -> list[str]:
    """The `triage` argv of one stored, unreleased public description."""
    return [
        "triage",
        need_id,
        "--outcome",
        outcome,
        "--public-en",
        public_en,
        "--as",
        _DEV,
        "--json",
    ]


def _read_lines(path: Path) -> list[TriageLine]:
    """Parse every line of a triage file through the `TriageLine` union."""
    return [_TRIAGE.validate_json(line) for line in path.read_bytes().split(b"\n") if line]


def _tree_files(worktree: Path) -> dict[str, bytes]:
    """Every file under the worktree log folder, by repository-relative path."""
    root = worktree / "tasklog"
    return {
        path.relative_to(worktree).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()
    }


def _run_attached_payload(task_id: str, model_files: list[str]) -> dict[str, Any]:
    """One `run_attached` payload holding base model file names (spec 0015 4.3)."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": _AT,
        "kind": "run_attached",
        "by": "harness",
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        "run_id": "run_01KDVDNA00EEHMW00B9ZA4ZDSH",
        "workflow": "model_edit_cycle",
        "status": "COMPLETED",
        "event_count": 3,
        "last_seq": 3,
        "chain_sha256": "b" * 64,
        "report": "runs/run_01KDVDNA00EEHMW00B9ZA4ZDSH/report/report.html",
        "unreleased_tools": {},
        "timings": {"machine_ms": 1, "waiting_ms": 0, "resumes": 0},
        "model_files": model_files,
    }


def test_triage_containment(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC29: triage writes only the need's file, needs a release-bound identity, and leaks no text in listings."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t12-containment", clock)
    _task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Owner request with one need",
        text="Please do the requested work.",
        filename="request_triage.txt",
    )
    capsys.readouterr()
    need_id = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="no_workflow",
        need_en="needmarkerphrase for a client workflow.",
        target="dxf_to_etabs_model",
    )
    before = _tree_files(worktree)
    records_before = records_file.read_bytes()
    public_en = "A workflow that builds a model from drawings."

    # The development-session identity and the public text are both required; an agent identity refuses.
    assert (
        cli_main(
            ["triage", need_id, "--outcome", "new_spec", "--public-en", public_en], workspace=repo, clock=clock, ids=ids
        )
        == ExitCode.USAGE
    )
    assert (
        cli_main(["triage", need_id, "--outcome", "new_spec", "--as", _DEV], workspace=repo, clock=clock, ids=ids)
        == ExitCode.USAGE
    )
    assert (
        cli_main(
            [*_triage_argv(need_id, public_en)[:-3], "--as", "agent:test-tool", "--json"],
            workspace=repo,
            clock=clock,
            ids=ids,
        )
        == ExitCode.USAGE
    )
    assert _tree_files(worktree) == before

    code = cli_main(_triage_argv(need_id, "publicmarkerphrase:" + public_en), workspace=repo, clock=clock, ids=ids)
    assert code == ExitCode.OK
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["need_id"] == need_id
    after = _tree_files(worktree)
    assert set(after) - set(before) == {f"tasklog/triage/{need_id}.jsonl"}
    assert records_file.read_bytes() == records_before
    stored = _read_lines(worktree / "tasklog" / "triage" / f"{need_id}.jsonl")
    assert len(stored) == 1
    first = stored[0]
    assert isinstance(first, Triaged)
    assert first.outcome == "new_spec"
    assert first.by == _DEV
    assert first.public_en_sha256 == _sha(first.public_en.encode("utf-8"))

    # An unknown need exits NOT_FOUND and writes nothing.
    assert (
        cli_main(_triage_argv("need_task_01NOWHERE_1", public_en), workspace=repo, clock=clock, ids=ids)
        == ExitCode.NOT_FOUND
    )
    assert _tree_files(worktree) == after

    # `needs` lists ids and categories only: neither the need text nor the unreleased public text.
    assert cli_main(["needs", "--state", "triaged"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    text_out = capsys.readouterr().out
    assert need_id in text_out
    assert "no_workflow" in text_out
    assert "needmarkerphrase" not in text_out
    assert "publicmarkerphrase" not in text_out
    assert cli_main(["needs", "--json"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    json_out = capsys.readouterr().out
    assert "needmarkerphrase" not in json_out
    assert "publicmarkerphrase" not in json_out
    entries = json.loads(json_out.strip().splitlines()[-1])["needs"]
    assert entries[0]["state"] == "triaged"
    assert entries[0]["outcome"] == "new_spec"


def test_public_en_needs_release(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC29: a project label or model name in `public_en` refuses; only a released text reaches the digest."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t12-release", clock)
    task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Owner request with a labelled project",
        text="Please do the requested work.",
        filename="request_label.txt",
        project_label="HarborView",
    )
    capsys.readouterr()
    locks = repo / ".eng" / "tasklog" / "locks"
    append_record(records_file, locks, _RECORDS.validate_python(_run_attached_payload(task_id, ["VillaEDB.EDB"])))
    need_id = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="no_workflow",
        need_en="A workflow for the labelled project.",
        target="dxf_to_etabs_model",
    )
    triage_file = worktree / "tasklog" / "triage" / f"{need_id}.jsonl"

    labeled = cli_main(
        _triage_argv(need_id, "A workflow for HarborView drawings."), workspace=repo, clock=clock, ids=ids
    )
    assert labeled == ExitCode.REFUSED
    assert "HarborView" not in capsys.readouterr().err
    modelled = cli_main(
        _triage_argv(need_id, "A workflow that reads VillaEDB.EDB files."), workspace=repo, clock=clock, ids=ids
    )
    assert modelled == ExitCode.REFUSED
    assert "VillaEDB" not in capsys.readouterr().err
    assert not triage_file.exists()

    public_en = "A workflow that builds a model from drawings."
    assert cli_main(_triage_argv(need_id, public_en), workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    capsys.readouterr()

    # Unreleased: the digest prints neither form of it.
    assert cli_main(["digest"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert public_en not in capsys.readouterr().out
    assert cli_main(["digest", "--json"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    digest_payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert digest_payload["released"] == []

    # Release binds the exact latest text and hashes the owner's reply file.
    reply = tmp_path / "owner-reply.txt"
    reply.write_text("Yes, that wording may be published.\n", encoding="utf-8")
    assert (
        cli_main(
            ["release-public", need_id, "--reply-file", str(reply), "--json"], workspace=repo, clock=clock, ids=ids
        )
        == ExitCode.OK
    )
    capsys.readouterr()
    lines = _read_lines(triage_file)
    assert isinstance(lines[1], PublicReleased)
    assert lines[1].public_en_released == "owner"
    assert lines[1].reply_sha256 == _sha(reply.read_bytes())
    assert lines[1].public_en_sha256 == _sha(public_en.encode("utf-8"))

    assert cli_main(["digest"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert public_en in capsys.readouterr().out

    # A later triage replaces the text: both texts stay out of the digest until the new one is released.
    replacement = "A workflow that prepares drawings for a model."
    assert (
        cli_main(_triage_argv(need_id, replacement, outcome="covered"), workspace=repo, clock=clock, ids=ids)
        == ExitCode.OK
    )
    capsys.readouterr()
    assert cli_main(["digest"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    digest_out = capsys.readouterr().out
    assert public_en not in digest_out
    assert replacement not in digest_out

    assert (
        cli_main(["release-public", need_id, "--reply-file", str(reply)], workspace=repo, clock=clock, ids=ids)
        == ExitCode.OK
    )
    capsys.readouterr()
    assert cli_main(["digest"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert replacement in capsys.readouterr().out

    # Answered records the release and commit; a malformed commit is a usage refusal writing nothing.
    before = triage_file.read_bytes()
    assert (
        cli_main(
            ["answered", need_id, "--release", "eng-harness==0.2.0", "--commit", "not-a-sha"],
            workspace=repo,
            clock=clock,
            ids=ids,
        )
        == ExitCode.USAGE
    )
    assert triage_file.read_bytes() == before
    assert (
        cli_main(
            ["answered", need_id, "--release", "eng-harness==0.2.0", "--commit", _COMMIT_SHA, "--json"],
            workspace=repo,
            clock=clock,
            ids=ids,
        )
        == ExitCode.OK
    )
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["release"] == "eng-harness==0.2.0"
    stored = _read_lines(triage_file)
    assert isinstance(stored[-1], Answered)
    assert cli_main(["needs", "--state", "answered"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert need_id in capsys.readouterr().out

    # Releasing a need that was never triaged is refused; an unknown need is NOT_FOUND.
    other_id = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="host_limitation",
        need_en="A host capability that is missing.",
        target="host_capability",
    )
    assert (
        cli_main(["release-public", other_id, "--reply-file", str(reply)], workspace=repo, clock=clock, ids=ids)
        == ExitCode.REFUSED
    )
    capsys.readouterr()
    assert (
        cli_main(
            ["release-public", "need_task_01NOWHERE_9", "--reply-file", str(reply)],
            workspace=repo,
            clock=clock,
            ids=ids,
        )
        == ExitCode.NOT_FOUND
    )


def test_digest_containment(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC30: the digest holds only ids, categories, counts and released `public_en`."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t12-digest", clock)
    _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Owner request for the digest",
        text="ownerwordsmarkerphrase please do the work.",
        filename="request_digest.txt",
        project_label="HarborView",
    )
    capsys.readouterr()
    first = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="no_workflow",
        need_en="needonephrasemarker for the client.",
        target="dxf_to_etabs_model",
    )
    second = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="host_limitation",
        need_en="needtwophrasemarker in the host.",
        target="host_export",
    )
    released_text = "A workflow that builds a model from drawings."
    unreleased_text = "A host export that has not been released."
    assert cli_main(_triage_argv(first, released_text), workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert cli_main(_triage_argv(second, unreleased_text), workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    capsys.readouterr()
    reply = tmp_path / "reply.txt"
    reply.write_text("Release approved.\n", encoding="utf-8")
    assert (
        cli_main(["release-public", first, "--reply-file", str(reply)], workspace=repo, clock=clock, ids=ids)
        == ExitCode.OK
    )
    capsys.readouterr()

    assert cli_main(["digest"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    out = capsys.readouterr().out
    assert released_text in out
    assert unreleased_text not in out
    assert "needonephrasemarker" not in out
    assert "needtwophrasemarker" not in out
    assert "ownerwordsmarkerphrase" not in out
    assert "HarborView" not in out
    assert first in out
    assert "no_workflow: 1" in out
    assert "host_limitation: 1" in out
    assert "needs: 2" in out

    assert cli_main(["digest", "--json"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["needs"] == 2
    assert payload["counts"] == {"untriaged": 0, "triaged": 2, "answered": 0}
    assert [entry["public_en"] for entry in payload["released"]] == [released_text]

    # `--since` filters by the need's date (the fixed clock day is 2023-11-14).
    assert cli_main(["digest", "--since", "2023-11-15"], workspace=repo, clock=clock, ids=ids) == ExitCode.OK
    assert "needs: 0" in capsys.readouterr().out
    assert cli_main(["digest", "--since", "yesterday"], workspace=repo, clock=clock, ids=ids) == ExitCode.USAGE


def test_triage_free_text_guard_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC29: a guard hit in triage free text is refused with exit 3, naming field and rule, never the text."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t12-guard", clock)
    _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Owner request for the guard",
        text="Please do the requested work.",
        filename="request_guard.txt",
    )
    capsys.readouterr()
    need_id = _missing_id(
        repo,
        clock,
        ids,
        capsys,
        category="no_workflow",
        need_en="A workflow that is missing.",
        target="dxf_to_etabs_model",
    )
    triage_file = worktree / "tasklog" / "triage" / f"{need_id}.jsonl"

    code = cli_main(
        _triage_argv(need_id, f"A workflow using {_AWS_KEY} for access."), workspace=repo, clock=clock, ids=ids
    )
    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert "public_en" in captured.err
    assert "aws-access-key-id" in captured.err
    assert _AWS_KEY not in captured.err + captured.out
    assert not triage_file.exists()

    personal = r"A workflow stored under C:\Users\alice\project."
    code = cli_main(_triage_argv(need_id, personal), workspace=repo, clock=clock, ids=ids)
    captured = capsys.readouterr()
    assert code == ExitCode.REFUSED
    assert "public_en" in captured.err
    assert "personal-path" in captured.err
    assert "alice" not in captured.err + captured.out
    assert not triage_file.exists()
