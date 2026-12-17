"""Focused reproduction of the R2 dead-host save-recovery defect (lane 7e; decision note
`docs/build/proposals/dead-host-save-recovery.md`).

The three parametrized cuts kill the `column_design` worker between a save step's
`step_completed` and its `model_saved`, with the host dead: the working copy on disk already
holds the saved bytes while the journal still names the prior save, so the explicit
`restore` the engineer is offered feeds the prior hash to `HostPort.restore`, which rightly
rejects it with `CONFLICT`. These tests pass on the current code and pin both the defect and
the integrity invariants any fix (prior-snapshot preservation, or verified completed-save
recovery) must preserve: tampering and stale bytes still fail closed, the `_tools.py` save
proof contract is what it is today, and a clean dead-host cut still resumes through the
`engine.host_state` gate with no duplicated writes on a repeated resume.

The uninterrupted run is computed once (session fixture); each cut then replays only up to
its pinned `step_completed` sequence and asserts that sequence and path exactly.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from eng_contract.envelope import SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from replay.column_design.test_resume import _design_model, _events, _process

from eng_harness.engine import RunStatus
from eng_harness.journal import EventType
from eng_harness.journal import _events as ev
from eng_harness.ports import InputRequest, SavedModel

worker: Any = importlib.import_module("replay.column_design._worker")
"""The crash/resume worker under its runtime name, as in `replay.column_design.test_resume`."""

T = EventType
MODEL_KEY = "original.EDB@copy"
WORKING_NAME = "original.EDB"
FIRST_PRE_SAVE = "1/0/0/4/0~pre.save.hd91b1624e1ea"
SECOND_PRE_SAVE = "1/0/0/4/1~pre.save.hd91b1624e1ea"
SAVED_HASH_MESSAGE = "the saved file's hash differs from the record"

CUTS = (
    (43, FIRST_PRE_SAVE),
    (49, SECOND_PRE_SAVE),
    (107, "2"),  # the `etabs_save_model` tool save with `as_new_revision=True`
)


@pytest.fixture(scope="session")
def uninterrupted(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, list[ev.Event]]:
    """The uninterrupted design run, computed once for every cut in this module."""
    base = tmp_path_factory.mktemp("dead-host-uninterrupted") / "base"
    assert _process(worker.run_design_worker, str(base), None) == 0
    run_id, events = _events(base)
    return base, run_id, events


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _working_copy(root: Path, run_id: str) -> Path:
    return root / "workspace" / "runs" / run_id / "copies" / WORKING_NAME


def _last_saved(events: list[ev.Event]) -> ev.ModelSaved:
    """The last journaled `model_saved` of the working copy."""
    for event in reversed(events):
        if isinstance(event.payload, ev.ModelSaved) and event.payload.model_key == MODEL_KEY:
            return event.payload
    raise AssertionError("no model_saved journaled for the working copy")


def _conflict_errors(error: BaseException) -> list[ContractError]:
    """Every `ContractError` leaf of an exception (group), following causes and contexts."""
    found: list[ContractError] = []

    def walk(current: BaseException) -> None:
        if isinstance(current, ContractError):
            found.append(current)
        group = getattr(current, "exceptions", None)
        if isinstance(group, tuple):
            for member in group:
                walk(cast(BaseException, member))
        if current.__cause__ is not None:
            walk(current.__cause__)
        if current.__context__ is not None and current.__context__ is not current.__cause__:
            walk(current.__context__)

    walk(error)
    return found


def _assert_saved_hash_conflict(error: BaseException) -> None:
    """The failure is the restore hash check failing closed, nothing softer reached it."""
    conflicts = [
        caught
        for caught in _conflict_errors(error)
        if caught.detail.code is ErrorCode.CONFLICT and caught.detail.message == SAVED_HASH_MESSAGE
    ]
    assert conflicts, f"no saved-file CONFLICT in {error!r}"


def _crash(root: Path, seq: int) -> tuple[str, list[ev.Event]]:
    """Run the design worker in its own process up to `seq`; return the run id and its journal."""
    assert _process(worker.run_design_worker, str(root), seq) == worker.CRASH_EXIT
    return _events(root)


@pytest.mark.parametrize(("seq", "path"), CUTS, ids=[f"cut{seq}" for seq, _path in CUTS])
def test_dead_host_save_cut_fails_restore_with_conflict(
    tmp_path: Path,
    uninterrupted: tuple[Path, str, list[ev.Event]],
    seq: int,
    path: str,
) -> None:
    """Cut between `step_completed` and `model_saved`: disk is saved, journal is not, resume conflicts."""
    _, _, base_events = uninterrupted
    pinned = [e for e in base_events if e.type is T.STEP_COMPLETED and e.path == path]
    assert pinned, f"the uninterrupted run has no step_completed at {path}"
    assert pinned[0].seq == seq, f"the uninterrupted run moved {path} off seq {seq}"

    root = tmp_path / f"cut{seq}"
    run_id, events = _crash(root, seq)

    completed = [e for e in events if e.type is T.STEP_COMPLETED and e.path == path]
    assert len(completed) == 1
    assert completed[0].seq == seq
    assert completed[0].type is EventType.STEP_COMPLETED
    assert completed[0].path == path
    assert not [e for e in events if e.type is T.MODEL_SAVED and e.path == path]
    disk = _working_copy(root, run_id)
    assert disk.is_file()
    assert _sha256(disk) != _last_saved(events).file_sha256

    with pytest.raises(ExceptionGroup) as raised:
        worker.resume_design(root)
    _assert_saved_hash_conflict(raised.value)


def test_tools_save_proof_contract(store: Any, run_dir: Path, clock: Any, ids: Any) -> None:
    """Today's `_tools.py` contract: in-place saves carry no proof; revision saves carry name+hash only.

    Neither carries the real `SavedModel.fingerprint` the saver returned, which any
    verified completed-save recovery would need captured at save time.
    """
    from workflow.adapters.test_etabs_analysis import CHECK, _stub_config, _StubCaller
    from workflow.adapters.test_etabs_edits import _Binder

    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    saved = SavedModel(
        model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV",
        revision=3,
        fingerprint="fp-real-at-save-time",
        file_sha256="a" * 64,
        file_name=WORKING_NAME,
    )

    async def saver(key: str) -> SavedModel:
        assert key == MODEL_KEY
        return saved

    async def scenario() -> tuple[SuccessEnvelope, SuccessEnvelope]:
        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
            saver=saver,
        )
        in_place = await port.call(
            "etabs_save_model",
            {"model": MODEL_KEY, "as_new_revision": False},
            op_id="op-in-place",
            model=MODEL_KEY,
        )
        revision = await port.call(
            "etabs_save_model",
            {"model": MODEL_KEY, "as_new_revision": True},
            op_id="op-revision",
            model=MODEL_KEY,
        )
        assert isinstance(in_place, SuccessEnvelope)
        assert isinstance(revision, SuccessEnvelope)
        return in_place, revision

    in_place, revision = anyio.run(scenario)

    assert in_place.summary == {}
    assert "saved_file" not in in_place.summary
    assert "fingerprint" not in json.dumps(in_place.summary)
    assert "fingerprint" not in json.dumps(in_place.data)
    assert in_place.data == {"value": {"model": MODEL_KEY, "file": WORKING_NAME}}

    assert revision.summary == {"saved_file": {"name": "original.rev001", "sha256": "a" * 64}}
    saved_file = cast(dict[str, Any], revision.summary["saved_file"])
    assert set(saved_file) == {"name", "sha256"}
    assert "fingerprint" not in json.dumps(revision.summary)
    assert "fingerprint" not in json.dumps(revision.data)
    assert revision.data == {"value": {"model": MODEL_KEY, "file": WORKING_NAME}}
    assert revision.provenance.host is not None
    assert revision.provenance.host.model_revision == 7  # the binder's, while the saver's revision is 3


def _crash_at_clean_save(root: Path, uninterrupted_events: list[ev.Event]) -> tuple[str, list[ev.Event], Path]:
    """Crash at seq 45 (`before_started` of `etabs_run_analysis`), right after the seq-44 save."""
    at_44 = next(e for e in uninterrupted_events if e.seq == 44)
    assert at_44.type is T.MODEL_SAVED
    assert isinstance(at_44.payload, ev.ModelSaved)
    assert at_44.payload.model_key == MODEL_KEY
    assert at_44.payload.role == "pre_analysis"
    assert at_44.path == FIRST_PRE_SAVE
    run_id, events = _crash(root, 45)
    assert any(e.seq == 44 and e.type is T.MODEL_SAVED for e in events)
    disk = _working_copy(root, run_id)
    assert _sha256(disk) == _last_saved(events).file_sha256  # clean: disk and journal agree
    return run_id, events, disk


def test_tampered_working_copy_fails_closed(tmp_path: Path, uninterrupted: tuple[Path, str, list[ev.Event]]) -> None:
    """Bytes changed after a journaled save: the explicit restore must still refuse with CONFLICT."""
    _, _, base_events = uninterrupted
    root = tmp_path / "tampered"
    _run_id, _events_at_cut, disk = _crash_at_clean_save(root, base_events)
    disk.write_bytes(disk.read_bytes() + b"tampered-after-the-save")

    with pytest.raises(ExceptionGroup) as raised:
        worker.resume_design(root)
    _assert_saved_hash_conflict(raised.value)


def test_stale_working_copy_bytes_fail_closed(tmp_path: Path, uninterrupted: tuple[Path, str, list[ev.Event]]) -> None:
    """The working copy replaced with the prior save's bytes (`seq=36`) fails against the `seq=44` record."""
    _, _, base_events = uninterrupted
    root = tmp_path / "stale-bytes"
    _run_id, events, disk = _crash_at_clean_save(root, base_events)
    at_36 = next(
        e.payload
        for e in events
        if e.seq == 36 and isinstance(e.payload, ev.ModelSaved) and e.payload.model_key == MODEL_KEY
    )
    assert isinstance(at_36, ev.ModelSaved)
    original = root / WORKING_NAME
    assert _sha256(original) == at_36.file_sha256  # the original file still holds the seq-36 bytes
    disk.write_bytes(original.read_bytes())
    assert _sha256(disk) == at_36.file_sha256 != _last_saved(events).file_sha256

    with pytest.raises(ExceptionGroup) as raised:
        worker.resume_design(root)
    _assert_saved_hash_conflict(raised.value)


def _write_steps(events: list[ev.Event]) -> list[tuple[str, int]]:
    """The write steps of a journal as (path, attempt): a duplicated write changes this list."""
    return [
        (cast(str, e.path), cast(int, e.attempt))
        for e in events
        if e.type is T.STEP_STARTED and isinstance(e.payload, ev.StepStarted) and e.payload.effect == "write"
    ]


def test_clean_dead_host_cut_resumes_through_gate_and_repeated_resume_is_idempotent(
    tmp_path: Path,
    uninterrupted: tuple[Path, str, list[ev.Event]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cut 42 (`after_started` of the first `~pre.save`): disk still matches the `seq=36` save.

    Resume must complete through `engine.host_state` offering `restore`/`abandon` (never
    `accept` for `model_not_loaded`), journal `model_bound` (`restored`) and the restore cut,
    and a second resume of the completed run must duplicate no write.
    """
    _, _, base_events = uninterrupted
    at_42 = next(e for e in base_events if e.seq == 42)
    assert at_42.type is T.STEP_STARTED
    assert at_42.path == FIRST_PRE_SAVE

    presented: list[InputRequest] = []
    existing = worker._existing_design_stand

    def existing_capturing(root: Path) -> Any:
        stand = existing(root)
        original_present = stand.inputs.present

        async def capturing(request: InputRequest) -> None:
            presented.append(request)
            await original_present(request)

        stand.inputs.present = capturing
        return stand

    monkeypatch.setattr(worker, "_existing_design_stand", existing_capturing)

    root = tmp_path / "clean-cut-42"
    run_id, _events_at_cut = _crash(root, 42)
    assert _sha256(_working_copy(root, run_id)) == _last_saved(_events_at_cut).file_sha256

    outcome, _store = worker.resume_design(root)
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None, outcome

    host_state = [request for request in presented if request.kind == "engine.host_state"]
    assert host_state, "the dead host never presented engine.host_state"
    for request in host_state:
        properties = cast(dict[str, Any], request.fields_schema["properties"])
        offered = cast(list[str], properties["state"]["enum"])
        assert offered == ["restore", "abandon"]
        assert "accept" not in offered

    _run_id, events = _events(root)
    restored_bounds = [
        e
        for e in events
        if isinstance(e.payload, ev.ModelBound) and e.payload.model_key == MODEL_KEY and e.payload.reason == "restored"
    ]
    assert restored_bounds, "no model_bound (restored) journaled"
    cuts = [
        e.payload.restored_to_seq
        for e in events
        if isinstance(e.payload, ev.RunResumed) and e.payload.restored_to_seq is not None
    ]
    assert 36 in cuts

    writes_before = _write_steps(events)
    model_before = _design_model(root)
    saved_before = [e.seq for e in events if e.type is T.MODEL_SAVED]

    again, _store_again = worker.resume_design(root)
    assert again.status is RunStatus.COMPLETED, again
    _run_id_again, events_again = _events(root)
    assert _write_steps(events_again) == writes_before
    assert [e.seq for e in events_again if e.type is T.MODEL_SAVED] == saved_before
    assert _design_model(root) == model_before
