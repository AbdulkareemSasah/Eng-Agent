"""Tests for task-log record sub-commands: search, missing, refused, add --batch (plan 0015 T5; AC16-AC19)."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from eng_contract.canonical import canonical_json
from eng_contract.ids import Clock, FixedClock, IdSource, SeededIdSource
from pydantic import TypeAdapter

from eng_harness._runlock import RunLock
from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._cli import main as cli_main
from eng_harness.tasklog._ids import new_need_id
from eng_harness.tasklog._records import (
    DidInstead,
    Handoff,
    Narration,
    NotFound,
    RunRefused,
    Searched,
    TaskRecord,
    TriageLine,
)
from eng_harness.tasklog._store import MAX_FILE_BYTES, append_record, append_triage

_AT = "2026-11-14T10:00:00Z"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_DEV = "dev-session:B-478"
_COMMIT_SHA = "a1b2c3d4" * 5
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
) -> tuple[str, Path]:
    """Open a task via the CLI and return `(task_id, records_path)`."""
    in_dir = repo / ".eng" / "tasklog" / "in"
    in_dir.mkdir(parents=True, exist_ok=True)
    said_file = in_dir / filename
    said_file.write_text(text, encoding="utf-8")

    code = cli_main(
        ["open", "--said-file", str(said_file), "--lang", "en", "--title", title],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code == ExitCode.OK

    current = json.loads((repo / ".eng" / "tasklog" / "current.json").read_text(encoding="utf-8"))
    task_id = str(current["task_id"])
    matches = list((worktree / "tasklog" / "tasks").glob(f"*/*/{task_id}/records.jsonl"))
    assert len(matches) == 1
    return task_id, matches[0]


def _read_chained_records(records_file: Path) -> list[TaskRecord]:
    """Parse `records.jsonl` through `TaskRecord`, asserting LF-only framing, consecutive seq and SHA-256 chain."""
    raw = records_file.read_bytes()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    lines = raw.split(b"\n")[:-1]
    records = [_RECORDS.validate_json(line) for line in lines]
    assert [record.seq for record in records] == list(range(1, len(records) + 1))
    assert records[0].prev_sha256 == _ZERO_SHA
    for index in range(1, len(records)):
        assert records[index].prev_sha256 == _sha(lines[index - 1] + b"\n")
    return records


def _not_found_record(
    task_id: str,
    need_id: str,
    *,
    category: str,
    need_en: str,
    target: str | None = None,
    gap_id: str | None = None,
) -> TaskRecord:
    """Build a valid `NotFound` task record for fixture setup."""
    payload: dict[str, Any] = {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": _AT,
        "kind": "not_found",
        "by": _AGENT,
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        "need_id": need_id,
        "category": category,
        "need_en": need_en,
        "target": target,
        "gap_id": gap_id,
        "evidence": ["#2"],
        "blocking": True,
    }
    return _RECORDS.validate_python(payload)


def _triaged_line(need_id: str, public_en: str) -> TriageLine:
    """Build a valid `Triaged` triage line (`harness.tasklog_triage/1`)."""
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


def _answered_line(need_id: str, release: str) -> TriageLine:
    """Build a valid `Answered` triage line (`harness.tasklog_triage/1`)."""
    return _TRIAGE.validate_python(
        {
            "schema": "harness.tasklog_triage/1",
            "need_id": need_id,
            "seq": 2,
            "at": _AT,
            "kind": "answered",
            "by": _DEV,
            "redactions": [],
            "prev_sha256": _ZERO_SHA,
            "release": release,
            "commit": _COMMIT_SHA,
        }
    )


def test_catalog_unavailable_is_recorded(tmp_path: Path) -> None:
    """AC16: `search` records `catalog: unavailable` while the workflow registry module is absent (spec 0015 §4.5.1)."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t5-search", clock)

    _task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Build an ETABS model from DXF drawings",
        text="Please build the structural model from the DXF drawings.",
        filename="request_search.txt",
    )

    code = cli_main(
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
            "--ref",
            "packages/eng-harness/docs/specs/0007-model-edit-cycle.md",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code == ExitCode.OK

    records = _read_chained_records(records_file)
    assert len(records) == 3
    searched = records[2]
    assert isinstance(searched, Searched)
    assert searched.for_en == "a workflow that starts from DXF"
    assert searched.where == "workflow_registry"
    assert searched.result == "not_found"
    assert searched.detail_en == "No workflow registry in this build."
    assert searched.refs == ["packages/eng-harness/docs/specs/0007-model-edit-cycle.md"]
    assert searched.catalog == "unavailable"


def test_missing_answered_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """AC17: `missing` prints the need id and the release of a matching answered triage file (§4.3.1, §4.5.1)."""
    repo, worktree = _setup_repo(tmp_path)
    locks_dir = repo / ".eng" / "tasklog" / "locks"
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t5-missing", clock)

    # Seed an earlier task with three needs and fixture triage files (`harness.tasklog_triage/1`).
    prior_task_id, prior_records = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Prior request with logged needs",
        text="Earlier owner request.",
        filename="prior_request.txt",
    )
    need_target = new_need_id(prior_task_id, 1)
    need_gap = new_need_id(prior_task_id, 2)
    need_unanswered = new_need_id(prior_task_id, 3)

    append_record(
        prior_records,
        locks_dir,
        _not_found_record(
            prior_task_id,
            need_target,
            category="no_workflow",
            need_en="One workflow from DXF drawings to a complete ETABS model.",
            target="dxf_to_etabs_model",
        ),
    )
    append_record(
        prior_records,
        locks_dir,
        _not_found_record(
            prior_task_id,
            need_gap,
            category="not_implemented",
            need_en="Edit kind slab_section.",
            gap_id="H-G1",
        ),
    )
    append_record(
        prior_records,
        locks_dir,
        _not_found_record(
            prior_task_id,
            need_unanswered,
            category="no_workflow",
            need_en="Workflow for retaining wall design.",
            target="retaining_wall_workflow",
        ),
    )

    triage_dir = worktree / "tasklog" / "triage"
    append_triage(triage_dir / f"{need_target}.jsonl", locks_dir, _triaged_line(need_target, "DXF workflow spec."))
    append_triage(triage_dir / f"{need_target}.jsonl", locks_dir, _answered_line(need_target, "eng-harness==0.2.0"))

    append_triage(triage_dir / f"{need_gap}.jsonl", locks_dir, _triaged_line(need_gap, "Slab section edit kind."))
    append_triage(triage_dir / f"{need_gap}.jsonl", locks_dir, _answered_line(need_gap, "eng-harness==0.3.0"))

    # Triaged only (no `answered` line); public_en mentions a release string to ensure model-level inspection.
    append_triage(
        triage_dir / f"{need_unanswered}.jsonl",
        locks_dir,
        _triaged_line(need_unanswered, "Not yet released in eng-harness==9.9.9."),
    )

    # Open the active task where `missing` will record new needs.
    task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="New task checking answered hints",
        text="Build the model from DXF drawings.",
        filename="active_request.txt",
    )
    capsys.readouterr()

    # 1. Match by (category, target) -> names eng-harness==0.2.0.
    code_target = cli_main(
        [
            "missing",
            "--category",
            "no_workflow",
            "--need",
            "One workflow from DXF drawings to an ETABS model.",
            "--target",
            "dxf_to_etabs_model",
            "--evidence",
            "#2",
            "--blocking",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_target == ExitCode.OK
    out_target = capsys.readouterr().out
    expected_need_1 = new_need_id(task_id, 1)
    assert expected_need_1 in out_target
    assert "eng-harness==0.2.0" in out_target

    # 2. Match by (category, gap_id) -> names eng-harness==0.3.0.
    code_gap = cli_main(
        [
            "missing",
            "--category",
            "not_implemented",
            "--need",
            "Slab section edit kind.",
            "--gap-id",
            "H-G1",
            "--evidence",
            "#2",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_gap == ExitCode.OK
    out_gap = capsys.readouterr().out
    expected_need_2 = new_need_id(task_id, 2)
    assert expected_need_2 in out_gap
    assert "eng-harness==0.3.0" in out_gap

    # 3. Unanswered need (no `answered` line in triage file) -> prints need_id only, no bogus release hint.
    code_unanswered = cli_main(
        [
            "missing",
            "--category",
            "no_workflow",
            "--need",
            "Retaining wall workflow.",
            "--target",
            "retaining_wall_workflow",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_unanswered == ExitCode.OK
    out_unanswered = capsys.readouterr().out
    expected_need_3 = new_need_id(task_id, 3)
    assert expected_need_3 in out_unanswered
    assert "eng-harness==9.9.9" not in out_unanswered
    assert "eng-harness==0.2.0" not in out_unanswered

    # 4. Same target but different category -> must not match (category plus target or gap id).
    code_diff_cat = cli_main(
        [
            "missing",
            "--category",
            "host_limitation",
            "--need",
            "Host limitation on the same target name.",
            "--target",
            "dxf_to_etabs_model",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_diff_cat == ExitCode.OK
    out_diff_cat = capsys.readouterr().out
    expected_need_4 = new_need_id(task_id, 4)
    assert expected_need_4 in out_diff_cat
    assert "eng-harness==0.2.0" not in out_diff_cat

    records = _read_chained_records(records_file)
    assert len(records) == 6
    first_nf = records[2]
    assert isinstance(first_nf, NotFound)
    assert first_nf.need_id == expected_need_1
    assert first_nf.category == "no_workflow"
    assert first_nf.target == "dxf_to_etabs_model"
    assert first_nf.blocking is True
    assert first_nf.evidence == ["#2"]

    second_nf = records[3]
    assert isinstance(second_nf, NotFound)
    assert second_nf.need_id == expected_need_2
    assert second_nf.category == "not_implemented"
    assert second_nf.gap_id == "H-G1"
    assert second_nf.blocking is False


def test_refused_mapping(tmp_path: Path) -> None:
    """AC18: `refused` writes `run_refused` and maps refusal kinds to `not_found` categories (spec 0015 §4.5.1)."""
    repo, worktree = _setup_repo(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t5-refused", clock)

    task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Run refusals mapped to needs",
        text="Run the requested workflow.",
        filename="request_refused.txt",
    )

    # 1. Unknown workflow -> `no_workflow`.
    code_unknown = cli_main(
        [
            "refused",
            "--workflow",
            "dxf_to_etabs_model",
            "--exit-code",
            "3",
            "--code",
            "UNKNOWN_WORKFLOW",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_unknown == ExitCode.OK

    # 2. `BASIS_INCOMPLETE` -> `value_without_source`.
    code_basis = cli_main(
        [
            "refused",
            "--workflow",
            "model_edit_cycle",
            "--exit-code",
            "3",
            "--code",
            "BASIS_INCOMPLETE",
            "--missing",
            "compare.length_mm",
            "--missing",
            "limits.drift_ratio",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_basis == ExitCode.OK

    # 3. "not available in this build" (exit 2) -> `harness_unavailable`.
    code_unavailable = cli_main(
        [
            "refused",
            "--workflow",
            "model_edit_cycle",
            "--exit-code",
            "2",
            "--code",
            "not available in this build",
        ],
        workspace=repo,
        clock=clock,
        ids=ids,
    )
    assert code_unavailable == ExitCode.OK

    records = _read_chained_records(records_file)
    assert len(records) == 8

    # Pair 1: unknown workflow -> no_workflow.
    ref1, nf1 = records[2], records[3]
    assert isinstance(ref1, RunRefused)
    assert ref1.workflow == "dxf_to_etabs_model"
    assert ref1.exit_code == 3
    assert ref1.code == "UNKNOWN_WORKFLOW"
    assert ref1.missing == []
    assert ref1.message_en
    assert isinstance(nf1, NotFound)
    assert nf1.need_id == new_need_id(task_id, 1)
    assert nf1.category == "no_workflow"

    # Pair 2: BASIS_INCOMPLETE -> value_without_source.
    ref2, nf2 = records[4], records[5]
    assert isinstance(ref2, RunRefused)
    assert ref2.workflow == "model_edit_cycle"
    assert ref2.exit_code == 3
    assert ref2.code == "BASIS_INCOMPLETE"
    assert ref2.missing == ["compare.length_mm", "limits.drift_ratio"]
    assert ref2.message_en
    assert isinstance(nf2, NotFound)
    assert nf2.need_id == new_need_id(task_id, 2)
    assert nf2.category == "value_without_source"

    # Pair 3: "not available in this build" -> harness_unavailable.
    ref3, nf3 = records[6], records[7]
    assert isinstance(ref3, RunRefused)
    assert ref3.workflow == "model_edit_cycle"
    assert ref3.exit_code == 2
    assert ref3.code == "not available in this build"
    assert ref3.missing == []
    assert ref3.message_en
    assert isinstance(nf3, NotFound)
    assert nf3.need_id == new_need_id(task_id, 3)
    assert nf3.category == "harness_unavailable"


def test_batch_atomic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC19: `add --batch` writes all records under one lock, or writes none (spec 0015 §4.2, §4.4, §4.5.1, §5, §6)."""
    repo, worktree = _setup_repo(tmp_path)
    locks_dir = repo / ".eng" / "tasklog" / "locks"
    in_dir = repo / ".eng" / "tasklog" / "in"
    clock = FixedClock(1_700_000_000_000, 1_000)
    ids = SeededIdSource(b"tasklog-t5-batch", clock)

    task_id, records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Batch append atomicity check",
        text="Check batch record appending.",
        filename="request_batch.txt",
    )

    # 1. Valid multi-record batch: all three records are written under a single lock acquisition.
    valid_batch = in_dir / "valid_batch.jsonl"
    valid_batch.write_text(
        "\n".join(
            [
                json.dumps({"kind": "narration", "text_en": "Checked the available workflows."}),
                json.dumps(
                    {
                        "kind": "did_instead",
                        "way": "owner_by_hand",
                        "text_en": "The owner runs the tool by hand.",
                        "refs": [],
                    }
                ),
                json.dumps(
                    {
                        "kind": "handoff",
                        "to": "owner",
                        "done_en": "Logged the missing workflow.",
                        "left_en": "Run the tool manually.",
                        "why_en": "No workflow exists in this build.",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    acquires: list[int] = []
    real_acquire = RunLock.acquire

    def _counting_acquire(self: RunLock) -> None:
        acquires.append(1)
        real_acquire(self)

    monkeypatch.setattr(RunLock, "acquire", _counting_acquire)
    code_ok = cli_main(["add", "--batch", str(valid_batch)], workspace=repo, clock=clock, ids=ids)
    assert code_ok == ExitCode.OK
    assert len(acquires) == 1

    records = _read_chained_records(records_file)
    assert len(records) == 5
    assert isinstance(records[2], Narration)
    assert records[2].text_en == "Checked the available workflows."
    assert isinstance(records[3], DidInstead)
    assert records[3].way == "owner_by_hand"
    assert isinstance(records[4], Handoff)
    assert records[4].to == "owner"

    # 2. Guard refusal on line 2 -> neither line 1 nor line 2 is written, exit 3, secret not echoed.
    secret_token = "ghp_" + "A1b2" * 9
    guard_batch = in_dir / "guard_batch.jsonl"
    guard_batch.write_text(
        "\n".join(
            [
                json.dumps({"kind": "narration", "text_en": "Clean first line that must roll back."}),
                json.dumps({"kind": "narration", "text_en": f"Leaky second line {secret_token}"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    before_guard = records_file.read_bytes()
    capsys.readouterr()
    code_guard = cli_main(["add", "--batch", str(guard_batch)], workspace=repo, clock=clock, ids=ids)
    captured_guard = capsys.readouterr()
    assert code_guard == ExitCode.REFUSED
    assert records_file.read_bytes() == before_guard
    assert secret_token not in captured_guard.err
    assert secret_token not in captured_guard.out

    # 3. Schema error on line 2 (extra forbidden field) -> neither line is written.
    invalid_batch = in_dir / "invalid_batch.jsonl"
    invalid_batch.write_text(
        "\n".join(
            [
                json.dumps({"kind": "narration", "text_en": "Valid first line that must not persist."}),
                json.dumps({"kind": "narration", "text_en": "Invalid second line.", "unknown_extra": 1}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    code_invalid = cli_main(["add", "--batch", str(invalid_batch)], workspace=repo, clock=clock, ids=ids)
    assert code_invalid in (ExitCode.USAGE, ExitCode.REFUSED)
    assert records_file.read_bytes() == before_guard

    # 4. Held task lock -> exit 4 (RUN_LOCKED), nothing written.
    monkeypatch.setattr(RunLock, "acquire", real_acquire)
    holder = RunLock(locks_dir / task_id)
    holder.acquire()
    try:
        code_locked = cli_main(["add", "--batch", str(valid_batch)], workspace=repo, clock=clock, ids=ids)
        assert code_locked == ExitCode.RUN_LOCKED
        assert records_file.read_bytes() == before_guard
    finally:
        holder.release()

    # 5. Size cap exceeded on line 2 while line 1 alone would fit -> neither line is written, exit 3 (TASKLOG_FULL).
    cap_task_id, cap_records_file = _open_task(
        repo,
        worktree,
        clock,
        ids,
        title="Batch size cap atomicity",
        text="Check batch size cap.",
        filename="request_cap.txt",
    )
    current_size = cap_records_file.stat().st_size
    last_line = cap_records_file.read_bytes().split(b"\n")[-2]
    probe = _not_found_record(cap_task_id, new_need_id(cap_task_id, 1), category="no_workflow", need_en="")
    probe_sealed = probe.model_copy(update={"seq": 3, "prev_sha256": _sha(last_line + b"\n")})
    fixed_len = len(canonical_json(_RECORDS.dump_python(probe_sealed, mode="json"))) + 1
    # Leave 450 bytes free: enough for one small narration line (~220 bytes), not two (~440+ bytes -> over cap).
    pad_len = MAX_FILE_BYTES - current_size - fixed_len - 450
    assert pad_len > 1000
    append_record(
        cap_records_file,
        locks_dir,
        _not_found_record(cap_task_id, new_need_id(cap_task_id, 1), category="no_workflow", need_en="x" * pad_len),
    )
    remaining = MAX_FILE_BYTES - cap_records_file.stat().st_size
    assert 350 <= remaining <= 550

    cap_batch = in_dir / "cap_batch.jsonl"
    cap_batch.write_text(
        "\n".join(
            [
                json.dumps({"kind": "narration", "text_en": "First line fits under cap."}),
                json.dumps({"kind": "narration", "text_en": "Second line pushes the batch past the cap."}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    before_cap = cap_records_file.read_bytes()
    code_cap = cli_main(["add", "--batch", str(cap_batch)], workspace=repo, clock=clock, ids=ids)
    assert code_cap == ExitCode.REFUSED
    assert cap_records_file.read_bytes() == before_cap
