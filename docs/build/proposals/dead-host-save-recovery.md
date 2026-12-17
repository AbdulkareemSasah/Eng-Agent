# Proposal: recovery when a dead host overwrote the working copy before its save was journaled (owner decision)

Lane 7e, 2026-12-16. Status: **pending owner decision; no production behavior changed.**
This note changes no code. The companion tests
(`packages/eng-harness/tests/replay/test_dead_host_save_repro.py`) pin the defect and the
integrity invariants a future fix must preserve.

## The defect, reproduced

In the R2 crash matrix (`tests/replay/column_design/test_resume.py::test_crash_matrix_design`),
three cuts kill the worker between a save step's `step_completed` and the `model_saved` that
should follow it, with the host process dead. The working copy is
`workspace/runs/<run_id>/copies/original.EDB`, model key `original.EDB@copy`.

| Cut | Completed step | Next event never journaled | Journal `f.saved` still points to | Disk file |
| --- | --- | --- | --- | --- |
| `('after_completed', 43)` | `1/0/0/4/0~pre.save.hd91b1624e1ea` (invariant-7 pre-analysis save) | `seq=44` `model_saved`, role `pre_analysis` | `seq=36`, role `working_copy` | already overwritten in place |
| `('after_completed', 49)` | `1/0/0/4/1~pre.save.hd91b1624e1ea` | `seq=50` `model_saved`, role `pre_analysis` | `seq=44` | already overwritten in place |
| `('after_completed', 107)` | `path=2`: `etabs_save_model` with `as_new_revision=True` | `seq=108` `model_saved`, role `revision` | `seq=50` | already overwritten in place |

The fake updates the file in place on save
(`tests/fakes/etabs_mcp/server.py:2030-2032` appends to the open model path), as a real
in-place save does. On resume, every cut raises
`ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")` at
`packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_session_ops.py:795`.

### Why resume fails

1. The host process died with the worker, so the resume reads
   `HostModelState(loaded=False)`.
2. Step 8b, `_repair_pre_save` (`engine/_hoststate.py:185`), returns `False` whenever
   `not state.loaded`. It repairs a pending `~pre.save` only against a live host that still
   holds the save.
3. Step 8a, `_revision` (`engine/_hoststate.py:154`, body at lines 220-241), only runs when
   `_difference` returns `None`. On a dead host `_difference` returns
   `("model_not_loaded", ...)` (`engine/_hoststate.py:70-71`), so 8a never runs.
4. The check therefore enters `_resolve` (`restore`/`abandon`; `accept` is not offered for
   `model_not_loaded`, `engine/_hoststate.py:251-252`) and then `_restore`, which passes the
   older `model_saved.file_sha256` — the `seq=36`/`44`/`50` record — to `HostPort.restore`.
5. `restore` hashes the working copy, finds the post-save bytes, and rejects with `CONFLICT`
   (`_session_ops.py:794-795`). The check is correct; the bytes it needs no longer exist.

### Scope

Every adapter enforcing the restore hash check has the same failure:
`adapters/_hostport.py:171`, `adapters/etabs_mcp/_session_ops.py:795`,
`adapters/safe_mcp/_session_ops.py:270` and `:281`,
`adapters/sap2000_mcp/_session_ops.py:255`, `adapters/idea/_session_ops.py:473`,
`adapters/idea_statica_mcp/_session_ops.py:800`,
`adapters/generic_mcp/_hostport.py:487`.

It does not block lane 18 (`lane/18-multi-server`, proposal
`docs/build/proposals/multi-server-runs.md` on that branch). Lane 18 touches
`adapters/__init__.py`, adds `adapters/_routing.py`, its routing test and the proposal; it
does not edit `engine/_hoststate.py`, `engine/_invariants.py` or
`adapters/etabs_mcp/_session_ops.py`, and its tests are non-crash multi-section tests. The
crash cuts above are not exercised there.

## The spec conflict and the `_tools.py` proof gap

Spec 0001 §4.6 "Tool saves" settles the live- and resumed-save cases, but not this one:

- §4.6, lines 1165-1166: when the host-state check stops the run, no `model_saved` is
  appended and `restore` cuts the step so it runs again live. On a dead host, step 8 always
  stops with `model_not_loaded`, so an in-place save that already overwrote the working copy
  cannot satisfy both "cut and restore the prior hash" and the strict `HostPort.restore`
  SHA-256 check unless prior checkpoint bytes are preserved somewhere.
- §4.5.1 step 8b (lines 991-1006, AC73/AC75): repairs `~pre.save` against live `state`
  without a host-state prompt. It does not cover dead-host `state.loaded=False`.
- §4.6 lines 1128 and 1162-1163, with `adapters/etabs_mcp/_tools.py:740-788`: the live save
  path reads `fingerprint` and `file_sha256` from `HostPort.model_state(...)` right after
  the step, and the step-8a path reads them from the check's own read. Neither path has a
  read on a dead host.
  - `_save_model` with `as_new_revision=False` (in-place save, `_tools.py:752`) emits
    `summary = {}`: neither `saved_file.sha256` nor `fingerprint`.
  - `_save_model` with `as_new_revision=True` (line 756) and `_open_revision` (line 784)
    emit `summary["saved_file"] = {"name": ..., "sha256": saved.file_sha256}`,
    `payload["value"]["file"] = saved.file_name`, and `provenance.host` (`model_id`,
    `model_revision`), but discard `saved.fingerprint` from the `SavedModel` returned by
    `saver(key)` (line 748).
  - `ModelSaved.fingerprint` (`journal/_events.py:281`) and `SavedModel.fingerprint`
    (`ports.py:125`) both require a non-None `str`. A fingerprint cannot be reconstructed
    after the fact and must never be invented.

## Option A — preserve a verified prior snapshot before in-place overwrite

Before any in-place save overwrites the working file, copy the current verified bytes to a
prior-checkpoint location keyed to the last journaled save. On an explicit dead-host
`restore`, put those bytes back (hash-verified), then let the existing restore path open
them. After the save is journaled, the checkpoint is no longer needed.

This honors Spec 0001 §4.6 restore-and-rerun semantics without deviating from §4.6 line
1165: `restore` still cuts the step, the step still runs again live, and the prior
`model_saved` is still the record `restore` checks against.

## Option B — verified completed-save recovery on explicit dead-host `restore`

Change the dead-host branch so that an explicit engineer `restore` may instead *accept the
completed save*: bind the completed step (`step_completed`, its `done.ref`, `model_key`, run
id, and the exact working copy `HostPort.model_files(key)[0]`) to the save's proof, verify
the disk hash against that proof, and append the missing `model_saved` from the proof rather
than restoring the prior save. This amends Spec 0001 §4.6 and §4.5.1 step 8b, and requires
capturing the real `SavedModel` — including a real non-empty `fingerprint` and
`file_sha256` — at save time in `_tools.py` (and the equivalent save paths in the other
adapters), because today's results do not carry the fingerprint and one save kind carries
no save proof at all (see the proof gap above).

## Comparison

### 1. Explicit `restore` only

Both options keep the `engine.host_state` engineer decision gate exactly as it is:
`restore`/`abandon` are offered for `model_not_loaded`, never `accept`
(`engine/_hoststate.py:251-252`). Neither option lets the engine silently recover, and
neither widens `accept` to a dead host — there is no live state to accept.

Both keep the actual `HostPort.restore` SHA-256 check, the `model_bound` (`restored`)
journaling (`engine/_hoststate.py:300`) and the `units_restored` read
(`engine/_hoststate.py:301`; `_units(..., must_load=True)`), because both end in a real
restore/open of verified bytes on a bound instance before any live step. Under Option B the
"restore" restores the completed save's verified bytes as the new baseline `model_saved`
instead of the prior one; the step cut, `run_resumed(restored_to_seq)`, `model_bound` and
`units_restored` sequence still runs, with `restored_to_seq` naming the recovered save.

`abandon` is unchanged under both: it appends no `model_saved` and mutates no working file.
No checkpoint is applied and no proof is trusted unless the engineer chose `restore`.

### 2. Prior checkpoint identification

**Option A** names the checkpoint after the save it protects: keyed to `f.saved[key]` (the
last journaled `model_saved` for that model key), e.g. a sibling of the working copy whose
name carries the saved `file_sha256` digest. It is written before the overwrite, its hash is
verified against `f.saved[key].file_sha256` before it may be used, and it is deleted once
the following `model_saved` is journaled (or left inert and overwritten by the next save on
the same key). This covers both save kinds uniformly:

- `~pre.save` (invariant 7): the prior checkpoint is the working copy as of the last
  `model_saved` (`working_copy` at `seq=36` for the first pre-save; the previous
  `pre_analysis` save at `seq=44` for the second).
- Tool saves: the same rule, including the first save of a run, where the prior checkpoint
  is the `working_copy` save — already a verified, journaled snapshot. In-place
  (`as_new_revision=False`) and revision saves are treated alike, because both overwrite
  the same working file.

**Option B** needs no checkpoint copy. It binds the completed step to the exact save record
instead: the step's `step_completed` and `done.ref` payload, the step's `model_key`, the run
id, and the exact working-copy path `model_files(key)[0]` that the save wrote. Recovery is
allowed only when that binding is complete and the disk hash equals the proof's
`file_sha256`. For the first save, the "prior" record is still the `working_copy`
`model_saved`; what differs is that B trusts the *new* save's proof rather than the prior
bytes. B's binding is therefore only as strong as the proof captured at save time, which
today is missing a `fingerprint` everywhere and missing entirely for in-place saves.

### 3. Other intervening writes

`_resolve` offers `restore` only when no other model was written after the `model_saved`
being restored to: `not any(s.seq > seq and s.began.model_key != key for s in f.writes())`
(`engine/_hoststate.py:251`; Spec 0001 §4.5.4, lines 1084-1085). Both options must keep this
guard and say what `seq` means under each:

- **Option A:** `seq` is unchanged — the prior `model_saved`. The guard is evaluated exactly
  as today. A write after the unjournaled save on the *same* model is covered by the cut
  (`step_rerun` for steps after `seq` on that key, `engine/_hoststate.py:302-304`); a write
  on *another* model still suppresses `restore`, so only `abandon` is offered. The
  checkpoint is per model key, so restoring one model's checkpoint never touches another
  model's file.
- **Option B:** `seq` becomes the recovered save's step. The guard must be re-evaluated
  against that later `seq`: a write on another model between the prior save and the
  recovered save would otherwise be silently kept while this model is jumped forward. B
  must either keep the old guard (restore-to-recovered-save offered only when nothing else
  was written after the *prior* save) or explicitly cut/re-run those other-model steps too.
  Keeping the old guard is simpler and preserves §4.5.4's "otherwise a restore would repeat
  writes on the other model" rule verbatim.

### 4. Crashes during recovery

Recovery must be crash-safe and idempotent: repeated resumes must produce zero duplicated
writes. The dangerous windows are between checkpoint copy / `model_saved` / `HostPort.restore`
/ `run_resumed(restored_to_seq)` / `model_bound` / `units_restored` / `step_rerun`.

- **Option A:** the checkpoint copy happens *before* the save, so a crash during the copy
  leaves the working file untouched and the save simply has not happened; the copy is
  hash-verified before use, and a torn copy fails closed. A crash after the copy but before
  `model_saved` is exactly today's cut, recovered the same way on the next resume. The
  contentious window is the recovery itself: putting checkpoint bytes back must be ordered
  so that a crash mid-recovery is re-drivable — either the checkpoint is copied back only
  after the engineer's `restore` and then `HostPort.restore` re-hashes it (a crash before
  the hash check leaves checkpoint bytes in place, which the next resume verifies and
  re-restores; a crash after `run_resumed(restored_to_seq)` is already journaled as a cut,
  so the steps rerun as new attempts and nothing is reconciled against the restored model,
  per `engine/_hoststate.py:266-274`), or the checkpoint is passed to the port and swapped
  inside `restore` before its hash check. Cleanup of the checkpoint must happen only after
  the new `model_saved` is journaled, so a crash before then still finds it.
- **Option B:** there is no byte copy to make idempotent; the recovery writes are journal
  events (`model_saved`, the cut `run_resumed`, `model_bound`). A crash between appending
  the recovered `model_saved` and `model_bound`/`units_restored` leaves a journal that on
  the next resume reads as an ordinary "save journaled, host dead" state — the same state
  as today's clean cuts — so recovery converges by the normal path, provided the recovered
  `model_saved` records enough (role, `restored_to_seq` link) for the next resume to apply
  the same cut instead of re-appending a second `model_saved` for the same step. The
  existing step-8a guard (`any(e.path == last.path ... ModelSaved)`,
  `engine/_hoststate.py:229`) is the pattern such an idempotence check must follow: at most
  one `model_saved` per save path, ever.

Under both options, the proof/counterexample tests in the companion test module pin the
repeated-resume property on a clean cut: a second `resume_design` on a completed run
duplicates no writes.

### 5. Absent or empty fingerprints

Neither option may trust current disk bytes alone, and neither may invent a fingerprint.
`SavedModel.fingerprint` is a required `str` (`ports.py:125`); an empty or fabricated value
would poison every later host-state comparison (`_difference` compares fingerprints,
`engine/_hoststate.py:77-94`).

- **Option A needs no new fingerprint on dead-host restore.** The prior `model_saved`
  already holds a real fingerprint, revision, model id and `file_sha256` from when it was
  journaled live. Restoring its bytes re-establishes exactly that recorded state; no value
  is read from the dead host or synthesized.
- **Option B must capture the real proof at save time.** For future runs it requires
  `_tools.py` (and each adapter's equivalent) to return the real `SavedModel` fingerprint
  and `file_sha256` in the result — including filling today's empty summary for in-place
  saves — and it must fail closed with `CONFLICT` whenever that proof or fingerprint is
  absent or unverifiable. Runs already journaled without proof (including all three cuts
  above, whose results carry no fingerprint) cannot be recovered by B's proof check; they
  would remain `abandon`-only. B therefore fixes future runs once adapters are updated, but
  does not rescue existing journals.

### 6. Tampered or unverifiable files

Both options keep `HostPort.restore`'s SHA-256 check intact and fail closed with `CONFLICT`
on disk tampering, the wrong copy, a missing file, or missing proof. Neither option weakens
the check to "the file exists" or "the revision matches": the companion tests pin that a
working copy tampered after a clean, journaled save, and a working copy replaced with the
prior save's older bytes, both fail closed with
`ContractError(ErrorCode.CONFLICT, "the saved file's hash differs from the record")`.

- **Option A** adds one more verified artifact, the checkpoint, and must verify it the same
  way: hash equals `f.saved[key].file_sha256`, else `CONFLICT` and no restore. A tampered
  checkpoint is no more trusted than a tampered working copy; the engineer is offered
  `abandon` (or the run stays escalated), never a silent accept of unverified bytes.
- **Option B** verifies disk hash against the captured proof's `file_sha256` and refuses
  when the proof is missing, the fingerprint is absent/empty, the model key or run id does
  not bind, or the file `model_files(key)[0]` is not the file the save wrote. Same
  `CONFLICT`, same no-silent-recovery rule.

### Summary

| Dimension | Option A: prior snapshot | Option B: verified-save recovery |
| --- | --- | --- |
| Engineer gate | `restore`/`abandon` unchanged; never `accept` | same gate; `restore` accepts the completed save |
| Spec change | none required; §4.6 line 1165 semantics kept | amends §4.6 and §4.5.1 step 8b |
| Restore hash check | kept; checkpoint verified against prior `model_saved` | kept; disk verified against captured save proof |
| `model_bound`/`units_restored` | unchanged, after restore opens checkpoint bytes | unchanged sequence; baseline becomes recovered save |
| Prior checkpoint ID | copy keyed to `f.saved[key]`, both save kinds, first save = `working_copy` | no copy; binds step + `done.ref` + `model_key` + run id + `model_files(key)[0]` |
| Other-model writes | existing `_resolve` guard reused verbatim | guard redefined or kept against prior save; otherwise risk |
| Crash during recovery | copy is pre-save and hash-verified; recovery re-drivable; cleanup after new `model_saved` | journal-only; next resume converges if one `model_saved` per path is enforced |
| Fingerprints | none needed; prior record already holds a real one | must capture real `fingerprint` + `file_sha256` at save time; absent ⇒ `CONFLICT` |
| Existing journals in cuts 43/49/107 | rescued (prior bytes preserved from now on; journals predating A have no checkpoint and stay `abandon`-only) | not rescued (proof was never captured) |
| Tampered files | checkpoint and working copy both hash-checked; fail closed | proof and disk hash-checked; fail closed |

Honest boundary for both: neither option rescues a run whose bytes/proof were never
preserved. Option A's protection starts when the checkpointing lands; Option B's starts
when save proof is captured. Journals already in the cut-43/49/107 state have neither the
prior bytes nor the new proof, and remain unrecoverable except by `abandon` — that is the
correct fail-closed outcome, not a silent repair.

## Separate investigation: analysis persistence across close/reopen (cut 51 and later)

Verified contract, harness side (Spec 0016 and the fake):

- `etabs_save_model`'s `results_survived` flag only reflects the same live session
  immediately after `File.Save`: the fake computes `survived = STATE.has_results` right
  after saving (`tests/fakes/etabs_mcp/server.py:2035-2038`). Spec 0016 AC8
  (`docs/specs/0016-etabs-mcp-adapter.md:108-114`) requires only that the reply's
  results-survival flag is journaled. Nothing in that contract guarantees analysis results
  survive closing and reopening the `.EDB` in a fresh process.
- The real server contract (etabs-mcp `cfa7b2b`, as briefed to this lane) is the same
  shape: `ComHost.has_results()` queries the live `GetCaseStatus()` of the open session;
  a fresh `open_model()` starts with no results; the server's `safety/state.py` enforces
  `Precondition.ANALYSIS_CURRENT` for results reads (Spec 0016 AC16, lines 157-161, and
  §4.7 line 399: "each requires `analysis_current`, enforced by the server").
- Therefore the harness fake **must keep** invalidating on open:
  `FakeHost.open_model()` resets `has_results = False` and `analysis_current = False`
  (`tests/fakes/etabs_mcp/server.py:1967-1968`), unless and until the real server contract
  proves results persist across reopen in a fresh process. Removing that invalidation
  would make the fake claim a persistence the real contract does not guarantee.

Where reanalysis is required: any resume point after `etabs_run_analysis` whose downstream
live steps need a current analysis — for example cuts 51, 106, 133 and 134 in
`column_design` — must re-run analysis after a dead-host restore (which reopens the file in
a fresh session) before any of: `etabs_run_design`, the `etabs_get_*` force/reaction/drift/
design readers, `etabs_read_analysis_messages`, `etabs_export_joint` (Spec 0016 §4.7,
lines 399-406). The etabs crash matrix already demonstrates the consequence: after a
restore reopen drops analysis currency, a rerun `etabs_run_design` stops with the server's
stale-analysis `PRECONDITION_FAILED`
(`tests/replay/test_etabs_resume.py::test_crash_matrix`, design cut). Whether the engine
should insert that reanalysis automatically on dead-host restore, or the workflow should
re-run it as a normal step after the cut, is part of the decision below — under either
option for the save defect, the reopened model has no current analysis.

## Owner decisions

1. **Save recovery:** Option A (preserve a verified prior snapshot before in-place
   overwrite; no Spec 0001 change) or Option B (verified completed-save recovery on explicit
   dead-host `restore`; amends Spec 0001 §4.6 / §4.5.1 step 8b and requires capturing real
   `fingerprint` + `file_sha256` at save time in `_tools.py` and equivalent adapter paths)?
2. **Existing unjournaled journals:** confirm that runs already in the cut-43/49/107 state
   (no preserved prior bytes, no captured proof) remain fail-closed / `abandon`-only under
   the chosen option.
3. **Reanalysis after dead-host restore:** confirm that a dead-host restore (fresh open)
   requires re-running analysis before any `analysis_current`-gated step, and decide who
   owns that rerun — engine (inserted after restore) or workflow (normal step after the
   cut) — including for cuts 51, 106, 133 and 134 in `column_design`.
4. **Fake invalidation:** confirm the etabs-mcp fake keeps `has_results = False` /
   `analysis_current = False` on `_open_model` until the real server contract proves
   results persist across reopen.

No production behavior changes in this lane. Whichever option is chosen will need its own
approved spec/plan task before code changes; this note and its tests are the evidence for
that decision.

## Decision (2026-12-17)

Decided by the coordinator under the owner's delegation of 2026-12-17; the owner may reverse it.

1. **Save recovery: Option A.** The engine keeps a hash-verified copy of the last recorded save in the run folder before every in-place save, which covers both the engine's pre-analysis save and tool saves. If the copy cannot be made or verified, the save fails closed. On an explicit dead-host `restore`, the copy is put back through a temporary file and an atomic replace, after its hash is checked again. The restore then goes through the normal hash-checked restore path. A missing or mismatched copy ends in `CONFLICT`, with abandon only. The copy is removed once the next `model_saved` is journaled. There is no adapter change, and Spec 0001 is not amended. Option A is built as its own draft on lane 7m.
2. **Existing journals:** runs already in the cut-43/49/107 state stay fail-closed, with `abandon` only.
3. **Reanalysis after a dead-host restore:** the workflow reruns analysis as a normal step after the cut. No step is inserted by the engine.
4. **Fake invalidation:** the etabs-mcp fake keeps `has_results = False` / `analysis_current = False` on open.

**Windows job policy (J1):** servers keep the SERVER policy (ADR-0030 decision 8), so a host program started by a server survives a harness crash. A live check on the owner's machine is an owner open item:
- kill the harness mid-run while ETABS is running, launched by the server;
- resume;
- record whether the new server attaches to that ETABS, starts a second one, or finds the working copy locked.

Correction to this note's PR thread: CI shows that `test_crash_matrix_design` also fails with this `CONFLICT` on Linux (probe #772 run 49901149820). The resume in this test always launches a new fake server.
