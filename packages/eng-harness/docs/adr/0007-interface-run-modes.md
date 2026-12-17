# ADR-0007: the run modes of the desktop interface and the harness's permission mode and run class

Status: Accepted · Date: 2026-12-16, accepted 2026-12-17 · Deciders: decided by the coordinator under the owner's
delegation of 2026-12-17, the owner may reverse it (first taken for the night by the coordinator of lane 22 under the
owner's standing rule: the most restrictive correct option, reversible, written down)

## Context
The desktop interface (`packages/eng-ui`, `eng_ui.gateway.PermissionMode`) offers three run modes: `dry_run`, `trial`
and `production`. The harness has two separate settings on every run (spec 0001):

- `PermissionMode` (spec 0001 §4.7, AC48 to AC50): `work_on_copy` (a working copy of the model is made and every write
  goes to it), `approve_each_write` (each write to the model waits for the engineer's approval, AC49) and
  `autonomous_logged` (writes are made without approval and journaled, AC50).
- `RunClass` (spec 0001 AC65, spec 0003 AC11): `trial` or `production`; a production run refuses a calc that is not
  approved.

No spec pairs the interface's modes with these two settings, and the interface must not invent a pairing
(`docs/linking.md` item 1, review of lane 22). Every permission mode of the harness writes: `work_on_copy` writes to a
copy, the other two to the model.

Requirements given for the decision: `dry_run` must never write; `trial` writes only to working copies; `production`
is never a default and is never reached by a fallback or an unknown value, which must be refused.

## Decision
`eng_harness.runs.interface_run_settings(mode)` is the only mapping, and `StartRequest.mode` and
`StartRequest.run_class` have no default, so no caller reaches a mode it did not name.

| Interface mode | Permission mode | Run class | Why |
|---|---|---|---|
| `dry_run` | refused (`RunRefusedError`, `usage`) | - | No harness mode never writes; `work_on_copy` still writes a copy. Refused until a read-only mode exists. |
| `trial` | `work_on_copy` | `trial` | Writes only to a working copy; the original model is not written. |
| `production` | `approve_each_write` | `production` | Writes to the model, each write approved by the engineer; approved calcs only. |
| any other value | refused (`RunRefusedError`, `usage`) | - | No fallback: an unknown or misspelled value never becomes a mode. |

`autonomous_logged` is not reachable from the interface. The command line is unchanged: it still resolves `--mode` or
`[engine] default_mode`, and `--run-class` (default `production`), itself.

## Alternatives
1. `dry_run` = `work_on_copy` + `trial`. Rejected: a working copy is written, so `dry_run` would write.
2. `trial` = `approve_each_write` + `trial`. Rejected: it writes to the original model, so `trial` would not be limited
   to working copies.
3. `production` = `autonomous_logged` + `production`. Rejected: writes to the model without the engineer's approval.
4. `production` = `work_on_copy` + `production`. Not chosen: production work is meant for the model itself; the
   engineer approving each write is the restrictive way to write it. The owner may prefer it; it is a one-line change.
5. An unknown value falls back to `trial`. Rejected: any fallback hides a wrong value; it is refused instead.

## Consequences
- The interface hides or disables `dry_run` until the harness has a mode that never writes (an engine change and a
  spec 0001 amendment, not made here).
- Changing a row is a change to `_INTERFACE_MODES` in `eng_harness/cli/_runlayer.py` and to this table; the tests in
  `tests/workflow/test_run_layer.py` pin every row and the refusals.
- Reversible: nothing is stored that depends on the mapping beyond each run's own journaled mode and run class.
