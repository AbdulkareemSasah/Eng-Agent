"""The prior snapshot before an in-place save (lane 7m, option A of the dead-host save-recovery proposal).

Unit tests of `engine/_prior.py` over a fake `FileOps` and over real files, and engine-level crash tests of both
in-place save paths (the invariant-7 pre-analysis save and a tool save): a crash at each stage of the copy/save/
cleanup sequence, then a resume over the same run folder with a dead host, answered `restore`, must end as the
uninterrupted run does, with no write applied twice.
"""

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest
from eng_contract.envelope import HostInfo, Provenance, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from fakes.ports import LedgerEntry
from workflows.ctx_flows import flow
from workflows.hoststate import answer, options
from workflows.modes import sha
from workflows.rig import Host, Rig, asking, make_rig, request

from eng_harness import errors
from eng_harness.engine import RunOutcome, RunStatus, _promote
from eng_harness.journal import EventType
from eng_harness.journal import _events as ev
from eng_harness.ports import HostModelState, SavedModel, ToolInfo

T = EventType
RUN = Path("run")
WORK = Path("work")


def _prior() -> Any:
    """The module under test, imported here so the engine-level tests fail on behaviour, not on the import."""
    from eng_harness.engine import _prior as module

    return module


class PowerCut(BaseException):
    """The process dies at one point: nothing in the engine may catch it."""


class DictOps:
    """A fake `FileOps` over a dictionary; `corrupt` names a copy target to spoil, `fail` an operation to refuse."""

    def __init__(self, files: dict[Path, bytes]) -> None:
        self.files, self.ops = dict(files), list[str]()
        self.corrupt: str | None = None
        self.fail: tuple[str, str] | None = None

    def sha256(self, paths: Any) -> str:
        return sha(b"".join(self.files[p] for p in paths))

    def copy(self, source: Path, target: Path) -> None:
        self.ops.append(f"copy {source.name} {target.name}")
        if self.fail is not None and self.fail[0] == "copy" and self.fail[1] in target.name:
            raise OSError("disk full")
        self.files[target] = self.files[source] + (b"!" if target.name == self.corrupt else b"")

    def replace(self, source: Path, target: Path) -> None:
        self.ops.append(f"replace {source.name} {target.name}")
        if self.fail is not None and self.fail[0] == "replace" and self.fail[1] in source.name:
            raise OSError("disk full")
        self.files[target] = self.files.pop(source)

    def unlink(self, path: Path) -> None:
        self.files.pop(path, None)

    def entries(self, folder: Path) -> list[Path]:
        return sorted(p for p in self.files if p.parent == folder)


def _dict_ops() -> DictOps:
    return DictOps({WORK / "a.edb": b"one", WORK / "b.edb": b"two"})


def _expected() -> str:
    return sha(b"onetwo")


def test_keep_writes_temporary_names_then_renames() -> None:
    """Each file is copied to a `.prior.tmp` name, renamed to its final name, and the finals hash to the record."""
    prior, ops = _prior(), _dict_ops()
    prior.keep(ops, RUN, "m1", [WORK / "a.edb", WORK / "b.edb"], _expected())
    folder = RUN / "prior" / "m1"
    finals = [folder / f"{_expected()}.0.prior", folder / f"{_expected()}.1.prior"]
    assert ops.ops == [
        f"copy a.edb {_expected()}.0.prior.tmp", f"copy b.edb {_expected()}.1.prior.tmp",
        f"replace {_expected()}.0.prior.tmp {_expected()}.0.prior",
        f"replace {_expected()}.1.prior.tmp {_expected()}.1.prior",
    ]  # fmt: skip
    assert [ops.files[p] for p in finals] == [b"one", b"two"]
    assert not [p for p in ops.files if p.name.endswith(".prior.tmp")]


def test_keep_hash_mismatch_raises_and_leaves_no_final() -> None:
    """A copy whose bytes do not hash to the recorded save fails closed and leaves nothing under a final name."""
    prior, ops = _prior(), _dict_ops()
    ops.corrupt = f"{_expected()}.0.prior.tmp"
    with pytest.raises(ContractError) as refused:
        prior.keep(ops, RUN, "m1", [WORK / "a.edb", WORK / "b.edb"], _expected())
    assert refused.value.detail.code is ErrorCode.CONFLICT
    assert not [p for p in ops.files if p.name.endswith(".prior")]


@pytest.mark.parametrize("op", ["copy", "replace"])
def test_keep_oserror_raises_and_leaves_the_model_unchanged(op: str) -> None:
    """A full disk on the copy or the rename raises `OSError` before the save can start; the model file is untouched."""
    prior, ops = _prior(), _dict_ops()
    ops.fail = (op, ".prior.tmp")
    with pytest.raises(OSError, match="disk full"):
        prior.keep(ops, RUN, "m1", [WORK / "a.edb", WORK / "b.edb"], _expected())
    assert (ops.files[WORK / "a.edb"], ops.files[WORK / "b.edb"]) == (b"one", b"two")
    assert not [p for p in ops.files if p.suffix == ".prior"]


def test_keep_over_real_files(tmp_path: Path) -> None:
    """Over real files the finals hold the sources' bytes, hashed in order as the record hashes them."""
    prior, ops = _prior(), _promote.LocalFileOps()
    folder = prior.folder(tmp_path, "m1")
    a, b = tmp_path / "a.edb", tmp_path / "b.edb"
    a.write_bytes(b"one")
    b.write_bytes(b"two")
    prior.keep(ops, tmp_path, "m1", [a, b], _expected())
    assert (folder / f"{_expected()}.0.prior").read_bytes() == b"one"
    assert (folder / f"{_expected()}.1.prior").read_bytes() == b"two"
    assert all(p.suffix.lower() not in (".edb", ".fdb", ".sdb", ".$et") for p in folder.rglob("*") if p.is_file())


def test_folder_names() -> None:
    """The copy folder is `prior/<path_key(key)>`: the key itself when it fits the grammar, its hash form otherwise."""
    prior = _prior()
    assert prior.folder(RUN, "m1.copy") == RUN / "prior" / "m1.copy"
    hashed = "h" + hashlib.sha256(b"a/b").hexdigest()[:12]
    assert prior.folder(RUN, "a/b") == RUN / "prior" / hashed


def _kept(tmp_path: Path, key: str = "m1", data: bytes = b"saved") -> tuple[_promote.LocalFileOps, Path, str]:
    """A run folder with a kept copy of one real model file holding `data`; the ops, the model file, the record hash."""
    prior, ops = _prior(), _promote.LocalFileOps()
    model = tmp_path / "m1.edb"
    model.write_bytes(data)
    digest = sha(data)
    prior.keep(ops, tmp_path, key, [model], digest)
    return ops, model, digest


def test_put_back_restores_the_targets(tmp_path: Path) -> None:
    """A verified copy is put back over the newer bytes through a `.restore.tmp` beside the target, leaving none."""
    prior = _prior()
    ops, model, digest = _kept(tmp_path)
    model.write_bytes(b"overwritten by the unrecorded save")
    assert prior.put_back(ops, tmp_path, "m1", [model], digest) is True
    assert model.read_bytes() == b"saved"
    assert not list(tmp_path.glob("*.restore.tmp"))


def test_put_back_is_idempotent_when_the_target_already_matches(tmp_path: Path) -> None:
    """A target that already has the recorded hash is left as it is and reported restored."""
    prior = _prior()
    ops, model, digest = _kept(tmp_path)
    assert prior.put_back(ops, tmp_path, "m1", [model], digest) is True
    assert model.read_bytes() == b"saved"
    assert not list(tmp_path.glob("*.restore.tmp"))


def test_put_back_missing_mismatched_and_older_copies_leave_the_target(tmp_path: Path) -> None:
    """No copy, a tampered copy, and a copy of an older save leave the target untouched (the restore conflicts)."""
    prior = _prior()
    ops, model, digest = _kept(tmp_path)
    model.write_bytes(b"newer")
    folder = prior.folder(tmp_path, "m1")
    assert prior.put_back(ops, tmp_path, "m2", [model], digest) is False  # missing: another key's folder
    assert prior.put_back(ops, tmp_path, "m1", [model], sha(b"older")) is False  # an older save's name
    (folder / f"{digest}.0.prior").write_bytes(b"tampered")
    assert prior.put_back(ops, tmp_path, "m1", [model], digest) is False  # a tampered copy
    assert model.read_bytes() == b"newer"


def test_put_back_is_redrivable_after_a_cut(tmp_path: Path) -> None:
    """A death after the first file was put back leaves a state the next `put_back` completes to the same result."""
    prior = _prior()
    ops, model, _digest = _kept(tmp_path, data=b"one")
    second = tmp_path / "second.edb"
    second.write_bytes(b"two")
    prior.keep(ops, tmp_path, "m2", [tmp_path / "m1.edb", second], _expected())
    model.write_bytes(b"newer-one")
    second.write_bytes(b"newer-two")

    class Cut(_promote.LocalFileOps):
        done = 0

        def replace(self, source: Path, target: Path) -> None:
            if ".restore.tmp" in source.name:
                Cut.done += 1
                if Cut.done == 2:
                    return super().replace(source, target)
                raise PowerCut("cut during the put-back")
            return super().replace(source, target)

    with pytest.raises(PowerCut):
        prior.put_back(Cut(), tmp_path, "m2", [model, second], _expected())
    assert prior.put_back(ops, tmp_path, "m2", [model, second], _expected()) is True
    assert (model.read_bytes(), second.read_bytes()) == (b"one", b"two")


def test_drop_removes_only_that_keys_copies(tmp_path: Path) -> None:
    """`drop` removes the key's `.prior` finals and `.prior.tmp` leftovers, never another key's copies."""
    prior = _prior()
    ops, _model, digest = _kept(tmp_path)
    other_model = tmp_path / "other.edb"
    other_model.write_bytes(b"saved")
    prior.keep(ops, tmp_path, "m2", [other_model], sha(b"saved"))
    folder, other = prior.folder(tmp_path, "m1"), prior.folder(tmp_path, "m2")
    (folder / "leftover.prior.tmp").write_bytes(b"staged")
    prior.drop(ops, tmp_path, "m1")
    assert not list(folder.glob("*"))
    assert (other / f"{digest}.0.prior").read_bytes() == b"saved"
    prior.drop(ops, tmp_path, "absent")  # a key with no copies is no error


def _saved_event(seq: int, key: str, digest: str) -> ev.Event:
    body = ev.ModelSaved(
        model_key=key, model_id="mdl_" + "1" * 26, revision=1, fingerprint="fp1",
        file_sha256=digest, file_name="m1.edb", role="revision",
    )  # fmt: skip
    return ev.Event(seq=seq, type=T.MODEL_SAVED, path="0", attempt=1, at="2026-01-01T00:00:00.000Z", payload=body)


def test_recorded_sha256_reads_the_journal_not_the_disk() -> None:
    """The hash a copy is kept and checked against is the last `model_saved` outside a restore's cut, per key."""
    prior = _prior()
    a, b, c = sha(b"a"), sha(b"b"), sha(b"c")
    cut = ev.Event(
        seq=10, type=T.RUN_RESUMED, path=None, attempt=None, at="2026-01-01T00:00:00.000Z",
        payload=ev.RunResumed(resume_no=1, code_hash_changed=False, servers=[], restored_to_seq=3),
    )  # fmt: skip
    events = [_saved_event(2, "m1", a), _saved_event(5, "m1", b), cut]
    assert prior.recorded_sha256(events, "m1") == a  # the seq=5 save was cut by the restore at seq=10
    assert prior.recorded_sha256([*events, _saved_event(12, "m1", c)], "m1") == c
    assert prior.recorded_sha256(events, "m2") is None


class PriorHost(Host):
    """The rig's host over real model files: a save (engine or tool) appends to the file in place, as a real save
    does, and `restore` refuses with `CONFLICT` when the file's hash is not the record's, as the adapters do.
    Writes that are not saves change only the in-memory revision (the file changes only at a save). The `cut_*`
    flags die with `PowerCut` at one stage of one save, once."""

    def __init__(self, ids: SeededIdSource, clock: FixedClock, runs_dir: Path, store: Any) -> None:
        super().__init__(ids, clock, runs_dir)
        self.alias_copies = False
        self.files: dict[str, Path] = {}
        self._store = store
        self.cut_save_before = self.cut_save_after = self.cut_restore = False
        self.cut_tool_before = self.cut_tool_state = False
        self._armed = False

    def _written(self, model_key: str | None, revision: int | None) -> SuccessEnvelope:
        state = self.models[model_key] if model_key is not None else None
        host = (
            None
            if state is None or state.model_id is None
            else HostInfo(program="csi", version="1", model_id=state.model_id, model_revision=revision or 0)
        )
        producer = Provenance(
            tool="harness", tool_version="fake", host=host, inputs={}, started_at=self._clock.now(), duration_ms=0
        )  # fmt: skip
        stored = self._store.put("harness.run_output/1", {"value": {"revision": revision}}, producer)
        return SuccessEnvelope(
            contract="eng-contract/1", ok=True, result_id=stored.result_id, kind="harness.run_output/1",
            summary={"revision": revision}, complete=True, provenance=producer,
        )  # fmt: skip

    async def call(self, tool: str, args: Any, *, op_id: str, model: str | None) -> Any:
        if tool == "save_s" and self.cut_tool_before:
            self.cut_tool_before = False
            raise PowerCut("cut after the copy, before the tool save")
        info = await self.describe(tool)
        self.ledger.append(LedgerEntry(tool, dict(args), op_id, model))
        self._succeeded.add(op_id)
        revision = None
        if info.action == "save" and model in self.files:
            target = self.files[model]
            data = target.read_bytes() + b"|save_s"
            target.write_bytes(data)
            revision = (self.models[model].revision or 0) + 1
            self.models[model] = self.models[model].model_copy(
                update={"revision": revision, "fingerprint": f"fp{revision}", "file_sha256": sha(data)}
            )
            if self.cut_tool_state:
                self.cut_tool_state = False
                self._armed = True
        elif info.effect == "write" and model in self.models and self.models[model].loaded:
            revision = (self.models[model].revision or 0) + 1
            self.models[model] = self.models[model].model_copy(
                update={"revision": revision, "fingerprint": f"fp{revision}"}
            )
        return self._written(
            model, revision if revision is not None else (self.models[model].revision if model in self.models else None)
        )

    async def save(self, model_key: str, role: str) -> SavedModel:
        if self.cut_save_before:
            self.cut_save_before = False
            raise PowerCut("cut after the copy, before the pre-analysis save")
        target = self.files[model_key]
        data = target.read_bytes() + b"|pre_save"
        target.write_bytes(data)
        state = self.models[model_key]
        revision = (state.revision or 0) + 1
        self.models[model_key] = state.model_copy(
            update={"revision": revision, "fingerprint": f"fp{revision}", "file_sha256": sha(data)}
        )
        if self.cut_save_after:
            self.cut_save_after = False
            raise PowerCut("cut after the pre-analysis save wrote the file, before its model_saved")
        return SavedModel(
            model_id=state.model_id or "", revision=revision, fingerprint=f"fp{revision}",
            file_sha256=sha(data), file_name=target.name,
        )  # fmt: skip

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        if self._armed:  # the tool save completed; its revised() reads the state before journaling model_saved
            self._armed = False
            raise PowerCut("cut after the tool save wrote the file, before its model_saved")
        return await super().model_state(model_key, instance_id)

    async def restore(self, model_key: str, saved: SavedModel) -> Any:
        if self.cut_restore:
            self.cut_restore = False
            raise PowerCut("cut during the restore, after the copy was put back")
        if sha(self.files[model_key].read_bytes()) != saved.file_sha256:
            raise ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")
        return await super().restore(model_key, saved)

    async def working_copy(self, model_key: str, folder: Path) -> str:
        key = await super().working_copy(model_key, folder)
        target = folder / f"{key}.edb"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.files[model_key].read_bytes())
        self.files[key] = target
        return key

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        return (self.files[model_key],)


def _prior_rig(root: Path) -> tuple[Rig, PriorHost]:
    """A rig in `work_on_copy` whose model `m1` is a real file, with a save tool and an analysis tool."""
    rig = make_rig(root)
    host = PriorHost(rig.ids, rig.clock, rig.workspace.root / "runs", rig.store)
    rig = replace(rig, host=host)
    host._tools["save_s"] = ToolInfo(name="save_s", effect="write", action="save", host_key="csi", model_param="model")
    host._tools["analyse_a"] = ToolInfo(
        name="analyse_a", effect="write", action="analysis", host_key="csi", model_param="model"
    )  # fmt: skip
    original = root / "m1.edb"
    root.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b"original")
    host.files["m1"] = original
    host.models["m1"] = host.models["m1"].model_copy(update={"file_sha256": sha(b"original")})
    return rig, host


async def _body(ctx: Any) -> list[str]:
    await ctx.tool("write_b", {"n": 1, "model": "m1"})
    await ctx.tool("save_s", {"n": 2, "model": "m1"})
    await ctx.tool("analyse_a", {"n": 3, "model": "m1"})
    return []


WORKFLOW = flow(_body)


def _reference(root: Path) -> bytes:
    """The working-copy file of the uninterrupted run in `root`."""
    rig, host = _prior_rig(root)
    outcome = asyncio.run(rig.engine(WORKFLOW).start(asking()))
    assert outcome.status is RunStatus.COMPLETED, outcome
    return host.files["m1.copy"].read_bytes()


def _cut_drop(monkeypatch: pytest.MonkeyPatch, at: int) -> None:
    """Die with `PowerCut` at the `at`-th prior-copy cleanup (`unlink`) of the whole test, across generations."""

    class CutDrop(_promote.LocalFileOps):
        calls: ClassVar[list[int]] = [0]

        def unlink(self, path: Path) -> None:
            CutDrop.calls[0] += 1
            if CutDrop.calls[0] == at:
                raise PowerCut("cut after model_saved, before the cleanup")
            super().unlink(path)

    monkeypatch.setattr(_promote, "LocalFileOps", CutDrop)


def _resume_restore(rig: Rig, run_id: str) -> RunOutcome:
    """Resume with a fresh engine; answer the host-state request with `restore`; the resumed outcome."""
    engine = rig.engine(WORKFLOW)
    stopped = asyncio.run(engine.resume(run_id))
    assert stopped.status is RunStatus.NEEDS_ENGINEER, stopped
    asked = rig.inputs.presented[-1]
    assert asked.kind == "engine.host_state"
    assert "abandon" in options(asked, "state")
    assert "restore" in options(asked, "state")
    rig.inputs.script(asked.request_id, answer(asked, "restore", "state"))
    return asyncio.run(engine.resume(run_id))


@pytest.mark.parametrize(
    ("path", "stage"),
    [(p, s) for p in ("pre", "tool") for s in ("a", "b", "c", "d")],
)
def test_crash_at_each_stage_resumes_as_the_uninterrupted_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, stage: str
) -> None:
    """Stages: (a) after the copy, before the save; (b) after the save wrote the file, before `model_saved`;
    (c) after `model_saved`, before the cleanup; (d) a second crash during the restore itself. The host is dead at
    the resume and the engineer chooses `restore`: the run ends as the uninterrupted one does, byte for byte."""
    expected = _reference(tmp_path / "reference")
    rig, host = _prior_rig(tmp_path / "case")
    if path == "pre":
        host.cut_save_before = stage == "a"
        host.cut_save_after = stage in ("b", "d")
        if stage == "c":
            _cut_drop(monkeypatch, 2)  # the tool save's cleanup is the first, the pre-save's the second
    else:
        host.cut_tool_before = stage == "a"
        host.cut_tool_state = stage in ("b", "d")
        if stage == "c":
            _cut_drop(monkeypatch, 1)
    host.cut_restore = stage == "d"
    with pytest.raises(PowerCut):
        asyncio.run(rig.engine(WORKFLOW).start(asking()))
    run_id = rig.run_ids()[0]
    kept = rig.run_dir(run_id) / "prior" / "m1.copy"
    assert list(kept.glob("*.prior")), "the verified copy was made before the save"
    host.crash("csi")  # the host is dead at the resume: the model is not loaded anywhere
    if stage == "d":
        with pytest.raises(PowerCut):
            _resume_restore(rig, run_id)
        outcome = asyncio.run(rig.engine(WORKFLOW).resume(run_id))  # the put-back is re-driven, idempotently
    else:
        outcome = _resume_restore(rig, run_id)
    assert outcome.status is RunStatus.COMPLETED, (path, stage, outcome)
    assert host.files["m1.copy"].read_bytes() == expected, (path, stage)
    assert [e.tool for e in host.ledger].count("analyse_a") == 1, (path, stage)


def test_tampered_copy_fails_closed_with_conflict_and_abandon_offered(tmp_path: Path) -> None:
    """A copy whose bytes changed after it was made is not put back: the restore conflicts, abandon was offered,
    and the working file is left exactly as the unrecorded save left it."""
    rig, host = _prior_rig(tmp_path / "case")
    host.cut_save_after = True
    with pytest.raises(PowerCut):
        asyncio.run(rig.engine(WORKFLOW).start(asking()))
    run_id = rig.run_ids()[0]
    kept = list((rig.run_dir(run_id) / "prior" / "m1.copy").glob("*.prior"))
    assert len(kept) == 1
    kept[0].write_bytes(kept[0].read_bytes() + b"tampered")
    host.crash("csi")
    engine = rig.engine(WORKFLOW)
    stopped = asyncio.run(engine.resume(run_id))
    assert stopped.status is RunStatus.NEEDS_ENGINEER
    asked = rig.inputs.presented[-1]
    assert options(asked, "state") == ["restore", "abandon"]
    rig.inputs.script(asked.request_id, answer(asked, "restore", "state"))
    with pytest.raises(ContractError) as refused:
        asyncio.run(engine.resume(run_id))
    assert refused.value.detail.code is ErrorCode.CONFLICT
    assert host.files["m1.copy"].read_bytes() == b"original|save_s|pre_save"


class _RefusePrior(_promote.LocalFileOps):
    """A full disk exactly when the prior copy is written."""

    def copy(self, source: Path, target: Path) -> None:
        if target.name.endswith(".prior.tmp"):
            raise OSError("disk full")
        super().copy(source, target)


async def _body_pre_only(ctx: Any) -> list[str]:
    await ctx.tool("write_b", {"n": 1, "model": "m1"})
    await ctx.tool("analyse_a", {"n": 2, "model": "m1"})
    return []


@pytest.mark.parametrize(
    ("workflow", "failed_path", "saved_tool"),
    [(WORKFLOW, "1", "save_s"), (flow(_body_pre_only), "1~pre.save.m1.copy", "analyse_a")],
)
def test_an_unmakeable_copy_fails_the_save_step_and_leaves_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workflow: Any, failed_path: str, saved_tool: str
) -> None:
    """When the copy cannot be made, the save step fails closed (`MODEL_INTEGRITY`, not retryable) before the host
    save runs: the model file is untouched and the save tool was never called."""
    monkeypatch.setattr(_promote, "LocalFileOps", _RefusePrior)
    rig, host = _prior_rig(tmp_path / "case")
    outcome = asyncio.run(rig.engine(workflow).start(asking()))
    assert outcome.status is RunStatus.NEEDS_ENGINEER, outcome
    assert host.files["m1.copy"].read_bytes() == b"original"
    assert saved_tool not in [e.tool for e in host.ledger]
    (failed,) = [
        e.payload for e in rig.events(outcome.run_id) if isinstance(e.payload, ev.StepFailed) and e.path == failed_path
    ]
    assert failed.retryable is False
    assert isinstance(failed.error, ev.HarnessError)
    assert failed.error.harness_code is errors.HarnessCode.MODEL_INTEGRITY


def test_first_save_without_a_recorded_save_takes_no_copy(tmp_path: Path) -> None:
    """Restore is not offered for a model with no recorded save, so its first save makes no copy and needs no file."""
    rig, _host = _prior_rig(tmp_path / "case")

    async def only_save(ctx: Any) -> list[str]:
        await ctx.tool("save_s", {"n": 1, "model": "m1"})
        return []

    # autonomous_logged (the rig default): no working copy, no recorded save for m1 before the save
    outcome = asyncio.run(rig.engine(flow(only_save)).start(request()))
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert not (rig.run_dir(outcome.run_id) / "prior").exists()
