# Deviations from plans and specs, 2026-12-01 to 2026-12-16

Under the owner's fast-track rule of 2026-12-15, the lanes built what the code and the real servers needed instead of
amending plans and specs first. This file lists every deviation the lanes reported, grouped by spec, each with its pull
request, so the specs can be brought up to date after v1. The specs themselves are not edited here. Sources: the lane
reports of 2026-12-15/16 and the lane deviation notes; each line was checked against the merged code where it names a
behaviour.

Common to all lanes from 2026-12-15: no test-first commit order, no per-task pull requests, plan line budgets treated as
guides, no mutation runs, no documents amendments (the owner's fast-track rule).

## eng-contract spec 0001

- §4.5.2 rule 5 (workspace probe): a `CfGetSyncRootInfoByPath` answer of `ERROR_INVALID_FUNCTION`
  (`0x80070001`, no Cloud Files filter attached to the volume) is classified `LOCAL`; the rule says any other HRESULT is
  `UNKNOWN`. Every C: workspace on the owner's machine was refused before (#726). The Windows test
  `test_real_sync_root_status_of_a_local_folder` keeps the old expectation and fails on this machine.
  Accepted, decided by the coordinator under the owner's delegation of 2026-12-17; the owner may reverse it. The test
  now also accepts `0x80070001` (lane 7j). The spec is a protected contract and is not edited here; the sentence that
  changes is rule 5's "`HRESULT_FROM_WIN32(ERROR_CLOUD_FILE_NOT_UNDER_SYNC_ROOT)`: not a sync root; continue to rule
  6.", which becomes "`HRESULT_FROM_WIN32(ERROR_CLOUD_FILE_NOT_UNDER_SYNC_ROOT)`, or
  `HRESULT_FROM_WIN32(ERROR_INVALID_FUNCTION)` (the Cloud Files filter is not attached to the volume, so it cannot
  hold a sync root): not a sync root; continue to rule 6."
- Preconditions the contract does not name, mapped in the interim to `HOST_ERROR` with the precondition in `host_code`:
  `model_path_ascii` and `host_visible` (etabs-mcp, sap2000-mcp; #736, #737); `document_writable`, `view_active`,
  `elements_editable`, `path_allowed` (revit-mcp, owner question Q11; #715); `license_seat` mapped to
  `HOST_NOT_CONNECTED` (idea-statica-mcp; #701).

## Spec 0001 (engine)

- The engine and journal are host-keyed, but the model-keyed `HostPort` methods carry no host key; see spec 0002 below
  and the proposal on draft #747.

## Spec 0002 (servers and adapters)

- §4.1 `build_ports` returns one tool port and one host port and refuses more than one server section, so
  `column_revit_update` (etabs-mcp plus Revit) and the footing SAFE stage (etabs-mcp plus safe-mcp) cannot be assembled
  for a real run. Proposal: `docs/build/proposals/multi-server-runs.md` on draft #747 (options A, B, C; A recommended:
  composite ports, models routed by file extension; `min_server_builds` keyed by adapter name). Not decided by the
  owner; see the resume file section 6.
- `min_server_builds` is keyed by adapter name in the workflows, by section name in `ServerManager.preflight`.
- Launcher argv (#736, #737): `--call-timeout-sec` and `--audit-log` are not appended for etabs-mcp and sap2000-mcp
  (their argparse rejects them); `--include-unverified` is added for etabs-mcp and required in a sap2000-mcp section,
  because no tool is verified at the pinned commits and `tools/list` would be empty without it. The allowlist, not the
  server list, still decides what is served.
- §4.2 config (#740): repeated single-value flags are refused for every standalone section; revit-mcp `--allow-dir`
  stays repeatable.
- sap2000-mcp launch binding (#736, #740): the before/after process diff cannot see a host the server launches at
  startup; the bind confirms the named pid through the server's lock record and the creation-time order instead.
- `ServerManager` defaults to the platform launcher (#720).
- `doctor --no-servers` (#726): a new option that runs the static rows and skips every row that needs a running server.
- Recorder sanitizer defaults read `HOME`/`USERPROFILE` and `USER`/`USERNAME` (#739).

## Spec 0003 (calcs)

- No method change. Calc versions moved under the existing rule (a changed output is a new version):
  `harness.section_round` v2, `harness.change_set_check` v3, `harness.expected_effects` v2,
  `harness.analysis_summary` v2, `harness.column_demands` v3 (#731), `harness.host_design_verdicts` v2 (#749); new calc
  `harness.column_design_record` v1 (#731).
- #739 regenerated the lock hashes of `harness.reactions_to_joint_loads` and `harness.safe_equilibrium` without a
  version bump: only their import closure (`_kinds.py`, from #659 and #675) moved. #746 records it in their verification
  records.

## Spec 0007 (model edit cycle)

- **§4.4.3 steel host verdicts (#749):** the spec still says steel is `PASS` when the ratio is at most the limit.
  Version 2: `PASS` only when the ratio is within `limits.ratio_limit_ratio` and the host's `error_summary` and
  `warning_summary` were read (at the row's top level, the etabs-mcp shape, or under `host_values`, the sap2000-mcp
  shape) and are empty; a flagged or unread row within the limit is `NEEDS_ENGINEER` with the host's text or the unread
  columns in `assumptions`; above the limit stays `FAIL`. Real sap2000-mcp rows use `frame_name`/`combo_name`, which the
  calc does not map, and the edit cycle has no sap2000-mcp entry.
- `harness.analysis_summary` v2 reads `harness.etabs_analysis_messages/1` (#731).
- Edit-cycle blocks at version 8; `StateRefs` carries `sections` on an etabs-mcp read (#731).

## Spec 0010 (isolated footing)

- `FootingOutput` gains `safe_status`, `safe_reason`, `safe_warnings`; the report shows a "SAFE cross-check" section
  when the stage ran (#742).
- `isolated_footing_design` is block version 3 (version 2 was the etabs-mcp re-pin of #726); `min_server_builds` gains
  `safe_mcp` at `4e07f758` (#742).
- The SAFE stage stops with `NEEDS_ENGINEER` and a reason on duplicate rows, a missing joint or pattern, a combination
  conflict, a rejected approval or any tool or calc failure, instead of raising per row; soil pressures are read for the
  service combinations, the factored ones when there are none (#742).

## Spec 0013 (column workflow)

All in #731 unless noted; the lane's full list is in `.claude/lane4/DEVIATIONS.md` of the main checkout.
- `modeling.section_rounding` is a `text` field with the value `up`, not a `choice` (FieldSpec refuses a choice with one
  value).
- Scope and layout answers are one-field answer models (`ScopeAnswer`, `LayoutsAnswer`).
- One `etabs_get_frame_forces` call for all frames; a second `etabs_read_model_state` in the cycle for sections and
  materials.
- The review takes the steel host verdict set only (concrete rows are `NEEDS_ENGINEER`, CW-G1).
- Block versions: `column_design` 2, `column_cycle_once` 3, `column_revit_update` 2 (spec AC1 says 1).
- T13: an ETABS fingerprint mismatch raises `ModelIntegrityError` naming `etabs_revision`; R4 passes the whole frame read
  to `frame_element_map`; R7 order is duplicate, change type, set parameters (AC25 lists another order); role statuses
  come from the Revit read, and `parameter_name` sends the role name; an adapter-local composed
  `revit_read_model_state` was added to the Sasaah Revit tool port.
- T15 (#744): `test_crash_matrix_design` fails on an etabs-mcp resume defect; `test_crash_matrix_revit` at
  `(after_completed, 3)` differs only in ledger `op_id` values (owner decision).

## Spec 0015 (task log)

- **§4.7 hook first line (#723):** the installed hook starts `#!/bin/sh` and binds the absolute interpreter that ran
  `install-hook` (a polyglot sh and Python header); the shipped text keeps `#!/usr/bin/env python3`. On the owner's
  machine `python3` resolved to a shim that cannot start the hook.
- T8 (#718, amendment B-846 #713): the commit helper has its own git runner that clears inherited `GIT_*` variables
  except the three config-file selectors.
- T7b (#721): the rewritten line gets no `Redaction` entry.
- T8b (#721): the log-only range is also checked before the rebase; remote URLs are compared after normalising
  separators and a trailing slash.
- T9 (#721): a refreshed `run_attached` record on every incremental attach that covers new events; step-failure messages
  are referenced, not copied.
- T10 (#721): a `NOT_IMPLEMENTED` failure gives a need only when its message names a gap id; no needs for closed tasks;
  TLC006 dates a run by its journal's first event.
- T11 (#721): an opening `RUNNING` snapshot at start and an attach in a `finally` at exit; an attach failure never
  changes the run's exit code; a `--task` without a records file attaches nothing.
- T12 (#721): `check` gained `--need`; `release-public` and `answered` take an optional `--as`.
- T14 (#721): the package rule sits in the `purpose` value of `.gate/agents.yml`.

## Spec 0016 (etabs-mcp)

- A section must carry `--timeout-fast`, `--timeout-normal` and `--timeout-long` in `args` (#737).
- `etabs_read_table` passes the server's new filters; `convert_to_si` is sent only when asked (#737).
- `HOST_ERROR` keeps the server's `retryable` flag (launch failure is retryable) (#737).
- Stories drop the zero-height `Base` datum row; doctor reads `server_version` inside the envelope data (#737).
- Design results are stored as `harness.csi_design_results/1` (B-831, #709).
- Pin moved to the installed build `cfa7b2b0` (#726).

## Spec 0017 (safe-mcp)

- **§4.3 `confirm` wording:** `safe_assign_joint_loads`, `safe_define_load_combinations` and `safe_run_analysis` are
  allowlisted with `confirm = "never"` because the server takes no `confirm` argument on them; the spec says `approved`.
  The engine's approval keys on the write effect and never reads `confirm`; the footing stage sends all three under an
  explicit change-set approval (lane 14). Wording only.
- `SafeToolPort` takes a lazy tolerance provider for `checks.readback_relative_tolerance_ratio` and stores the joint-load
  read-back inside the result's `value` (#727).
- `SafeRunHostPort.check_model` answers `issues.model_check/1` from `safe_check_model` plus the soil-support issues;
  `process_started_at` is the observed time (#727).
- Pin moved to the installed build `4e07f758` (#726). Lane 9's review (`safe-review.md`) lists further gaps for lane 12:
  `--include-unverified`, the status tool, punch-dimension read-back, `safe_export_model` as a write.

## Spec 0018 (sap2000-mcp)

- `sap_export_joint` is a confirm-gated write, not a read; it is served by no port (#736).
- `--allow-classical-ini-preset` is forbidden (it would rewrite the owner's SAP2000 ini) (#736).
- Checkout HEAD and `uv.lock` are compared when the section launches through `uv run --project` (#736).
- `check_model` is stored as `issues.model_check/1` (#736).
- Pin moved to the installed build `251c68e8` (#726).

## Spec 0019 (revit-mcp)

All from lane 1 (#700, #708, #714, #715, #717, #724); the full list is in the lane 1 report.
- The section's toolsets must be the six `core, read, structure_read, families, file, edit`; argv always passes
  `--toolsets`, the host instance and the workspace; versions live under `src/revit_mcp/versions`.
- Server-specific excluded tools are refused by absence from the allowlist, not at allowlist load.
- Wire shapes differ from §4.8: create items `{family: {name}, name}`; parameter entries `{parameter, value, unit}`; write
  data holds only `model_id` and `model_revision`, with changes in a top-level `changes` member.
- The server increments `model_revision` on save and checkpoint save; the adapter treats its own saves as adapter
  writes (AC22 says the revision is kept).
- Parameter records carry no writable flag, guid or builtin; writable is assumed unless a record says read-only.
- Grids without length are left out with the info issue `GRID_GEOMETRY_UNAVAILABLE`.
- `HOST_LOCKED` is never retried though the server marks it retryable.
- A missing column offset stays unknown instead of 0 mm (#732).
- The setters accept any writable parameter, not only role-mapped ones (owner decision).

## Spec 0020 (idea-statica-mcp)

From lane 2 (#701, #710, #716, #725); the full list is in the lane 2 report.
- `_replies.py` returns server-shaped models instead of the reused `harness.idea_*/1` kinds.
- A host PASS or FAIL without a ratio goes to `NEEDS_ENGINEER`.
- `idea_reconcile_operation` is allowlisted as a read; `idea_run_calculation` as a write with read-back.
- The allowlist adds `route_fingerprint`, `[[unsupported]]` and `[[not_served]]`.
- The calculation-timeout `host_method` is dropped (the contract allows host fields only on `HOST_ERROR` and
  `HOST_BUSY`).
- The ETABS-to-IDEA load correspondence is undocumented: production raises `NOT_IMPLEMENTED` IG-2 until the owner
  confirms it in L4.
- A requested zero must read back as exactly zero (#735; the spec defines only a relative tolerance).
- The tool port serves only the 17 tools that have argument models; the launcher uses the configured entry point, and
  the `uv run --project` form is checked by hand in L1.
- Pin moved to the installed build `e3a38727` (#726).

## Specs 0021 and 0022 (DXF and the generic MCP adapter)

- Plan 0021 is superseded by plan 0022 (#702, #707); 0021 AC20 is dropped.
- dxf-mcp has 55 tools, not 52; three structural read tools were first left unprofiled and are profiled since #722.
- `dxf_import_dwg` and `dxf_export_dwg` take no `op_id`; only six writes accept `confirm`; `dxf_export_pdf` is a read
  that takes `confirm`; `dxf_set_drawing_units` is a write.
- The path gate of §4.7 was built late, in #728, with profile `path_params`, roots for the run folder and workspace, and
  `--allow-dir` added by the launcher.
- `started_instances` stays empty, so drawings are released when the server exits; `check_model` sends no
  `tolerance_mm`; the host port's own fresh-path writes send no `confirm` (#719).
- Server defect for the owner (Q9): `dxf_get_model_status` refuses any `drawing_id` with `NOT_FOUND`.
