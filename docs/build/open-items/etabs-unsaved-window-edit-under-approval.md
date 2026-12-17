# Open item: an unsaved edit in the ETABS window can be saved under an approval given for something else

Written by lane 18 on 2026-12-17 from the independent reviewer's finding on #747. This is the owner's decision.
Nothing here changes how the harness behaves today beyond the guard described under "What was closed".

## What the problem is

An approval is the engineer saying yes to one change set. Between steps under that approval the engine checks that
the model is still the one the engineer approved. If anything else changed, the approval is void and the run stops
to ask.

An unsaved edit in the ETABS window is a change the engineer, or anyone at that machine, makes by hand in the open
ETABS model and does not save. It exists only in ETABS's memory, not in the file on disk.

## Why the checks miss it

On etabs-mcp the engine compares three things, and none of them sees an unsaved edit:

- **Revision.** The harness's own counter, keyed by the hash of the file on disk. The file has not changed, so the
  revision has not changed.
- **File hash.** The hash of the file on disk. Unchanged for the same reason.
- **Fingerprint.** A hash of the model's contents as the host program reports them. The etabs-mcp port does not
  read one: its model state and its save both report an empty fingerprint
  (`adapters/etabs_mcp/_session_ops.py`, `_StatusModelReader.model_state` and `EtabsHostPort.save`).

So the model looks exactly as approved.

## What then happens

The next save writes everything in ETABS's memory into the file, the unsaved edit included. The engine then takes
the saved state as the approved state and carries on. The run analyses, or keeps writing to, a model holding a
change the engineer never approved for this run, and nothing stops to ask. Two saves can do this:

- **A save through an ETABS tool under the approval** (`etabs_save_model` with `under=`). Spec 0001 amendment B-415
  makes a tool save continue the approval.
- **The engine's own save before an analysis** (invariant 7, `p~pre.save`), since option 1 of 2026-12-16.

## Where it is reachable today

- **Attach mode, or a visible ETABS instance:** the engineer works in that ETABS window, so this is a direct path.
- **Launch mode with a hidden instance** (the owner's current setup): the instance is the server's own and nobody
  sees it, so an edit there is unlikely.

SAFE and SAP2000 are not affected: their ports read a content fingerprint, so an unsaved edit changes it.

## What was closed tonight, and what was left open

- **Closed (commit 143abb04):** the engine's own pre-analysis save continues an approval only when the port reports
  a non-empty fingerprint before and after it, and the one before matches what the approval expects. On etabs-mcp
  the fingerprint is empty, so the approval now voids at the analysis step, as it did before option 1. Spec 0001
  §4.9 and EC5 say so.
- **Left open:** the tool save under an approval (B-415). Closing it the same way would void every etabs-mcp edit
  cycle that saves through a tool until a fingerprint exists, so it was not changed without the owner.

## Built behind a setting in the stacked draft (lane 18 F1, not merged)

The full-state-read fingerprint (fix 1 above) is built in the stacked draft on `lane/18-etabs-fingerprint`, behind
a new optional `content_fingerprint` key on the etabs-mcp server section, refused on every other adapter. The
effective value is the explicit setting when set; unset, it is **on by default for a visible or attached instance**
and **off by default for a hidden launch**. Why: a hidden instance is the server's own and nobody sees it, so an
edit there is unlikely, while the full read costs about nineteen server calls per model state (below); a visible
or attached window is exactly where a hand edit can happen, so there the check is worth its cost.

With the setting on, `model_state` returns the T4 fingerprint (identity, revision and file hash exactly as the
status reader gives them), `save` reads the fingerprint once after saving and records it, and a tool save under
an approval continues the chain only when the state before the save had a non-empty fingerprint matching the
expected state and the save's `model_saved` has a non-empty fingerprint; with an empty fingerprint on both sides
the B-415 behaviour is unchanged. With the setting off, the status reader and today's empty fingerprint stand
exactly as before. Spec 0001 §4.9 and EC5 carry one clause each for the tool-save condition (decided by the
coordinator under the owner's delegation of 2026-12-17, the owner may reverse it).

Measured against the etabs-mcp fake's seeded default model (a probe counting at the server-call boundary;
wall time is the fake's local process time, not a real ETABS timing):

- One `model_state` with the setting on: **19 server calls** — the model status 3 times (the port's locate, the
  status passed to the reader, and the T4 read's own), each of the 11 paged lists once (stories, grids, joints,
  frames, areas, frame sections, area sections, materials, load patterns, load cases, load combinations),
  frame details once, area details once, and assigned loads 3 times (point, frame, area). About 0.18–0.21 s
  against the fake.
- One `save` with the setting on: **18 server calls** — the save itself plus one full read (status once, the
  same 11 lists, 2 detail batches, 3 assigned-load reads). About 0.20–0.23 s against the fake.

How the count grows: the details are one batched call each for all frames and all areas (their cost is payload,
not calls), and each paged list costs one call per 5000 rows, so the call count stays at 19 until a list passes
5000 rows. Against a real model the same reads go to ETABS itself and will be slower; nobody has timed that yet.

**This draft is not merged until the owner has timed it on a real model.** If the timing is unacceptable, the
setting can be turned off per section (`content_fingerprint = false`), which restores today's behaviour, and the
cheaper fingerprint of fix 2 remains the fallback.

## The two fixes

1. **Use the full ETABS state read as the fingerprint.** The read already exists and already computes a fingerprint
   (`EtabsStateReader` in `adapters/etabs_mcp/_state.py`, plan 0016 T4). It is not yet used for the model state.
   - Size: about 80 to 150 source lines plus tests, one to two working sessions.
   - Files: a reader class in `adapters/etabs_mcp/_session_ops.py`, and `build_ports` in `adapters/__init__.py`
     passing it to `EtabsHostPort`.
   - Tests: the etabs-mcp session, transition, build-ports, edit-cycle and resume tests. Recorded journals that hold
     an empty fingerprint, at least `tests/data/journals/edit_cycle` (lane 7's fixtures), may need re-recording.
   - Cost: the model state is read before every write under an approval and at every resume check, and each read
     becomes a full ETABS model read: the status, a dozen paged table lists, frame and area details and assigned
     loads. On a large model that is slow.
2. **A cheaper content fingerprint.** For example, the status object counts plus a hash of a few tables that edits
   usually touch. It is much faster, but an edit outside the chosen tables would still be missed. Which tables are
   enough is a design choice.

With either fix, both saves above are guarded the same way, and the B-415 tool-save rule can take the same
fingerprint condition as the pre-analysis save.

What the fingerprint covers: it is computed from what the ETABS state read covers (the status, the listed tables,
frame and area details and assigned loads). A change outside those kinds would still pass unseen.
