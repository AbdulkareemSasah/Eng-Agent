---
id: spec-0018-sap2000-mcp-adapter
issue: "B-682"
status: draft        # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1]
---

# Spec 0018: eng-harness, SAP2000 through `sap2000-mcp`

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec replaces the SAP2000 path of [spec 0012](0012-sap2000-adapter.md) ("0012 §n"): the harness drives SAP2000
through the owner's standalone `sap2000-mcp` server instead of `sasaah-csi-mcp`. It follows the owner's live-session
decision of 2026-12-01 that the harness reaches every host program through the owner's own standalone MCP servers,
built to be compatible with Eng-Agent (this decision covers all the MCP servers), recorded in ADR-0037 (written by
work item B-680 on another branch; this spec neither writes nor edits any ADR file). The trigger is the first live
ETABS recording: Sasaah marks a server-launched instance `launched: false` as soon as a call carries a `target`
(`../Sasaah/02_Engines/Sasaah.Csi.Engine/CsiSession.cs` `Attach`), which breaks open and exit. Tool facts come from a
read-only reading of the `sap2000-mcp` checkout (`docs/migration-eng-agent.md` ("migration §n"), the generated
`docs/tools.md` ("tools §n") at server version 0.1.0, `README.md`, `SUPPORT.md`, `src/sap2000_mcp/` and
`src/sap2000_mcp/host/binding.py`, `safety/oplog.py`, `safety/reconcile.py`, `safety/lock.py`, `kinds/envelope.py`,
`config.py`, `cli.py`). Nothing here was run against SAP2000 or against the server's live tool listing (the shell was
unavailable in this session, so `sap2000-mcp --list-tools --include-unverified` is local check L0); every live-only
fact is "needs local test" (§12). The sibling spec 0016 (`etabs-mcp` adapter, B-680) did not exist on this branch when
this was written, so the structure below stays parallel to 0012 and to the migration note, not to 0016. Details the
architecture leaves open are marked **[added]** and listed in §11.

## 1. Problem

The harness SAP2000 path of 0012 is a client of `sasaah-csi-mcp`, which the owner decision retires as a harness route:
all host programs move to the owner's standalone servers. The Sasaah route is also technically broken for server-driven
sessions: any call carrying a `target` flips a server-launched instance to `launched: false`, after which open, exit
and deletes are refused. `sap2000-mcp` is built for exactly this harness: it speaks one instance per server process
(§4.2, so the `target` class of bug has no carrier), answers in the [04](../../../../design/docs/architecture/04-tool-contract.md)
("04 §n") envelope shape with unit-suffixed quantities, requires caller `op_id` keys on writes, reconciles uncertain
writes itself, and carries `model_id` with a `model_revision` in every provenance. The adapter must therefore be
rebuilt as a native client of this server: new server configuration and build pin, a new allowlist over `sap_*` tools,
HostPort operations mapped to its file and status tools, reads mapped to its suffixed replies, reconciliation through
its `sap_reconcile_operation`, and contract tests against its documented replies until the owner runs live acceptance
(`SUPPORT.md`: no SAP2000 version is supported yet; 26 is pending acceptance, and no tool is verified, so the tool
listing and every call need `--include-unverified` until then).

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0002 servers and adapters ("0002 §n": server config §4.2, lifecycle §4.3, host lock §4.4.1, process guard §4.4.2, allowlist §4.5.1, record mode §4.8, doctor §4.9) | Product-neutral except the adapter name, the build-pin fields and the per-product profile | Reused unchanged; this spec adds one adapter, one allowlist file and the SAP2000 profile (§4) |
| 0012 SAP2000 coverage (gaps SP-1 to SP-8, declared absences, fingerprint rule) | The workflow needs (§4.2) and the gap analysis transfer; the tool rows do not (different server) | Needs and gaps reused as the delta of §4.13; tool rows replaced by §4.3 |
| Migration note `migration-eng-agent.md` | Old-to-new tool map, reply-shape changes (envelope, suffixes, provenance, write change sets, no read cache, explicit timeouts), and which SP gap each new tool closes | The normative server-side source for §4; field names below come from it and from tools §n |
| `sap2000-mcp` `docs/tools.md` (generated from the registry), `registry.py` (verb and toolset caps), `config.py` (timeout defaults, toolsets), `cli.py` (startup flags, `--list-tools --json`) | 142 tools in 13 toolsets; per-tool timeout class and MCP annotations in `_meta`; defaults `core,read,results,plans`, timeouts 10/60/7200 s | Allowlist (§4.3) chosen tool by tool; flags and toolsets in §4.1; nothing hand-copied (the file is generated) |
| `binding.py` (one bound instance per server lifetime; launched instance exits on server stop unless `--keep-host-on-exit`; attach keeps the host), `lock.py` (per-instance lock recording the server pid), `oplog.py` (input hash, deterministic names from `op_id`), `safety/reconcile.py` (applied/partial/not_applied), `host/errors.py` (HRESULT map), `kinds/envelope.py` (closed 17-code vocabulary, retry table), `host/fake.py` (`--host-mode fake`, test/dev only) | The server's own lifecycle, safety and error model | §4.2, §4.6 and §4.8 follow them; the harness keeps its own lock, journal and read-back on top |
| Contract API [eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md) ("contract §n" §4.2.3: 22 codes, `reconcile_first` with `op_id`, `RETRY_RULES`) | The 17 server codes are a subset by name; server retry defaults equal the contract rules | Error mapping is one to one by name (§4.8); no contract change |
| Column workflow [spec 0013](0013-column-workflow.md) Q9 (SAP2000 as the frame model: not in v1 while SP-3 concrete column results and SP-5 orientation are missing) | The workflow need the adapter must meet | §4.13 names which of the two this spec closes and what the owner check must confirm |
| [05](../../../../design/docs/architecture/05-mcp-server-standard.md) ("05 §n") | The server was built against it (PLAN.md §6) | Cited as the basis for trusting the toolset, envelope and safety shape before live acceptance |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Synthetic sap2000-mcp fake" is the test-only MCP server of §4.11
(a real process over stdio answering in the documented `sap.*` reply shape). "Fake-host workflow test" is a test block
run by the real engine with the real `ToolPort` and `HostPort` of this spec against that fake.

### 3.1 Server selection and allowlist

- AC1. Given a `harness.toml` with `[servers.sap2000]` (`adapter = "sap2000-mcp"`, a launch command for the Python
  server, `toolsets`, the server's `--timeout-*` flags in `args`, one `main` role serving harness classes
  `["session", "call", "long"]` with `call_timeout_s`, required `client_grace_s`,
  and a `build` pin `{ server_commit, uv_lock_sha256, version }` of §4.1) **[changed: B-691]**,
  and `[host_programs.sap2000]`, when loaded, then `ServersConfig` holds it; a missing adapter, an unknown toolset, a
  second role, or a missing timeout gives `ConfigError` naming the key; a model file name resolves `.SDB` to this
  server; a product different from the server's gives `INVALID_ARGUMENT` (`field: model`) before any call. Tests:
  `tests/unit/servers/test_config.py::test_sap2000_mcp_server_section`,
  `tests/unit/adapters/test_products.py::test_product_by_extension_sap2000_mcp`.
- AC2. Given the allowlist, when loaded for SAP2000, then exactly the tools marked `serve` in §4.3 are served, each
  with the descriptor fields of 0002 AC16; a tool of the `plans` or `view` toolsets, or any other unlisted `sap_*`
  tool, gives `INVALID_ARGUMENT` (`field: tool`); the escape-hatch deny list has nothing to add (the server has no
  script, invoke, generic-property or table-write tool). Tests:
  `tests/unit/adapters/test_allowlist.py::test_sap2000_mcp_entries_match_coverage_table`,
  `::test_unlisted_tools_refused_for_sap2000_mcp`.
- AC3. Given the generated tool reference, when the fingerprint is computed over the served tools, then it equals the
  value pinned in the allowlist header; a live `tools/list` (L0) that differs stops the run before any write. Tests:
  `tests/contract/test_sap2000_mcp_allowlist.py::test_fingerprint_from_tool_reference`,
  `tests/unit/servers/test_buildcheck.py::test_sap2000_mcp_fingerprint`,
  `tests/workflow/servers/test_session.py::test_sap2000_mcp_build_mismatch_stops_run` (the stop).
- AC4. Given this server and another server in one run and a timeout injected on one, then only its `session_epoch`
  increases; launch ownership, wedge state and pending reconciliation never mark another product. Test:
  `tests/workflow/adapters/test_sap2000_mcp_isolation.py::test_epochs_independent`.
- AC5. Given a server section with two roles, when loaded, then `ConfigError` (the server holds the open model in its
  own process, so the `single` topology of 0002 §4.2 rule 5 is required **[added]**). Test:
  `tests/unit/servers/test_config.py::test_sap2000_mcp_single_topology_required`.

### 3.2 Session and files

- AC6. Given a `.SDB` model, when `working_copy` runs, then the server starts with `--host-mode launch` (no
  `--host-instance`), a hidden SAP2000 instance is launched, the copy is opened with `sap_open_model` under an
  approval (`confirm: true`), the hash and the verified units are recorded and the identity is `derived_from` the
  original (0002 AC30); the provenance of the open reply names the pid, `model_id` and `model_revision`, which enter
  `HostPort.started_instances`. Tests:
  `tests/workflow/adapters/test_sap2000_mcp_session_ops.py::test_working_copy_sdb`.
- AC7. Given the session-operation suite of 0002 (AC15, AC30), when run against this adapter, then it passes: close
  only what was started, fallback after a timeout, restore after a timeout, identity resolution. The `target`
  invalidation class does not exist (no tool takes an instance target). Tests:
  `tests/workflow/adapters/test_sap2000_mcp_session_ops.py` (suite),
  `tests/workflow/servers/test_guard.py` (parametrized).
- AC8. Given run end, when `close_started` runs, then for each instance the run started whose pid and start time still
  match, the adapter stops its server process (the server exits the launched host itself by default); a hidden
  instance that survives is terminated through `ProcessInspector.terminate` (identity re-checked); a visible one is
  left running and listed in `run_dir/hosts/left_open.json`. Instances the run did not start are never touched.
  Test: `tests/workflow/adapters/test_sap2000_mcp_session_ops.py::test_close_started_stops_server`.

### 3.3 Model state

- AC9. Given the fake, when the model-state reader runs, then it produces `model.frame_placements/1`
  (`story: null`, `kind: other` until SP-5 closes), `model.area_placements/1`, `harness.model_points/1`,
  `model.sections/1`, `model.materials/1`, `model.load_set/1` and the status, all validating, with unit-suffixed
  server fields converted to canonical units through `eng_contract.units` (never the Sasaah units token, which this
  server does not take), and a fingerprint equal for the same state read twice and different after each edit kind of
  §4.6. Tests: `tests/workflow/adapters/test_sap2000_mcp_state.py::test_kinds_and_fingerprint`,
  `tests/property/test_fingerprint.py::test_sap2000_mcp_order_independent_and_edit_sensitive`.
- AC10. Given no story tool exists on the server, then the reader declares `stories` absent (as in 0012 AC8), one
  `info` issue names the cause, and the fingerprint is defined over the kinds the profile lists. Grid lines are
  definable (`sap_define_grid_lines`) but not listable, so grid reads stay a gap (SP-7). Tests:
  `::test_declared_absences`, `::test_unserved_tool_refused`.
- AC11. Given a paged reply with no further page (`offset` past the end) or a `LIMIT_EXCEEDED` error, then the reader
  pages or raises `LIMIT_EXCEEDED` with the received count. Test: `::test_paging_and_limit`.

### 3.4 Edits

- AC12. Given an `add frame` edit, when applied, then one batched `sap_add_frames` call carries the adapter-generated
  `op_id` (one ULID per write step, journaled and reused across retries), the host names come from the reply
  (deterministic from `op_id` per the server), and the read-back through `sap_list_frames` compares points and
  section. Test: `tests/workflow/adapters/test_sap2000_mcp_edits.py::test_add_frames_batched_with_op_id`.
- AC13. Given `dry_run: true`, when sent, then the server validates and returns the change set without touching the
  model. Test: `::test_dry_run_validates_without_mutating`.
- AC14. Given a write in flight at a timeout with outcome `TIMEOUT_UNKNOWN_OUTCOME`, when reconciled, then the
  adapter calls `sap_reconcile_operation` with the same `op_id` before anything else and answers `applied`,
  `partial` (with what is missing) or `not_applied`; no write is ever resent with a new `op_id`. Tests:
  `tests/workflow/adapters/test_sap2000_mcp_reconcile.py::test_reconcile_outcomes` (faults: timeout before and
  after apply).
- AC15. Given the same `op_id` with different inputs, when sent, then the server answers `CONFLICT` and the adapter
  maps it without retry. Test: `::test_op_id_conflict`.
- AC16. Given the remaining edit kinds of §4.6 (assign sections, restraints, loads, definitions), when applied, then
  each carries `op_id`, passes `confirm` only under an approval, and is read back through its typed list or
  `sap_get_assigned_loads` (labelled by the server reply, in present units per `sap_get_model_status`). Edit kinds
  with no typed read-back raise `NotImplementedGap` with the gap id. Tests:
  `tests/workflow/adapters/test_sap2000_mcp_edits.py::test_typed_readback_edits`,
  `::test_unreadable_edits_are_gaps`.

### 3.5 Analysis, results and design

- AC17. Given a SAP2000 analysis, then the run cases are set with `sap_set_run_cases` first (SP-6 is a served tool,
  not a gap), the call uses the `long` class of the single role after the engine's save, the status reports `locked`
  as the host says, and an edit while locked is refused as in 0002 AC29. Tests:
  `tests/workflow/adapters/test_sap2000_mcp_analysis.py::test_run_cases_then_long_analysis`.
- AC18. Given `sap_get_joint_reactions`, `sap_get_frame_forces`, `sap_get_base_reactions` and
  `sap_get_analysis_status`, then the replies become `forces.joint_reactions/1`, `forces.member_end/1`
  (`host_local/1`, rows keep `station` and `step_type`), `harness.base_reactions/1` and
  `harness.csi_analysis_status/1`, in canonical units. The server applies the requested case/combo selection and
  restores it; the adapter passes the selection and never changes the saved one otherwise. Test:
  `tests/workflow/adapters/test_sap2000_mcp_results.py::test_reply_kinds_and_units`.
- AC19. Given `sap_run_design` with a `design_kind` and `sap_get_design_results`, then the replies become
  `harness.csi_design_run/1` and `harness.csi_design_results/1` as raw host output, never a verdict; concrete
  results for frames that are not beams stay `NotImplementedGap` (SP-3) until the recorded row check of §12 passes;
  `sap_list_design_combinations` feeds the combo names. Tests:
  `tests/workflow/adapters/test_sap2000_mcp_design.py::test_steel_run_and_raw_results`,
  `::test_concrete_non_beam_gap`.
- AC20. Given `sap_get_table_fields` and `sap_read_table`, then declared table keys become typed readers; the tables
  toolset is enabled only for runs that need it; there is no write path (owner decision D-03), so table-backed edits
  without a typed tool stay gaps (SP-4 remainder). Test:
  `tests/workflow/adapters/test_sap2000_mcp_tables.py::test_typed_table_reads`.
- AC21. Given `sap_check_model`, then its diagnostics become `harness.model_check/1`: a finding list, never a
  code-compliance verdict. Test: `tests/workflow/adapters/test_sap2000_mcp_state.py::test_check_model_findings`.

### 3.6 End to end and recordings

- AC22. Given a test block that starts the server against the fake host mode? No: against the synthetic fake server
  (§4.11), opens a copy, reads the state, assigns a section, saves, runs the analysis and reads frame forces and
  reactions, then the journal holds every step, check and save and only the started instance is closed; when the
  fake is killed at each write step and resumed, it reconciles with the same `op_id` and completes without a
  repeated write. Tests: `tests/workflow/test_sap2000_mcp_cycle.py::test_cycle_steps`,
  `tests/replay/test_sap2000_mcp_resume.py::test_crash_matrix`.
- AC23. Given owner-committed recordings, the adapter's contract tests pass on them and the synthetic fake gives the
  same reply shape and error codes for every recorded operation; the fake's schemas equal the generated tool
  reference. Tests: `tests/contract/test_sap2000_mcp_recordings.py::test_adapter_on_recordings`,
  `::test_synthetic_matches_recordings`,
  `tests/contract/test_sap2000_mcp_allowlist.py::test_fake_schemas_match_reference`.

### 3.7 CLI wiring through `build_ports` **[changed: B-736]**

- AC24. Given a `harness.toml` with one `[servers.<name>]` section (`adapter = "sap2000-mcp"`, the §4.1 shape),
  when `build_ports` runs, then the returned tool port is the `SapToolPort` over the merged T5 builders with the
  T5 typed read-back and reconcile, and the host port is the run host port over the merged T3 session operations
  with the T4 state reader; a `sap_*` tool outside the served set still gives `INVALID_ARGUMENT` with nothing sent
  (AC2 holds through `build_ports`). Tests:
  `tests/workflow/adapters/test_sap2000_mcp_build_ports.py::test_sap2000_section_wires_host_and_tool_ports`,
  `::test_write_tool_served_through_build_ports`.

## 4. Design

### 4.1 Server configuration

`[servers.sap2000]` (example, placeholders in angle brackets):

```toml
[servers.sap2000]
adapter = "sap2000-mcp"
command = ["uv", "run", "--project", "<absolute path to sap2000-mcp>", "sap2000-mcp"]
# ... or an installed entry point: command = ["<absolute path to sap2000-mcp.exe>"]
args = ["--host-mode", "launch", "--toolsets", "<§4.3 toolsets>", "--timeout-fast", "<s>",
  "--timeout-normal", "<s>", "--timeout-long", "<s>", "--include-unverified"]
env = {}                                  # added to a minimal inherited environment
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex>", version = "<server --version>" }  # **[changed: B-691]**
host_key = "sap2000"
client_grace_s = <required>
max_restarts_per_run = 1                  # software setting
shutdown_grace_s = 10                     # software setting

[servers.sap2000.roles.main]
classes = ["session", "call", "long"]  # single topology only (AC5); harness classes, mapped in §4.3 **[changed: B-691]**
call_timeout_s = <required>
```

Rules:

1. The `command` is either `uv run --project <checkout> sap2000-mcp` (a Python server: no exe to hash) or an
   installed entry point; no default. The build pin is the server commit plus the hash of its lock file at that
   commit **[added]** (the exact lock file hashed is open question Q8; the recommendation is `uv.lock`).
   The pin shape is `{ server_commit, uv_lock_sha256, version }` **[changed: B-691]**.
2. No timeout has a default (0002 §4.2 rule 1): the harness timeouts (`client_grace_s`, the role's `call_timeout_s`)
   and the server values passed as `--timeout-fast/normal/long` in `args` are required **[changed: B-691]**;
   the server defaults (10/60/7200 s) are printed by the doctor for comparison only.
3. The adapter passes `--host-mode launch` without `--host-instance` (the server launches and owns its instance);
   `--toolsets` for exactly the toolsets of §4.3 the run needs (never `plans`, never `view`); `--include-unverified`
   until the owner records acceptance (SUPPORT.md: nothing verified yet), removed by the task that lands the first
   verified acceptance. Forbidden for runs: `--host-mode attach` (a run never drives the engineer's instance),
   `--keep-host-on-exit` (close_started owns the exit), `--no-backup` (the pre-write backup of foreign models stays
   on), `--allow-replace-model` and `--allow-view-on-attached` (attach-mode flags; runs do not attach).
4. One role only (AC5). Every harness class of §4.3 is served by it **[changed: B-691]**; the doctor's `single`-topology warning still
   applies (a hung read waits as long as an analysis).
5. `host_programs.sap2000` names `SAP2000.exe` to recognise host instances, as in 0002 §4.2.

### 4.2 Host lifecycle and ownership

The server binds exactly one host instance for its whole process lifetime (migration §"startup options",
`binding.py`): in `launch` mode it launches SAP2000 and owns it; in `attach` mode it binds the sole running instance
(or `--host-instance <pid>`) and never exits it. Runs always use `launch` without `--host-instance`. Consequences:

- Which instance the run started: the pid, `model_path`, `model_id` and `model_revision` the server reports in
  `provenance.host` of `sap_get_server_info` and every reply. No before/after process diff is needed and no `target`
  parameter exists on any tool, so the Sasaah `Attach`-with-`target` invalidation that motivated this migration has
  no carrier here.
- Launch ownership: the server-launched instance is the run's own by construction (`attach` is never used by a run,
  so the harness never writes to an instance it did not start). A server restart binds a fresh instance; the
  adapter treats a restart like a Sasaah session invalidation (0002 §4.4.2): ownership and pending `op_id`s are
  re-established, never assumed.
- Closing (`close_started`, run end only): the adapter stops the server process (Windows job kill-on-close, 0002
  §4.3.1); the server exits its launched instance itself (default; `--keep-host-on-exit` is forbidden in §4.1).
  Fallback as in 0002 §4.4.2: a surviving hidden instance is terminated through `ProcessInspector.terminate` with its
  identity re-checked; a visible one is left running and listed in `run_dir/hosts/left_open.json`. What the run did
  not start is never closed.
- The host lock is unchanged (0002 §4.4.1, keyed by program, pid and start time): the adapter locks before the
  first call to the bound instance. The server's own per-instance lock (recording its server pid) is a second layer
  below the harness, not a replacement.
- Model lineage (`derived_from`, `promoted_from`) and the harness-side identity store follow ADR-0032 as in 0012:
  the server reports `model_id` and `model_revision` in provenance, but whether that identity survives renames and
  save-as cycles is local check L4, so the adapter keeps the harness-side store until L4 proves otherwise.

### 4.3 Allowlist (tool by tool)

Kind, effect/action and `confirm` follow 0002 §4.5.1; `timeout_class` is a harness class (`session`,
`call`, `long`): server `fast` and `normal` → harness `call`, server `long` → harness `long`, and the
session-start `sap_get_server_info` → harness `session` **[changed: B-691]**. `serve` means the adapter may call
it; `not served` means `INVALID_ARGUMENT` before any call. Evidence
is T (typed tool in the generated reference) plus the migration note; L marks what still needs the owner's live
acceptance (§12). The reference below was read from `docs/tools.md` at server 0.1.0; the live listing (L0) is
authoritative and any difference is a spec amendment, never a silent allowlist change. The adapter is a new
top-level adapter module reusing the engine ports, units, journal and lock (not a fourth product of the CSI
adapter: envelope, units, `op_id` and reconcile all differ by construction).

| Tools | Status | Kind / effect, action | Timeout | `confirm` |
|---|---|---|---|---|
| `sap_get_server_info` | serve | session / read, `plain` | session | never |
| `sap_get_model_status` | serve | read / read, `plain` | call | never |
| `sap_reconcile_operation` | serve (adapter-internal; workflows do not call it) | session / read, `plain` | call | never |
| `sap_check_model` | serve | read / read, `plain` | call | never |
| `sap_create_model` | serve | session / write, `open` | call | approved (L: blank models ship no sections; define after) |
| `sap_open_model` | serve | session / write, `open` | call | approved (owned by construction: runs only launch) |
| `sap_save_model`, `sap_save_model_as` | serve | write / `save` | call | approved |
| `sap_close_model` | serve | session / write, `plain` | call | approved |
| `sap_delete_analysis_results` | serve (the unlock step, ADR-0031) | write / `unlock` | call | approved; always-ask action `unlock` |
| `sap_list_joints`, `sap_list_frames`, `sap_list_areas` | serve | read / read, `plain` | call | never |
| `sap_get_frame_details` (no label/design-orientation per SAP2000v1.dll), `sap_get_area_details`, `sap_get_joint_connectivity` | serve | read / read, `plain` | call | never |
| `sap_get_assigned_loads` | serve | read / read, `plain` | call | never |
| `sap_get_selection` | serve | read / read, `plain` | call | never |
| `sap_list_materials`, `sap_list_frame_sections`, `sap_list_area_sections`, `sap_list_load_patterns`, `sap_list_load_cases`, `sap_list_load_combinations`, `sap_list_groups`, `sap_list_constraints`, `sap_list_coordinate_systems`, `sap_list_section_cuts` | serve | read / read, `plain` | call | never |
| `sap_define_materials`, `sap_define_frame_sections`, `sap_define_area_sections`, `sap_define_load_patterns`, `sap_define_load_cases`, `sap_define_load_combinations`, `sap_define_constraints`, `sap_define_groups`, `sap_define_coordinate_systems`, `sap_define_mass_source`, `sap_define_functions` | serve (SP-2 closes) | write / write, `plain` | call | approved |
| `sap_delete_definitions` (patterns, combinations and other definition families) | serve | write / `delete` | call | approved |
| `sap_add_frames`, `sap_add_areas` | serve | write / write, `plain` | call | approved |
| `sap_assign_frame_sections`, `sap_assign_area_sections` | serve | write / write, `plain` | call | approved |
| `sap_assign_restraints`, `sap_assign_joint_loads`, `sap_assign_frame_loads`, `sap_assign_area_loads` | serve (read back through the matching list or `sap_get_assigned_loads`) | write / write, `plain` | call | approved |
| `sap_assign_frame_local_axes`, `sap_assign_area_local_axes` | serve (SP-5 partial: axes readable and writable; orientation verdicts stay out) | write / write, `plain` | call | approved |
| `sap_set_run_cases` | serve (SP-6 closes) | write / write, `plain` | call (reference) | approved |
| `sap_run_analysis` (`wait` true/false) | serve | analysis / `analysis` | long | approved |
| `sap_get_analysis_status` | serve | read / read, `plain` | call | never |
| `sap_get_joint_reactions`, `sap_get_frame_forces`, `sap_get_base_reactions` | serve | read / read, `plain` | call | never |
| `sap_run_design` (`design_kind`) | serve | design / `design` | long | approved |
| `sap_get_design_results`, `sap_list_design_combinations` | serve (SP-3: concrete non-beam results stay a gap until §12) | read / read, `plain` | call | never |
| `sap_list_tables`, `sap_get_table_fields`, `sap_read_table` | serve (read-only; toolset enabled only when needed; SP-4 closes for reads) | read / read, `plain` | call | never |
| `sap_export_joint` | serve | read / read, `plain` | call | never |
| `plans` toolset (`sap_run_plan`, `sap_check_plan`, `sap_save_plan`, `sap_get_plan`, `sap_list_plans`, `sap_delete_plan`) | not served (the harness owns sequencing; server plans are a composition mechanism, refused like scripts) | — | — | — |
| `view` toolset (11 tools: windows, capture, zoom, results display) | not served in v1 (no workflow names viewport work; owner question Q11) | — | — | — |
| `sap_add_joints`, `sap_add_cables`, `sap_add_tendons`, `sap_add_solids`, `sap_add_links`, `sap_move_objects`, `sap_delete_objects`, `sap_delete_loads` | not served in v1 (no workflow names them; SP-8) | — | — | — |
| `sap_define_cable_sections`, `sap_define_tendon_sections`, `sap_define_solid_properties`, `sap_define_link_properties`, `sap_define_auto_seismic`, `sap_define_auto_wind`, `sap_define_section_cuts`, `sap_define_generalized_displacements`, `sap_define_joint_patterns`, `sap_define_frame_section_reinforcement`, `sap_define_grid_lines` | not served in v1 (SP-8; grid lines: definable but not listable, so no read-back; SP-7) | — | — | — |
| `sap_assign_*` beyond §4.3 rows (groups, temperature, springs, modifiers, offsets, insertion points, releases, constraints, tendon/cable properties, solid/cable/tendon loads, temperature loads) | not served in v1 (no workflow names them) | — | — | — |
| `sap_set_analysis_options`, `sap_set_design_preferences`, `sap_set_design_overwrites`, `sap_set_design_combinations`, `sap_apply_*` (division, replication, merge, extrusion), `sap_export_model`, `sap_get_*` results beyond §4.3 rows (displacements, frame-joint forces, cable/area/solid/link/section-cut forces, modal, buckling) | not served in v1 (a later spec serves each when a workflow names it) | — | — | — |

No story tool exists on the server (no `cStory` in SAP2000); stories stay declared absent (§4.5). `sap_get_design_results`
`takes target` (a member-selection filter), not an instance target: the Sasaah `target` class of bug has no carrier.

### 4.4 `HostPort` operations

| Operation | Server tool(s) | Notes |
|---|---|---|
| Open working copy | `sap_open_model` (`confirm: true`, `path`) on the launched instance | Hash, units (`sap_get_model_status.units_verified` and current host units) and `derived_from` as in 0012 AC5 |
| Save | `sap_save_model` (`confirm: true` under the save approval) | Analysis results survive a save (reference); journal the save as in 0002 |
| Save-as with lineage | `sap_save_model_as` (`path`) | New identity with `derived_from`; pre-write file hash to the identity store before `model_saved` is journaled (ADR-0032) |
| Restore | `sap_open_model` of the last saved copy | Same tool as open; no separate restore tool exists |
| Model status and revision | `sap_get_model_status` | `model_id`, `model_path`, `model_revision`, `dirty`, `locked`, analysis currency, units state; read before every write batch and after every save |
| Check model | `sap_check_model` | Deterministic findings into `harness.model_check/1`; never a verdict (the server emits none) |
| Unlock | `sap_delete_analysis_results` (`confirm: true`, whole model) | The ADR-0031 unlock step: journaled write step under the `unlock` always-ask approval naming the model and revision |

### 4.5 Model-state reader

The reader calls the `serve` list tools of §4.3 plus `sap_get_model_status`, and maps their replies to the same
contract kinds as 0012 AC7 (`model.frame_placements/1`, `model.area_placements/1`, `harness.model_points/1`,
`model.sections/1`, `model.materials/1`, `model.load_set/1`, status). Differences from 0012:

- Item identity: list items carry both `name` (unique) and `label`; the reader keys the identity map by `name` and
  records `label` alongside (migration "preserved names").
- Units: every boundary quantity carries its suffix (`_mm`, `_kN`, `_kNm`, `_MPa`, …); the adapter converts to
  canonical units through `eng_contract.units` from the suffix, never from a per-call token (the server takes no
  units token; its units guard restores the engineer's units after each batch).
- Reads are never cached by the server (the engineer may edit in the program window); the adapter keeps no read
  cache either, so a state read is always fresh.
- Provenance `host` (`program`, `version`, `pid`, `model_path`, `model_id`, `model_revision`) replaces adapter-kept
  instance state wherever the two overlap.
- Stories are declared absent (no story tool exists); grid lines are definable but not listable, so grid reads stay
  a gap (SP-7). The fingerprint covers exactly the kinds the profile lists, as in 0012 §4.3.

### 4.6 Edits and reconciliation

- One `op_id` (a ULID) per write step, generated by the adapter, journaled with the step, and reused across retries
  and resume: a replay with the same `op_id` and inputs returns the first result; the same `op_id` with different
  inputs is `CONFLICT` (AC15).
- Batched tools take up to 500 items (`sap_add_frames`, `sap_add_areas`, define and assign families); host names
  come from the reply (deterministic from `op_id`) and are recorded in the ledger and identity map.
- `dry_run: true` validates and returns the change set without mutating (AC13); whether approval previews use it is
  open question Q5.
- After a timeout the outcome is resolved with `sap_reconcile_operation` (`applied`, `partial` with what is
  missing, `not_applied`) before anything else (AC14); the harness read-back through the typed list stays as
  evidence for the change set, but the outcome source is the server's operation log, not harness-side
  reconciliation-by-reading alone. `TIMEOUT_UNKNOWN_OUTCOME` without a prior reconcile is never resent.
- Every write still passes `confirm` only under an approval (0002 §4.5.1), and destructive tools additionally need
  their server-side `confirm: true`.

### 4.7 Analysis, results and calculation reads

- `sap_set_run_cases` selects the cases before `sap_run_analysis` (SP-6 closes: the saved selection is no longer
  the only option); `wait: true` runs synchronously, `wait: false` reports started and the adapter polls
  `sap_get_analysis_status`. The engine saves before the run; the model state reports `locked` afterwards.
- Result readers take case/combo selection plus paging (`limit`, `offset`, `names`, `objects`, `step_types`,
  `steps`); the server applies the selection and restores its hidden original afterwards. Rows keep `station` and
  `step_type`; nothing is dropped or merged.
- `sap_run_design` takes `design_kind` (`steel`, `concrete`, `aluminum`, `cold_formed`, `concrete_shell`); only
  `steel` and `concrete` results are wired in v1 (other kinds are refused before any call until a workflow names
  them). `sap_get_design_results` returns raw program rows; the adapter never renders a verdict (06 §9, and the
  server emits none by construction).

### 4.8 Error code mapping

The server's closed vocabulary (`kinds/envelope.py`) is a subset of the contract's 22 codes by name, and its default
`retryable` values equal the contract `RETRY_RULES`, so the mapping is one to one:

| Server code | Contract code | Notes |
|---|---|---|
| `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `UNIT_MISMATCH`, `NOT_FOUND`, `CONFLICT`, `CONFIRMATION_REQUIRED`, `LIMIT_EXCEEDED`, `NOT_SUPPORTED_BY_VERSION`, `INTERNAL` | same | Direct; `incident_id` on `INTERNAL` is carried (the contract requires it) |
| `PRECONDITION_FAILED` with `model_open`, `model_saved`, `analysis_current`, `units_verified`, `local_workspace` | `PRECONDITION_FAILED` with the same precondition | Direct; all five exist in the contract |
| `PRECONDITION_FAILED` with `model_unlocked` | `HOST_LOCKED` until ADR-0031 is accepted, then `PRECONDITION_FAILED` with `model_unlocked` | Same interim rule as the Sasaah `model_locked` mapping (ADR-0031 §5); the refused call is certain "not applied" |
| `PRECONDITION_FAILED` with `host_owned` or `host_visible` | `CONFLICT` until ADR-0031 is accepted (its `not_launched_by_server` rule), then `PRECONDITION_FAILED` with `server_owned_instance` | Runs only launch, so these name a broken assumption, never a normal path |
| `HOST_NOT_CONNECTED`, `HOST_BUSY`, `HOST_WEDGED`, `TIMEOUT_NO_EFFECT` | same | Retry rules `always` / `after_wedge_clears`, as in the contract |
| `HOST_ERROR` | `HOST_ERROR` (`depends`: the adapter sets `retryable` from `host_code`/`host_method`) | COM faults arrive here with the HRESULT in `host_code` (`errors.py`: disconnects map to `HOST_NOT_CONNECTED`, missing members to `NOT_SUPPORTED_BY_VERSION`) |
| `TIMEOUT_UNKNOWN_OUTCOME` | same (`reconcile_first`, contract P9) | Only `sap_reconcile_operation` with the same `op_id` may follow (AC14) |
| `HOST_LOCKED` | same (`never`) | From the harness-side machine lock (0002 §4.4.1), not from the server in normal runs |

### 4.9 Record mode

`RecordMode` (0002 §4.8.1) wraps the server's stdio transport unchanged: every `tools/list`, `tools/call` and the
`initialize` result goes to `acceptance/recordings/sap2000-mcp-<build>/<seq>-<tool>.json`, sanitized as in 0002
(model and file base names become `<model-n>.SDB`, run-folder paths become `<run>/…`); a `manifest.json` lists the
file hashes, the adapter, the build string, the recorded `tools/list` fingerprint and the harness version. Record
scripts live in `acceptance/scripts/` (owner only). When a recording exists for a build, the allowlist header's
`fingerprint_source` becomes `recording` and its fingerprint the recorded one.

The 0011 §4.13 title rule (a JSON string under the key `title` is a document title) does not apply to sap2000-mcp
recordings **[changed: B-722]**: SAP2000 has no document titles, and the `title` and `key` fields of `sap_list_tables`
and the table-field replies are program vocabulary (for example a database table name) that the contract tests must
read back verbatim. The recording is opened with the title rule switched off; paths, file and model names and the user
are still sanitized as in 0002 §4.8.1. The switch is per recording and defaults to on, so Revit recordings are unchanged.

### 4.10 Doctor rows

`eng-harness doctor` keeps the rows of 0002 §4.9 with SAP2000 substitutions: the server command exists and is
executable; the build pin fields (`server_commit`, `uv_lock_sha256`, `version`) match the checkout or the installed package
(Q8) **[changed: B-691]**; the live `tools/list` fingerprint (brief start, no host launched) matches the allowlist; installed host
programs from `[host_programs.sap2000]`; integrity level, workspace, the `single`-topology warning (always shown
for this adapter), lock directory, unreleased tools. A row that needs the host program is `skip` without it.

### 4.11 How tests run without the host program

No SAP2000 runs in CI (Windows-only COM; the owner machine alone has the program). Two routes exist:

- Route A (this spec): a fake server under `tests/fakes/sap2000_mcp/`, a real process over stdio built from the
  documented replies (envelope, suffixes, provenance, `op_id` replay, `CONFLICT`, `TIMEOUT_UNKNOWN_OUTCOME` with
  fault injection, `truncated`/paging). No new dependency, so no package ADR is needed.
- Route B (deferred): the real `sap2000-mcp` package as a development dependency, spawned with `--host-mode fake`
  over stdio. It tests the real wire format and the real `--list-tools` fingerprint, but adding any dependency
  needs a package ADR (rule A10), and depending on an unpublished sibling checkout is not versioned. Open question
  Q3 recommends route A now and route B after live acceptance, through that ADR.

### 4.12 What happens to today's SAP2000 adapter

The 0012 path (`csi` adapter with `product = "SAP2000"`, `[servers.csi_sap2000]`, `products/_sap2000*.py`) stays until
the 0018 live check passes (lead recommendation): while both exist, a run may configure one SAP2000 server or the
other, never both on one `host_key`. After the owner accepts the live check (§12), the 0012 SAP2000 product is
removed by one plan task (plan 0018, last, owner-gated): profile, allowlist entries, fingerprint entry, tables file,
tests and docs. 0012 itself stays as the record of the retired path.

### 4.13 Gap delta against 0012

| Id | 0012 | This spec |
|---|---|---|
| SP-1 new model | gap (grid-only fails; blank unusable) | closed by `sap_create_model` + `define_*`; blank still ships no sections until defined (L) |
| SP-2 definitions | gap (untyped `spec`) | closed by typed `define_*` tools |
| SP-3 concrete non-beam results | gap | still a gap until the recorded row check (§12); steel served |
| SP-4 tables | gap (all keys unknown) | closes for reads via `sap_list_tables` / `sap_get_table_fields` / `sap_read_table` once the owner records the SAP2000 26 keys (V-16 in the server suite); no write path exists by owner decision D-03, so table-only edits stay gaps |
| SP-5 orientation/labels/axes | gap | partial: labels ride on every list item, local axes assignable and readable; design orientation still absent (no label/design-orientation per SAP2000v1.dll) |
| SP-6 run cases | gap | closed by `sap_set_run_cases` |
| SP-7 levels/grids | absent | stories stay absent; grid lines definable but not listable, so grid reads stay a gap |
| SP-8 cable/link/shell | no tool | tools exist but are unverified and unnamed by any workflow: not served in v1; a later spec serves each with its live check |

Still needing the owner live check: every `serve` row (none verified), L0–L13 of §12, and the 0013 Q9 verdict on
SAP2000 as the frame model.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `op_id` (every write) | string (ULID) | n/a | max 200 | no | adapter-generated, journaled |
| `confirm` (writes, destructive tools) | bool | n/a | true only under an approval | no | engine approval |
| `call_timeout_s`, `client_grace_s` (harness) and the server `--timeout-*` values in `args` | int/float | s | >= 1, required, no default | no | `harness.toml` **[changed: B-691]** |
| `cases`, `combos`, `names`, `objects`, `limit`, `offset`, `steps`, `step_types` (readers) | arrays/int | n/a | server paging bounds | no | workflow step |
| Outputs | envelopes of the kinds of §4.5 and §4.7 | canonical | - | - | adapter |

No new engineering number enters this spec.

## 6. Errors

Everything of 0002 §6 applies, with the mapping of §4.8. Additions: unserved tools (including the `plans` and
`view` toolsets) give `INVALID_ARGUMENT` (`field: tool`); gaps SP-3 (remainder), SP-5 (remainder), SP-7 (grid reads)
and SP-8 are `NotImplementedGap` (`NOT_IMPLEMENTED`, gap id); a second role is `ConfigError`.

## 7. Non-goals

- A SAP2000 server or plugin; viewport work; server-side plans; engineering verdicts from design or check output.
- Cable, link, tendon, solid and shell modeling runs (tools exist; no workflow names them in v1).
- Grid reads, story workflows, concrete non-beam design results, table writes in any form.
- Setting or reading the SAP2000 design code; versions other than the one the owner accepts (Q2).
- The column workflow and every code-pack check (B-082, B-083); the engineer-prepared `.SDB` route stays valid
  beside `sap_create_model` until the owner decides (Q4).

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| The generated tool reference differs from the live server (this session never ran `--list-tools`) | R1 | L0 is the first local check; any difference amends the spec, never the allowlist silently (AC3 stops the run) |
| Batched writes apply partially under one `op_id` | R1 | `partial` reconciliation with what is missing; no resend with a new `op_id` (AC14) |
| A suffix is misread and a quantity converted wrongly | R1 | Conversion only from documented suffixes; unknown suffix is `INTERNAL`, never a guess |
| Provenance `model_id` trusted across save-as when the host does not preserve it | R1 | Harness-side identity store stays until L4 proves otherwise |
| Two SAP2000 adapters configured at once (0012 and 0018) | R1 | One server per `host_key`; the old product is removed after the live check (§4.12) |
| Unverified server behavior treated as proven | R3 | Every `serve` row is L-marked; CI runs only the fake and recordings |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1, AC2, AC5 (definition) | Unit | `tests/unit/` |
| AC3, AC23 (reference, fingerprint) | Contract (markers `synthetic`, `recorded`) | `tests/contract/` |
| AC4, AC6–AC22 | Fake-host workflow | `tests/workflow/` |
| AC22 (crash matrix) | Replay | `tests/replay/` |
| AC9 (fingerprint) | Property (Hypothesis, derandomized in CI) | `tests/property/` |

No golden engineering tests: the adapter computes no engineering value. Coverage floors 85% line and 75% branch
(process/05 §2); mutation testing on the new adapter modules carrying reconcile and read-back rules (R1).

## 10. Version impact

Part of `eng-harness` 0.1.0 (changelog entries): one adapter (`sap2000-mcp`), one allowlist file, profile kinds,
issue reuse (no new issue codes: absences reuse the 0012 mechanism). `eng-contract` is unchanged.

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Single topology and the timeout mapping: one role serves the harness classes `session`, `call`, `long`; the server's `--timeout-fast/normal/long` travel in `args` **[changed: B-691]** | Owner | Accept §4.1 (the server holds the open model; a second process cannot act on it) |
| Q2 | Supported SAP2000 versions: none verified; 26 pending owner acceptance | Owner | Pin 26 once accepted; any other version is refused by the build check until listed |
| Q3 | Fake server under `tests/fakes/` now, real server in `--host-mode fake` as a dev dependency later (needs a package ADR) | Owner | Route A now; route B after live acceptance through that ADR |
| Q4 | v1 route to a model: engineer-prepared `.SDB` (as in 0012) or `sap_create_model` plus `define_*` | Owner | Serve the tool, keep the prepared route valid; decide after the blank-model live check |
| Q5 | `dry_run: true` for approval previews of the change set | Owner | Yes for previews; the approved call still carries the same `op_id` |
| Q6 | Concrete non-beam design rows (SP-3 remainder): which member types the recorded `get_design_results` covers | Owner | Wire only the recorded member types; the rest stays a gap |
| Q7 | `host_owned` / `host_visible` refusals and the ADR-0031 precondition values | Owner | Interim `CONFLICT` mapping of §4.8 until ADR-0031 is accepted |
| Q8 | Build pin fields for a Python server: commit plus which lock hash (`uv.lock` at that commit) | Owner | Commit plus `uv.lock` SHA-256; the doctor verifies both |
| Q9 | Parallel structure with spec 0016 (`etabs-mcp`, B-680, absent from this branch) | Owner | Keep parallel where it exists; the lead review aligns the two |
| Q10 | Retirement of the 0012 SAP2000 product after the live check passes | Owner | Retire (lead recommendation, §4.12); one owner-gated plan task |
| Q11 | `view` toolset (capture, windows, results display) in a later spec | Owner | Not in v1; serve only when a workflow names viewport work |
| Q12 | `sap_export_model` (text export inside the workspace) and further result readers | Owner | Not in v1; serve when a workflow names them |
| A1 | **[added]** adapter name, `single` topology requirement, `{ server_commit, uv_lock_sha256, version }` build pin **[changed: B-691]**, `op_id`-per-step with server-side reconcile as the outcome source, suffix-based units, no read cache, plans/view toolsets refused | Owner | Accept with this spec |

## 12. Needs local test

Listed in `docs/local-testing.md` by the plan (no host program runs in CI), on a copy of a frame model, SAP2000 26:

- L0. `sap2000-mcp --list-tools --include-unverified` (and `--json`): the served set and every served tool's
  harness class against §4.3 **[changed: B-691]**; the fingerprint against the allowlist header. (Could not run in this session: no shell.)
- L1. Server start with the §4.1 flags, hidden launch, the pid from `sap_get_server_info`, survival after unrelated
  calls, stop-on-server-exit, and the exit of the launched instance (AC6, AC8).
- L2. `sap_open_model` and `sap_save_model` on `.SDB`: hash change, backup behavior, copy equality (AC6).
- L3. Replies of every `serve` list tool: `name` with `label`, paging, suffix set, and that no story tool is listed
  (AC9, AC10).
- L4. Save-as lineage and `model_id`/`model_revision` across rename and save-as cycles: whether the harness-side
  identity store can retire (ADR-0032).
- L5. `sap_create_model` blank: no default sections, then `define_*` and use (Q4, SP-1).
- L6. `dry_run`, `op_id` replay (same inputs return the first result) and `CONFLICT` (same `op_id`, different
  inputs); `sap_reconcile_operation` outcomes after a killed call (AC13–AC15).
- L7. `sap_run_analysis` with `wait` true and false: duration (sizes the `long` timeout), lock state after, and the
  `sap_set_run_cases` selection semantics (AC17, SP-6).
- L8. Sign, axes and station semantics of reactions and frame forces; case/combo selection and its restoration
  (AC18).
- L9. `sap_run_design` for steel and concrete and the shape of `sap_get_design_results` per member type (AC19,
  SP-3, Q6).
- L10. `sap_list_tables`, `sap_get_table_fields`, `sap_read_table` keys for the readers (loads, restraints,
  definitions); the owner commits the recorded keys (AC20, SP-4).
- L11. `sap_check_model` findings on a known-good and a known-broken copy (AC21).
- L12. `sap_assign_frame_local_axes` and `sap_get_frame_details`: what orientation information truly exists
  (SP-5).
- L13. Record mode on a SAP2000 copy: scenario, owner review and commit of recordings, and contract-test
  verification against the real server (AC23).
