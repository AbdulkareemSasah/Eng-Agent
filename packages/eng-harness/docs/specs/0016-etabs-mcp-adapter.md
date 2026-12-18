---
id: spec-0016-etabs-mcp-adapter
issue: "B-680"
status: draft        # draft | approved (approving this file's own pull request)
size: large
risk: [r1]
---

# Spec 0016: eng-harness, ETABS through the `etabs-mcp` adapter

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec adds ETABS on the owner's `etabs-mcp` server as a second ETABS adapter beside the CSI adapter of
[spec 0002](0002-servers-and-adapters.md) ("0002 §n"), under [ADR-0037](../../../../design/docs/adr/0037-host-programs-on-standalone-servers.md).
It follows ADR-0024 only for what stays on `sasaah-csi-mcp` until specs 0017 and 0018 (SAFE through `safe-mcp`, SAP2000 through `sap2000-mcp`) pass their live checks. Tool facts come from a read-only reading
of the `etabs-mcp` checkout (`../etabs-mcp/`, read-only): `README.md`, `PLAN.md` (all 903 lines, "PLAN §n" below),
`docs/tools.md` (generated from the tool registry), `docs/migration-from-csi.md` ("migration §n", the `csi_*` to
`etabs_*` map with the unit-suffixed reply fields), `docs/eng-agent-migration.md` (open decision D-01),
`SUPPORT.md`, and `src/etabs_mcp/` (`config.py`, `cli.py`, `server.py`, `host/session.py`, `host/port.py`,
`host/fake.py`, `host/com.py`, `tools/read.py`, `tools/registry.py`, `safety/identity.py`, `safety/state.py`,
`safety/oplog.py`, `safety/reconcile.py`, `errors.py`). The catalog below was listed by running
`uv run --project ../etabs-mcp etabs-mcp --list-tools` and `--list-tools --include-unverified` with all fourteen
toolsets. The contract API is [eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md)
("contract §n"); the engine ports are in [spec 0001](0001-engine.md) ("engine §n"). Everything here that needs ETABS
is "needs local test" (§12). Details the architecture leaves open are marked **[added]** and listed in §11. The
house style follows specs 0008 and 0012, which added the SAFE and SAP2000 products on top of spec 0002.

## 1. Problem

The first live recording against real ETABS showed that the Sasaah CSI server cannot carry the harness edit cycle:
`CsiToolService.NeedModel` re-attaches on every call that carries a `target`, `CsiSession.Attach` ends that
re-attach with `launched: false`, and the launched-only guards then refuse `csi_open_model` and `csi_exit` on an
instance the server itself launched (ADR-0037). The harness CSI adapter sends `target` on every call, so the cycle
would fail on real ETABS at the open. The owner then decided that ETABS runs through the owner's own server
`etabs-mcp`, which was built to be specifically compatible with Eng-Agent (ADR-0037, with the owner's words). The
harness needs an adapter for that server: its startup flags instead of session tools, its single-instance binding
instead of `target` parameters, its typed reads in place of the table reads and the unbuilt `csi_frame_details`
reader (0002 T25, superseded for ETABS), its own op ledger and reconciliation in place of reconciliation by reading,
and its error and precondition values mapped to the contract. Until this adapter passes the owner's live check, no
workflow may address ETABS through it.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0002 framework (config, roles, guard, lock, envelopes, record mode, doctor, crash matrix) | Product- and server-neutral except the CSI session tools, the `target` parameter, the Sasaah error table and the reconciliation by reading | Reused unchanged; this spec replaces only the session tools, the target, the error table and the reconciler (§4) |
| `etabs-mcp` catalog (`docs/tools.md`, generated; verified by `--list-tools`) | 144 tools in fourteen toolsets; default `core,read,results,plans`; every quantity unit-suffixed; no script runner, free-named API call, generic setter or generic table write (PLAN §1, §11.3, decision D-03) | The allowlist is chosen tool by tool (§4.3); `plans` is never enabled, `view` is not adopted in v1 |
| `docs/migration-from-csi.md` | Maps every `csi_*` tool the harness uses to an `etabs_*` tool; lists the preserved reply names and the unit-suffixed replacements | The reader and edit mappings of §4.5 and §4.6 follow it; field names are taken from `tools/read.py`, never from the prose alone |
| `etabs-mcp` safety layer (`safety/identity.py`, `state.py`, `oplog.py`, `reconcile.py`, `lock` in `host/session.py`) | `model_id`/`model_revision` in every status with a workspace-side store (`models/<model_id>.json`, by-path pointers); write-ahead op journal (`oplog/operations.jsonl`) with deterministic names from `op_id`; `applied`/`partial`/`not_applied` reconciliation with evidence; per-instance lock | The harness consumes the identity and revision (no ADR-0032 store for ETABS), passes its `op_id` through, and stores the server's reconcile report as evidence (§4.6) |
| `etabs-mcp` fake host (`host/fake.py`, `ENG_HOST_ADAPTER=fake`, `host/session.py:354-396`) | A full in-memory host selectable over MCP, but `serve` fails fast on non-Windows (`cli.py`, `require_windows`) | Usable for the owner's Windows-local runs only, never in Linux CI; the committed test fake is built from documented replies (§4.9, Q4) |
| S-12 inventory and the 0002 gaps (H-G1 to H-G12, S12-G8, H-G5, H-G7) | H-G1 to H-G3 and OQ-G8 name missing typed tools; H-G5, H-G11, H-G12 and S12-G8 name missing typed reads | Each gap row in §11 says which `etabs-mcp` tool closes it after the live recording, and which rule carries over unchanged (H-G7) |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Synthetic etabs fake" is the test-only `etabs-mcp` fake of §4.9
(lead decision D-5 pattern), run as a real process over stdio. "Fake-host workflow test" is a test block run by the
real engine with the real `ToolPort` and `HostPort` of this spec against the synthetic fake.

### 3.1 Server configuration and build check

- AC1. Given a `harness.toml` with `[servers.etabs_mcp]` (`adapter = "etabs-mcp"`, absolute entry-point `command`,
  `args` with `--toolsets`, `--host-mode`, `--host-instance`, timeout and workspace flags, required `client_grace_s`,
  `max_restarts_per_run`, `shutdown_grace_s`, `build = { server_commit, uv_lock_sha256, version }` **[changed: B-691]**, own `host_key`)
  and `[host_programs.etabs]`, when loaded, then `ServersConfig` holds them; a missing timeout, a `plans` toolset, or
  a missing build field gives `ConfigError` naming the key. Tests:
  `tests/unit/servers/test_config.py::test_etabs_mcp_server_section`, `::test_etabs_mcp_forbidden_options`.
- AC2. Given the pinned build, when the build check runs, then the server `--version`, the repository commit, the
  lock-file hash and the tool-list fingerprint (over the allowlisted `etabs_*` entries, computed from the enabled
  toolsets) all match and `ServerCheck.ok` is true; any mismatch, or an allowlisted tool missing from the live
  `tools/list`, gives `ok` false with the reason, and the engine stops before any write. Tests:
  `tests/unit/servers/test_buildcheck.py::test_etabs_mcp_fingerprint_definition`, `::test_etabs_mcp_each_mismatch`,
  `tests/workflow/servers/test_session.py::test_etabs_mcp_build_mismatch_stops_run`.
- AC3. Given one server section with two roles, when loaded, then `ConfigError`: `etabs-mcp` binds one instance per
  process (its instance lock refuses a second process with `HOST_LOCKED`), so only the `single` topology is served.
  Test: `tests/unit/servers/test_config.py::test_etabs_mcp_single_topology`.

### 3.2 Host lifecycle and ownership

- AC4. Given `[servers.etabs_mcp]` with `--host-mode launch`, when the session starts, then one hidden ETABS instance
  is launched by the server (bounded by `--launch-timeout`), the adapter records its pid and start time from the
  server's instance record for this server process (confirmed by the process inspector; zero or several candidates
  give `CONFLICT`), locks it before any other call, and journaled `host_started` names it. Given `--host-mode attach`
  with `--host-instance <pid>`, the adapter locks that running instance and never closes it. Tests:
  `tests/workflow/adapters/test_etabs_session.py::test_launch_records_instance`,
  `::test_attach_never_closed`.
- AC5. Given instances this run launched and an instance it attached to, when `close_started` runs, then a launched
  instance whose pid and start time still match is closed by stopping its server (whose close exits the host it
  launched); an attached instance is never closed. A launch with `visible: true` starts its server with
  `--keep-host-on-exit` and is reported left running, never terminated. Tests:
  `tests/workflow/servers/test_guard.py::test_etabs_close_only_started` (parametrized),
  `tests/workflow/adapters/test_etabs_session.py::test_visible_launch_kept`.
- AC6. Given a server `timeout`, backstop, crash or restart, when the next call runs, then the session epoch increases
  and the restarted server attaches to the recorded instance by pid (it never launches a second instance); the wedge
  and reconciliation rules are those of 0002 §4.5.6. Test:
  `tests/workflow/servers/test_session.py::test_etabs_crash_restart_attaches`.

### 3.3 Tool allowlist

- AC7. Given the allowlist, when loaded, then every entry has a kind, timeout class, effect, action, units handling
  and canonical argument model; no entry carries a `target` parameter; the `plans` toolset is refused at load; an
  `etabs_*` tool outside the allowlist gives `INVALID_ARGUMENT` and nothing is sent. Tests:
  `tests/unit/adapters/test_allowlist.py::test_etabs_entries_complete`,
  `tests/unit/adapters/test_toolport.py::test_etabs_not_allowlisted`.

### 3.4 HostPort and model status

- AC8. Given a `.EDB` model, when `working_copy` runs, then `etabs_open_model` opens the file on the bound instance
  (no `target`, backslash-absolute path), the copy's hash equals the original's, expected units are recorded, and the
  identity is `derived_from` the original (from the server's `save_as` lineage, read from the status). Given
  `etabs_save_model`, then `confirm` is set, an externally changed file gives `CONFLICT`, and the reply's
  results-survival flag is journaled. Tests:
  `tests/workflow/adapters/test_etabs_session_ops.py::test_working_copy_edb`,
  `::test_save_conflict_and_results_flag`.
- AC9. Given `etabs_get_model_status`, when read, then the harness status carries `model_id`, `model_revision`,
  `dirty`, `locked`, `analysis_current` and `units_verified` from the reply; the revision is the server's counter
  (no harness identity store for ETABS); staleness and provenance use the two values. Test:
  `tests/workflow/adapters/test_etabs_state.py::test_status_identity_and_revision`.
- AC10. Given `etabs_check_model`, when run, then each issue code of §4.4 maps to the harness issue kinds of 0002
  §4.5.8 with no tolerance applied, and the summary `{errors, warnings, infos, clean}` validates. Test:
  `tests/workflow/adapters/test_etabs_checks.py::test_check_model_issues`.

### 3.5 Model state

- AC11. Given an ETABS model in the synthetic fake, when the model-state reader runs, then it produces
  `model.stories/1`, `model.grid_system/1`, `model.frame_placements/1` (with `kind`, end joints and `rotation_deg`
  from `etabs_get_frame_details`), `model.area_placements/1`, `model.sections/1` (frame shapes with `dims_mm`, area
  `thickness_mm` and material), `model.materials/1` (typed per material kind: `e_MPa`, `poisson`,
  `unit_weight_kN_m3`, `fy_MPa`/`fu_MPa` or `fc_MPa`), `model.load_set/1` and `model.joint_restraints/1`, all
  validating, with a fingerprint equal for the same state read twice and different after each edit kind of §4.6.
  Tests: `tests/workflow/adapters/test_etabs_state.py::test_kinds_and_fingerprint`,
  `tests/property/test_fingerprint.py::test_etabs_order_independent_and_edit_sensitive`.
- AC12. Given a reply that misses a row the mapping requires, or a value the host never returned (the server omits
  it, R-1), then the first is `HOST_ERROR` (`UNEXPECTED_REPLY`) and the second is left out with an `info` issue, as
  the unmapped grid types of 0002 §4.6.4 are. Test:
  `tests/workflow/adapters/test_etabs_state.py::test_missing_and_omitted_fields`.

### 3.6 Edits and reconciliation

- AC13. Given each edit kind of §4.6, when applied, then the canonical arguments map to the tabled `etabs_*` tool with
  `dry_run` first and the same `op_id` the journal holds (the pass-through of §4.6); a direction or shape the server
  answers with `NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed. Tests:
  `tests/workflow/adapters/test_etabs_edits.py::test_edit_kinds`, `::test_unsupported_not_retried`.
- AC14. Given a write cut off by a timeout, when reconciled, then the adapter calls `etabs_reconcile_operation` with
  the journaled `op_id` and stores its report (`applied`, `partial` with the missing items, or `not_applied`, with
  the evidence) as the reconciliation evidence; a harness read-back of the written items still runs at the next
  `check_model` (0002 §4.5.8). Given an analysis or design in flight, then the answer is `unknown` whatever the host
  answers (0002 H-G7 carries over), until the live check of §12 proves the server's answer distinguishes an abandoned
  call. Tests: `tests/workflow/adapters/test_etabs_reconcile.py::test_outcomes_per_tool`,
  `::test_long_tools_unknown_without_proof_of_end`.

### 3.7 Analysis and results

- AC15. Given analysis, then the call goes to `etabs_run_analysis` (`confirm_save: true`, synchronous `wait: true`,
  0002 C1 carried over) after the engine's save; the reply's `saved_to` is journaled and the model reads `locked`.
  Test: `tests/workflow/adapters/test_etabs_analysis.py::test_save_first_and_locked`.
- AC16. Given each results read of §4.7, when the analysis is current, then the reply becomes the tabled neutral kind
  with canonical units; without a current analysis the server's `PRECONDITION_FAILED` (`analysis_current`) is passed
  through; host design results stay raw output with `source: host`, never a verdict. Tests:
  `tests/workflow/adapters/test_etabs_results.py::test_result_kinds`,
  `::test_stale_analysis_refused`, `::test_design_results_raw`.

### 3.8 Record mode, fakes and doctor

- AC17. Given record mode, when a session runs, then every `tools/list` and `tools/call` request and reply is written
  and sanitized exactly as in 0002 §4.8.1 (placeholders, dropped project information, manifest); the recorded-reply
  fake serves the adapter's contract tests on them, and the synthetic fake gives the same reply shape for every
  recorded operation. Tests: `tests/unit/servers/test_record.py::test_etabs_sanitized_and_manifest`,
  `tests/contract/test_etabs_recordings.py::test_adapter_on_recordings`,
  `::test_synthetic_matches_recordings`.
- AC18. Given the synthetic etabs fake, then its tool list equals the documented schemas for every allowlisted tool
  (so its fingerprint equals the pinned one); it imports no `etabs-mcp` code and runs on Linux and Windows. Tests:
  `tests/contract/test_etabs_allowlist.py::test_fake_schemas_match_documented`,
  `tests/unit/test_package_contents.py::test_etabs_fake_not_shipped`.
- AC19. Given `eng-harness doctor`, then it reports the entry-point path and `--version` against the pin, the live
  tool-list fingerprint, the ETABS install probe, the integrity level and the workspace class; a hung analysis still
  warns for the `single` topology. Tests: `tests/unit/test_doctor.py::test_etabs_mcp_checks_and_output`,
  `tests/windows/test_doctor_windows.py::test_etabs_mcp_integrity_level`.

### 3.9 Transition

- AC20. Given a `harness.toml` that holds both `[servers.csi]` (SAFE, SAP2000) and `[servers.etabs_mcp]`, when a run
  addresses a `.EDB` model, then it goes to the `etabs-mcp` server; the CSI adapter keeps serving SAFE and SAP2000
  unchanged. Test: `tests/workflow/adapters/test_etabs_transition.py::test_edb_routes_to_etabs_mcp`.
- AC21. Given the owner's live check of §12 passed and recorded, when the retirement task runs, then the ETABS entries
  leave the CSI allowlist data (the ETABS fingerprint is re-pinned without them) and the 0002 suite still passes for
  SAFE and SAP2000. Test: `tests/contract/test_csi_allowlist.py::test_etabs_entries_retired`.

### 3.10 Composed reads and the edit cycle **[added: B-727]**

- AC22. Given an ETABS model in the synthetic fake, when `etabs_read_model_state` runs through `ctx.tool`, then it
  stores each of the eight neutral kinds of §4.5 (`model.stories/1`, `model.grid_system/1`,
  `model.frame_placements/1`, `model.area_placements/1`, `model.sections/1` with frame `dims_mm`, area
  `thickness_mm` and material, `model.materials/1` typed per material kind, `model.load_set/1`,
  `model.joint_restraints/1`) and the model status (`harness.csi_model_status/1`, A1), each as its own result, with
  the references in the summary; every list is read to the end at the server maximum, so no truncation rule applies
  (Q2). Test: `tests/workflow/adapters/test_etabs_read_state.py::test_model_state_parts_and_kinds`.
- AC23. Given the synthetic fake, when `etabs_read_analysis_messages` runs through `ctx.tool`, then the host's
  analysis-messages table, read read-only through `etabs_read_table`, is stored as
  `harness.etabs_analysis_messages/1`, rows as read. Test:
  `tests/workflow/adapters/test_etabs_read_state.py::test_analysis_messages_stored`.
- AC24. Given a list or table read the server cuts at the page cap, when a composed read runs, then it gives
  `LIMIT_EXCEEDED`; a reply without its rows gives `HOST_ERROR` (`UNEXPECTED_REPLY`); a value the host never
  returned stays omitted with an `info` issue (§4.5, R-1). Test:
  `tests/workflow/adapters/test_etabs_read_state.py::test_truncated_and_missing_rows`.
- AC25. Given a run that addresses a `.EDB` model through the `etabs-mcp` server section, when the edit cycle
  reads, writes, analyses or summarizes, then every host tool it calls is the §4.10 name map's `etabs-mcp` entry for
  that step, and no `csi_*` name is called on that run. Tests:
  `tests/unit/edit_cycle/test_tool_names.py::test_etabs_names`,
  `tests/workflow/edit_cycle/test_etabs_cycle.py::test_read_state_through_etabs_tools`.

### 3.11 Edit-cycle edits, save and restore **[added: B-731]**

- AC26. Given a run that addresses a `.EDB` model through the `etabs-mcp` server section, when the edit cycle
  applies an accepted change set, saves (steps 7 and 10) or restores (D-2 `restore_previous`), then every per-item
  edit calls its §4.6 `etabs_*` tool with etabs-shaped arguments, the save reaches the HostPort save through the
  port-served `etabs_save_model`, and the restore reaches the HostPort restore through the port-served revision
  open; no `csi_*` name is called and no call answers `INVALID_ARGUMENT`. Tests:
  `tests/unit/edit_cycle/test_etabs_edit_args.py::test_etabs_edit_names_and_args`,
  `tests/workflow/edit_cycle/test_etabs_cycle.py::test_edits_through_etabs_tools`,
  `tests/workflow/edit_cycle/test_etabs_cycle.py::test_save_and_restore_through_port`.

### 3.12 CLI wiring through `build_ports` **[changed: B-736]**

- AC27. Given a `harness.toml` with one `[servers.<name>]` section (`adapter = "etabs-mcp"`, the §4.2 shape),
  when `build_ports` runs, then the returned tool port is the `EtabsToolPort` over the merged T5 builders and
  T6 readers with the T10 composed reads, and the host port is the `EtabsHostPort` over the merged T3 session
  operations; an `etabs_*` tool outside the allowlist still gives `INVALID_ARGUMENT` with nothing sent (AC7 holds
  through `build_ports`). Tests:
  `tests/workflow/adapters/test_etabs_build_ports.py::test_etabs_section_wires_host_and_tool_ports`,
  `::test_composed_read_served_through_build_ports`.

### 3.13 Host design results as raw CSI rows **[added: B-830]**

- AC28. Given steel and concrete design rows of the synthetic fake, when `etabs_get_design_results` runs through
  `ctx.tool`, then the stored kind is `harness.csi_design_results/1` with the rows unchanged, raw and never a
  verdict (§4.7), and `harness.host_design_verdicts` run through the CalcPort on that reference gives one host
  verdict per row. Test:
  `tests/workflow/adapters/test_etabs_results.py::test_design_results_stored_as_csi_rows`.

## 4. Design

### 4.1 Package layout

New modules beside the CSI adapter (same public surface pattern as 0002 §4.1):
`adapters/etabs_mcp/` (`_allowlist.toml`, `_tools.py`, `_errors.py`, `_edits.py`, `_replies.py`, `_state.py`,
`_reconcile.py`, `_checks.py`, `_session_ops.py`), fakes in `tests/fakes/etabs_mcp/` only. `build_ports` selects the
adapter by the server section's `adapter` value (`"etabs-mcp"`).

### 4.2 `harness.toml`: the `etabs-mcp` server section

```toml
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "<absolute path to the etabs-mcp entry point>"
args = ["serve", "--toolsets", "core,read,results,file,define,edit,loads,analysis,tables,host_design",
        "--host-mode", "launch", "--timeout-fast", "10", "--timeout-normal", "60",
        "--timeout-long", "7200", "--include-unverified"]
env = {}
client_grace_s = <required>
max_restarts_per_run = 1
shutdown_grace_s = 10
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex>", version = "<server --version>" }  # **[changed: B-691]**
host_key = "etabs"
```

Rules (mirroring 0002 §4.2 where the server allows it):

1. No timeout has a default: `client_grace_s` and `ENG_TIMEOUT_<CLASS>_S` (fast 10 s, normal 60 s, long 2 h, the
   server's own defaults in `config.py`) are required in the section; the doctor prints the server defaults beside
   them.
2. `single` topology only (AC3): one role serves all classes. The doctor warns that a hung analysis then waits as
   long as an analysis (0002 §4.9 timeouts row). A second role is a `ConfigError`.
3. The harness never enables the `plans` toolset (engine sequencing lives in the harness, ADR-0037 decision 7); a
   section that names it is a `ConfigError`. The `view` toolset is not enabled in v1 (§11 EG-2).
4. The build pin is the repository commit, the lock-file hash and the version (a Python server has no executable
   hash; ADR-0037 pre-mortem). `uv run --project <checkout>` is the owner's development route, never a
   `harness.toml` command: checkouts move, entry points do not (Q1).
5. Paths are absolute; `--host-instance` names a pid only in `attach` mode. Backslash-absolute model paths are always
   sent (V-19: a forward-slash absolute path was read as relative on ETABS 22.7.0).

### 4.3 Server lifecycle

One server process drives one ETABS instance for its lifetime (PLAN §6.3, §8.3). Startup flags replace the CSI
session tools (`migration §Tool Mapping`, PLAN §8.3): `--host-mode launch` (the server starts `ETABS.exe` with
`Popen` and attaches with `Helper.GetObjectProcess` on that pid only, bounded by `--launch-timeout`, default 120 s;
only the started process is ever terminated) or `--host-mode attach` with `--host-instance <pid>`. No adapter call
carries a `target`: the server binds its instance at startup and every tool acts on it; several instances with no
selector is `INVALID_ARGUMENT` listing them.

- **Launch identification** (0002 §4.4.2 pattern, without a launch call): after start, the adapter reads the launched
  pid from the server's instance record for this server process (`<workspace>/.eng/state/instances.json`,
  `host/session.py` `record_launched`) and confirms it with the process inspector (pid and start time). Zero or
  several candidates give `CONFLICT` and the run escalates; the instance is not adopted.
- **Launch ownership** is known from the configuration (this server was started with `--host-mode launch`), not from
  a session counter: the server re-binds its own instance on restart, and a restart after a crash re-attaches by the
  recorded pid instead of launching again (AC6). The harness journal (`host_started`) stays the authority; the
  server's record is a hint.
- **Closing** (0002 §4.4.2 semantics, the server's mechanism): stopping a launch-mode server exits the host it
  launched (`session.close` calls `ApplicationExit(False)` unless `--keep-host-on-exit`); an attached host is never
  closed. A visible launch starts its server with `--keep-host-on-exit` and is reported left running (Q3).
- **The host lock** is the harness's own 0002 §4.4.1 lock, keyed by the instance pid and start time under the
  `etabs` program name. It is acquired after launch identification (or before the first call on an attached
  instance) and re-acquired at resume for every live recorded instance. The server's per-instance lock is the second
  barrier that forces the single topology; it does not replace the harness lock.

### 4.4 Allowlist and HostPort

Tool descriptors (`_allowlist.toml`, a sibling of the CSI one) carry kind, timeout class, effect, action, units
handling and the canonical argument model, as in 0002 §4.5.1. The escape-hatch deny list is applied and empty by
construction: the catalog holds no script runner, free-named call, generic setter or generic table write (PLAN
decision D-03). `csi_db_tables_apply` has no counterpart and stays absent.

| Port method | Implementation |
|---|---|
| `preflight` | §4.2 build check (0002 §4.3.4 pattern) |
| `acquire`, `release` | §4.3 host lock (0002 §4.4.1) |
| `session_epoch` | per `host_key`, increased on timeout, backstop, crash, restart |
| `locate(model_key)` | the bound instance if alive and its `model_path` (normalized) is the model's file, else `None`; an instance the run did not launch or bind is never searched |
| `model_state(model_key, instance_id)` | §4.5; `loaded: false` when the instance is not running or holds another file |
| `check_model`, `save` | `etabs_check_model` (§4.4 issue mapping); `etabs_save_model` (`confirm: true`, `CONFLICT` on an externally changed file, results-survival flag journaled) |
| `read_units` | `etabs_get_model_status` `units` and `units_verified` (the server's own unit guard restores and verifies, PLAN §9.1) |
| `open_original(model_key)` | the file of `model_key` (else `NOT_FOUND`); `etabs_open_model` with no `target` on the run's own instance (launching and locking one when the run has none); binds the key, records expected units |
| `working_copy(model_key, folder)` | copy with hash equality before and after, `etabs_open_model` on the copy, identity `derived_from` the original from the server's lineage; returns `<model_key>@copy` |
| `restore(model_key, saved)` | hash check as in 0002 §4.5.9, then `etabs_open_model` of the saved file on the bound instance; on refusal or a dead instance, relaunch and attach anew (the old instance is left to `close_started`) |
| `model_files` | the model file only (`.EDB`); text imports (`.e2k`, `.$et`) stay untitled until `save_as` writes the `.EDB` |
| `started_instances`, `close_started` | §4.3 |
| `describe`, `call`, `preview`, `read_back`, `supports_reconcile`, `reconcile` | §4.3 allowlist; preview from the canonical arguments and the server's change set (0002 §4.5.9 pattern); `supports_reconcile` true for every write; `reconcile` is §4.6 |

`check_model` issue mapping (server code to harness issue, no tolerance): `FRAME_WITHOUT_SECTION` /
`AREA_WITHOUT_SECTION`, `JOINT_UNCONNECTED` (warning), `JOINT_DUPLICATE`, `FRAME_DUPLICATE`, `FRAME_ZERO_LENGTH`,
`FRAME_END_NEAR_MISS` (warning), `STRUCTURE_WITHOUT_RESTRAINTS`, `COMBINATION_MISSING_REFERENCE`, `MASS_SOURCE_MISSING`
(warning), `AREA_OUTSIDE_STORY` (warning), `ANALYSIS_WARNING` / `ANALYSIS_INSTABILITY`, `UNIT_STATE_UNKNOWN`,
`MODEL_PATH_NOT_ASCII` (warning).

### 4.5 Model-state reader and fingerprint

`model_state` reads through the single role with the paging of the tools (`offset`/`limit`, default 200, maximum
5000; the reader pages to the end, so no 2000-row `truncated` rule applies). Values arrive unit-suffixed and are
converted to canonical units by `eng_contract.units`, never by hand. The fingerprint is the 0002 §4.6.4 rule (SHA-256
over the canonical JSON of the host sections as read, lists ordered, plus `object_counts`, no save time).

| Kind | Source (all paged; unit-suffixed fields from `tools/read.py` and `migration §Reply Field Compatibility`) |
|---|---|
| `model.stories/1` | `etabs_list_stories` (`name`, `elevation_mm`, `height_mm`, `splice_height_mm`, master/similar flags) |
| `model.grid_system/1` | `etabs_list_grids` (Cartesian systems: `origin_x_mm`, `origin_y_mm`, `rotation_deg`, lines with `ordinate_mm`); other grid types are skipped and listed as `info` issues |
| `model.frame_placements/1` | `etabs_list_frames` (`point1`, `point2`, `section`, `label`, `story`, `design_orientation`) joined by name with `etabs_get_frame_details` (`point1`/`point2` joint dicts with `x_mm`, `y_mm`, `z_mm`; `length_mm`; `angle_deg`; local axes; end offsets; releases; `design_orientation`); `kind` is `column`, `beam` or `brace` from the design orientation, else `other` (the spellings are recorded by the local check of §12 and held in the mapping, never guessed) |
| `model.sections/1` | `etabs_list_frame_sections` (name, type, material, `dims_mm`) joined with the details reply; `etabs_list_area_sections` (name, type, material, `thickness_mm`); rectangular with `b_mm`/`h_mm` and circular with `D_mm` map as in 0002 §4.6.4, else `other` with the host shape name |
| `model.materials/1` | `etabs_list_materials`, typed per material kind (`e_MPa`, `poisson`, `unit_weight_kN_m3` with `fy_MPa`/`fu_MPa` for steel and rebar, `fc_MPa` for concrete); a value the host never returned is omitted by the server (R-1) and left out here with an `info` issue |
| `model.area_placements/1` | `etabs_list_areas` plus `etabs_get_area_details` (`thickness_mm`, `angle_deg`, diaphragm, pier and spandrel labels) |
| `model.load_set/1` | `etabs_list_load_patterns` (full pattern-type enum), `etabs_list_load_cases`, `etabs_list_load_combinations` (`items` with `kind`, `name`, `factor`); assigned loads from `etabs_get_assigned_loads` (forces in `_kN`/`_kNm`, area loads in `_kPa`) |
| `model.joint_restraints/1` | `etabs_list_joints` (coordinates `x_mm`, `y_mm`, `z_mm` with restraints) |
| status (`harness.csi_model_status/1`) | `etabs_get_model_status`: `model_id`, `model_revision`, `dirty`, `locked`, `analysis_current`, `units_verified`, `units`, `object_counts`, program version, file base name only |

This closes H-G11 (end joints, rotation, design orientation through `etabs_get_frame_details`), H-G12 (typed
material fields through `etabs_list_materials`) and S12-G8 (frame `dims_mm`, area `thickness_mm` and material) once
the live recording of §12 confirms the reply spellings; until then the mapping holds the 0002 reader's values (a
spec change, not a silent substitution). The joint-name equality that 0002 §4.6.4 asks for (end points against
reaction rows) is re-checked on the new replies in the same local check.

### 4.6 Edits and reconciliation

| Edit kind (0002 §4.6.2) | Tool and argument mapping |
|---|---|
| Assign a section to frames | `etabs_assign_frame_sections` (section checked against the state first) |
| Assign an area section | `etabs_assign_area_sections` |
| Define a frame, area or wall section; define a material | `etabs_define_frame_sections` (rectangular, circular; other shapes answer `NOT_SUPPORTED_BY_VERSION`, V-04), `etabs_define_area_sections` (slab, wall; deck, ribbed and waffle geometry answer `NOT_SUPPORTED_BY_VERSION`, V-04/V-16), `etabs_define_materials` (creation, unit weight, isotropic stiffness, concrete/steel/rebar design properties, `migration §M4`) |
| Frame section reinforcement | `etabs_define_frame_section_reinforcement` (table-edit service with the §11.3 field-merge rule) |
| Uniform or point load on frames | `etabs_assign_frame_loads` (`kind` distributed or point, `relative` or `dist_mm`, explicit `LoadDirectionEnum`) |
| Uniform load on areas | `etabs_assign_area_loads` (default `gravity`, API code 10; ribbed-slab loads distribute to local axis 1, documented) |
| Joint loads | `etabs_assign_joint_loads` (forces `_kN`, moments `_kNm`) |
| Add or change a load pattern | `etabs_define_load_patterns` (create and update with the full pattern-type enum; full-row writes, OQ-G8) |
| Add or replace a load combination | `etabs_define_load_combinations` (full combination-type enum); replace is not atomic (§4.6 reconciliation) |
| Delete a definition or a load | `etabs_delete_definitions`, `etabs_delete_loads` (`confirm: true`, action `delete`) |
| Change restraints | `etabs_assign_restraints` (preset or six booleans) |
| Local axes, end offsets, releases, insertion points, modifiers, diaphragms, groups, pier and spandrel labels | the matching `etabs_assign_*` tools, one call per batch (batches to the tool limit, default 500) |
| Move objects | `etabs_move_objects` (`dx_mm`, `dy_mm`, `dz_mm`); an area move deletes and re-adds, then re-assigns springs and removes auto-added base restraints (declared by the tool, PLAN §16.2) |
| Delete objects | `etabs_delete_objects` (`confirm: true`, action `delete`) |
| Auto seismic and wind | `etabs_define_auto_seismic`, `etabs_define_auto_wind` (full-row table writes) |
| Mass source | `etabs_define_mass_source` |

Every write runs `dry_run` first and carries the journaled `op_id` through to the server (pass-through): the
server's idempotency, deterministic naming and ledger then work on the same key the harness reconciles. A repeated
call with the same `op_id` and inputs returns the first result without applying again; the same `op_id` with
different inputs is `CONFLICT`. The read-back of every written quantity runs at the next `check_model` within the
frozen-basis tolerance (0002 AC44, carried over).

Reconciliation calls `etabs_reconcile_operation(op_id)` and stores its report as the evidence; the harness's own
read-back stays the verifier. Analysis and design keep the v1 `unknown` rule (0002 H-G7, AC14) until the live check
proves the server's answer distinguishes an abandoned call (Q7).

### 4.7 Analysis and results reads

- `etabs_run_analysis` (`confirm_save: true`, synchronous `wait: true`, 0002 C1 carried over) after the engine's
  save; the reply's `saved_to` is journaled and the model reads `locked`. `etabs_set_run_cases` selects the run
  flags; `etabs_get_analysis_status` is polled only after a timeout. Unlocking deletes results:
  `etabs_delete_analysis_results` (`confirm: true`) replaces `csi_unlock_model`; the approval preview names the
  deletion (ADR-0031 decision 4 pattern).
- Results (each requires `analysis_current`, enforced by the server): `etabs_get_joint_reactions` to
  `forces.joint_reactions/1`, `etabs_get_frame_forces` (stations in `station_mm`) to `forces.member_end/1`,
  `etabs_get_story_drifts` (`drift_ratio`, `x_mm`, `y_mm`, `z_mm`) to `forces.story_drifts/1`,
  `etabs_get_base_reactions`, `etabs_get_joint_displacements`, `etabs_get_modal_results` (`period_s`, mass ratios),
  `etabs_get_frame_joint_forces`, `etabs_get_area_forces`, `etabs_get_link_forces`, pier, spandrel and story forces.
- Host design (`etabs_run_design` on a locked or unlocked model with current results; `etabs_get_design_results`,
  shear-wall and slab results; `etabs_list_design_combinations` with the V-18 caveat: concrete
  `GetComboStrength` returns -99 on ETABS 22, so the combination list is `unknown` until the live check settles it):
  `etabs_get_design_results` is stored as `harness.csi_design_results/1`, the host's rows as read, raw, never a
  verdict, as spec 0018 does for sap2000-mcp, so the edit cycle's step 14 `harness.host_design_verdicts` reads it on
  an etabs-mcp run **[changed: B-830]**; shear-wall and slab results stay raw output with `source: host`, never a
  verdict (06 §9 pattern).
- Tables (`etabs_list_tables`, `etabs_get_table_fields`, `etabs_read_table`): read-only, paged, with row filtering;
  the server restores the display cases and combinations afterwards (PLAN §11.2 note 441). Table reads never feed
  writes; they are the fallback where no typed read exists, with explicit field maps.

### 4.8 Error mapping (`errors.py`, PLAN §10.2)

Every `etabs-mcp` code passes through to the same contract code with the same retryable flag, except the rows below.
There are no `REF_*` codes on the wire (D-01): reference errors stay harness-side, raised by the adapter before any
call, exactly as for the Sasaah replies.

| Server code | Contract code | Rule |
|---|---|---|
| `model_locked` (as `PRECONDITION_FAILED` with `model_unlocked`) | `PRECONDITION_FAILED` (`model_unlocked`) after ADR-0031; interim `HOST_LOCKED` | never retried; certain not-applied; unlock only under approval |
| `host_owned` | `PRECONDITION_FAILED` (`server_owned_instance`) after ADR-0031; interim `CONFLICT` (ADR-0031 decision 5 pattern) | an open, create or close on an attached host |
| `model_path_ascii` | `PRECONDITION_FAILED` (`model_path_ascii`) | needs the `eng-contract` minor of plan task T1; until it lands, mapped to `HOST_ERROR` with `host_code` `model_path_ascii`, never retried, the ASCII hint in the message **[changed: B-688]** (`eng-contract` refuses `PRECONDITION_FAILED` without a `precondition` value; found by the B-685 writer) |
| `host_visible` | `PRECONDITION_FAILED` (`host_visible`) | same minor as above, and the same interim `HOST_ERROR` with `host_code` `host_visible` **[changed: B-688]**; a hidden instance at a view or capture-scale step |
| `NOT_SUPPORTED_BY_VERSION` | `NOT_SUPPORTED_BY_VERSION` | never retried, never re-expressed (AC13); an unverified shape or an older ETABS under `--include-unverified` |
| `TIMEOUT_UNKNOWN_OUTCOME` | `TIMEOUT_UNKNOWN_OUTCOME` with the `op_id` | reconcile with `etabs_reconcile_operation` before anything else (§4.6) |
| unexpected shape or missing rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | raised by the adapter itself (0002 §4.5.5 harness host codes); the reply is stored only as failure evidence |

### 4.9 Record mode, recorded-reply fakes and synthetic fakes

0002 §4.8 applies unchanged (the recording proxy wraps the harness transport, which is server-neutral): recordings
live under `acceptance/recordings/etabs-mcp-<commit>/`, sanitized by the same rules (placeholders, dropped project
information, manifest with the tool-list fingerprint). Contract tests run every recorded reply through the adapter and
compare the recorded `tools/list` fingerprint with the allowlist's; when a recording exists for a pin, the
allowlist's `fingerprint_source` becomes `recording`.

`tests/fakes/etabs_mcp/`: an MCP server built with the SDK's server API, started as a real process over stdio by the
harness launcher. Its tool list is generated from the documented schemas (`docs/tools.md` at the pinned commit; a
contract test keeps it equal). It holds an in-memory model (stories, grids, joints, frames, areas, sections typed as
the fake host's, materials with the typed fields, patterns, cases, combinations, loads, restraints, units, `locked`,
`model_id`, `model_revision`, file path), answers in the `etabs-mcp` envelope shape (`ok`, `kind`, `summary`,
`data`, `complete`, `warnings`, `provenance.host` with pid, path, `model_id`, `model_revision`), and implements the
behaviors the adapter relies on: single-instance binding with no `target`, `model_locked` after analysis,
`host_owned` on open/create/close in attach mode, `NOT_SUPPORTED_BY_VERSION` for the V-04 shapes, paging at the
documented limits, omission of never-returned values (R-1). Faults by control file: `timeout_before_apply`,
`timeout_after_apply`, `crash_during_call`, `units_left_changed`. It imports no `etabs-mcp` code (the owner's rule
O-2) and runs on Linux and Windows, so CI needs no ETABS and no new dependency (Q4). A recording replaces a
synthetic fixture per operation; the fake-fidelity test compares the two and a mismatch is fixed in the fake first.
`ENG_HOST_ADAPTER=fake` against the real server is the owner's Windows-local route only (`serve` fails fast on other
systems); it is a local check (§12), never a CI layer.

### 4.10 Adapter-local composed reads **[changed: B-727]**

Block code may not import adapters (spec 0001 §4.1.2), so workflows reach the model state through adapter-local
composed tools served by the tool port, in parity with spec 0007 §4.10. `EtabsToolPort` serves two such tools, defined
beside the port (the CSI `_local` pattern in `adapters/csi/_tools.py`), not in the allowlist file, since no new
server tool is called:

- `etabs_read_model_state` (effect `read`): runs the §4.5 reader and stores each part as its own result; the last
  part answers and its summary holds the references of the others by key (the CSI `_read_state_tool` pattern):

| Part (summary key) | Stored kind |
|---|---|
| `stories` | `model.stories/1` |
| `grids` | `model.grid_system/1` |
| `frames` | `model.frame_placements/1` |
| `areas` | `model.area_placements/1` |
| `sections` | `model.sections/1` |
| `materials` | `model.materials/1` |
| `loads` | `model.load_set/1` |
| `restraints` | `model.joint_restraints/1` |
| `status` | `harness.csi_model_status/1` (A1) |

Unlike the CSI read, every neutral kind the T4 reader produces is stored, including `model.sections/1` and the
typed `model.materials/1`, which ETABS can read (the CSI S12-G8 gap does not apply); `model.load_set/1` serves case
discovery directly, so no name-lists kind is stored. The read takes the model key only (no `target`: the server
binds its instance at startup) and pages every list to the end at the server maximum (Q2).

- `etabs_read_analysis_messages` (effect `read`): reads the host's analysis-messages table read-only through
  `etabs_read_table` and stores the rows as read under `harness.etabs_analysis_messages/1` (a new
  adapter-namespaced kind with the rows-as-read shape of the CSI kind, registered in `_kinds.py` by plan task T10).
  The exact table name is pinned by the §12 live check.

Errors (`ContractError`): `LIMIT_EXCEEDED` for a list or table read cut at the page cap; `HOST_ERROR`
(`UNEXPECTED_REPLY`) for a reply without its rows; the reader's own errors (§4.5, AC12). Each descriptor carries kind
`read`, timeout class `call`, effect `read`, action `plain`, the model-key argument model, units `none` and `confirm:
never`; no entry carries a `target`.

How the edit cycle reaches ETABS through these tools is open question Q9. The CSI ETABS retirement (T9, AC21)
waits for the cycle tasks T11 and T12 (§4.11).

### 4.11 Edit-cycle edits, save and restore on `etabs-mcp` **[changed: B-731]**

Plan task T11 (Q9, AC25) gives the cycle an adapter-keyed tool-name map, but two gaps stay open on an ETABS run.
First, the map's `save_model` (`etabs_save_model`) and `open_revision` (`etabs_open_model`) entries resolve as names,
yet `EtabsToolPort` does not serve them: session operations live on `HostPort` (T3, `_session_ops.py`), and the port
answers `INVALID_ARGUMENT` for a tool outside its served set. The cycle cannot take a HostPort path instead: block
code reaches hosts only through `ctx.tool` (the cycle uses `ctx.tool` for every host call and `ctx` exposes no host
to blocks, spec 0001 §4.1.2), so no HostPort path exists in the cycle to reuse. Second, the per-item edit dispatch
(`_TOOLS` in `_cycle.py`) stays CSI-only: each change-set item kind names a `csi_*` tool with CSI-shaped arguments
(`_item_args`: the model key, one target field and the item fields as they are), while the T5 edit tools take
etabs-shaped canonical arguments (placements lists, full-row enums and unit-suffixed fields in `_edits.py`, with no
`target`: the server binds its instance at startup, §4.6).

The route mirrors what the CSI side already does. Save and restore stay on the T11 mapped names and keep going
through `ctx.tool`: `EtabsToolPort` serves the two session operations beside the port (the CSI `SESSION_TOOLS` and
adapter-local `csi_open_revision` pattern in `adapters/csi/_tools.py`), with the port-served `etabs_save_model`
delegating to the HostPort save (`confirm: true`, `CONFLICT` on an externally changed file, the results-survival
flag journaled, §4.4) and the port-served revision open delegating to the HostPort restore of the step 7 snapshot.
Edits extend the T11 adapter-keyed dispatch from names to arguments: each change-set item kind selects, by the run's
server section adapter, the §4.6 `etabs_*` tool with etabs-shaped canonical arguments built in the cycle from the
same resolved references (plain data matching the T5 canonical models; block code imports no adapter, spec 0001
§4.1.2), while the CSI column is unchanged. A direction or shape the server answers with
`NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed (AC13 carries over).

Why this route and not the alternatives: a bare name entry in the map cannot carry the edits, because the call must
name a served tool with that tool's own argument model, so the etabs column needs both the T5 name and the T5 shape.
Calling HostPort from the cycle is not available: `ctx` exposes no host to block code, and adding one would break
the ports boundary the CSI path keeps.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `thickness_mm` (slab, wall) | float | mm | > 0 | yes, engineering quantity | design basis or change set |
| `w_kN_m` (frame distributed load), `q_kPa` (area load) | float | kN/m, kPa | finite | yes, engineering quantity | change set (`model.load_set/1`) |
| `dist_mm`, offsets, coordinates | float | mm | finite | yes, engineering quantity | change set, placements |
| `angle_deg` (local axes) | float | deg | -360 to 360 | yes, engineering quantity | change set |
| `call_timeout_s`, `client_grace_s`, `ENG_TIMEOUT_<CLASS>_S` | int/float | s | ≥ 1 / > 0 | no | `harness.toml`, required |
| `checks.readback_relative_tolerance_ratio` | float | 1 | > 0 | basis field | design basis (0002 G-2) |
| Outputs | envelopes of the kinds in §4.5 and §4.7 | canonical | — | — | adapter |

## 6. Errors

Everything of 0002 §6 applies. Additions:

| Condition | Code | Fields |
|---|---|---|
| Tool not on the allowlist; `plans` toolset named | `INVALID_ARGUMENT` | `field: tool` / `toolset` |
| Second role for an `etabs-mcp` section | `ConfigError` | `roles` |
| Open, create or close on an attached host | `PRECONDITION_FAILED` (`host_owned`; interim `CONFLICT`) | tool |
| Non-ASCII model path at analysis | `PRECONDITION_FAILED` (`model_path_ascii`) | `path` (base name only) |
| Hidden instance at a view-scale step | `PRECONDITION_FAILED` (`host_visible`) | — |
| Unsupported shape, older ETABS, unverified tool | `NOT_SUPPORTED_BY_VERSION` | `host_method` |
| Gap EG-1 to EG-4 | `NotImplementedGap` (`NOT_IMPLEMENTED`) | gap id |
| Reply without its rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | `host_method` |
| A list or table read cut at the page cap (the §4.10 composed reads) | `LIMIT_EXCEEDED` | tool |
| Pinned build changed | `ServerCheck.ok` false → engine `SERVER_CHECK_FAILED` | `reason` |

## 7. Non-goals

- Any MCP server for a host program (ADR-0024; the fakes under `tests/` are test doubles only); any change to the
  `etabs-mcp` repository (read-only from here).
- The `plans` toolset (sequencing lives in the harness engine), the `view` toolset and screenshots (EG-2), the
  in-process plugin path (the COM path is the v1 path; the adapter records which adapter the server reports in
  provenance).
- Copying `etabs-mcp` code, schemas or the fake into the harness (the owner's rule O-2).
- The SAFE and SAP2000 move: specs 0017 and 0018 under ADR-0037; until then the CSI adapter stays as specified.
- Scripts, generic invoke, table writes or any escape hatch, in any form and as a workaround for any gap.
- Engineering checks beyond read-back equality within a basis tolerance.

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| The server's reply spellings differ from the documented ones (design orientations, section type names, `dims` keys) | R1 | No spelling is guessed; the live recording (§12) pins them, and anything else is `UNEXPECTED_REPLY` (AC12) |
| A write repeated or lost after a timeout | R1 | `op_id` pass-through with the server ledger, its reconcile report as evidence, harness read-back (AC14) |
| Units left changed after a timeout produce wrong values | R1 | Server-side unit guard with restore-and-verify; harness reads units after every timeout or reconnect (0002 AC22 pattern) |
| A launched host killed with the engine, or an orphaned instance | R1 | Job-object server processes; close only identified launched instances; visible ones reported, never terminated (AC5) |
| A silent behavior change behind an unchanged fingerprint | R1 | Commit and lock-hash pins beside the fingerprint (AC2; ADR-0037 pre-mortem) |
| Fake host drifting from the real host | R3 | Fake-fidelity test against recordings; no claim from the fake alone (AC17) |
| Linux-only CI cannot run the real server (`require_windows`) | R3 | The committed fake runs everywhere; `ENG_HOST_ADAPTER=fake` is a Windows-local check only (AC18, §4.9) |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1, AC3, AC7, AC18 (packaging), AC19 (non-live rows) | Unit | `tests/unit/` |
| AC2, AC7 (documented schemas), AC17, AC18 | Contract (documented schemas, recordings; markers `synthetic`, `recorded`) | `tests/contract/` |
| AC4 to AC6, AC8 to AC16, AC20 | Fake-host workflow (real engine, real fake-server process) | `tests/workflow/` |
| AC11 (fingerprint) | Property (Hypothesis, derandomized in CI) | `tests/property/` |
| AC14 (crash), AC15 | Replay (crash matrix at each write step) | `tests/replay/` |
| AC22, AC23, AC24 | Fake-host workflow (real engine, real fake-server process) | `tests/workflow/adapters/test_etabs_read_state.py` |
| AC25 | Unit (the name map) and fake-host workflow (the read path) | `tests/unit/edit_cycle/`, `tests/workflow/edit_cycle/` |
| AC26 **[added: B-731]** | Unit (the adapter-keyed edit dispatch) and fake-host workflow (edit, save and restore path) | `tests/unit/edit_cycle/`, `tests/workflow/edit_cycle/` |
| AC28 **[added: B-830]** | Fake-host workflow (design results stored as raw CSI rows, then host verdicts through the CalcPort) | `tests/workflow/adapters/test_etabs_results.py` |

No golden engineering tests: the adapter computes no engineering value (conversions are the contract's). Coverage
floors 85% line and 75% branch (process/05 §2); mutation testing on the new `_errors.py`, `_reconcile.py`,
`_read_state_tool.py` and the `_args.py`-equivalent mapping (R1).

## 10. Version impact

Part of `eng-harness` 0.1.0. A new allowlist data file and its fingerprint are versioned with the package; a new
`etabs-mcp` pin is a new header (and recordings) in a minor release. The new kind
`harness.etabs_analysis_messages/1` (§4.10) starts at version 1 with its T10 registration. The `precondition`
values `model_path_ascii` and `host_visible` need additive `eng-contract` minors with regenerated JSON Schema
snapshots (plan task T1).

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Start method: installed entry point (absolute path in `harness.toml`) or `uv run --project <checkout>` | Owner | Installed entry point; checkouts move and cannot be pinned by a hash the doctor can re-read |
| Q2 | `model_state` paging: page to the end (`limit` 5000) or keep the 0002 2000-row rule with `LIMIT_EXCEEDED` | Owner | Page to the end: the server pages deterministically and reports no truncation flag, so a cap would invent failures |
| Q3 | Visible launches: start the server with `--keep-host-on-exit` and report the instance left running | Owner | Accept (matches 0002 §4.4.2: a visible instance is never terminated) |
| Q4 | Test dependency: committed `tests/fakes/etabs_mcp/` from documented replies, or a development dependency on `etabs-mcp` with `ENG_HOST_ADAPTER=fake` | Owner | The committed fake: `serve` fails fast off Windows so Linux CI could not run it, and the owner's rule O-2 forbids shared code; no package ADR is filed |
| Q5 | `op_id` namespace: the harness journal key passed straight to the server, or a derived per-call key | Owner | Pass-through: one key for the journal, the server ledger and the reconcile call, so the evidence joins without a map |
| Q6 | New `eng-contract` precondition values `model_path_ascii` and `host_visible` (additive minors) | Owner | Accept with this spec; until they land the adapter maps them to `HOST_ERROR` with the precondition name in `host_code` (§4.8, B-688) |
| Q7 | Long-tool reconciliation stays `unknown` (0002 H-G7 carries over) despite the server's evidenced report | Owner | Keep `unknown` until the live check proves the report distinguishes an abandoned call; then amend this spec |
| Q8 | Retirement of the CSI ETABS profile: right after the live check, or a transition period with both adapters | Lead | Retire right after the acceptance record lands (AC21): two ETABS adapters invite addressing the wrong one |
| EG-1 | `etabs_list_design_combinations` on concrete: `GetComboStrength` returns -99 on ETABS 22 (V-18) | Owner | Local check first; until proven, the combination list is a gap and design combinations are engineer input |
| EG-2 | `view` toolset (windows, view state, screenshots) and the uimap self-check (V-08, V-11) | Owner | Not adopted in v1; the engineer's own window shows the model, and screenshots never enter a verdict |
| EG-3 | Shapes and properties the COM path does not serve (`I`, `Box`, `Pipe`, `Channel`, `Angle`, `Tee` frame sections; `Deck`, ribbed/waffle geometry; V-04, V-16) | Owner | Stay `NOT_SUPPORTED_BY_VERSION`; a typed tool for an unserved shape is never improvised |
| EG-4 | `model_path_ascii`: proven for another product, unproven on ETABS (V-25) | Owner | The adapter honors the server's refusal; whether models must avoid non-ASCII paths is settled by the local check |
| A1 | **[added]** `adapters/etabs_mcp/` modules; `[servers.<key>].adapter = "etabs-mcp"`; build pin `{ server_commit, uv_lock_sha256, version }` **[changed: B-691]**; `single` topology; harness kinds reused unchanged (`model.*`, `forces.*`, `harness.csi_model_status/1` carried as the status kind); no `target` parameter on any call | Owner | Accept with this spec |
| C1 | Conflict: 0002 C1 chose synchronous analysis; `etabs_run_analysis` also offers `wait: false` with polling | Owner | This spec follows 0002 (synchronous, `wait: true`); `wait: false` with status polling is a later amendment with its own proof-of-end argument |
| Q9 | **[added: B-727]** The edit cycle (`workflows/model_edit_cycle/_cycle.py`) calls `csi_*` tool names directly: `csi_read_model_state` (steps 3, 4, 9 and 13), `csi_save_model` (steps 7 and 10), `csi_open_revision` (D-2 `restore_previous`), `csi_run_analysis` (step 11), `csi_design_run` (step 12), `csi_read_analysis_messages`, `csi_results_story_drifts` and `csi_design_results` (step 13). Once plan task T9 retires the CSI ETABS entries, the cycle has no ETABS path | Owner | Writer's recommendation: a product-neutral tool-name map in the cycle, keyed by the run's server section adapter, mapping each logical step to its tool name (the `csi_*` names on the CSI column; the §4.10 composed reads and the allowlisted `etabs_*` session, analysis and result tools on the `etabs-mcp` column). The cycle keeps calling `ctx.tool` with the mapped name, so block code still imports no adapter (spec 0001 §4.1.2) and no new port method is needed; the alternative (the cycle reading the tool names from the adapter) adds a port method for what is fixed data. On the `etabs-mcp` column step 13 reads its combinations from `model.load_set/1` (no name-lists kind is stored). The CSI ETABS retirement (T9, AC21) waits for the map's task T11 and the edit/save/restore task T12 (§4.11, B-731) |
| Q10 | **[added: B-830]** `etabs_get_design_results` is stored raw as `etabs.design_results/1` (no `RESULT_READERS` entry in `adapters/etabs_mcp/_tools.py`; only frame forces, joint reactions and story drifts have neutral readers), but `harness.host_design_verdicts` (`calcs/edit_cycle/host_design_verdicts.py`) accepts only a `harness.csi_design_results/1` reference (rows with `frame`, `combo`, `ratio`), so `run_and_summarize` on an etabs-mcp run with a design kind fails at the host verdicts (edit cycle step 14). The etabs-mcp server's rows already carry `frame`, `combo` and `ratio` | Lead (owner queue) | Decided by the lead under the owner's instruction of 2026-12-15 (owner queue): store `etabs_get_design_results` as `harness.csi_design_results/1`, the host's rows as read, raw, never a verdict, as spec 0018 does for sap2000-mcp (`adapters/sap2000_mcp/_results.py` `_design_results`); planned as plan task T14 (AC28, §4.7). Shear-wall and slab results stay raw |

## 12. Needs local test

Listed in `docs/local-testing.md` by the plan (no host program runs in CI), on a copy of a real analysed model,
ETABS 22:

- L1. `--host-mode launch` on the owner's machine: the launched pid, survival after the server job closes, and
  `ApplicationExit` at server close; `--host-mode attach --host-instance <pid>` to a running instance and that it is
  never closed.
- L2. `etabs_open_model` and `etabs_save_model` on a `.EDB`: `CONFLICT` on an externally changed file, the
  results-survival flag after a save, and `etabs_save_model_as` lineage (`derived_from`).
- L3. The live `tools/list` fingerprint of the enabled entry set and `get_server_info` (version, toolsets, adapter)
  against the allowlist's; the pinned commit and lock hash.
- L4. Reply fields of `etabs_get_frame_details` on a real analysed model (end point names against the joint names of
  `etabs_get_joint_reactions` rows, shape names, `dims` keys, local-angle sign and unit, design-orientation
  spellings), recorded; the material rows behind `etabs_list_materials`; area `thickness_mm` and material.
- L5. A server `timeout` during a write and during an analysis, the units afterwards, each reconciliation outcome of
  `etabs_reconcile_operation`, `locked` after a completed analysis, and `etabs_delete_analysis_results` under approval.
- L6. Fingerprint stability and the blind spots of the read set (the 0002 S-04 pattern on the new reads).
- L7. `etabs_run_design` (steel, concrete) and the design result readers: what runs, and whether
  `etabs_list_design_combinations` works on concrete (EG-1, V-18).
- L8. Non-ASCII model path at analysis (EG-4, V-25); backslash against forward-slash paths (V-19).
- L9. `close_started` on a launched hidden instance and on a visible one (Q3); the host-instance lock across two
  engine processes.
- L10. Record mode on a copy, and the owner's review of the recordings before commit.
- L11. `eng-harness doctor` on the owner's machine, including the entry-point pin and the single-topology warning.
- L12. `ENG_HOST_ADAPTER=fake` over MCP on the owner's machine (Windows only): the fake serves the adapter's
  workflow tests end to end without ETABS.
- L13. The composed reads on a real analysed model: `etabs_read_model_state` stores the same parts as the fake run,
  and the analysis-messages table name behind `etabs_read_analysis_messages`, recorded.
