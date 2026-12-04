"""Completeness checks TLC001 to TLC009, warnings TLW001 to TLW003, and the close refusal (spec 0015 AC24, AC39)."""

import datetime
import hashlib
import json
from collections.abc import Iterable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from eng_contract.ids import FixedClock
from pydantic import TypeAdapter

from eng_harness.cli._exit import ExitCode
from eng_harness.tasklog._records import TaskRecord
from eng_harness.tasklog._render import render_story
from eng_harness.tasklog._store import append_record

_AT = "2026-11-14T10:00:00Z"
_OPENED = datetime.datetime(2026, 11, 14, 10, 0, 0, tzinfo=datetime.UTC)
_NOW = datetime.datetime(2026, 11, 14, 12, 0, 0, tzinfo=datetime.UTC)
_LATE = _OPENED + datetime.timedelta(hours=25)
_TASK = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_TASK_B = "task_01KDVDNA00EEHMW00B9ZA4ZDSJ"
_TASK_C = "task_01KDVDNA00EEHMW00B9ZA4ZDSK"
_TASK_D = "task_01KDVDNA00EEHMW00B9ZA4ZDSM"
_NEED = "need_01KDVDNA00EEHMW00B9ZA4ZDSH_1"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_ARABIC = "من فضلك نفذ المطلوب"
_REPO_COMMIT = "a" * 40
_VECTORS_PATH = Path(__file__).resolve().parents[2] / "data" / "tasklog" / "secret_vectors.json"
_RECORDS = TypeAdapter(TaskRecord)


def _check_module() -> ModuleType:
    """Import eng_harness.tasklog._check dynamically so pytest collects tests before implementation exists."""
    module_name = "eng_harness.tasklog._check"
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name:
            raise
        pytest.fail(f"Missing task-log check module: {module_name}", pytrace=False)


def _cli_module() -> ModuleType:
    """Import eng_harness.tasklog._cli dynamically (spec 0015 §4.5.1)."""
    return import_module("eng_harness.tasklog._cli")


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repository with `[tasklog]` in harness.toml; the log worktree and the lock folder (spec 0015 §4.6)."""
    repo = tmp_path / "repo"
    worktree = repo / ".eng" / "tasklog" / "worktree"
    worktree.mkdir(parents=True)
    (repo / "harness.toml").write_text(
        f'[tasklog]\nworktree = "{worktree.as_posix()}"\n'
        'integration_branch = "build/v1"\n'
        'policy = "full"\n'
        "require_task = true\n",
        encoding="utf-8",
    )
    return repo, worktree, repo / ".eng" / "tasklog" / "locks"


def _records_file(worktree: Path, task_id: str, month: str = "11") -> Path:
    """The records file of `task_id` under the log worktree (spec 0015 §4.2)."""
    return worktree / "tasklog" / "tasks" / "2026" / month / task_id / "records.jsonl"


def _sha(data: bytes) -> str:
    """The SHA-256 of `data` as lowercase hex."""
    return hashlib.sha256(data).hexdigest()


def _payload(task_id: str, kind: str, at: str = _AT, **fields: Any) -> dict[str, Any]:
    """One record payload with the common fields of spec 0015 §4.3; the store assigns seq and prev_sha256."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": task_id,
        "seq": 1,
        "at": at,
        "kind": kind,
        "by": _AGENT,
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
        **fields,
    }


def _opened(task_id: str, at: str = _AT) -> dict[str, Any]:
    """A task_opened payload opened at `at` (spec 0015 §4.3)."""
    return _payload(
        task_id,
        "task_opened",
        at=at,
        title_en="Build the model from the drawings.",
        agent={"tool": "test-tool"},
        session={"place": "local"},
        repo_commit=_REPO_COMMIT,
        integration_branch="build/v1",
        harness_version="0.1.0",
    )


def _owner(task_id: str, text: str, lang: str = "ar", role: str = "request") -> dict[str, Any]:
    """An owner_words payload whose text_sha256 is the hash of the input bytes (spec 0015 §4.3)."""
    return _payload(task_id, "owner_words", role=role, lang=lang, text=text, text_sha256=_sha(text.encode("utf-8")))


def _request(task_id: str) -> dict[str, Any]:
    """The owner's request in Arabic (spec 0015 §4.3, TLC002)."""
    return _owner(task_id, _ARABIC)


def _narration(task_id: str, text_en: str) -> dict[str, Any]:
    """A narration payload (spec 0015 §4.3)."""
    return _payload(task_id, "narration", text_en=text_en)


def _searched(task_id: str) -> dict[str, Any]:
    """A searched payload that found nothing (spec 0015 §4.3)."""
    return _payload(
        task_id,
        "searched",
        for_en="a workflow that starts from DXF",
        where="workflow_registry",
        result="not_found",
        detail_en="no workflow registry in this build",
        refs=[],
        catalog="unavailable",
    )


def _not_found(task_id: str, evidence: list[str]) -> dict[str, Any]:
    """A not_found payload of category no_workflow citing `evidence` (spec 0015 §4.3, TLC003)."""
    return _payload(
        task_id,
        "not_found",
        need_id=_NEED,
        category="no_workflow",
        target="dxf_to_model",
        need_en="One workflow from DXF drawings to a model.",
        evidence=evidence,
        blocking=True,
    )


def _did_instead(task_id: str) -> dict[str, Any]:
    """A did_instead payload (spec 0015 §4.3)."""
    return _payload(task_id, "did_instead", way="owner_by_hand", text_en="The owner ran the tools himself.", refs=[])


def _closed(task_id: str, status: str = "DONE", open_needs: list[str] | None = None) -> dict[str, Any]:
    """A task_closed payload (spec 0015 §4.3)."""
    return _payload(
        task_id,
        "task_closed",
        status=status,
        summary_en="Finished.",
        open_needs=[] if open_needs is None else open_needs,
    )


def _handoff(task_id: str) -> dict[str, Any]:
    """A handoff payload to the next session (spec 0015 §4.3, TLC005)."""
    return _payload(
        task_id,
        "handoff",
        to="next_session",
        done_en="The request was read.",
        left_en="The model is not built.",
        why_en="The session ended.",
    )


def _write(records: Path, locks: Path, payloads: Iterable[dict[str, Any]]) -> list[TaskRecord]:
    """Append each payload through the store, so seq and prev_sha256 are chained as in production (spec 0015 §4.2)."""
    return [append_record(records, locks, _RECORDS.validate_python(payload)) for payload in payloads]


def _codes(findings: Iterable[Any]) -> set[str]:
    """The check codes of `findings`, errors and warnings alike."""
    return {finding.code for finding in findings}


def test_check_tlc001(tmp_path: Path) -> None:
    """TLC001 fails when a stored line changed after the chain was written, and passes an intact chain (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    _write(records, locks, [_opened(_TASK), _request(_TASK), _narration(_TASK, "Built the model."), _closed(_TASK)])
    assert "TLC001" not in _codes(check.check_task_file(worktree, records, now=_NOW))

    records.write_bytes(records.read_bytes().replace(b"Built the model.", b"Built the model!"))
    assert "TLC001" in _codes(check.check_task_file(worktree, records, now=_NOW))


def test_check_tlc002(tmp_path: Path) -> None:
    """TLC002 fails when the second record is not the owner's request, and passes with the request (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    good = _records_file(worktree, _TASK)
    _write(good, locks, [_opened(_TASK), _request(_TASK), _closed(_TASK)])
    assert "TLC002" not in _codes(check.check_task_file(worktree, good, now=_NOW))

    bad = _records_file(worktree, _TASK_B)
    _write(bad, locks, [_opened(_TASK_B), _narration(_TASK_B, "Started."), _closed(_TASK_B)])
    assert "TLC002" in _codes(check.check_task_file(worktree, bad, now=_NOW))


def test_check_tlc003(tmp_path: Path) -> None:
    """TLC003 fails a no_workflow need that cites no searched record, and passes one that cites the search (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    good = _records_file(worktree, _TASK)
    _write(
        good,
        locks,
        [
            _opened(_TASK),
            _request(_TASK),
            _searched(_TASK),
            _not_found(_TASK, ["#3"]),
            _closed(_TASK, "BLOCKED", [_NEED]),
        ],
    )
    assert "TLC003" not in _codes(check.check_task_file(worktree, good, now=_NOW))

    bad = _records_file(worktree, _TASK_B)
    _write(
        bad,
        locks,
        [
            _opened(_TASK_B),
            _request(_TASK_B),
            _searched(_TASK_B),
            _not_found(_TASK_B, ["#1"]),
            _closed(_TASK_B, "BLOCKED", [_NEED]),
        ],
    )
    assert "TLC003" in _codes(check.check_task_file(worktree, bad, now=_NOW))


def test_check_tlc004(tmp_path: Path) -> None:
    """TLC004 fails a DONE task with a not_found and no did_instead, or without open_needs; other closes pass (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)

    def task(task_id: str, *, did_instead: bool, status: str, open_needs: list[str]) -> list[dict[str, Any]]:
        """A closed task with one not_found and optionally a did_instead."""
        rows = [_opened(task_id), _request(task_id), _searched(task_id), _not_found(task_id, ["#3"])]
        if did_instead:
            rows.append(_did_instead(task_id))
        rows.append(_closed(task_id, status, open_needs))
        return rows

    cases = {
        _TASK: (False, "DONE", [_NEED], True),
        _TASK_B: (True, "DONE", [_NEED], False),
        _TASK_C: (False, "BLOCKED", [_NEED], False),
        _TASK_D: (True, "DONE", [], True),
    }
    for task_id, (did_instead, status, open_needs, failing) in cases.items():
        records = _records_file(worktree, task_id)
        _write(records, locks, task(task_id, did_instead=did_instead, status=status, open_needs=open_needs))
        codes = _codes(check.check_task_file(worktree, records, now=_NOW))
        assert ("TLC004" in codes) is failing, task_id


def test_check_tlc005(tmp_path: Path) -> None:
    """TLC005 names an open session task that is neither closed nor handed off; earlier tasks are ignored (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    _write(_records_file(worktree, _TASK), locks, [_opened(_TASK), _request(_TASK), _closed(_TASK)])
    _write(_records_file(worktree, _TASK_C), locks, [_opened(_TASK_C), _request(_TASK_C), _handoff(_TASK_C)])
    _write(_records_file(worktree, _TASK_B), locks, [_opened(_TASK_B), _request(_TASK_B)])
    _write(_records_file(worktree, _TASK_D, "10"), locks, [_opened(_TASK_D, "2026-10-15T09:00:00Z"), _request(_TASK_D)])

    findings = check.check_session(worktree, "2026-11-01")
    assert {(finding.code, finding.task_id) for finding in findings} == {("TLC005", _TASK_B)}

    _write(_records_file(worktree, _TASK_B), locks, [_closed(_TASK_B)])
    assert "TLC005" not in _codes(check.check_session(worktree, "2026-11-01"))


def test_check_tlc007(tmp_path: Path) -> None:
    """TLC007 fails a STORY.md that differs from its rendering, and passes the rendering itself (AC24, AC20)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    records = _records_file(worktree, _TASK)
    stored = _write(
        records, locks, [_opened(_TASK), _request(_TASK), _narration(_TASK, "Read the request."), _closed(_TASK)]
    )
    story = records.parent / "STORY.md"
    rendered = render_story(stored).encode("utf-8")

    story.write_bytes(rendered)
    assert "TLC007" not in _codes(check.check_task_file(worktree, records, now=_NOW))

    story.write_bytes(rendered.replace(b"Read the request.", b"Read the request!"))
    assert "TLC007" in _codes(check.check_task_file(worktree, records, now=_NOW))


def test_check_tlc009(tmp_path: Path) -> None:
    """TLC009 fails a stored agent field that the guard would refuse, and passes clean text (AC24, §4.4)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    vectors = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))["vectors"]
    aws_key = "".join(next(vector["parts"] for vector in vectors if vector["id"] == "aws"))

    good = _records_file(worktree, _TASK)
    _write(good, locks, [_opened(_TASK), _request(_TASK), _narration(_TASK, "Read the request."), _closed(_TASK)])
    assert "TLC009" not in _codes(check.check_task_file(worktree, good, now=_NOW))

    bad = _records_file(worktree, _TASK_B)
    _write(
        bad,
        locks,
        [_opened(_TASK_B), _request(_TASK_B), _narration(_TASK_B, f"Key {aws_key} was seen."), _closed(_TASK_B)],
    )
    assert "TLC009" in _codes(check.check_task_file(worktree, bad, now=_NOW))


def test_check_tlw001(tmp_path: Path) -> None:
    """TLW001 warns on a number in a *_en field and passes text without one (AC24, §4.3 numbers rule)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    good = _records_file(worktree, _TASK)
    _write(good, locks, [_opened(_TASK), _request(_TASK), _narration(_TASK, "Read the beams."), _closed(_TASK)])
    assert "TLW001" not in _codes(check.check_task_file(worktree, good, now=_NOW))

    bad = _records_file(worktree, _TASK_B)
    _write(bad, locks, [_opened(_TASK_B), _request(_TASK_B), _narration(_TASK_B, "Read 3 beams."), _closed(_TASK_B)])
    assert "TLW001" in _codes(check.check_task_file(worktree, bad, now=_NOW))


def test_check_tlw002(tmp_path: Path) -> None:
    """TLW002 warns on question marks standing in for non-Latin owner words, and passes the words (AC24, §4.5.2)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    good = _records_file(worktree, _TASK)
    _write(good, locks, [_opened(_TASK), _request(_TASK), _closed(_TASK)])
    assert "TLW002" not in _codes(check.check_task_file(worktree, good, now=_NOW))

    bad = _records_file(worktree, _TASK_B)
    _write(bad, locks, [_opened(_TASK_B), _owner(_TASK_B, "????????"), _closed(_TASK_B)])
    assert "TLW002" in _codes(check.check_task_file(worktree, bad, now=_NOW))


def test_check_tlw003(tmp_path: Path) -> None:
    """TLW003 warns on a task open for more than 24 hours and passes a recent open task or a closed one (AC24)."""
    check = _check_module()
    _, worktree, locks = _setup(tmp_path)
    recent = _records_file(worktree, _TASK)
    _write(recent, locks, [_opened(_TASK), _request(_TASK)])
    assert "TLW003" not in _codes(check.check_task_file(worktree, recent, now=_NOW))

    old = _records_file(worktree, _TASK_B)
    _write(old, locks, [_opened(_TASK_B), _request(_TASK_B)])
    assert "TLW003" in _codes(check.check_task_file(worktree, old, now=_LATE))

    closed = _records_file(worktree, _TASK_C)
    _write(closed, locks, [_opened(_TASK_C), _request(_TASK_C), _closed(_TASK_C)])
    assert "TLW003" not in _codes(check.check_task_file(worktree, closed, now=_LATE))


def test_close_refused_while_incomplete(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`close` is refused with exit 3, naming TLC004 or TLC002, and writes nothing; a complete task closes (AC39)."""
    _check_module()
    cli = _cli_module()
    repo, worktree, locks = _setup(tmp_path)
    clock = FixedClock(1_700_000_000_000, 1_000)

    incomplete = _records_file(worktree, _TASK)
    _write(incomplete, locks, [_opened(_TASK), _request(_TASK), _searched(_TASK), _not_found(_TASK, ["#3"])])
    before = incomplete.read_bytes()
    code = cli.main(
        ["close", "--task", _TASK, "--status", "DONE", "--summary", "Finished."],
        workspace=repo,
        clock=clock,
    )
    assert code == ExitCode.REFUSED
    assert "TLC004" in capsys.readouterr().err
    assert incomplete.read_bytes() == before

    no_request = _records_file(worktree, _TASK_B)
    _write(no_request, locks, [_opened(_TASK_B), _narration(_TASK_B, "Started.")])
    code = cli.main(
        ["close", "--task", _TASK_B, "--status", "BLOCKED", "--summary", "Stopped."],
        workspace=repo,
        clock=clock,
    )
    assert code == ExitCode.REFUSED
    assert "TLC002" in capsys.readouterr().err

    code = cli.main(
        ["close", "--task", _TASK, "--status", "BLOCKED", "--summary", "Stopped."],
        workspace=repo,
        clock=clock,
    )
    assert code == ExitCode.OK
