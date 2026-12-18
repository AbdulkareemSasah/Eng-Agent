---
id: spec-0021-dxf-mcp-adapter
issue: "B-687"
status: draft        # draft | approved (approving this file's own pull request)
size: large
risk: [r1]
---

# Spec 0021: eng-harness, DXF and DWG drawings through the `dxf-mcp` adapter

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec adds DXF and DWG drawing access on the owner's `dxf-mcp` server as the drawing-file adapter
beside the CLI adapter of [spec 0002](0002-servers-and-adapters.md) ("0002 §n"), under
[ADR-0037](../../../../design/docs/adr/0037-host-programs-on-standalone-servers.md).
It follows ADR-0024 only for what stays on the Sasaah CLI tools until this adapter passes its live check.
Tool facts come from a read-only reading of the `dxf-mcp` checkout (`../dxf-mcp/`, read-only): `README.md`,
`PLAN.md` ("PLAN §n"), `docs/tools.md` (generated from the tool registry), `docs/adr/0001-plans-toolset.md`
("D-01", the Eng-Agent note), `SUPPORT.md`, and `src/dxf_mcp/` (`config.py`, `cli.py`, `server.py`,
`registry.py`, `responses.py`, `executor.py`, `tools/read.py`, `tools/file.py`, `tools/convert.py`,
`tools/define.py`, `tools/edit_add.py`, `tools/edit_modify.py`, `tools/export_image.py`, `tools/plans.py`,
`safety/identity.py`, `safety/session.py`, `safety/ledger.py`, `safety/paths.py`, `safety/write_safety.py`,
`host/autocad.py`, `host/oda.py`, `host/fake.py`, `host/port.py`, `host/versions.py`, `drawing/ezdxf_impl.py`,
`drawing/port.py`, `service/units.py`, `service/model_check.py`, `kinds/entities.py`, `versions/*.toml`).
The catalog below was listed by running the `.venv` interpreter's `python -m dxf_mcp --list-tools`
(the `uv run --project` form failed on this machine with a uv-cache access error; same `cli.main` code path).
There is no `--include-unverified` flag on this server. The contract API is
[eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md)
("contract §n"); the engine ports are in [spec 0001](0001-engine.md) ("engine §n"). Everything here that needs
a converter (AutoCAD or ODA) is "needs local test" (§12). Details the architecture leaves open are marked
**[added]** and listed in §11. The house style follows spec 0016, which added ETABS on `etabs-mcp`.

## 1. Problem

No v1 workflow reads a drawing file through a typed adapter. The only drawing path in the harness is the CLI
adapter of 0002 §4.7: the Sasaah `dxf-prep/prepare` and `dxf-prep/inspect` tools for drawing access and the
`etabs-model/build` tool for model creation (0002 AC31, AC32, plan 0002 T16, routed by T19b). That path parses
drawings outside the harness edit cycle, has no typed reads, no unit-suffixed fields, no op ledger and no
reconciliation, and nothing in it consumes a `.dwg` file at all. The owner then decided that every host program
runs through the owner's own standalone servers (ADR-0037, with the owner's words), and named `dxf-mcp` for DXF
"when the harness needs it per ADR-0020". The harness needs it now: the first slice (an engineer's prepared DXF
drawing to an ETABS model, [18-first-slice-dxf-to-etabs.md](../../../../design/docs/architecture/18-first-slice-dxf-to-etabs.md)
§6, [ADR-0020](../../../../design/docs/adr/0020-dxf-reading-as-mcp-server.md)) starts from a drawing, and no
v1 workflow can even open one with typed tools. Until this adapter passes the owner's live check, no workflow
may address a drawing through it, and the CLI adapter keeps serving drawing access unchanged.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0002 framework (config, build check, guard, envelopes, record mode, doctor, crash matrix) | Product- and server-neutral except the host-instance lock, the launch/attach lifecycle and reconciliation by reading | Reused unchanged; this spec replaces only the host lifecycle (there is no host program), the drawing identity and the reconciler (§4) |
| `dxf-mcp` catalog (`docs/tools.md`, generated; verified by `--list-tools`) | 52 tools in seven toolsets; default `core,read,plans`; every length unit-suffixed (`_*_mm`, angles `_deg`); no script runner, free-named API call, generic setter or in-place overwrite (README §boundaries) | The allowlist is chosen tool by tool (§4.3); `plans` is never enabled (D-01) |
| `docs/adr/0001-plans-toolset.md` | Accepted: Eng-Agent keeps its own orchestrator and does NOT enable `plans`; the toolset is caller-composed data only | `plans` refused at load (AC7), same as 0016 |
| `dxf-mcp` safety layer (`safety/identity.py`, `session.py`, `ledger.py`, `paths.py`, `write_safety.py`) | `drawing_id` sessions (cap 8, `LIMIT_EXCEEDED`), file fingerprints, write-ahead op ledger (`ops/<drawing_id>.jsonl`) with `op_id` idempotency, `applied`/`not_applied`/`unknown` reconciliation with file-hash evidence, allowed-dirs path gate | The harness consumes the drawing identity and revision (no ADR-0032 store for drawings), passes its `op_id` through, and stores the server's reconcile report as evidence (§4.6) |
| `dxf-mcp` converter backends (`host/autocad.py`, `oda.py`, `fake.py`, `versions.py`) | DWG is never opened by the engine: `open` on DWG magic raises `is_dwg` directing to `dxf_import_dwg`; conversion is a short-lived subprocess (fixed accoreconsole scripts or ODA argv), auto-discovery win32-only; `fake` backend is explicit-only and test-only | DWG reads go through `dxf_import_dwg` to a DXF working copy; without a detected converter DWG is a gap (DW-1), never a silent failure (§4.4, §11) |
| S-12 inventory and the 0002 gaps (H-G8) | H-G8 names the unrouted `[cli_tools.*]` entries; the DXF start itself lives in 0002 AC31/AC32 and plan 0002 T16/T19b | §11 says which half this adapter replaces after the live recording (drawing reads and routing), and which half stays (`etabs-model/build` until the DXF-to-ETABS workflow) |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Synthetic dxf fake" is the test-only `dxf-mcp` fake of §4.9,
run as a real process over stdio. "Fake-host workflow test" is a test block run by the real engine with the real
`ToolPort` and `HostPort` of this spec against the synthetic fake.

### 3.1 Server configuration and build check

- AC1. Given a `harness.toml` with `[servers.dxf_mcp]` (`adapter = "dxf-mcp"`, absolute entry-point `command`,
  `args` with `--toolsets`, `--dwg-backend`, timeout flags and workspace flags, required `client_grace_s`,
  `max_restarts_per_run`, `shutdown_grace_s`, `build = { server_commit, uv_lock_sha256, version }` **[changed: B-691]**, own
  `host_key`) and `[host_programs.dxf]`, when loaded, then `ServersConfig` holds them; a missing timeout, a
  `plans` toolset, or a missing build field gives `ConfigError` naming the key. Tests:
  `tests/unit/servers/test_config.py::test_dxf_mcp_server_section`, `::test_dxf_mcp_forbidden_options`.
- AC2. Given the pinned build, when the build check runs, then the server `--version`, the repository commit, the
  lock-file hash and the tool-list fingerprint (over the allowlisted `dxf_*` entries, computed per enabled
  toolset from the live `tools/list`) all match and `ServerCheck.ok` is true; any mismatch, or an allowlisted
  tool missing from the live `tools/list`, gives `ok` false with the reason, and the engine stops before any
  write. The `convert` toolset fingerprint is conditional: it is checked only when the live listing carries a
  detected converter, and the detected converter name and version are journaled either way. Tests:
  `tests/unit/servers/test_buildcheck.py::test_dxf_mcp_fingerprint_definition`,
  `::test_dxf_mcp_each_mismatch`, `tests/workflow/servers/test_session.py::test_dxf_mcp_build_mismatch_stops_run`.
- AC3. Given one server section with two roles, when loaded, then `ConfigError`: the open-drawing sessions live in
  the one server process (the 8-drawing store), so only the `single` topology is served. Test:
  `tests/unit/servers/test_config.py::test_dxf_mcp_single_topology`.

### 3.2 Drawing lifecycle and ownership (no host program)

- AC4. Given `[servers.dxf_mcp]` with `--dwg-backend auto`, when the session starts, then the adapter reads
  `dxf_get_server_info` and journals the enabled toolsets and the detected converters (name, version); no host
  instance is launched, attached, locked or closed at any point. Given `dxf_open_drawing` with a `.dxf` path and
  engineer-confirmed `drawing_units`, the adapter records the returned `drawing_id`, file hash, revision and
  confirmed units, and binds the drawing key to them. A second open of the same path reuses the recorded
  `drawing_id`. Tests: `tests/workflow/adapters/test_dxf_session.py::test_info_journaled_no_host`,
  `::test_open_records_identity`.
- AC5. Given a `.dwg` path and a detected converter, when opened, then the adapter converts it with
  `dxf_import_dwg` (verify mode, recorded) to a DXF working copy and opens the copy; the copy's lineage names
  the source `.dwg` hash. Given a `.dwg` path and no detected converter, then the open is refused with
  `NOT_SUPPORTED_BY_VERSION` naming gap DW-1, and nothing is guessed or partially read. Tests:
  `tests/workflow/adapters/test_dxf_session.py::test_dwg_converts_with_converter`,
  `::test_dwg_without_converter_refused`.
- AC6. Given a server `timeout`, backstop, crash or restart, when the next call runs, then the session epoch
  increases and the adapter reopens each drawing the run had open (by absolute path, hash-checked against the
  recorded fingerprint); a hash change gives `CONFLICT` and the drawing is not adopted. The wedge and
  reconciliation rules are those of 0002 §4.5.6. Test:
  `tests/workflow/servers/test_session.py::test_dxf_crash_restart_reopens`.
- AC7. Given the allowlist, when loaded, then every entry has a kind, timeout class, effect, action, units
  handling and canonical argument model; the `plans` toolset is refused at load; a `dxf_*` tool outside the
  allowlist gives `INVALID_ARGUMENT` and nothing is sent. Tests:
  `tests/unit/adapters/test_allowlist.py::test_dxf_entries_complete`,
  `tests/unit/adapters/test_toolport.py::test_dxf_not_allowlisted`.

### 3.3 HostPort and drawing status

- AC8. Given a `.DXF` drawing, when `working_copy` runs, then the copy's hash equals the original's,
  `dxf_open_drawing` opens the copy with the confirmed units, and the identity is `derived_from` the original
  (harness-side record; the server keeps no lineage). Given `dxf_save_drawing_as`, then `confirm` is set, a
  destination equal to the source path gives `CONFLICT` (the server never overwrites in place), and the reply's
  revision and change set are journaled. Tests:
  `tests/workflow/adapters/test_dxf_session_ops.py::test_working_copy_dxf`,
  `::test_save_as_lineage_and_revision`.
- AC9. Given `dxf_get_model_status`, when read, then the harness status carries `drawing_id`, file hash,
  `revision`, `dirty` and confirmed units from the reply; the revision is the server's counter (no harness
  identity store for drawings); staleness and provenance use the hash and revision. A file changed outside the
  server reads `MODEL_CHANGED_OUTSIDE` as a warning and the status is re-read before any write. Test:
  `tests/workflow/adapters/test_dxf_state.py::test_status_identity_and_revision`.
- AC10. Given `dxf_check_model`, when run, then each issue code of §4.4 maps to the harness issue kinds of 0002
  §4.5.8 with the call's `tolerance_mm` and no other tolerance, and the summary validates; `only_new: true`
  returns the delta against the open baseline. Test:
  `tests/workflow/adapters/test_dxf_checks.py::test_check_model_issues`.

### 3.4 Drawing reads

- AC11. Given a drawing in the synthetic fake, when the reader runs, then it produces `geom.drawing_info/1`
  (units, extents, layers, blocks, layouts, text and dimension styles), `geom.entities/1` (typed entities with
  `_*_mm` lengths and `_deg` angles from `dxf_get_entities`), `geom.texts/1` (decoded content with style and
  placement), all validating, with a fingerprint equal for the same state read twice and different after each
  edit kind of §4.6. Tests: `tests/workflow/adapters/test_dxf_state.py::test_kinds_and_fingerprint`,
  `tests/property/test_fingerprint.py::test_dxf_order_independent_and_edit_sensitive`.
- AC12. Given a reply that misses a row the mapping requires, or a value the server omits for an entity the
  engine never serves (uninterpreted coverage: `ACAD_TABLE`, proxy, `DIMENSION`), then the first is
  `HOST_ERROR` (`UNEXPECTED_REPLY`) and the second is left out with an `info` issue. Test:
  `tests/workflow/adapters/test_dxf_state.py::test_missing_and_omitted_fields`.
- AC13. Given each candidate read of §4.5, when run, then the reply becomes the tabled neutral kind with
  canonical millimetre units; table cells arrive decoded only with `decode: true`, otherwise raw with an `info`
  issue. Tests: `tests/workflow/adapters/test_dxf_reads.py::test_table_and_candidates`,
  `::test_differences`.

### 3.5 Edits and reconciliation

- AC14. Given each edit kind of §4.6, when applied, then the canonical arguments map to the tabled `dxf_*` tool
  with `dry_run` first and the same `op_id` the journal holds (the pass-through of §4.6); a batch over the
  5000-item limit is never split by the adapter. Tests:
  `tests/workflow/adapters/test_dxf_edits.py::test_edit_kinds`,
  `::test_batch_limit_not_split`.
- AC15. Given a write cut off by a timeout, when reconciled, then the adapter calls
  `dxf_reconcile_operation` with the journaled `op_id` and stores its report (`applied`, `not_applied`, or
  `unknown`, with the file-hash evidence) as the reconciliation evidence; a harness read-back of the written
  items still runs at the next `check_model` (0002 §4.5.8). Tests:
  `tests/workflow/adapters/test_dxf_reconcile.py::test_outcomes_per_tool`,
  `::test_read_back_after_reconcile`.

### 3.6 Conversion reads

- AC16. Given `dxf_export_pdf` or `dxf_export_image`, when run, then the file lands at the declared output path
  and its hash is journaled; the reply is a file reference with `source: host`, never a verdict. Given
  `dxf_export_dwg`, then the verify mode is recorded and a mismatch fails the step. Tests:
  `tests/workflow/adapters/test_dxf_convert.py::test_export_files_hashed`,
  `::test_export_dwg_verify`.

### 3.7 Record mode, fakes and doctor

- AC17. Given record mode, when a session runs, then every `tools/list` and `tools/call` request and reply is
  written and sanitized exactly as in 0002 §4.8.1 (placeholders keep the `.dxf`/`.dwg` extension, dropped project
  information, manifest); the recorded-reply fake serves the adapter's contract tests on them, and the synthetic
  fake gives the same reply shape for every recorded operation. Tests:
  `tests/unit/servers/test_record.py::test_dxf_sanitized_and_manifest`,
  `tests/contract/test_dxf_recordings.py::test_adapter_on_recordings`,
  `::test_synthetic_matches_recordings`.
- AC18. Given the synthetic dxf fake, then its tool list equals the documented schemas for every allowlisted
  tool (so its fingerprint equals the pinned one); it imports no `dxf-mcp` code and runs on Linux and Windows.
  Tests: `tests/contract/test_dxf_allowlist.py::test_fake_schemas_match_documented`,
  `tests/unit/test_package_contents.py::test_dxf_fake_not_shipped`.
- AC19. Given `eng-harness doctor`, then it reports the entry-point path and `--version` against the pin, the
  live tool-list fingerprint per enabled toolset, the detected converters (informational: absence only warns,
  DXF needs none), the integrity level and the workspace class; a second role still warns for the `single`
  topology. Tests: `tests/unit/test_doctor.py::test_dxf_mcp_checks_and_output`,
  `tests/windows/test_doctor_windows.py::test_dxf_mcp_integrity_level`.

### 3.8 Transition

- AC20. Given a `harness.toml` that holds both `[cli_tools."dxf-prep/prepare"]` and `[servers.dxf_mcp]`, when a
  run addresses a `.dxf` or `.dwg` drawing, then it goes to the `dxf-mcp` server; the CLI adapter keeps serving
  `etabs-model/build` unchanged. Test:
  `tests/workflow/adapters/test_dxf_transition.py::test_drawing_routes_to_dxf_mcp`.
- AC21. Given the owner's live check of §12 passed and recorded, when the retirement task runs, then the
  `dxf-prep/prepare` and `dxf-prep/inspect` entries leave the CLI allowlist data and the 0002 suite still passes
  for `etabs-model/build`. Test: `tests/contract/test_cli_allowlist.py::test_dxf_prep_entries_retired`.

## 4. Design

### 4.1 Package layout

New modules beside the CSI adapter (same public surface pattern as 0002 §4.1):
`adapters/dxf_mcp/` (`_allowlist.toml`, `_tools.py`, `_errors.py`, `_edits.py`, `_replies.py`, `_state.py`,
`_reconcile.py`, `_checks.py`, `_session_ops.py`, `_convert.py`), fakes in `tests/fakes/dxf_mcp/` only.
`build_ports` selects the adapter by the server section's `adapter` value (`"dxf-mcp"`) and by file extension
(`.dxf`, `.dwg`) for drawing inputs.

### 4.2 `harness.toml`: the `dxf-mcp` server section

```toml
[servers.dxf_mcp]
adapter = "dxf-mcp"
command = "<absolute path to the dxf-mcp entry point>"
args = ["serve", "--toolsets", "core,read,file,convert,define,edit",
        "--dwg-backend", "auto", "--timeout-long", "600"]
env = {}
client_grace_s = <required>
max_restarts_per_run = 1
shutdown_grace_s = 10
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex>", version = "<server --version>" }  # **[changed: B-691]**
host_key = "dxf"

[servers.dxf_mcp.roles.main]  # single main role with the harness classes **[changed: B-691]**
classes = ["session", "call", "long"]
call_timeout_s = <required>
```

Rules (mirroring 0002 §4.2 where the server allows it):

1. No timeout has a default: `client_grace_s` and `ENG_TIMEOUT_<CLASS>_S` (fast 10 s, normal 60 s, long 600 s,
   the server's own defaults in `config.py`) are required in the section; the doctor prints the server defaults
   beside them. The conversion timeout (server default 120 s) is covered by the `long` class, never set apart.
2. `single` topology only (AC3): one `main` role serves the harness classes `session`, `call`, `long` with its `call_timeout_s` **[changed: B-691]**. The open-drawing sessions live in the one server
   process, so a second role is a `ConfigError`. The doctor warns that a hung conversion then waits as long as a
   conversion (0002 §4.9 timeouts row).
3. The harness never enables the `plans` toolset (engine sequencing lives in the harness, ADR-0037 decision 7,
   D-01); a section that names it is a `ConfigError`. No `view` toolset exists on this server.
4. The build pin is the repository commit, the lock-file hash and the version (a Python server has no executable
   hash; ADR-0037 pre-mortem). `uv run --project <checkout>` is the owner's development route, never a
   `harness.toml` command: checkouts move, entry points do not (Q1).
5. Paths are absolute; `--dwg-backend` is `auto`, a named backend, `fake` (test-only, never in `harness.toml`)
   or `none`. The detected converters are journaled at session start (AC4), not pinned.

### 4.3 Server lifecycle (file-based: no host program)

One server process holds the open-drawing sessions for its lifetime (the 8-drawing store in
`safety/session.py`; `LIMIT_EXCEEDED` past the cap). There are no launch or attach flags, no instance record
and no per-instance lock: `config.py` and `cli.py` expose only `--dwg-backend`, `--dwg-backend-path`,
`--conversion-timeout` and the timeout flags, and converters are short-lived subprocesses per call
(`host/autocad.py`, `host/oda.py`). Startup replaces the CLI adapter's per-call processes, not a host launch.

- **Drawing identification** (0002 §4.4.2 pattern, without a launch): after `dxf_open_drawing` the adapter
  records the `drawing_id`, the file fingerprint (SHA-256, size, mtime), the revision and the confirmed units
  from the status. Zero or several candidates never arise: one path opens to one `drawing_id` in the one
  server process.
- **Drawing ownership** is known from the journal: drawings this run opened (by path and hash) against drawings
  it found already open. A restart reopens by absolute path with a hash check (AC6); a changed file is
  `CONFLICT`, never adopted silently.
- **Closing** (`close_started`): drawings this run opened are closed with `dxf_close_drawing` at run end;
  drawings the run did not open are left open. Nothing is ever terminated: there is no host process to exit.
- **No host lock** is taken: there is no host program to serialize (0002 §4.4.1 does not apply). Concurrent runs
  share one server process only through separate `drawing_id` sessions; the server's FIFO queue (depth 32,
  `HOST_BUSY`) is the second barrier, and `HOST_BUSY` is retried, never assumed.

### 4.4 Allowlist and HostPort

Tool descriptors (`_allowlist.toml`, a sibling of the CSI one) carry kind, timeout class, effect, action, units
handling and the canonical argument model, as in 0002 §4.5.1. The `timeout_class` values are harness classes:
server `fast` and `normal` → harness `call`, server `long` (conversion) → harness `long` **[changed: B-691]**.
The escape-hatch deny list is applied and empty by
construction: the catalog holds no script runner, free-named call, generic setter or in-place overwrite (README
boundaries). The `plans` toolset is refused at load (AC7).

| Port method | Implementation |
|---|---|
| `preflight` | §4.2 build check (0002 §4.3.4 pattern), with the conditional convert fingerprint |
| `acquire`, `release` | no machine lock (no host program); acquire verifies the server answers `dxf_get_server_info`, release is a no-op |
| `session_epoch` | per `host_key`, increased on timeout, backstop, crash, restart |
| `locate(drawing_key)` | the open drawing with this path and hash, else `None`; a drawing the run did not open is visible but never closed |
| `model_state(drawing_key, instance_id)` | §4.5; `loaded: false` when the drawing is not open |
| `check_model`, `save` | `dxf_check_model` (§4.4 issue mapping, `tolerance_mm`, `only_new`); `dxf_save_drawing_as` (`confirm: true`, `CONFLICT` on source-path destination, revision journaled) |
| `read_units` | `dxf_get_model_status` confirmed units; units are engineer-confirmed at open and never guessed (the server's `UNITS_CONFIRMED` guard) |
| `open_original(drawing_key)` | the file of `drawing_key` (else `NOT_FOUND`); `.dxf` opens directly, `.dwg` converts first (AC5); binds the key, records confirmed units |
| `working_copy(drawing_key, folder)` | copy with hash equality before and after, `dxf_open_drawing` on the copy, identity `derived_from` the original (harness-side record) |
| `restore(drawing_key, saved)` | hash check as in 0002 §4.5.9, then `dxf_open_drawing` of the saved file; on refusal the epoch rule of AC6 applies |
| `model_files` | the drawing file only (`.dxf`; a `.dwg` reads through its converted DXF working copy, which is the journaled file) |
| `started_instances`, `close_started` | `started_instances` is always empty (no host instances); `close_started` closes drawings this run opened (§4.3) |
| `describe`, `call`, `preview`, `read_back`, `supports_reconcile`, `reconcile` | §4.3 allowlist; preview from the canonical arguments and the server's change set (0002 §4.5.9 pattern); `supports_reconcile` true for every write; `reconcile` is §4.6 |

`check_model` issue mapping (server code to harness issue, `tolerance_mm` only): `UNITS_MISSING`,
`FILE_RECOVERED`, `FORMAT_OLD`, `AUDIT_ERROR`, `XREF_UNBOUND` (warning), `PROXY_ENTITY` (warning),
`FONT_MISSING` (warning), `TEXT_UNDECODABLE`, geometry issues at the call's tolerance.

### 4.5 Drawing-state reader and fingerprint

`model_state` reads through the single role with the paging of the tools (`offset`/`limit`, default 200, maximum
5000; the reader pages to the end, so no 2000-row `truncated` rule applies). Values arrive unit-suffixed and are
converted to canonical units by `eng_contract.units`, never by hand. The fingerprint is the 0002 §4.6.4 rule
(SHA-256 over the canonical JSON of the read sections as read, lists ordered, plus `object_counts`, no save
time). No v1 workflow consumes these reads (0007 §7 non-goal; 0010 and 0013 name no drawing step); the reader is
specified so the later DXF-to-ETABS workflow can use it.

| Kind | Source (all paged; unit-suffixed fields from `tools/read.py` and `docs/tools.md`) |
|---|---|
| `geom.drawing_info/1` | `dxf_get_drawing_extents`, `dxf_list_layers`, `dxf_list_blocks`, `dxf_list_layouts`, `dxf_list_text_styles`, `dxf_list_dimension_styles` |
| `geom.entities/1` | `dxf_get_entities` (layers, types, bounding boxes, hatch boundaries, block expansion, space; the ten write types of `kinds/entities.py`, all `_*_mm` with `_deg` angles) |
| `geom.texts/1` | `dxf_get_texts` (decoded content with style and placement); `dxf_get_block_definition` for attributed content |
| `geom.tables/1` | `dxf_find_tables` (row/column counts, bounding box, snap tolerance) plus `dxf_get_table` |
| `geom.candidates/1` | `dxf_find_line_families`, `dxf_find_closed_outlines`, `dxf_find_parallel_line_pairs`, `dxf_find_texts_near_points` (geometry candidates for the later workflow; the harness decides meaning, never the server) |
| `geom.differences/1` | `dxf_get_drawing_differences` (two-revision compare with tolerance) |
| status (`harness.dxf_model_status/1`) | `dxf_get_model_status`: `drawing_id`, file hash, `revision`, `dirty`, confirmed units, format, codepage, file base name only |

### 4.6 Edits and reconciliation

| Edit kind | Tool and argument mapping |
|---|---|
| Define layers, text styles, dimension styles, linetypes, blocks | the matching `dxf_define_*` tools (idempotent; blocks non-idempotent, re-defined whole) |
| Add entities, tables, table rows, layouts | the matching `dxf_add_*` tools (non-idempotent; explicit `dry_run` first) |
| Move or copy entities | `dxf_move_entities`, `dxf_copy_entities` with `_*_mm` deltas |
| Set entity properties, texts, replace text or region | `dxf_set_entity_properties`, `dxf_set_texts`, `dxf_replace_text`, `dxf_replace_region` (region is destructive: `confirm: true`, action `delete`) |
| Delete entities, explode a block | `dxf_delete_entities`, `dxf_apply_block_explosion` (`confirm: true`, action `delete`) |
| Create a drawing, set its units | `dxf_create_drawing` (units, format version, codepage, template), `dxf_set_drawing_units` (idempotent; `UNITS_CONFIRMED` guard) |

Every write runs `dry_run` first and carries the journaled `op_id` through to the server (pass-through): the
server's idempotency, deterministic naming and ledger then work on the same key the harness reconciles. A
repeated call with the same `op_id` and inputs returns the first result without applying again; the same `op_id`
with different inputs is `CONFLICT`. A batch over the 5000-item limit is refused whole (`LIMIT_EXCEEDED`), never
split. The read-back of every written quantity runs at the next `check_model` within the frozen-basis tolerance
(0002 AC44, carried over).

Reconciliation calls `dxf_reconcile_operation(op_id)` and stores its report (`applied`, `not_applied`, or
`unknown`, with the output-file SHA-256 and size evidence) as the evidence; the harness's own read-back stays
the verifier. A conversion in flight (DWG import or export) at a timeout reads `unknown` until the file-hash
evidence settles it (the 0002 H-G7 pattern, carried over).

### 4.7 Conversion reads

- `dxf_import_dwg` (verify mode recorded: header, counts, roundtrip or none) converts to a DXF working copy;
  the copy's lineage names the source hash (AC5). `dxf_export_dwg` converts back with the recorded verify mode;
  a mismatch fails the step.
- `dxf_export_pdf` (layout, AutoCAD or ezdxf method) and `dxf_export_image` (shots, inline) land files at
  declared output paths; each output hash is journaled and the reply is a file reference with `source: host`,
  never a verdict (06 §9 pattern).
- `dxf_export_image` lives in the `convert` toolset in code (registered under `Toolset.CONVERT`); enabling
  `convert` enables it, and the fingerprint treats it as a convert entry.

### 4.8 Error mapping (`responses.py`, PLAN §10)

Every `dxf-mcp` code passes through to the same contract code with the same retryable flag. There are no `REF_*`
codes on the wire (D-01): reference errors stay harness-side, raised by the adapter before any call, exactly as
for the Sasaah replies.

| Server code | Contract code | Rule |
|---|---|---|
| `drawing_open` (as `PRECONDITION_FAILED` with `drawing_open`) | `PRECONDITION_FAILED` (`drawing_open`) after ADR-0031; interim `CONFLICT` (ADR-0031 decision 5 pattern) | an open, create or close on a drawing the run did not open |
| `units_confirmed` (as `PRECONDITION_FAILED` with `units_confirmed`) | `PRECONDITION_FAILED` (`units_confirmed`) | needs the `eng-contract` minor of plan task T1; until it lands, mapped to `PRECONDITION_FAILED` with the units hint in the message and no `precondition` value |
| `local_workspace`, `path_allowed` | `PRECONDITION_FAILED` | never retried; the adapter only sends allowed absolute workspace paths |
| `NOT_SUPPORTED_BY_VERSION` | `NOT_SUPPORTED_BY_VERSION` | never retried, never re-expressed (AC5, AC13); DWG without a converter, an older format, an unverified backend |
| `TIMEOUT_UNKNOWN_OUTCOME` | `TIMEOUT_UNKNOWN_OUTCOME` with the `op_id` | reconcile with `dxf_reconcile_operation` before anything else (§4.6) |
| `TIMEOUT_NO_EFFECT`, `HOST_BUSY`, `HOST_NOT_CONNECTED` | same code | retried per the server's retryable set; `HOST_BUSY` never wedges the run |
| unexpected shape or missing rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | raised by the adapter itself (0002 §4.5.5 harness host codes); the reply is stored only as failure evidence |

### 4.9 Record mode, recorded-reply fakes and synthetic fakes

0002 §4.8 applies unchanged (the recording proxy wraps the harness transport, which is server-neutral):
recordings live under `acceptance/recordings/dxf-mcp-<commit>/`, sanitized by the same rules (placeholders keep
the `.dxf`/`.dwg` extension — both are already in the sanitizer's extension list — dropped project information,
manifest with the tool-list fingerprint). Contract tests run every recorded reply through the adapter and compare
the recorded `tools/list` fingerprint with the allowlist's; when a recording exists for a pin, the allowlist's
`fingerprint_source` becomes `recording`.

`tests/fakes/dxf_mcp/`: an MCP server built with the SDK's server API, started as a real process over stdio by
the harness launcher. Its tool list is generated from the documented schemas (`docs/tools.md` at the pinned
commit; a contract test keeps it equal). It holds an in-memory drawing (layers, blocks, entities with the typed
`_*_mm` fields, texts, tables, candidates, units, `dirty`, `drawing_id`, revision, file hash, confirmed units),
answers in the `dxf-mcp` envelope shape (`ok`, `kind`, `summary`, `data`, `complete`, `warnings`,
`provenance.tool` with `dxf-mcp/<name>`), and implements the behaviors the adapter relies on: single process
with per-`drawing_id` sessions, `UNITS_CONFIRMED` on unconfirmed writes, `CONFLICT` on source-path save
destination and on changed `op_id` inputs, `NOT_SUPPORTED_BY_VERSION` for DWG without a converter, paging at
the documented limits, omission of never-returned values. Faults by control file: `timeout_before_apply`,
`timeout_after_apply`, `crash_during_call`, `units_left_changed`, `changed_outside`. It imports no `dxf-mcp`
code (the owner's rule O-2) and runs on Linux and Windows, so CI needs no converter and no new dependency (Q4).
A recording replaces a synthetic fixture per operation; the fake-fidelity test compares the two and a mismatch
is fixed in the fake first. The real server over MCP with `--dwg-backend fake` (synthetic payloads with
`HOST_WARNING`) is the owner's Windows-local route only; it is a local check (§12), never a CI layer.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `drawing_units` (open), `units` (create) | enum | — | `m`, `mm`, `cm`, `in`, `ft` | no | engineer input, confirmed |
| `dist_mm`, coordinates, extents | float | mm | finite | yes, engineering quantity | drawing, `geom.*` |
| `angle_deg` | float | deg | -360 to 360 | yes, engineering quantity | drawing, `geom.*` |
| `tolerance_mm` (check, differences) | float | mm | > 0, ≤ 1000 | no | call |
| `call_timeout_s`, `client_grace_s`, `ENG_TIMEOUT_<CLASS>_S` | int/float | s | ≥ 1 / > 0 | no | `harness.toml`, required |
| `checks.readback_relative_tolerance_ratio` | float | 1 | > 0 | basis field | design basis (0002 G-2) |
| Outputs | envelopes of the kinds in §4.5 and §4.7 | canonical | — | — | adapter |

## 6. Errors

Everything of 0002 §6 applies. Additions:

| Condition | Code | Fields |
|---|---|---|
| Tool not on the allowlist; `plans` toolset named | `INVALID_ARGUMENT` | `field: tool` / `toolset` |
| Second role for a `dxf-mcp` section | `ConfigError` | `roles` |
| Open, create or close on a drawing the run did not open | `PRECONDITION_FAILED` (`drawing_open`; interim `CONFLICT`) | tool |
| Write with unconfirmed units | `PRECONDITION_FAILED` (`units_confirmed`) | `drawing_id` |
| DWG without a detected converter; unsupported format | `NOT_SUPPORTED_BY_VERSION` | `host_method` |
| Gap DW-1 to DW-3 | `NotImplementedGap` (`NOT_IMPLEMENTED`) | gap id |
| Reply without its rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | `host_method` |
| Pinned build changed | `ServerCheck.ok` false → engine `SERVER_CHECK_FAILED` | `reason` |

## 7. Non-goals

- Any MCP server for a host program (ADR-0024; the fakes under `tests/` are test doubles only); any change to the
  `dxf-mcp` repository (read-only from here).
- The `plans` toolset (sequencing lives in the harness engine), and any composed multi-step drawing workflow
  (the later DXF-to-ETABS workflow owns sequencing).
- The `etabs-model/build` move: it stays on the CLI adapter until the DXF-to-ETABS workflow spec; only drawing
  reads and routing move here.
- Copying `dxf-mcp` code, schemas or the fake into the harness (the owner's rule O-2).
- Scripts, generic invoke or any escape hatch, in any form and as a workaround for any gap.
- Semantic interpretation of drawing content (layer meaning, unit guessing, grid snapping): the server returns
  geometry candidates, the harness decides (ADR-0020, carried over).
- Engineering checks beyond read-back equality within a basis tolerance.

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| The server's reply spellings differ from the documented ones (entity type names, candidate keys) | R1 | No spelling is guessed; the live recording (§12) pins them, and anything else is `UNEXPECTED_REPLY` (AC12) |
| A write repeated or lost after a timeout | R1 | `op_id` pass-through with the server ledger, its reconcile report as evidence, harness read-back (AC15) |
| Units left changed after a timeout produce wrong values | R1 | Units are confirmed per drawing, not switched per call; harness re-reads status after every timeout or reconnect (0002 AC22 pattern) |
| A wrong converter silently alters geometry on DWG import | R1 | Verify mode recorded per import; roundtrip verification on export; no converter means refusal, never a guess (AC5, DW-1) |
| A silent behavior change behind an unchanged fingerprint | R1 | Commit and lock-hash pins beside the fingerprint (AC2; ADR-0037 pre-mortem) |
| Fake drifting from the real server | R3 | Fake-fidelity test against recordings; no claim from the fake alone (AC17) |
| Linux-only CI cannot run real DWG conversion | R3 | The committed fake covers conversion shapes; real conversion is an owner local check only (AC16, §12) |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1, AC3, AC7, AC18 (packaging), AC19 (non-live rows) | Unit | `tests/unit/` |
| AC2, AC7 (documented schemas), AC17, AC18 | Contract (documented schemas, recordings; markers `synthetic`, `recorded`) | `tests/contract/` |
| AC4 to AC6, AC8 to AC10, AC13 to AC16, AC20 | Fake-host workflow (real engine, real fake-server process) | `tests/workflow/` |
| AC11 (fingerprint) | Property (Hypothesis, derandomized in CI) | `tests/property/` |
| AC15 (crash) | Replay (crash matrix at each write step) | `tests/replay/` |

No golden engineering tests: the adapter computes no engineering value (conversions are the contract's). Coverage
floors 85% line and 75% branch (process/05 §2); mutation testing on the new `_errors.py`, `_reconcile.py` and the
`_args.py`-equivalent mapping (R1).

## 10. Version impact

Part of `eng-harness` 0.1.0. A new allowlist data file and its fingerprint are versioned with the package; a new
`dxf-mcp` pin is a new header (and recordings) in a minor release. The `precondition` value `drawing_open` and
`units_confirmed` need additive `eng-contract` minors with regenerated JSON Schema snapshots (plan task T1).

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Start method: installed entry point (absolute path in `harness.toml`) or `uv run --project <checkout>` | Owner | Installed entry point; checkouts move and cannot be pinned by a hash the doctor can re-read |
| Q2 | Reader paging: page to the end (`limit` 5000) or keep the 0002 2000-row rule with `LIMIT_EXCEEDED` | Owner | Page to the end: the server pages deterministically and reports no truncation flag, so a cap would invent failures |
| Q3 | `op_id` namespace: the harness journal key passed straight to the server, or a derived per-call key | Owner | Pass-through: one key for the journal, the server ledger and the reconcile call, so the evidence joins without a map |
| Q4 | Test dependency: committed `tests/fakes/dxf_mcp/` from documented replies, or a development dependency on `dxf-mcp` with `--dwg-backend fake` | Owner | The committed fake: the `fake` backend serves synthetic payloads with `HOST_WARNING` (test-only by design), and the owner's rule O-2 forbids shared code; no package ADR is filed |
| Q5 | New `eng-contract` precondition values `drawing_open` and `units_confirmed` (additive minors) | Owner | Accept with this spec; until they land the adapter maps them with the interim rows of §4.8 |
| Q6 | Conversion in flight at a timeout stays `unknown` (0002 H-G7 pattern) despite the file-hash evidence | Owner | Keep `unknown` until the live check proves the hash evidence settles every cut-off direction; then amend this spec |
| Q7 | Retirement of the CLI `dxf-prep` entries: right after the live check, or a transition period with both adapters | Lead | Retire right after the acceptance record lands (AC21): two drawing readers invite addressing the wrong one |
| DW-1 | DWG without a detected converter (no AutoCAD, no ODA) | Owner | Stay `NOT_SUPPORTED_BY_VERSION`; a DWG the engine cannot open is never approximated from elsewhere |
| DW-2 | `geom.candidates/1` meaning (which line families and outlines the later workflow consumes) | Owner | The reader serves all four candidate tools raw; the DXF-to-ETABS workflow spec chooses, this spec never filters |
| DW-3 | `etabs-model/build` input: whether it accepts the converted DXF working copy path as recorded here | Owner | Settled by the DXF-to-ETABS workflow spec; until then the CLI entry keeps its own `dxf` config value |
| A1 | **[added]** `adapters/dxf_mcp/` modules; `[servers.<key>].adapter = "dxf-mcp"`; build pin `{ server_commit, uv_lock_sha256, version }` **[changed: B-691]**; `single` topology; new neutral kinds (`geom.*`, `harness.dxf_model_status/1`); no host lifecycle, no host lock, `started_instances` always empty; `.dxf`/`.dwg` routing in `build_ports` | Owner | Accept with this spec |

## 12. Needs local test

Listed in `docs/local-testing.md` by the plan (no converter runs in CI), on copies of real drawings:

- L1. Server start on the owner's machine: `--toolsets` selection, `--dwg-backend auto` detection, the live
  `tools/list` fingerprint per enabled toolset against the allowlist's; the pinned commit and lock hash.
- L2. `dxf_open_drawing` on a real `.dxf`: engineer-confirmed units, `drawing_id` reuse on second open, status
  revision and hash, `MODEL_CHANGED_OUTSIDE` after an outside edit.
- L3. `dxf_check_model` on a real drawing: issue codes against the mapping, `tolerance_mm` effect, `only_new`
  delta after an edit.
- L4. Reply fields on a real drawing eyeballed against AutoCAD: layers, entities (`_*_mm`, `_deg`), texts with
  decode on and off, tables, the four candidate tools; uninterpreted entities left out with `info` issues.
- L5. `dxf_save_drawing_as` lineage (source-path refusal, revision journal), `working_copy` hash equality,
  `restore` of a saved file.
- L6. A write timeout during an edit and during a save: each reconciliation outcome of
  `dxf_reconcile_operation`, the read-back at the next `check_model`, fingerprint change after each edit kind.
- L7. `.dwg` import through the detected converter (AutoCAD or ODA): verify modes, the converted copy against
  the source eyeballed in AutoCAD, `dxf_export_dwg` roundtrip with verification.
- L8. `dxf_export_pdf` and `dxf_export_image` outputs against the drawing as shown in AutoCAD.
- L9. Fingerprint stability and the blind spots of the read set (the 0002 S-04 pattern on the new reads).
- L10. Record mode on a copy, and the owner's review of the recordings before commit.
- L11. `eng-harness doctor` on the owner's machine, including the entry-point pin, the converter probe and the
  single-topology warning.
- L12. `--dwg-backend fake` over MCP on the owner's machine: the fake backend serves the adapter's workflow
  tests with synthetic payloads end to end (test-only route, never CI).

