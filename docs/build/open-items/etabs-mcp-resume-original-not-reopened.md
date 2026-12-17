# Open item: etabs-mcp resume does not reopen an original opened before the crash

Found by lane 18 on 2026-12-16 while running the footing SAFE stage over two server sections. The owner assigned it
to lane 18, which fixed it in `EtabsHostPort.locate` (see "Fix" below).

## Reproduction

From `packages/eng-harness` on `lane/18-multi-server`, Windows, synthetic fakes only:

```
uv run pytest -q -p no:cacheprovider "tests/workflow/footing/test_two_sections.py::test_safe_stage_crash_and_resume_in_etabs_part" --runxfail -rA
```

What the test does:

1. Generation one opens `tower.EDB` through `EtabsHostPort.open_original` and `footing.FDB` through
   `SafeRunHostPort.open_original`, analyses ETABS, then starts `isolated_footing_design`.
2. The run dies (a simulated process death) right after `etabs_read_model_state` (step 2) completes.
3. Generation two builds new ports over the same run folder and `harness.toml` and calls `engine.resume`.

## What happens

Journal of the resumed run (seq numbers from one run):

```
12 run_resumed               resume_no 1
13 step_started   @resume1.units.tower.EDB
14 step_completed @resume1.units.tower.EDB   loaded: false, ok: true
15-16 step 3 (read of the stored load set)   replayed
17 step_started   4  etabs_get_... on tower.EDB   (read, host_key etabs)
18 step_failed    4  PRECONDITION_FAILED model_open "no unique open model"
19 run_escalated  unhandled_error "no unique open model"
```

The run ends `NEEDS_ENGINEER`. Because `tower.EDB` was never written, the resume's host-state check raises no
`engine.host_state` request, and nothing reopens the model in the new generation's ETABS. The next ETABS read finds
no open model.

## Where

`engine/_hostsafety.py` (binding at resume) and the etabs-mcp host port (`adapters/etabs_mcp/_session_ops.py`,
`EtabsHostPort.locate` / `open_original`). #758 (lane 17) fixed a crash before the working copy is bound. It does
not cover an original that was bound and read, but not written, before the crash.

## Not affected

The crash in the SAFE part (`test_safe_stage_crash_and_resume_in_safe_part`) also reads `tower.EDB` as not loaded
at resume. It completes because the workflow makes no ETABS call after that point.

## Fix (lane 18, adapter only)

`EtabsHostPort.locate`, for a model key with no instance binding in the port, rebinds it to the port's own session
instance when that instance holds exactly the model's file (same normalised full path), and persists the binding.
It returns `None` (so the engine reports the model not open or lost, as before) when: the key is a working copy
(`@copy`, which `restore` reopens), the file is unknown, two model keys map to the same file, several live slots
exist, there is no live slot (a launch-mode port never launches here; an attach-mode port with no slot at all may
attach only to its configured instance through `ensure`), or the instance holds another file. No engine or spec
change. Tests: `tests/workflow/adapters/test_etabs_session_ops.py` (locate tests) and the footing test above.

## Still open

If the ETABS instance itself died with the crash (an etabs-mcp-launched hidden instance ends with its server),
nothing reopens the never-written original: the model still ends `lost` and the run still stops. This is an owner
item.

Whether a hidden ETABS that etabs-mcp launched ends with its server when the harness crashes is not settled. This
item assumes it ends. Lane 7's J1 item in `HANDOFF.md` section 5 (#791) expects the opposite: there, a program
started by the server kept running after a harness crash, in a stand-in test with the Windows job policy of the
server. Neither was tested with a real ETABS. The owner's live check in `HANDOFF.md` section 5 (#791) settles it. If
the instance survives, the fix above does not by itself reach it in launch mode: a fresh port there rebinds only
through a slot it already holds, and never attaches. The same live check should show whether the resumed run finds
the model.
