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
