"""Instance binding, lost and reopened models, and the host-state check before live execution (spec 0001 4.5.4, 4.8).

Purpose: each model is bound to the host instance that holds it (`model_bound`); at a resume a model its bound instance
no longer has is found again (reopened) or lost (4.5.1 step 6), a lost or reopened model is never reconciled, and every
model the run wrote is compared with the journal (step 8): a difference stops the run with `engine.host_state`, whose
answer is `accept` (a new baseline), `restore` (the last save returns, the steps after it run again) or `abandon`.
Units: none. Errors: `Stopped` (see `_inflight`), `ContractError` from a failing port call.
"""

from typing import cast

from eng_contract.canonical import payload_sha256
from pydantic import JsonValue

from eng_harness.engine import _prior
from eng_harness.engine._inflight import Fold, Resume, Step
from eng_harness.engine._inputs import Question
from eng_harness.engine._invariants import path_key
from eng_harness.engine._steps import inserted_path
from eng_harness.journal import EventType, JournalWriter
from eng_harness.journal import _events as ev
from eng_harness.ports import HostModelState, HostPort, SavedModel, UnitsState

_Obj = dict[str, JsonValue]


def bind(writer: JournalWriter, host: HostPort, key: str, host_key: str, instance_id: str, reason: str) -> None:
    """Journal `model_bound`: the model `key` is held by the instance `instance_id` (4.8)."""
    names = [path.name for path in host.model_files(key)]
    body = {"model_key": key, "host_key": host_key, "instance_id": instance_id, "reason": reason, "file_names": names}
    writer.append(EventType.MODEL_BOUND, body)


async def _units(rt: Resume, kind: str, key: str, instance_id: str, *, must_load: bool = False) -> UnitsState:
    """Read the units of `key` in `instance_id` as `@resume<n>.<kind>.<key>`; differing units stop the run (4.6 #9)."""
    units = await rt.host.read_units(key, instance_id)
    rt.note(kind, key, {"loaded": units.loaded, "ok": units.ok, "instance_id": instance_id})
    if not units.ok or (must_load and not units.loaded):
        rt.stop(f"the units of {key} are {units.present or 'not loaded'}, not {units.expected}", None, "units_mismatch")
    return units


async def locate_models(rt: Resume) -> set[str]:
    """Step 6 of a resume (4.5.1): read the units of each model the journal addressed in its bound instance.

    A model that instance lacks is bound again when another instance holds it (reopened) and is lost when none does.
    Returns the models not to reconcile: the lost ones, and the reopened ones whose file lacks writes (a reconciler
    could report `not_applied` for an edit that is only gone from memory).
    """
    f, lost = Fold(rt.events()), set[str]()
    for key in sorted({s.began.model_key for s in f.steps.values() if s.began.model_key in f.bound}):
        if (await _units(rt, "units", key, f.bound[key].instance_id)).loaded:
            continue
        if (found := await rt.host.locate(key)) is None:
            lost.add(key)
            continue
        bind(rt.writer, rt.host, key, f.bound[key].host_key, found.instance_id, "reopened")
        await _units(rt, "units_reopened", key, found.instance_id, must_load=True)
    f = Fold(rt.events())
    return lost | {key for key in f.written() if f.lacking(key)}


def _difference(rt: Resume, f: Fold, key: str, state: HostModelState) -> tuple[str, str] | None:
    """Why the host's state of `key` is not the journal's (reason, detail), or None when they agree (4.5.4).

    The state is compared with the last `model_saved`, or, when a write completed or was reconciled `applied` after
    it, with the identity and revision of the latest such result's `provenance.host` (`HostInfo` has no fingerprint;
    draft decision B-427); a result without `provenance.host` leaves the save as the comparison. A new-file save's
    `saved_file.sha256` must also be the live file hash (spec 4.6 "Tool saves", EC2).
    """
    if not state.loaded:
        return "model_not_loaded", f"{key} is not loaded in its host"
    if lost := f.lacking(key):
        return "model_reopened", f"{key} was reopened from its last save, which lacks {len(lost)} write(s) after it"
    if key not in f.saved:
        return None  # nothing was saved: there is no state to compare with
    seq, saved = f.saved[key]
    want: tuple[str | None, int | None, str | None] = (saved.model_id, saved.revision, saved.fingerprint)
    # a reopened file starts at its save; an unbound copy (saved, never bound) has no reopening to discount
    since = max(seq, f.bound_at[key] if key in f.bound and f.bound[key].reason == "reopened" else 0)
    results = [
        (s.closed_at, s.closing.result) for s in f.content(key)
        if isinstance(s.closing, ev.StepCompleted | ev.StepReconciled) and s.closing.result and s.closed_at > since
    ]  # fmt: skip
    digest: JsonValue = None
    if results:
        latest = max(results, key=lambda r: r[0])[1]
        file = latest.summary.get("saved_file")
        digest = file.get("sha256") if isinstance(file, dict) else None
        if (info := rt.store.get(latest.ref).producer.host) is not None:
            want = (info.model_id, info.model_revision, None)
    found = (state.model_id, state.revision, state.fingerprint)
    if all(w in (None, n) for w, n in zip(want, found, strict=True)) and digest in (None, state.file_sha256):
        return None
    # A fresh reopen/restore of the saved file restarts the host's revision count from the reopen, so a reading that
    # agrees on identity, fingerprint and file hash but not on revision is the reopen's own reading, not a change
    # (lane 7r (c)); identity, fingerprint and file-hash differences still stop the run above.
    bound = f.bound.get(key)
    if (
        bound is not None
        and bound.reason in ("restored", "reopened")
        and f.bound_at[key] > seq
        and want[0] in (None, state.model_id)
        and want[2] in (None, state.fingerprint)
        and digest in (None, state.file_sha256)
    ):
        return None
    return "model_differs", f"{key} is at revision {state.revision} ({state.fingerprint}), the journal has {want[1]}"


def _copied_keys(f: Fold) -> set[str]:
    """The working copies the journal saved (`model_saved` role `working_copy`), bound or not."""
    return {saved.model_key for _seq, _path, saved in f.copies}


def _origin_key(f: Fold, key: str) -> str | None:
    """The original the working copy `key` was taken of, from the journal, or None when it does not say.

    `Fold.copies` pairs each saved working copy with its step path; that step's completed result summary
    records `model` (the original) and `copy` (`key`), the link `handed_off` reads. Its started step also
    names the original as its `model_key`, for a copy step cut before its completion was journaled.
    """
    for _seq, path, saved in reversed(f.copies):
        if saved.model_key != key or path is None or (step := f.steps.get(path)) is None:
            continue
        done = step.closing.result if isinstance(step.closing, ev.StepCompleted) else None
        if done is not None and done.summary.get("copy") == key:
            origin = done.summary.get("model")
            if isinstance(origin, str) and origin != key:
                return origin
        if step.began.model_key not in (None, key):
            return step.began.model_key
    return None


async def check(rt: Resume) -> None:
    """Step 8 of a resume (4.5.4): compare each model the run wrote with the journal; on a difference ask the engineer.

    The state is read from the bound instance as `@resume<n>.model_state.<key>`; a model never bound is left alone,
    except a working copy the journal saved but never bound (a crash between the copy's save and its first
    binding): its state is read from the instance `locate` finds, and a missing copy is restored like any other
    differing model, so the steps after the save run again instead of failing at the first step addressed to it.
    A model the run never wrote is visited only for the step-8b pre-save repair, and stays silent without it (B-674).
    """
    first = Fold(rt.events())
    keys = [*first.written(), *(k for k in sorted(_copied_keys(first)) if k not in first.written())]
    for key in keys + _pre_save_pending(rt, first):
        f = Fold(rt.events())  # an earlier model's answer may have added events
        if handed_off(f, key):
            continue
        if key in f.bound:
            state = await rt.host.model_state(key, f.bound[key].instance_id)
        elif key in _copied_keys(f):
            held = await rt.host.locate(key)
            state = (
                await rt.host.model_state(key, held.instance_id) if held is not None else HostModelState(loaded=False)
            )
        else:
            continue  # no baseline to compare with: step 8 never had this model (B-674)
        rt.note("model_state", key, {"loaded": state.loaded, "revision": state.revision})
        if _repair_pre_save(rt, f, key, state):
            continue
        if key not in f.written() and key not in _copied_keys(f):
            continue  # no baseline to compare with: step 8 never had this model (B-674)
        if (found := _difference(rt, f, key, state)) is not None:
            await _resolve(rt, f, key, *found)
        else:
            await _revision(rt, f, key, state)


def _pending_pre_save(rt: Resume, f: Fold, key: str) -> Step | None:
    """The last step on `key` when it is a completed pre-save without its `model_saved`, else None (step 8b, B-676)."""
    last = max((s for s in f.steps.values() if s.began.model_key == key), key=lambda s: s.seq, default=None)
    if last is None or last.rerun is not None or "~pre.save." not in last.path:
        return None
    if (last.began.kind, last.began.name) != ("read", "save"):
        return None
    done = last.closing.result if isinstance(last.closing, ev.StepCompleted) else None
    if done is None or last.path in _saved_paths(rt) or f.lacking(key) or not rt.store.exists(done.ref):
        return None
    return last


def _pre_save_pending(rt: Resume, f: Fold) -> list[str]:
    """Bound models the run never wrote whose last step may need the step-8b repair (B-674)."""
    return [key for key in sorted(f.bound) if key not in f.written() and _pending_pre_save(rt, f, key) is not None]


def _repair_pre_save(rt: Resume, f: Fold, key: str, state: HostModelState) -> bool:
    """Step 8b (4.5.1, B-656): the pending pre-save on `key` (see `_pending_pre_save`) lost its `model_saved`
    in a crash between the two journal writes. When the host holds that save, append the missing `model_saved`
    (role `pre_analysis`) and `check_enforced` (invariant 7, `pass`) at the same path and return True; else False."""
    last = _pending_pre_save(rt, f, key)
    if last is None or not isinstance(last.closing, ev.StepCompleted) or last.closing.result is None:
        return False
    done = last.closing.result
    saved = SavedModel.model_validate(rt.store.payload(done.ref)["value"])
    host = (state.model_id, state.revision, state.fingerprint)
    if not state.loaded or (saved.model_id, saved.revision, saved.fingerprint) != host:
        return False
    body = {"model_key": key, "role": "pre_analysis", **saved.model_dump(mode="json")}
    rt.writer.append(EventType.MODEL_SAVED, body, path=last.path)
    rt.writer.append(EventType.CHECK_ENFORCED, {"invariant": 7, "model_key": key, "outcome": "pass"}, path=last.path)
    _prior.drop(rt.files, rt.run_dir, key)
    return True


def handed_off(f: Fold, key: str) -> bool:
    """Whether the journal proves the EC1 handoff of the original `key` to its working copy (4.5.4, B-562).

    Its latest write is an open recorded as changing no model content that completed or was applied, every write on it
    is such an open, none was cut by a restore, and the open's `~post.working_copy` completed after the open's outcome
    with a distinct copy whose `model_saved` (role `working_copy`) lies within that step, before any later binding.
    """
    writes = sorted(f.writes(key, live=False), key=lambda s: s.seq)
    if not writes or f.content(key) or any(s.rerun is not None for s in writes):
        return False
    opened = writes[-1]
    copy = f.steps.get(inserted_path(opened.path, "post", "working_copy", path_key(key)))
    if copy is None or not isinstance(done := copy.closing, ev.StepCompleted) or done.result is None:
        return False
    if copy.rerun is not None or not opened.closed_at < copy.seq or f.bound_at.get(key, 0) > copy.seq:
        return False
    target = done.result.summary.get("copy")
    if done.result.summary.get("model") != key or not isinstance(target, str) or target == key:
        return False
    return any(p == copy.path and saved.model_key == target and copy.seq < seq < copy.closed_at
               for seq, p, saved in f.copies)  # fmt: skip


def _saved_paths(rt: Resume) -> set[str | None]:
    return {e.path for e in rt.events() if isinstance(e.payload, ev.ModelSaved)}


async def _revision(rt: Resume, f: Fold, key: str, state: HostModelState) -> None:
    """Step 8a of a resume (4.5.1): the latest write on `key` is a tool save, completed or reconciled `applied`, that
    has no `model_saved` (the process stopped between the two, or it was reconciled): append it, role `revision`, from
    the check's own read `state`. A result without `provenance.host`, or a new-file save without `saved_file`, gets none
    and raises nothing (spec 4.6 "Tool saves", EC2)."""
    last = max(f.content(key), key=lambda s: s.seq, default=None)  # a content-free open hides no save (B-562)
    if last is None or last.began.kind != "tool" or last.began.action not in ("save", "open"):
        return  # no port call for any other step: only a save, or an open that may save to a new file, is asked about
    done = last.closing.result if isinstance(last.closing, ev.StepCompleted | ev.StepReconciled) else None
    if done is None or any(e.path == last.path for e in rt.events() if isinstance(e.payload, ev.ModelSaved)):
        return
    info, args = await rt.tool.describe(last.began.name), last.began.args
    new = info.saves_new_file(
        args if args is not None else cast(_Obj, rt.store.payload(last.began.args_ref or "")["value"])
    )
    if not (info.action == "save" or new) or (new and not isinstance(done.summary.get("saved_file"), dict)):
        return
    if (host := rt.store.get(done.ref).producer.host) is None:
        return
    body = {"model_key": key, "model_id": host.model_id, "revision": host.model_revision, "role": "revision"}
    body |= state.model_dump(include={"fingerprint", "file_sha256"}) | {"file_name": rt.host.model_files(key)[0].name}
    rt.writer.append(EventType.MODEL_SAVED, body, path=last.path)
    _prior.drop(rt.files, rt.run_dir, key)


async def _resolve(rt: Resume, f: Fold, key: str, reason: str, detail: str) -> None:
    """Ask the engineer what to do with the model `key` (`accept` only if it differs; `restore` only if it is safe).

    The request id names the last save and the binding: an open request keeps its id at every resume, and a mismatch
    after an accept or a restore is a new request.
    """
    seq = f.saved[key][0] if key in f.saved else 0
    restorable = key in f.saved and not any(s.seq > seq and s.began.model_key != key for s in f.writes())
    offered = [o for o, ok in (("accept", reason == "model_differs"), ("restore", restorable), ("abandon", True)) if ok]
    question = Question(name="state", prompt="What to do with the model", options=tuple(offered))
    rid = "hst_" + payload_sha256([rt.run_id, key, seq, reason, f.bound_at.get(key, 0)])[:32]
    title = f"A model changed while the run was stopped ({key})"
    if (await rt.ask(rid, title, question, detail, "engine.host_state"))[0] == "accept":
        saved = await rt.host.save(key, "baseline")  # the engineer's changes become the baseline
        rt.writer.append(EventType.MODEL_SAVED, {"model_key": key, **saved.model_dump(mode="json"), "role": "baseline"})
        _prior.drop(rt.files, rt.run_dir, key)
        return
    await _restore(rt, f, key, seq)


async def _restore(rt: Resume, f: Fold, key: str, seq: int) -> None:
    """Restore the last save of `key` (journaled at `seq`); the steps after it run again as new attempts.

    The cut is journaled first: a process that dies after the host restored the model finds the steps after the save
    undone whatever else was journaled, so none is reconciled against or compared with the restored model (4.5.4).
    """
    was, old = f.saved[key][1], f.bound.get(key)
    kept = was.model_dump(include={"model_id", "revision", "fingerprint", "file_sha256", "file_name"})
    _prior.put_back(rt.files, rt.run_dir, key, rt.host.model_files(key), was.file_sha256)
    instance = await rt.host.restore(key, SavedModel.model_validate(kept))
    # a second `run_resumed` with this resume's number cuts the steps after the save (the first came before the check)
    cut = {"resume_no": rt.number, "code_hash_changed": False, "servers": [], "restored_to_seq": seq}
    rt.writer.append(EventType.RUN_RESUMED, cut)
    if old is None:
        # A copy saved but never bound: its host is the bound original's (or its own steps'), from the journal.
        # `host_started` is journaled only for an instance the server started for the restore (4.5.4): when the
        # restore returns the bound original's own instance, no host was started for it.
        origin = _origin_key(f, key)
        if origin is None:  # no recorded link: `working_copy` returns `<model_key>@copy` (spec 0002, 4.5.9)
            origin = key[: -len("@copy")] if key.endswith("@copy") else key
        if (base := f.bound.get(origin)) is not None:
            host_key = base.host_key
            if instance.instance_id != base.instance_id:
                rt.writer.append(EventType.HOST_STARTED, {"host_key": host_key, **instance.model_dump(mode="json")})
        else:
            host_key = next((s.began.host_key for s in f.steps.values() if s.began.host_key), "")
            # No bound original to compare with: journal only when the port reports this instance among the
            # ones this run started. With no host key the port cannot be asked, so that sub-case keeps
            # journaling it, as before.
            started = host_key == "" or instance.instance_id in {
                i.instance_id for i in await rt.host.started_instances(host_key)
            }
            if started:
                rt.writer.append(EventType.HOST_STARTED, {"host_key": host_key, **instance.model_dump(mode="json")})
    else:
        if instance.instance_id != old.instance_id:  # an instance the server started for the restore
            rt.writer.append(EventType.HOST_STARTED, {"host_key": old.host_key, **instance.model_dump(mode="json")})
        host_key = old.host_key
    bind(rt.writer, rt.host, key, host_key, instance.instance_id, "restored")
    await _units(rt, "units_restored", key, instance.instance_id, must_load=True)
    # Re-baseline at the reopen (lane 7r (c)): the restored model's revision and fingerprint count from this
    # reopen, so journal the reading the restore itself made when it agrees with the save on identity and file
    # hash; a later check then compares with the reopen, not with the pre-restore count.
    state = await rt.host.model_state(key, instance.instance_id)
    if (
        state.loaded
        and state.model_id == was.model_id
        and state.revision is not None
        and state.file_sha256 == was.file_sha256
    ):
        body = {
            "model_key": key,
            "model_id": state.model_id,
            "revision": state.revision,
            "fingerprint": state.fingerprint or "",
            "file_sha256": state.file_sha256,
            "file_name": was.file_name,
            "role": "revision",
        }
        rt.writer.append(EventType.MODEL_SAVED, body)
    for step in f.pending():  # a write in flight after the save is never reconciled against the restored model
        if step.seq > seq and step.began.model_key == key:
            rt.writer.append(EventType.STEP_RERUN, {"reason": "restored"}, path=step.path, attempt=step.attempt)
