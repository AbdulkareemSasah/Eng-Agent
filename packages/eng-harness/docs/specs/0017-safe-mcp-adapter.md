---
id: spec-0017-safe-mcp-adapter
issue: "B-681"
status: draft        # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1]
---

# Spec 0017: eng-harness, SAFE through `safe-mcp`

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec replaces the SAFE path of [spec 0008](0008-safe-adapter.md) ("0008 §n") with the owner's
standalone `safe-mcp` server. It follows the owner's live-session decision of 2026-12-01: the harness
reaches every host program through the owner's own standalone MCP servers, built to be compatible with
Eng-Agent, instead of the Sasaah servers of
[ADR-0024](../../../../design/docs/adr/0024-harness-on-existing-sasaah-servers.md). The decision covers
all MCP servers; [ADR-0037](../../../../design/docs/adr/0037-owner-standalone-mcp-servers.md) records it
(written by work item B-680; this spec neither writes nor edits it). Trigger: the first live ETABS
recording found that Sasaah marks a server-launched instance `launched: false` as soon as a call carries
a `target` (`Sasaah.Csi.Engine`, `CsiSession.cs` `Attach`), which breaks open and exit. `safe-mcp` has
no `target` parameter on any tool: one server process is bound to one host instance for its whole life
(§4.2), so that trigger class is gone by construction.

Server facts come from a read-only reading of the `safe-mcp` checkout at commit `9fd287c`
(`safe-mcp 0.1.0`, `requires-python >=3.13`), its `README.md`, `PLAN.md` (the owner's approved build
plan, in Arabic; "PLAN §n"), `SUPPORT.md`, `docs/tool-verification.md`, and `src/` as observed through
`safe-mcp --list-tools` (strict listing empty, `--include-unverified` full). Nothing is live-verified
there yet: `SUPPORT.md` supports no SAFE version, `acceptance/GATES.toml` holds every milestone at
`complete = false`, and the `host_design` and `view` toolsets have no code (milestones M5 and M6 not
started). The checkout carried uncommitted changes when read, so the plan pins the exact commit and lock
hash at implementation (§12 L0). No dedicated Eng-Agent migration file exists under its `docs/`; the
migration facts are PLAN §18.1 (tool correspondence), PLAN §16.1 (the SG gap map), and the field-name
rule of PLAN §18.1 ("keep the current server field names where they do not clash with the unit
suffixes"). The parallel `etabs-mcp` spec 0016 (work item B-680) did not exist when this was written, so
this spec keeps the house style and structure of spec 0008 instead. The contract API is
[eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md) ("contract §n"); the
engine ports are in [spec 0001](0001-engine.md) ("engine §n"). Everything here that needs SAFE "needs
local test" (§12). Details the architecture leaves open are marked **[added]** and listed in §11.

**Amendment B-735.** The footing cross-check (spec 0010 §4.9) calls its SAFE tools through `ctx.tool`, which needs a
`safe-mcp` tool port: plan task T14 adds `SafeToolPort`, serving the allowlisted writes, the session save, the analysis
and the result reads of §4.3 over the merged T6 to T8 modules, plus the T13 composed read as adapter-local. The
allowlist gains one entry per served tool with the fingerprint re-pinned, so plan T1's exact-set test
`test_core_and_file_entries` is extended by T14 (a spec change to the served set). New acceptance criterion AC27 (§3.7)
covers the serving.

## 1. Problem

The footing workflow (the second workflow, [10](../../../../design/docs/architecture/10-structural-codes.md) §9,
phase 2 of [19](../../../../design/docs/architecture/19-roadmap-and-spikes.md)) needs SAFE to
cross-check what the code packs compute: column loads on a footing model, soil pressures under a
soil-spring support, and the host's punching and slab-design output. Spec 0008 built that path on
`sasaah-csi-mcp`: 759 column loads moved by table writes through an excluded escape hatch, about 76
`csi_invoke` or script calls in one session, 31 footing areas deleted and re-added by hand (18 of them
first with the wrong orientation), an ETABS hung for about 30 minutes by repeated analysis requests, and
a soil-pressure result that looked wrong because the loads were on other combinations. The tools that
`sasaah-csi-mcp` allows without escape hatches cover part of this; the rest is listed as gaps in 0008
§4.8 (SG-1 to SG-9), never worked around.

The owner's decision moves the harness to `safe-mcp` for SAFE. The server closes six of the nine gaps
with typed tools (§4.3, §11): model creation, slab-section and spring definition and assignment, area
moves, column punching dimensions, zero-load clearing, and paged soil-pressure, FE-force, strip and
displacement results. It keeps no escape hatch: there is no script, free API call, or generic table
write tool (PLAN decision D-03), and the harness never enables its `plans` toolset (PLAN §11.4: Eng-Agent
has its own engine). What the server cannot do yet (host design, views, F2K import) stays a gap (§11),
and everything unverified stays unverified: no claim of a live result is made by any task.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0008 SAFE path (CSI adapter product profile, field-mapped tables, gaps SG-1 to SG-9) | Product-specific code in `adapters/csi/products/_safe*.py`, `_safe_tables.toml`, and the SAFE entries of `adapters/csi/_allowlist.toml` | Retired after the owner's live check passes (§4.10, plan task T9); this spec reuses its kind names, its workflow step order, and its local-check list shape, not its code |
| 0002 framework (server lifecycle, build check, host lock, process guard, ledger, reconciliation, record mode, doctor, error table) | Product-neutral except the `sasaah-csi-mcp` start options, the `target` parameter, the timeout-class words (`session`, `call`, `long`), and Sasaah-specific build pins | Reused unchanged; the new adapter adds its own section shape, start flags, the unified `build` pin of §4.1, and error rows (§4). The server's own classes (`fast`, `normal`, `long`) map to harness classes once in §4.3 and never appear as harness classes **[changed: B-691]** |
| `safe-mcp` 0.1.0 (93 registered tools; 87 in the harness-relevant toolsets) | Typed tools with Pydantic inputs, explicit physical bounds, canonical boundary units (`mm`, `kN`, `kN.m`, `MPa`, `kPa`, `kN/m3`), structured envelopes with `kind`, `summary`, `complete`, `warnings`, and `provenance.host` (`program`, `version`, `pid`, `model_path`, `model_id`, `model_revision`); error and precondition vocabularies identical in code to the contract's; `outputSchema` per tool | The harness maps replies into its kinds instead of wrapping raw tables; the error mapping is 1:1 except four precondition names the contract lacks (Q3, §4.7) |
| PLAN §18.1 correspondence table, §16.1 SG map | Every Sasaah tool the Eng-Agent adapter consumes has a named `safe-mcp` successor except `csi_db_tables_apply` (no successor by D-03) and the design-result tools (M5); the nine SG gaps each name their tool | Followed tool by tool in §4.3; the table-read path (`list_tables`, `get_table_fields`, `read_table`) is kept only for owner diagnosis and table-backed read-back, never as a workflow table API |
| S-12 inventory, 83 tools | The schema reference behind the 0008 fingerprint | Not reused: the fingerprint is recomputed over the `safe-mcp` allowlist from its live `tools/list` (§4.1) |
| Sasaah `tools/footing-design`, bridge plugin, SAFE 22 table reference | As 0008 §2 | Unchanged: not adopted, not bridged, not copied; 0008 Q4 and Q5 stand |
| `safe-mcp` fake host (`--host-mode fake`, `SAFE_MCP_FAKE_HOST=1`) | A full MCP server over stdio with M0 to M4 behavior, used by the server's own suite; defaults `include_unverified` to true | Used by the owner for diagnosis; the harness test double is a harness-owned fake under `tests/fakes/` from the documented replies, with the server's recordings as its fidelity oracle (Q2) |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "SAFE fake" is the harness-owned `safe-mcp`-shaped
fake of §4.9, run as a real process over stdio. "Fake-host workflow test" is a test block run by the
real engine with the real `ToolPort` and `HostPort` against the fake.

### 3.1 Server configuration and build

- AC1. Given a `harness.toml` with `[servers.safe]` (`adapter = "safe-mcp"`, `command`, `args`
  (carrying the server's `--timeout-fast`, `--timeout-normal`, `--timeout-long` flags),
  `build = { server_commit, uv_lock_sha256, version }`, own `host_key`, one `main` role serving harness classes
  `["session", "call", "long"]` with `call_timeout_s`, required `client_grace_s`,
  and `[host_programs.safe]`) **[changed: B-691]**, when loaded, then `ServersConfig` holds the section;
  a missing adapter, a second role, a missing timeout, a `toolsets` entry naming `plans`, `view`, or
  `host_design`, or `host_mode` other than `launch` give `ConfigError` naming the key. Test:
  `tests/unit/servers/test_config.py::test_safe_mcp_server_section`,
  `::test_safe_mcp_section_rules`.
- AC2. Given a model file name, when the product is resolved, then `.FDB` is SAFE; an unknown extension
  gives `INVALID_ARGUMENT` (`field: model`) before any call. Test:
  `tests/unit/adapters/test_safe_mcp_products.py::test_product_by_extension`.
- AC3. Given the allowlist, when loaded, then every entry has `kind`, `effect`, `timeout_class` (one of
  `session`, `call`, `long`, mapped once from the server classes in §4.3) **[changed: B-691]**, `confirm`, and, for every `write`, a read-back helper; a tool outside it
  (for example `safe_run_plan`, `safe_export_view_image`, or any `safe-mcp` tool of §4.3 not served in
  v1) gives `INVALID_ARGUMENT` (`field: tool`); the deny list (any name containing `script`, `invoke`,
  `eval`, or `tables_apply`) is refused even if a future server lists one. Tests:
  `tests/unit/adapters/test_safe_mcp_allowlist.py::test_entries_complete`,
  `::test_unserved_tools_refused`, `::test_escape_hatches_refused`.
- AC4. Given the live `tools/list` shape, when the fingerprint is computed per 0002 §4.3.4 item 4
  (over the allowlisted tools, stripping string `description` and `title` members except inside
  `properties`), then it equals the value pinned in the allowlist header; a server whose checkout
  `HEAD` or `uv.lock` hash differs from `build`, or whose fingerprint mismatches, stops the run before
  any write (`SERVER_CHECK_FAILED`). Tests:
  `tests/unit/servers/test_buildcheck.py::test_safe_mcp_fingerprint`,
  `tests/workflow/servers/test_session.py::test_safe_mcp_build_mismatch_stops_run`.
- AC5. Given one `safe-mcp` server process driving one instance, when a second server process binds the
  same instance, then the server refuses with `HOST_LOCKED`; the adapter therefore uses the `single`
  topology only (Q1), and the doctor warns as in 0002 §4.2 rule 2. Test:
  `tests/workflow/adapters/test_safe_mcp_isolation.py::test_second_process_locked`.

### 3.2 Session and files

- AC6. Given a `.FDB` model, when `working_copy` runs, then a hidden SAFE instance is launched
  (`--host-mode launch`), the instance is locked, the copy is opened with `safe_open_model`, the copy's
  hash equals the original's, the expected units are recorded, and the identity is `derived_from` the
  original; the server stamps its own `model_id` with `derived_from` too, carried as evidence only
  (ADR-0032 stays authoritative). Test:
  `tests/workflow/adapters/test_safe_mcp_session_ops.py::test_working_copy_fdb`.
- AC7. Given the session-operation suite of 0002 (AC15, AC30) run against the new adapter, then it
  passes: close only what was started, restore after a timeout or crash, identity resolution. `restore`
  re-opens the working-copy path on the launched instance (`safe_open_model`); an attached instance is
  never opened, replaced, or closed (`PRECONDITION_FAILED`, interim `CONFLICT`, §4.7). Tests:
  `tests/workflow/adapters/test_safe_mcp_session_ops.py` (session suite),
  `tests/workflow/servers/test_guard.py` (guard suite).
- AC8. Given a write tool called with an `op_id` used before with different inputs, when sent, then the
  server answers `CONFLICT` and nothing is applied twice; the adapter passes its ledger `op_id`
  through on every write. Test:
  `tests/workflow/adapters/test_safe_mcp_idempotency.py::test_op_id_conflict`.

### 3.3 Model state

- AC9. Given a SAFE model in the fake, when the model-state reader runs, then it produces
  `model.grid_system/1`, `model.area_placements/1`, `model.frame_placements/1`
  (`kind: other` for every frame), `harness.model_points/1`, `model.sections/1`, `model.materials/1`,
  `model.load_set/1`, `harness.joint_loads/1`, `harness.safe_soil_supports/1`, and the status, all
  validating, and a fingerprint that is equal for the same state read twice and differs after each edit
  kind of §4.4. Tests:
  `tests/workflow/adapters/test_safe_mcp_state.py::test_kinds_and_fingerprint`,
  `tests/property/test_fingerprint.py::test_safe_mcp_order_independent_and_edit_sensitive`.
- AC10. Given a paged read with `complete: false`, then `LIMIT_EXCEEDED` with the received count; no
  partial payload is stored. Test:
  `tests/workflow/adapters/test_safe_mcp_state.py::test_partial_raises`.
- AC11. **[changed: B-702]** Given `safe_list_area_sections` and `safe_list_materials`, when read, then the server's
  section types `Slab`, `Wall` and `Deck` become `model.sections/1` entries of kinds `SLAB`, `WALL` and `DECK` with
  `thickness_mm`, and `Unknown` is left out with an `info` issue (the server at the pinned commit defines these four
  types, not the seven CSI slab types first assumed); materials other than concrete become kind `other` with `E`,
  `gamma` and `nu`; a concrete material is left out with `MATERIAL_VALUE_OMITTED` because the server's material
  payload carries no strength (gap G10). Test: `tests/unit/adapters/test_safe_mcp_tables.py::test_sections_and_materials`.
- AC12. **[changed: B-702]** Given `safe_list_spring_properties` and the area details (`safe_list_areas` carries no
  spring; §4.3 names the details as the spring-assignment helper), when read, then `harness.safe_soil_supports/1`
  lists each area-spring property with its nonlinearity option verbatim and its u1, u2, u3 stiffnesses, and each area
  with its property name or `null`; point and line springs are left out with an `info` issue (their units do not fit
  the kind). Test: `tests/unit/adapters/test_safe_mcp_tables.py::test_soil_supports`.
- AC13. Given a reply whose shape does not match the tool's `outputSchema`, then `HOST_ERROR`
  (`UNEXPECTED_REPLY`, 0002 §4.5.5 A3 row) with the tool as `host_method`; a reply the server invented
  with no host behind it is `HOST_ERROR` (`OFFLINE_STUB`). Test:
  `tests/unit/adapters/test_safe_mcp_replies.py::test_unexpected_reply`,
  `::test_offline_stub`.

### 3.4 Loads and edits

- AC14. Given a `harness.joint_loads/1` reference, when imported, then the rows go out in batches of at
  most 500 in `(joint, pattern)` order through `safe_assign_joint_loads` with each row's `x_dim_mm`
  and `y_dim_mm` (SG-7 is closed: the punch dimensions are written now, a change from 0008), values
  converted from `kN` and `kN.m` by `eng_contract.units`, one adapter `op_id` per call passed through
  to the server; the provenance holds the reference, not the values; a literal where a reference is
  required is refused (engine invariant 2). Test:
  `tests/workflow/adapters/test_safe_mcp_loads.py::test_assign_joint_loads_mapping`.
- AC15. Given a row whose six values are all zero, when imported, then the zero clears that joint's load
  for the pattern (SG-8 is closed: the server defines zero as clear), announced with warning
  `ZERO_LOAD_CLEARED`; a row for a joint or pattern that does not exist gives `NOT_FOUND` (`field`
  names the row) before the first write of the batch. Tests:
  `tests/workflow/adapters/test_safe_mcp_loads.py::test_zero_row_clears`,
  `::test_missing_joint_no_partial_write`.
- AC16. Given pattern and combination edits, when applied, then `Dead`, `SuperDead` (native server
  type; 0008 Q7 closed), `Live`, `ReduceLive`, `Quake`, `Wind`, `Snow`, `Other` map as named, and
  combination types `linear_add`, `envelope`, `abs_add`, `srss`, `range_add` (0008 H-G3 closed for SAFE)
  map as named; `roof_live` stays refused (`INVALID_ARGUMENT`). Test:
  `tests/workflow/adapters/test_safe_mcp_edits.py::test_patterns_and_combos`.
- AC17. Given a successful import, when `check_model` runs, then every written load is read back from
  `safe_get_assigned_loads` and compared within the basis tolerance; a mismatch is `READBACK_MISMATCH`
  (error); the punching dimensions read before and after the write must be equal unless the write set
  them, else `READBACK_MISMATCH` naming `punch_x_mm` or `punch_y_mm`; SAFE integrity issues of §4.7
  are produced. Tests:
  `tests/workflow/adapters/test_safe_mcp_readback.py::test_load_mismatch`,
  `::test_punch_dimension_change_detected`, `::test_safe_mcp_integrity_issues`.
- AC18. Given a write in flight at a timeout, when reconciled, then the adapter first calls
  `safe_reconcile_operation` with the call's `op_id` (`applied`, `partial` with the missing items, or
  `not_applied`, with evidence) and then applies the read-back rules of 0002 §4.5.7 row by row from the
  ledger; an answer of `partial` or `unknown` reconciles row by row and no row is repeated before its
  answer. Test:
  `tests/workflow/adapters/test_safe_mcp_reconcile.py::test_reconcile_outcomes`.

### 3.5 Analysis and results

- AC19. Given a SAFE analysis, then the call goes to the `long` class of the single role after the
  engine's save; the model is `locked` afterwards and an edit before `safe_delete_analysis_results`
  (confirm, approved) is refused; analysis requires `model_saved` and an ASCII path
  (`PRECONDITION_FAILED`, `model_path_ascii`, Q3). Test:
  `tests/workflow/adapters/test_safe_mcp_analysis.py::test_long_class_save_first_and_locked`.
- AC20. Given soil pressures for a case list, when read, then `harness.safe_soil_pressures/1` holds the
  rows (`area`, `joint`, `spring`, `case`, `step_type`, `pressure_kPa`, with `ks_kN_m3`, `u3_mm`, and
  `nonlinearity` as evidence; `element` and `case_type` null), `field_map_status: "reference"` (typed
  schema, no column guessing; 0008 Q8 is moot), `sign_convention: "host_unconfirmed/1"` (local check
  L7), pages joined only when every page is `complete`, and an explicit case list is always passed
  (the server reads only selected cases). Tests:
  `tests/workflow/adapters/test_safe_mcp_results.py::test_soil_pressure_rows`,
  `::test_soil_pressure_paging`, `::test_soil_pressure_step_type_and_unique_key`.
- AC21. Given `safe_get_base_reactions` and `safe_get_joint_reactions` with an explicit case list, then
  the replies become `harness.base_reactions/1` and `forces.joint_reactions/1` in canonical units; the
  moment reference and centroid of the base reactions stay `host_unconfirmed/1`.
  `safe_get_analysis_status` becomes `harness.safe_analysis_status/1` (raw per-case codes 1 to 4, not
  decoded). Tests:
  `tests/workflow/adapters/test_safe_mcp_results.py::test_base_and_joint_reactions`,
  `::test_analysis_status`.
- AC22. Given a request for host slab design, punching output, views, plans, F2K import, tendon loads,
  design-strip definition, or any FE result beyond soil pressures, then `NotImplementedGap` with its gap
  id (§11) and nothing is sent. Test:
  `tests/workflow/adapters/test_safe_mcp_gaps.py::test_gaps_not_implemented` (parametrized).

### 3.6 End to end, retirement, recordings

- AC23. Given a test block that launches SAFE, opens a copy, reads the state, imports loads, saves, runs
  the analysis, reads soil pressures and base reactions, and ends the run, then the journal holds every
  step, check and save, and only the started instance is closed. Test:
  `tests/workflow/test_safe_mcp_cycle.py::test_cycle_steps`.
- AC24. Given the same block, when the engine is killed at each write step (loads, save, analysis) and
  resumed, then it reconciles and completes without a repeated load write. Test:
  `tests/replay/test_safe_mcp_resume.py::test_crash_matrix`.
- AC25. Given the owner's live check has passed (lead gate), when the CSI adapter loads, then no entry
  lists a SAFE product and `[servers.*]` with `adapter = "sasaah-csi-mcp"` and a SAFE product gives
  `ConfigError`; the 0008 documented behaviors stay green for ETABS and SAP2000. Test:
  `tests/unit/adapters/test_allowlist.py::test_no_safe_in_csi_allowlist`,
  `tests/unit/servers/test_config.py::test_csi_safe_product_refused`.
- AC26. Given committed `safe-mcp` recordings, then the adapter's contract tests pass on them and the
  SAFE fake gives the same reply shape and error codes for every recorded operation; the fake's tool
  shapes equal the server's `outputSchema`s. Tests:
  `tests/contract/test_safe_mcp_recordings.py::test_adapter_on_recordings`,
  `::test_fake_matches_recordings`.

### 3.7 ToolPort serving through `ctx.tool` **[added: B-735]**

- AC27. Given a run addressing a `.FDB` model through the `safe-mcp` server section, when block code calls the
  footing stage's tools through `ctx.tool`, then `SafeToolPort` serves the allowlisted writes
  (`safe_assign_joint_loads` with the T6 `op_id` pass-through and batching, `safe_define_load_combinations`, each with
  the T7 read-back and reconcile), the session save (`safe_save_model`), the analysis (`safe_run_analysis` on the long
  class, `safe_get_analysis_status`) and the result reads (`safe_get_soil_pressures`, `safe_get_base_reactions`),
  reusing the merged T6 to T8 modules with no reimplementation, and serves the T13 composed read as adapter-local.
  Tests: `tests/workflow/adapters/test_safe_mcp_toolport.py::test_write_tools_served`,
  `::test_session_analysis_results_served`.

### 3.8 CLI wiring through `build_ports` **[changed: B-736]**

- AC28. Given a `harness.toml` with one `[servers.<name>]` section (`adapter = "safe-mcp"`, the §4.1 shape),
  when `build_ports` runs, then the returned tool port is the `SafeToolPort` over the merged T6 builders with the
  T7 read-back and reconcile and the T8 analysis and result readers, serving the T13 composed read beside them,
  and the host port is the run host port over the merged T3 session operations with the T5 state reader; a `safe_*`
  tool outside the served set still gives `INVALID_ARGUMENT` with nothing sent (AC3 holds through `build_ports`).
  Tests:
  `tests/workflow/adapters/test_safe_mcp_build_ports.py::test_safe_section_wires_host_and_tool_ports`,
  `::test_composed_read_served_through_build_ports`.

## 4. Design

### 4.1 Server configuration, start, and build check

**[added]** `[servers.safe]`:

```toml
[servers.safe]
adapter = "safe-mcp"
command = "<absolute path to uv>"
args = ["run", "--project", "<absolute path to the safe-mcp checkout>", "--no-sync", "--locked",
  "safe-mcp", "--host-mode", "launch", "--toolsets",
  "core,read,file,define,edit,loads,analysis,results,tables",
  "--timeout-fast", "<s>", "--timeout-normal", "<s>",  # server-side timeouts live in args, not in section keys **[changed: B-691]**
  "--timeout-long", "<s>",
  "--workspace", "<run workspace>", "--plans-dir", "<run workspace>/.eng/safe-mcp-plans"]
env = {}
client_grace_s = <required>
max_restarts_per_run = 1
shutdown_grace_s = 10
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex>", version = "<server --version>" }  # **[changed: B-691]**
host_key = "safe"

[servers.safe.roles.main]          # single topology: one process serves every class (Q1)
classes = ["session", "call", "long"]  # harness classes; §4.3 maps the server classes once **[changed: B-691]**
call_timeout_s = <required>        # covers the longest class served; the client backstop per call is the class timeout + client_grace_s

[host_programs.safe]
executables = ["SAFE.exe"]
install_dirs = ["<optional install folders, checked by doctor>"]
```

Rules (0002 §4.2 as adapted): the harness timeouts are the `main` role's `call_timeout_s` and
`client_grace_s` (each ≥ 1 s, no defaults); the server's own timeouts travel in `args` as `--timeout-fast`,
`--timeout-normal`, `--timeout-long`, so no server default ever governs a run **[changed: B-691]**.
`command` is `uv` and the
project is the pinned checkout; `--no-sync --locked` (both named by `uv run --help`) keep the start
offline and fail on a changed lockfile instead of resolving. An installed entry point (`safe-mcp` on
`PATH` from a pinned install) is allowed as an alternative `command` with no `args` prefix; the build
check then hashes the installed package's files instead of the lock (open detail of the same rule,
settled by L0). `build` holds the server source commit and the `uv.lock` hash instead of an exe hash:
at `preflight` the adapter compares `git -C <checkout> rev-parse HEAD` and the lock hash with the
pinned values, then the tool fingerprint per 0002 §4.3.4 item 4 (over the allowlisted `safe_*` tools,
with `--include-unverified`, since strict listings are empty until the owner deposits acceptance
records). A mismatch stops the run before any write (AC4). `toolsets` never names `plans` (the harness
never enables it; PLAN §11.4), `view`, or `host_design`. `host_mode` is `launch`: runs drive instances
the server launched; `attach` is for the owner's hand sessions only and never appears in `harness.toml`
(AC7). `--allow-replace-model` is never passed; `--keep-host-on-exit` is never passed (runs close what
they started); `--no-backup` is never passed (the server's pre-write backup stays on, §4.2).

### 4.2 Host lifecycle and ownership

One server process drives one SAFE instance for its whole life (PLAN §8.3). There is no `target`
parameter on any tool, so the Sasaah trigger (a call carrying `target` re-attaching with
`launched: false`) cannot occur. At start the server binds exactly one instance: the one it launched
(`launch`), or the sole running one in hand sessions; several running instances with no
`--host-instance` give `INVALID_ARGUMENT` listing them. `get_server_info` reports the running instances,
the adapter type, the capabilities, and the saved plan count; the process guard (§4.4.2 of 0002, kept)
confirms the launched pid by before/after snapshot as before.

**Launch ownership.** The server knows it (`launched_by_server`): it exits only a launched instance at
session close (`exit_application(save_prompt=false)`), and refuses `create_model`, `open_model`, and
`close_model` on an attached instance with `PRECONDITION_FAILED` (`host_owned`) unless
`--allow-replace-model` is passed, which the harness never passes. The harness keeps its own
`started_instances` journal and `close_started` semantics on top: at run end it closes only instances
whose pid and start time still match one the run launched; a launched hidden instance is exited through
the server, a launched visible one left running is listed in `left_open.json`; an instance the run did
not start is never touched. The harness machine-level host lock (0002 §4.4.1) and the server's own
per-instance lock file coexist: the first guards engines against each other, the second guards server
processes against each other (a second process binding the same live instance gets `HOST_LOCKED`, AC5).

**Single topology (Q1).** Because a second server process cannot bind the same live instance, all three
harness classes are served by the same process. The doctor warns for the `single` topology
as 0002 §4.2 rule 2 says (a hung read then waits as long as an analysis). The server classes keep their
meanings: `fast` 10 s, `normal` 60 s, `long` 7200 s defaults replaced by the `args` values **[changed: B-691]**;
the client backstop is the class timeout plus `client_grace_s`, with the same wedge rules as 0002
§4.5.6 (`HOST_WEDGED` until the stuck call returns; the server never swaps the worker thread).

**Safety that moved into the server.** The UnitGuard sets working units (`kN`, `mm`, °C), runs the
batch, restores and re-reads them, and keeps an open guard record across a killed process; a failed
restore or verify puts the session in `unit_state_unknown` and every later write is refused with
`PRECONDITION_FAILED` (`units_verified`) until the engineer confirms. The adapter therefore passes no
units token (there is none): it converts canonical quantities to the server's boundary units with
`eng_contract.units` and labels replies from the same contract. A `Ton_*` model is still refused by the
harness (`UNIT_MISMATCH`, contract G-1) before any call. Every write carries the ledger `op_id`
through to the server: a repeated `op_id` with the same inputs returns the first result, with different
inputs it is `CONFLICT` (AC8). Destructive tools require `confirm: true`, else `CONFIRMATION_REQUIRED`.
The operation log persists across server restarts and the server settles open entries at startup; the
harness ledger (`run_dir/adapter/ops.jsonl`) stays the engine's source of truth and the server's
`safe_reconcile_operation` answer is evidence inside it (§4.5). The server's pre-write backup and the
harness working copy are different layers (host file vs run folder) and both stay on (Q7).

### 4.3 Tool allowlist

`adapters/safe_mcp/_allowlist.toml`: header `adapter`, `server_commit`, `uv_lock_sha256`, `version`,
`tool_fingerprint`, `fingerprint_source` (`output-schema` until a recording replaces it, then
`recording`) **[changed: B-691]**, and one `[[tool]]` entry per tool with `kind` (`read`, `write`, `analysis`, `design`,
`session`), `timeout_class` (`session`, `call`, `long`) **[changed: B-691]**, `effect` (`read` or `write`), `action`
(engine `ToolInfo`: `plain`, `open`, `save`, `analysis`, `design`, `delete`), `args_model`,
`result_kind`, `units` (`boundary`: quantities follow the boundary-unit contract of PLAN §9.1,
converted by `eng_contract.units`; `none`: no quantity), `confirm` (`never` or `approved`; no `owned`:
attachment refusal is enforced by the server itself, §4.2), and `readback` (required for every
`write`). The `plans` toolset (6 tools) is never enabled; the read extras, the FE result extras, and
the unimplemented design and view tools are not served in v1 (second table). Tool facts below come from
`safe-mcp --list-tools --include-unverified` and the tool sources at the pinned commit.
Server classes map to harness classes once: server `fast` and `normal` → harness `call`, server
`long` → harness `long`, and the session-start `safe_get_server_info` → harness `session`; the `Class`
column below names the harness class **[changed: B-691]**.

| Tool | Kind | Effect | Class | Confirm | Read-back / notes |
|---|---|---|---|---|---|
| `safe_get_server_info` | session | read | session | never | running instances, capabilities, plan count; no host needed |
| `safe_get_model_status` | read | read | call | never | identity, path, revision, `dirty`, lock, analysis, units state |
| `safe_check_model` | read | read | call | never | §4.7 issue codes; `dirty` clears after it |
| `safe_reconcile_operation` | session | read | call | never | `applied`, `partial` (with missing), `not_applied`, with evidence |
| `safe_list_stories` | read | read | call | never | empty on footing models (L9) |
| `safe_list_grids` | read | read | call | never | `model.grid_system/1` |
| `safe_list_joints` | read | read | call | never | `harness.model_points/1` |
| `safe_list_frames` | read | read | call | never | `model.frame_placements/1`, `kind: other` |
| `safe_list_areas` | read | read | call | never | `model.area_placements/1` |
| `safe_list_materials` | read | read | call | never | `model.materials/1` (AC11) |
| `safe_list_frame_sections` | read | read | call | never | ground-beam sections |
| `safe_list_area_sections` | read | read | call | never | `model.sections/1` (AC11) |
| `safe_list_spring_properties` | read | read | call | never | `harness.safe_soil_supports/1` (AC12) |
| `safe_list_load_patterns` | read | read | call | never | `model.load_set/1` |
| `safe_list_load_cases` | read | read | call | never | `model.load_set/1` |
| `safe_list_load_combinations` | read | read | call | never | `model.load_set/1` |
| `safe_list_groups` | read | read | call | never | per-footing groups (SG-6 route) |
| `safe_list_tendons` | read | read | call | never | helper: read-back of tendon writes (evidence only; no tendon kind in v1) |
| `safe_list_design_strips` | read | read | call | never | helper: read-back of `safe_define_design_strips` when verified (G5) |
| `safe_get_frame_details` | read | read | call | never | helper: read-back of frame assignments (releases, offsets, modifiers) |
| `safe_get_area_details` | read | read | call | never | helper: vertices, spring assignment; read-back of moves |
| `safe_get_assigned_loads` | read | read | call | never | helper: read-back of every load write (AC17) |
| `safe_create_model` | session | write | call | approved | `InitializeNewModel` then `NewBlank` (SG-1) |
| `safe_open_model` | session | read | call | never | `.FDB` only; working copy and restore |
| `safe_save_model` | session | write | call | approved | `confirm` on overwrite; reports `saved_to` and whether results survived |
| `safe_save_model_as` | session | write | call | approved | lineage copy; `derived_from` recorded |
| `safe_close_model` | session | read | call | never | model replaced by blank untitled (no close-without-new); instance untouched |
| `safe_export_model` | read | read | call | never | F2K text export for owner diagnosis; no F2K import exists (G3) |
| `safe_define_stories` | write | write | call | approved | read-back `safe_list_stories` |
| `safe_add_grid_systems` | write | write | call | approved | read-back `safe_list_grids` |
| `safe_define_materials` | write | write | call | approved | read-back `safe_list_materials` |
| `safe_define_frame_sections` | write | write | call | approved | read-back `safe_list_frame_sections` |
| `safe_define_frame_section_reinforcement` | write | write | call | approved | read-back frame details |
| `safe_define_area_sections` | write | write | call | approved | slab/drop/stiff/mat/footing/ribbed/waffle (SG-2); read-back `safe_list_area_sections` |
| `safe_define_tendon_sections` | write | write | call | approved | helper read-back `safe_list_tendons` |
| `safe_define_spring_properties` | write | write | call | approved | nonlinearity enum explicit (SG-3); read-back `safe_list_spring_properties` |
| `safe_define_load_patterns` | write | write | call | approved | native types incl. `SuperDead`; read-back `safe_list_load_patterns` |
| `safe_define_load_cases` | write | write | call | approved | read-back `safe_list_load_cases` |
| `safe_define_load_combinations` | write | write | call | approved | `linear_add`, `envelope`, `abs_add`, `srss`, `range_add`; read-back `safe_list_load_combinations` |
| `safe_define_groups` | write | write | call | approved | read-back `safe_list_groups` |
| `safe_define_design_strips` | write | write | call | approved | coverage pending V-16 (G5); served, read back from strips list when verified (L-phase) |
| `safe_delete_definitions` | write | write | call | approved | refuses referenced definitions with `CONFLICT`; delete always asks |
| `safe_set_analysis_options` | write | write | call | approved | `two_d_only` etc.; field-level merge |
| `safe_add_joints` | write | write | call | approved | global mm coords; read-back `safe_list_joints` |
| `safe_add_frames` | write | write | call | approved | read-back `safe_list_frames` |
| `safe_add_areas` | write | write | call | approved | at `z = 0` only, else `OUT_OF_RANGE`; read-back `safe_list_areas` |
| `safe_add_tendons` | write | write | call | approved | helper read-back `safe_list_tendons` |
| `safe_move_objects` | write | write | call | approved | delete + re-add with restored assignments, declared in the changeset (SG-4); in-place moves need `confirm` |
| `safe_delete_objects` | write | write | call | approved | `confirm`; delete always asks |
| `safe_assign_frame_sections` | write | write | call | approved | read-back `safe_list_frames` |
| `safe_assign_area_sections` | write | write | call | approved | read-back `safe_list_areas` |
| `safe_assign_area_springs` | write | write | call | approved | (SG-3); read-back `safe_get_area_details` |
| `safe_assign_frame_releases` | write | write | call | approved | helper read-back `safe_get_frame_details` |
| `safe_assign_frame_end_offsets` | write | write | call | approved | helper read-back `safe_get_frame_details` |
| `safe_assign_frame_insertion_points` | write | write | call | approved | helper read-back `safe_get_frame_details` |
| `safe_assign_frame_modifiers` | write | write | call | approved | helper read-back `safe_get_frame_details` |
| `safe_assign_area_modifiers` | write | write | call | approved | read-back `safe_get_area_details` |
| `safe_assign_area_openings` | write | write | call | approved | read-back `safe_get_area_details` |
| `safe_assign_restraints` | write | write | call | approved | read-back `safe_list_joints` |
| `safe_assign_joint_springs` | write | write | call | approved | read-back `safe_list_joints` |
| `safe_assign_line_springs` | write | write | call | approved | helper read-back `safe_get_frame_details` / `safe_get_area_details` |
| `safe_assign_groups` | write | write | call | approved | read-back `safe_list_groups` |
| `safe_assign_tendon_properties` | write | write | call | approved | helper read-back `safe_list_tendons` |
| `safe_assign_joint_loads` | write | write | call | approved | batches to 500; zero clears; `x_dim_mm`, `y_dim_mm` (AC14, AC15) |
| `safe_assign_frame_loads` | write | write | call | approved | typed directions; v1 serves gravity (H-G2 closed-for-SAFE, §11) |
| `safe_assign_area_loads` | write | write | call | approved | gravity default (code 10), `+z` code 6 explicit |
| `safe_assign_tendon_loads` | write | write | call | approved | coverage pending V-15 (G4); served, reconciled when verified |
| `safe_delete_loads` | write | write | call | approved | `confirm`; delete always asks |
| `safe_set_run_cases` | write | write | call | approved | read-back `safe_get_analysis_status` |
| `safe_run_analysis` | analysis | write | long | approved | `SetRunCaseFlag` all then run; `wait` true; saves file, locks (AC19) |
| `safe_get_analysis_status` | read | read | call | never | raw codes 1–4, lock state, currency |
| `safe_get_analysis_messages` | read | read | call | never | `harness.safe_analysis_messages/1` **[added]** (raw host output, never a verdict) |
| `safe_delete_analysis_results` | write | write | call | approved | unlock; discards results (ADR-0031 step) |
| `safe_get_base_reactions` | read | read | call | never | explicit cases; `harness.base_reactions/1` (AC21) |
| `safe_get_joint_reactions` | read | read | call | never | explicit cases; `forces.joint_reactions/1` (AC21) |
| `safe_get_soil_pressures` | read | read | call | never | explicit cases; `harness.safe_soil_pressures/1` (AC20) |
| `safe_list_tables` | read | read | call | never | diagnosis only; never a workflow table API |
| `safe_get_table_fields` | read | read | call | never | diagnosis only |
| `safe_read_table` | read | read | call | never | diagnosis and table-backed read-back only; no table-write tool exists (D-03) |

Not served in v1 (unlisted tools are refused per AC3):

| Tool | Reason |
|---|---|
| `safe_check_plan`, `safe_run_plan`, `safe_save_plan`, `safe_list_plans`, `safe_get_plan`, `safe_delete_plan` | `plans` toolset: the engine owns orchestration (Q6) |
| `safe_get_joint_connectivity`, `safe_get_selection` | Read extras: no workflow step or read-back needs them yet |
| `safe_get_frame_forces`, `safe_get_frame_joint_forces`, `safe_get_area_forces`, `safe_get_area_stresses`, `safe_get_strip_forces`, `safe_get_joint_displacements` | FE result extras: served when a workflow names them (SG-9 remainder, G6) |
| host design and view tools (PLAN §11.2, §13.4) | Not implemented by the server (M5, M6; G1, G2) |

### 4.4 HostPort operations and the model-state reader

The footing workflow needs the same steps as 0008 §4.2, on the new tools:

| # | Step | Tools (class) | Neutral kind or result |
|---|---|---|---|
| 1 | Server build | `safe_get_server_info`, `tools/list` | §4.1 fingerprint |
| 2 | Working copy of the engineer's SAFE model | `safe_open_model`, `safe_save_model_as` with a new path | `HostPort.working_copy`; never on an instance the run did not launch |
| 3 | Read the model | below | `model.*`, `harness.*` kinds |
| 4 | Column loads in | `safe_assign_joint_loads`, `safe_define_load_patterns`, `safe_define_load_combinations`, `safe_delete_definitions`, `safe_delete_loads` | input `harness.joint_loads/1` (§4.5) |
| 5 | Read back and check | `safe_get_assigned_loads`, `safe_get_area_details`, `safe_check_model` | `issues.model_check/1` |
| 6 | Save, analysis | `safe_save_model`, `safe_run_analysis` (long), `safe_get_analysis_status` | `harness.csi_analysis_run/1`, `harness.safe_analysis_status/1` **[added]** |
| 7 | Results | `safe_get_soil_pressures`, `safe_get_base_reactions`, `safe_get_joint_reactions` | §4.6 |
| 8 | Slab design and punching | none (server M5) | gap G1 |
| 9 | Unlock for the next iteration | `safe_delete_analysis_results` (ADR-0031) | approved step |

The column loads still come from the analysed ETABS model exactly as in 0008 §4.2: the harness calc
matches ETABS base joints to SAFE joints and turns reactions into loads; the adapter never flips a
sign, matches a joint, or invents a tolerance. The footing areas keep the prepared geometry (no
workflow resize; `safe_move_objects` is allowlisted for owner-driven steps and later workflows, not for
the cross-check).

Model-state reader (read tools of §4.3, all paged; a page with `complete: false` is `LIMIT_EXCEEDED`
per AC10):

| Kind | Source |
|---|---|
| `model.grid_system/1` | `safe_list_grids` (Cartesian systems), as 0002 |
| `harness.model_points/1` | `safe_list_joints`: `points`: list of `{name, x_mm, y_mm, z_mm}` |
| `model.area_placements/1` | `safe_list_areas` (`points`, `section`); `kind` is `slab` for every area |
| `model.frame_placements/1` | `safe_list_frames` (`points`, `section`); `kind: other` |
| `model.sections/1`, `model.materials/1` | AC11 lists |
| `model.load_set/1` | `safe_list_load_patterns`, `safe_list_load_cases`, `safe_list_load_combinations`; `frame_loads` and `area_loads` are not read in v1 |
| `harness.joint_loads/1` | `safe_get_assigned_loads` for points (present boundary units, labelled by `safe_get_model_status`) |
| `harness.safe_soil_supports/1` | `safe_list_spring_properties` plus `safe_list_areas` spring assignments (AC12) |
| status `harness.csi_model_status/1` | `safe_get_model_status`: `model_id`, `model_revision`, `dirty`, `locked`, `analysis_current`, `units_verified`, file base name only |

`safe_list_stories` is read and carried when the model has stories; a footing model has none and the
reader yields an empty list (L9). The fingerprint is `sha256(canonical_json(...))` over the payloads in
the boundary units used for the reads, sorted by name, plus object counts (0002 §4.6.4, unchanged).
Edit kinds of v1 (each changes the fingerprint, property test AC9): assign an area or frame section,
add a load pattern, add or replace a combination, delete a combination or definition, set or delete a
joint load, define or assign a spring, move an area, set run cases. `model_id` and `revision` come from
the harness identity store (ADR-0032); the server's `model_id`/`model_revision` in
`provenance.host` are evidence of the same lineage, never the authority.

### 4.5 Edits and reconciliation

Import of a `harness.joint_loads/1` payload = batches of at most 500 rows in `(joint, pattern)` order
through `safe_assign_joint_loads` (server batch rule, PLAN §6.1 rule 4), one adapter `op_id` per call,
passed through to the server. The provenance holds the reference, not the values. An all-zero row
clears that joint-pattern load (server rule; warning `ZERO_LOAD_CLEARED` **[added]** replaces 0008's
`ZERO_LOAD_SKIPPED`). Validation of all rows precedes the first send; a missing joint or pattern is
`NOT_FOUND` before any write. `x_dim_mm` and `y_dim_mm` ride on the same call (SG-7 closed); the
read-back compares them.

Reconciliation keeps the harness rules of 0002 §4.5.7 (ledger pre-images, row-by-row decisions,
`unknown` for long tools without proof of end, H-G7 inherited as G8) and adds the server's answer as
first evidence: `safe_reconcile_operation(op_id)` returns `applied`, `partial` (naming the missing
items, which the adapter maps back to rows), or `not_applied` with the host evidence, and the adapter
then applies its read-back rules per row. No row is repeated before its answer (AC18). `dry_run`
previews a batch without touching the model; the run path does not use it (approval previews come from
the descriptors as today), it serves owner diagnosis (Q4).

### 4.6 Analysis, results, and calculation reads

- **Analysis.** `safe_run_analysis` (`wait: true`; the server's `SetRunCaseFlag("", true, true)` runs
  first inside the tool) on the `long` class after the engine's save; the reply's `saved_to` is
  recorded, the model is `locked` with current results, and the harness writes its `wrote` mark so the
  next state is not misread as an outside edit (0002 Q10 pattern). Status codes 1–4 stay raw.
  `safe_delete_analysis_results` is the ADR-0031 unlock step (approved, always asks).
- **Soil pressures.** `safe_get_soil_pressures` with an explicit case list, optional group or footing
  filter, joined across pages only when every page is `complete`. Each row carries `area`, `joint`,
  `spring`, `load_case`, `step_type`, `ks_kN_m3`, `u3_mm`, `pressure_kPa`, `nonlinearity`; the formula
  is the server's (`pressure_kPa = -ks * (u3_mm / 1000)`, PLAN §11.2, kind source tag
  `computed_from_spring_ks_and_joint_u3`). No column guessing replaces the 0008 candidate map: the
  reply is schema-typed, `field_map_status` is pinned to `"reference"` with that meaning (Q5), and the
  key uniqueness rule is (`area`, `joint`, `case`, `step_type`). No absolute value is taken, no
  envelope is computed by the adapter. `sign_convention` stays `host_unconfirmed/1` until L7.
- **Base and joint reactions.** `safe_get_base_reactions` → `harness.base_reactions/1` (`rows` with
  `case`, `FX_kN` … `MZ_kNm`, plus centroid `centroid_x_mm`, `centroid_y_mm` as evidence;
  `moment_reference: "host_unconfirmed/1"`), `safe_get_joint_reactions` →
  `forces.joint_reactions/1`, both in canonical units. The equilibrium comparison stays a harness calc
  with a basis tolerance (0008 §4.6, unchanged).
- **Messages.** `safe_get_analysis_messages` → `harness.safe_analysis_messages/1` **[added]** (raw
  host output, never a verdict).

### 4.7 Error mapping

Server codes are the contract codes (source: `src/safe_mcp/kinds/envelope.py`; contract:
`packages/eng-contract/src/eng_contract/errors.py`), so the mapping is 1:1 except the preconditions:

| Server reply | Contract code | Fields / rule |
|---|---|---|
| `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `UNIT_MISMATCH`, `NOT_FOUND`, `CONFLICT`, `CONFIRMATION_REQUIRED`, `LIMIT_EXCEEDED` | same code | `field` / `received` as the server names them |
| `HOST_NOT_CONNECTED`, `HOST_BUSY`, `HOST_WEDGED`, `HOST_LOCKED`, `HOST_ERROR` | same code | retry rules per contract §8 (04 §8.1); `HOST_ERROR` keeps `host_code` and `host_method` |
| `TIMEOUT_NO_EFFECT` | same code | read retried by the engine (`always`) |
| `TIMEOUT_UNKNOWN_OUTCOME` | same code | reconcile first (§4.5); re-run is the engineer's journaled retry |
| `NOT_SUPPORTED_BY_VERSION` | same code | unserved-on-this-version tools (G1, G2, G4, G5) |
| `INTERNAL` | same code | new `incident_id`; evidence stored |
| `PRECONDITION_FAILED` (`model_unlocked`) | interim `HOST_LOCKED`; after ADR-0031 `PRECONDITION_FAILED` (`model_unlocked`) | never retried; certain not-applied (0002 §4.5.5 pattern) |
| `PRECONDITION_FAILED` (`host_owned`) | interim `CONFLICT`; after ADR-0031 `PRECONDITION_FAILED` (`server_owned_instance`) | the harness never attaches for runs, so this fires only on misconfiguration |
| `PRECONDITION_FAILED` (`model_path_ascii`) | interim `INVALID_ARGUMENT` (`field: model`); after the contract minor `PRECONDITION_FAILED` (`model_path_ascii`) | Q3 |
| `PRECONDITION_FAILED` (`model_open`, `model_saved`, `analysis_current`, `units_verified`, `local_workspace`) | same code and name | 1:1 |
| `PRECONDITION_FAILED` (`host_visible`) | unreachable with the v1 allowlist (no view tool); if ever seen, `INTERNAL` with an `incident_id` | named so a future view task cannot silently inherit it |
| `PARTIAL_DATA`, `MODEL_CHANGED_OUTSIDE`, `HOST_WARNING`, `DEPRECATED` | contract warnings | `complete: false` payloads are never stored (AC10, AC13) |

The original code and message are kept in the stored failure evidence (never a summary beyond 2000
characters). No Sasaah-specific rows (`no_target`, `target_disconnected`, `com_worker_recycled`,
`csi_error`) exist on this path; the trigger they carried is gone (§1).

`check_model` keeps the harness issue kind `issues.model_check/1` and maps the server findings
(PLAN §12): `AREA_WITHOUT_SECTION` / `FRAME_WITHOUT_SECTION` → `SECTION_UNDEFINED`,
`COMBINATION_MISSING_REFERENCE` → `COMBO_REFERENCE_MISSING`, locked → `MODEL_LOCKED` (info),
plus the harness-only read-back (`READBACK_MISMATCH`, `READBACK_UNAVAILABLE`) and
`AREA_WITHOUT_SOIL_SUPPORT` (warning, 0008 §4.7, kept: a footing area whose spring is `None`).
`AREA_NOT_AT_BASE` (error), `AREA_UNLABELED` (error), `SLAB_WITHOUT_SUPPORT` (error),
`SPRING_TENSION_ONLY` (warning), `ANALYSIS_NOT_2D` (info), `AREA_LOAD_UPWARD` (warning),
`JOINT_LOAD_WITHOUT_COLUMN_DIMS` (info), `AREA_OVERLAP` (warning), `JOINT_DUPLICATE` /
`FRAME_ZERO_LENGTH` (error), `COLUMN_NOT_ON_SLAB` (warning), `ANALYSIS_WARNING` /
`ANALYSIS_INSTABILITY` (warning/error), `UNIT_STATE_UNKNOWN` (error), `MODEL_PATH_NOT_ASCII`
(warning) are carried with the server's severity and code unchanged alongside the harness codes.

### 4.8 Record mode, recorded-reply fakes and synthetic fakes

`RecordMode` wraps the process transport of the session exactly as in 0002 §4.8.1 (it is
server-neutral: request and reply JSON per `tools/list` and `tools/call`). Sanitizing gains the SAFE
habits: `<model-N>.FDB` placeholders, and `run_dir` mapping as before. Recordings live under
`acceptance/recordings/safe-mcp-<server_commit[:12]>/` **[changed: B-691]** with a `manifest.json` listing the adapter, the
commit, the lock hash, the tool fingerprint, and the harness version. The owner reviews every file for
client, project, and person names before commit (free text cannot be sanitized mechanically).

Contract tests run every recorded reply through the adapter (parse, map, envelope, kinds) and compare
the recorded `tools/list` fingerprint with the allowlist's (AC26). Until the owner commits recordings,
`fingerprint_source` stays `output-schema` and the source of truth is the server's `outputSchema`s
(AC26 second test). The harness-owned SAFE fake (§4.9 of the plan, Q2) serves the recorded shapes from
`tests/fakes/safe_mcp/` (plan task T2, Q2).

### 4.9 `eng-harness doctor`

The checks of 0002 §4.9, adapted:

| Check | How |
|---|---|
| uv and Python | `uv --version` on PATH; CPython 3.14 (ADR-0028 §5) |
| Server source and lock | the checkout exists; `git rev-parse HEAD` equals `build.server_commit`; `uv.lock` hash equals `build.uv_lock_sha256`; `--version` equals `build.version` **[changed: B-691]** |
| Tool-list fingerprints | starts each role briefly (no host program is launched; only `tools/list` with the role's flags and `--include-unverified`), compares with the allowlist; reports `include_unverified`, `host_mode`, enabled toolsets, and the `HOST_WARNING` of an untested server version from `safe_get_server_info` |
| Installed host programs | `install_dirs` plus the running instances `safe_get_server_info` reports; no registry probe (0008 H-G6 stands) |
| Integrity level, workspace, timeouts, lock directory, unreleased tools | as 0002 §4.9 (the `single`-topology warning always prints for this adapter) |

### 4.10 What happens to today's SAFE adapter

The CSI adapter path for SAFE (`products/_safe*.py`, `_safe_tables.toml`, the SAFE entries of
`adapters/csi/_allowlist.toml`, `[servers.csi_safe]`) is retired after the owner's live check passes
(lead recommendation; plan task T9, AC25): its entries are removed, a SAFE product on the CSI adapter
is refused, and the 0008 suite keeps covering ETABS and SAP2000. No workflow spec changes: every kind
name of 0008 stays valid on the new path; the two payload notes of §4.6 (`field_map_status` pinned to
`"reference"`, `ZERO_LOAD_CLEARED`) are the only semantic deltas, and both are additive to the kinds.

### 4.11 ToolPort serving (`SafeToolPort`) **[added: B-735]**

`SafeToolPort` serves the §4.3 tools the footing cross-check calls through `ctx.tool`, in the pattern of
`EtabsToolPort` (`adapters/etabs_mcp/_tools.py`: the arg models, the builders and the readers): writes run with the
T6 ledger `op_id` and the T7 read-back and reconcile; `safe_run_analysis` runs on the long class after the engine's
save; result reads join pages only when every page is `complete`. The merged `_edits.py`, `_checks.py`,
`_reconcile.py`, `_analysis.py` and `_results.py` are reused, never reimplemented. The allowlist gains one entry per
served tool and the fingerprint is re-pinned; plan T1's exact-set test `test_core_and_file_entries` is extended by
plan task T14 with the new entries.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `FX_kN`, `FY_kN`, `FZ_kN` (joint load) | float | kN | finite | yes, engineering quantity | the footing workflow's calc |
| `MX_kNm`, `MY_kNm`, `MZ_kNm` | float | kN.m | finite | yes, engineering quantity | same |
| `punch_x_mm`, `punch_y_mm` | float | mm | > 0 | written now (SG-7 closed; was read-only in 0008) | model, then the workflow |
| `thickness_mm` (read) | float | mm | > 0 | n/a | model |
| `pressure_kPa` (read) | float | kPa | finite | n/a | model (computed `-ks * Uz`) |
| `u3_kN_m3` (read) | float | kN/m3 | finite | n/a | model (0008 Q3 stays open: no contract quantity kind yet) |
| `call_timeout_s`, `client_grace_s` (harness) and the server `--timeout-fast`, `--timeout-normal`, `--timeout-long` values in `args` | int | s | ≥ 1 | no | `harness.toml`, required, no default (0002 §4.2) **[changed: B-691]** |
| `checks.readback_relative_tolerance_ratio` | float | 1 | > 0 | basis field | design basis (0002 G-2) |
| Outputs | envelopes of the kinds in §4.4 and §4.6 | canonical | — | — | adapter |

## 6. Errors

| Condition | Code | Fields |
|---|---|---|
| Product of the model file unknown | `INVALID_ARGUMENT` | `field: model` |
| Tool not on the allowlist; unserved, escape-hatch, or plans tool | `INVALID_ARGUMENT` | `field: tool` |
| Server replies, timeouts, wedge, second process on one instance | §4.7 | as tabled |
| Joint or pattern of a load row missing | `NOT_FOUND` | `field` names the row |
| Repeated `op_id` with different inputs | `CONFLICT` | `op_id` |
| File changed on disk at save; definition still referenced at delete | `CONFLICT` | path / users |
| Destructive tool without approval | `CONFIRMATION_REQUIRED` | tool |
| Paged read incomplete | `LIMIT_EXCEEDED` | `received` |
| Written load differs from the read-back, punching dimension changed unexpectedly | `READBACK_MISMATCH` (issue) | subject joint |
| Gap G1 to G9 | `NotImplementedGap` (`NOT_IMPLEMENTED`) | gap id |
| Reply shape mismatch; invented result | `HOST_ERROR` (`UNEXPECTED_REPLY`, `OFFLINE_STUB`) | `host_method` |
| Model in a `Ton_*` unit system | `UNIT_MISMATCH` (`UnitGapError`) | `received` |
| Launched instance not identified | `CONFLICT` | message |
| Host instance driven by another engine | `HOST_LOCKED` | message names the run |
| Server source, lock, or fingerprint mismatch | `ServerCheck.ok` false → engine `SERVER_CHECK_FAILED` | `reason` |
| Configuration invalid or forbidden | `ConfigError` (before any run) | key |

## 7. Non-goals

- Any SAFE server code; bridge targets; the footing-design tool as an adapter tool (0008 Q4 stands).
- The footing workflow, the block `footing_safe_cross_check`, the calc that turns ETABS reactions into
  footing loads, the equilibrium check, and every code-pack check.
- Host slab design and punching results, strips, FE forces, views, F2K import (gaps §11).
- SAP2000 and ETABS on this adapter (their servers are separate work items B-680 and B-682; their CSI
  paths stay until their own live checks pass).
- Scripts, generic invoke, table writes, `safe_run_plan` as a workaround, or any escape hatch in any
  form and as a workaround for any gap.
- Setting the SAFE design code: the engineer's model carries it; whether a host result is comparable
  with a code-pack result is the workflow's question (0008 §7, unchanged).
- A verdict from a `candidate` map: there is no candidate map on this path (§4.6).

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| Wrong sign or axes of pressures or reactions read from SAFE | R1 | No sign flip in the adapter; `host_unconfirmed/1` conventions; read-back equality; local checks L7, L8 |
| A load lands 1000 times too large or small (units) | R1 | Boundary-unit conversion in one place; `LIMIT_EXCEEDED` never partial; read-back of every load |
| A load replace silently changes the punching dimensions | R1 | Before/after comparison of `x_dim_mm`, `y_dim_mm` (AC17) |
| A second server process binds the same instance | R1 | Single topology by configuration (AC5); the server refuses with `HOST_LOCKED` |
| An unverified tool runs live before acceptance records exist | R1 | `--include-unverified` is explicit in the role flags; commit+lock+fingerprint stop drift; the owner accepts the risk at L0 (Q1) |
| A `safe-mcp` behavior change behind an unchanged schema passes the fingerprint | R1 | Source commit and lock hash beside the fingerprint (AC4) |
| The server's op log and the harness ledger disagree after a crash | R1 | Ledger authoritative; server reconcile is evidence; crash matrix (AC24) |
| Sasaah SAFE behavior assumed where the server differs | R1 | Field-name rule from PLAN §18.1; fidelity test against recordings (AC26) |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1 to AC4, AC11 to AC13, AC22, AC25 | Unit | `tests/unit/` |
| AC3, AC4, AC26 | Contract (output schemas, recordings; markers `synthetic`, `recorded`) | `tests/contract/` |
| AC4 (stop), AC5 to AC10, AC14 to AC21, AC23 | Fake-host workflow (real engine, real fake-server process) | `tests/workflow/` |
| AC24 (crash matrix) | Replay | `tests/replay/` |
| AC9 (fingerprint) | Property (Hypothesis, derandomized in CI) | `tests/property/` |

No golden engineering tests: the adapter computes no engineering value (conversions are the contract's).
Coverage floors 85% line and 75% branch (process/05 §2); mutation testing on `adapters/safe_mcp/_edits.py`,
`_reconcile.py` and the read-back rules (R1).

## 10. Version impact

Part of `eng-harness` 0.1.0. A new adapter package `adapters/safe_mcp/` and its allowlist with a new
header shape (`server_commit`, `uv_lock_sha256`, `version`) **[changed: B-691]**; two new harness kinds (`harness.safe_analysis_status/1`,
`harness.safe_analysis_messages/1`); additive optional evidence fields on the soil-pressure rows
(`ks_kN_m3`, `u3_mm`, `spring`, `nonlinearity`); a new warning `ZERO_LOAD_CLEARED`; the interim
precondition mappings of §4.7 (a minor with a changelog entry; the final mappings need the
`eng-contract` minor of Q3 and the accepted ADR-0031). `eng-contract` is unchanged by this spec.

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Single topology only (the server lock forbids a second process on one instance) and explicit `--include-unverified` until acceptance records exist | Owner | Accept: the lock (PLAN §6.3) forces it; the commit+lock+fingerprint check (AC4) is the drift guard meanwhile, and the doctor surfaces the `HOST_WARNING` |
| Q2 | Test double without the host program: the `safe-mcp` fake host as a development dependency, or a harness-owned fake under `tests/fakes/` | Owner | Harness-owned fake from the documented replies and `outputSchema`s, with committed `safe-mcp` recordings as its fidelity oracle; the dev-dependency needs a package ADR, couples CI to another checkout, and drifts with its fake |
| Q3 | Contract precondition names the server already emits: `model_unlocked` (ADR-0031 proposes it), `model_path_ascii`, `host_owned` → `server_owned_instance` (ADR-0031 proposes it) | Owner | `eng-contract` minor adding the three names (with ADR-0031 accepted); interim mappings of §4.7 meanwhile |
| Q4 | `dry_run` in the run path (approval previews from the server instead of the descriptors) | Owner | Not in v1: previews come from the descriptors as today; `dry_run` serves owner diagnosis |
| Q5 | `field_map_status` on soil pressures (spec 0010 AC26 refuses verdicts from `candidate` maps) | Owner | Pin `"reference"` with the typed-schema meaning (§4.6); the footing spec simplifies the guard in its own work item, not here |
| Q6 | `plans` toolset (the server's loops and saved plans) | Owner | Never enabled: the engine owns orchestration; a plan step is still one typed call each |
| Q7 | Backup duplication (server pre-write backup plus harness working copy) | Owner | Keep both: different layers (host file vs run folder) |
| Q8 | 0008 Q3 (subgrade-modulus quantity kind), Q4 (footing-design tool), Q5 (prepared model route), 0002 H-G4, H-G6, H-G9 | Owner | As decided in 0008 and 0002; unchanged by this spec |
| G1 | Host slab design run and punching/flexure output (server M5 `host_design`, unimplemented) | Owner | Plan task T8 starts only after the server ships the toolset and the owner records them; SG-5 moves here |
| G2 | Views and capture (server M6 `view`, unimplemented) | Owner | Later work item; the harness needs no view for the footing cross-check |
| G3 | F2K import (server V-18 open; export works) | Owner | Prepared `.FDB` stays the route (0008 Q5) |
| G4 | Tendon loads (server V-15 pending) | Owner | Served but unreconciled until verified; no workflow needs them |
| G5 | Design-strip definition (server V-16 pending) | Owner | Served; read back when verified |
| G6 | FE result extras (frame/area forces, stresses, strip forces, displacements on the harness side) | Owner | Served when a workflow names them; soil pressures cover the cross-check |
| G7 | Read extras (`safe_get_joint_connectivity`, `safe_get_selection`) | Owner | Served when a step needs them |
| G8 | No proof that a host call abandoned at a timeout has ended (0002 H-G7, inherited) | Owner | Long tools reconcile `unknown`; re-run is the engineer's journaled retry |
| G9 | Operation on an untested server version (server falls back with `HOST_WARNING`) | Owner | L0 decision; refused outright if the owner prefers, by a one-line config rule |
| G10 | **[added: B-702]** `safe_list_materials` returns no concrete strength (`fc`) at the pinned commit, so the reader cannot build a concrete `model.materials/1` entry from the server | Owner | Either safe-mcp adds the strength to its material payload (recommended: the server already reads the material from the host), or the footing workflow takes `fc` from the design basis for SAFE and the reader stays as it is; until then concrete rows are omitted with `MATERIAL_VALUE_OMITTED` and the live check L5 confirms the payload |
| A1 | **[added]** `adapters/safe_mcp/` package; allowlist header (`server_commit`, `uv_lock_sha256`, `version`, `fingerprint_source`); harness `timeout_class` words `session`, `call`, `long` (server classes mapped in §4.3) **[changed: B-691]**; `units: boundary`; harness kinds `harness.safe_analysis_status/1`, `harness.safe_analysis_messages/1`; warning `ZERO_LOAD_CLEARED` | Owner | Accept with this spec |
| C1 | Conflict: 06 §8 lists soil supports, punching output and strip results as SAFE tools; `sasaah-csi-mcp` has none of them, `safe-mcp` has all but the design output (M5) | Owner | This spec follows the server; 06 §8 is met except design output (G1) |
| C2 | Conflict: 0008 C2 (Sasaah `csi_new_model` fails on SAFE while the footing tool builds one) | Owner | Resolved: `safe_create_model` (`InitializeNewModel` then `NewBlank`, PLAN §16.2) is the supported sequence |
| C3 | Conflict: 0008 C3 (ACI 318-14 scope vs a host design result) | Owner | Unchanged: no host design result is compared with a code-pack result (G1) |

## 12. Needs local test

Listed in `docs/local-testing.md` by the plan (no host program runs in CI), on a copy of a footing
model, SAFE 22:

- L0. Pin the server: the exact `safe-mcp` commit and `uv.lock` hash the adapter is tested with; the
  owner's acceptance of explicit `--include-unverified` operation until acceptance records exist (Q1,
  Q9).
- L1. `--host-mode launch` hidden: the pid the reply names, the SAFE parent process, survival after
  the server job closes, and session close exiting the launched instance.
- L2. `safe_open_model` and `safe_save_model` / `safe_save_model_as` on a `.FDB`: the `saved_to`
  path, the hash change after a save, the files a SAFE model keeps next to it, whether results survive
  a save, `CONFLICT` on a changed file; copy hash equality; what `companion_globs` must list.
- L3. `safe_create_model` on a copy folder (SG-1 sequence, PLAN §19 V-19 blank-model content).
- L4. The live `tools/list` fingerprint of the allowlisted set, `safe_get_server_info` (running
  instances, capabilities, `HOST_WARNING` state), and the server version string.
- L5. The reply fields of every mapped tool in §4.3 and §4.4 (state lists, assigned loads, soil
  pressures with `ks`, `u3`, `spring`, reactions with centroid, analysis status codes), recorded.
- L6. Soil-pressure paging and filters (group, footing area) on a model of about 30 footings; whether
  Max/Min rows of envelope and multi-step cases stay key-unique under the (area, joint, case,
  step_type) rule.
- L7. Sign of `u3_mm` and pressure; sign and moment reference of base and joint reactions (0008 Q6,
  narrowed: the formula is fixed, only the sign reading is confirmed).
- L8. `safe_assign_joint_loads`: batch replace semantics, zero-row clearing, `x_dim_mm` / `y_dim_mm`
  write and read-back, units handling, and the assigned-loads read-back (SG-7, SG-8).
- L9. `safe_list_stories`, `safe_list_grids`, `safe_list_frames` on a footing model (empty vs absent).
- L10. `safe_run_analysis`: duration for a footing model (sizes the `--timeout-long` `args` value) **[changed: B-691]**, the save the tool
  performs, `locked` afterwards, `safe_delete_analysis_results`, the proof-of-end question (G8).
- L11. `model_path_ascii`: an Arabic-path copy refused before any call; the warning on a non-ASCII
  sibling path.
- L12. A server `timeout` during a write and during an analysis, units-guard restore and verify,
  `safe_reconcile_operation` for each outcome, and `HOST_WEDGED` until the stuck call returns.
- L13. `close_started` on a hidden and on a visible launched instance; the `left_open.json` entry.
- L14. Record mode on a SAFE copy; the owner's review of the recordings before commit.
- L15. Two engines, one instance: the harness lock refuses the second; two server processes, one
  instance: the server refuses with `HOST_LOCKED` (AC5).
