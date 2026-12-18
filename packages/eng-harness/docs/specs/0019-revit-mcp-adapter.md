---
id: spec-0019-revit-mcp-adapter
issue: "B-683"
status: draft        # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1]
---

# Spec 0019: eng-harness, the `revit-mcp` adapter (column workflow scope)

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec adds the adapter for `revit-mcp` — the owner's standalone Revit MCP server with its in-Revit C#
add-in — to the framework of [spec 0002](0002-servers-and-adapters.md) ("0002 §n"), for the column workflow
(spec 0013) and the owner's decision of 2026-12-01: the harness reaches every host program through the
owner's own standalone MCP servers instead of the Sasaah servers ("this decision covers all the MCP
servers"; recorded in ADR-0037, which this work item does not write or edit). The trigger was the first
live ETABS recording: Sasaah marks a server-launched instance `launched: false` as soon as a call carries
a `target`, which breaks open and exit. `revit-mcp` binds one server process to one Revit instance for its
whole lifetime and has no target switching at all, so that class of failure has nowhere to live.

Tool facts come from a read-only reading of the `revit-mcp` checkout (commit `532a8aa`, version `1.0.0rc1`,
observed 2026-12-01; the implementation task re-pins): `src/revit_mcp/` (Python: `cli.py`, `server.py`,
`tools/registry.py` and one module per toolset, `service/` validation and units, `safety/` journal and
approval, `host/` channel, instances and fake), `docs/migration.md` (§17, the 21-tool mapping from the
Sasaah adapter), `docs/tools.md` (generated tool reference), `SUPPORT.md` (nothing verified live yet) and
`PLAN.md` (the binding specification; "PLAN §n" below). The live surface was listed with
`revit-mcp --list-tools`: 389 tools in 26 toolsets. The contract API is
[eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md) ("contract §n"); the
engine ports are in [spec 0001](0001-engine.md) ("engine §n"). Everything that needs Revit is "needs local
test" (§12). Details the architecture leaves open are marked **[added]** and listed in §11.

## 1. Problem

The Revit adapter on top of the Sasaah server (spec 0011) works around a server built for an attended
engineer: every destructive-kind write opens a modal Yes/No dialog in Revit's UI; there is no save, close
or revert tool; parameter values travel in raw internal units next to a display string; the client resends
a call once after a pipe error with no idempotency key while a client-side timeout loses its code; model
identity cannot be stamped; and the add-in journal of failed and timed-out writes is unreachable. Spec 0011
§11 records sixteen gaps (R-G1 to R-G16) against that server.

`revit-mcp` was built to be compatible with Eng-Agent and removes most of them at the source: one tool per
responsibility with typed references that do not depend on the Revit UI language; metric-suffixed fields on
the wire with conversion in one Python module; every write carrying `op_id` with idempotency, `dry_run` by
real rollback, and an operation journal with `revit_reconcile_operation`; a stamped `model_id`
(`mdl_` + ULID in Extensible Storage); open, save, save-as, close and named document checkpoints; change
records of the model; a fixed `check_model` code list; and an in-memory fake host (`--host-mode fake`) so
tests run the real server binary with no Revit present.

The harness has to add a second Revit adapter beside the Sasaah one, selected by
`adapter = "revit-mcp"`, reuse the 0002 framework and the 0011 kinds and mapping calc unchanged, retire the
Sasaah path only after the owner's live check passes (lead recommendation), and state plainly what still
needs the owner in Revit.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| Framework of 0002 | Roles, build check, allowlist, envelopes, ledger, reconciliation, `HostPort`/`ToolPort` mapping, identity (ADR-0032), record mode, fakes, doctor | Reused unchanged; this spec adds a Revit-MCP module beside `adapters/revit/` files and the **[added]** extensions of §11 |
| Spec 0011 and plan 0011 | House structure of this spec; the 21-tool Sasaah surface; the `harness.revit_*/1` kinds; the `harness.frame_element_map/1` calc (§4.11); the role-map idea | Structure, kinds and calc reused as-is; the Sasaah tool rows, the attended `host_dialog` machinery and the pipe-keyed lock are replaced by §§4.4, 4.8, 4.12 |
| `revit-mcp` `docs/migration.md` | Row-for-row mapping of the 21 Sasaah-adapter tools to `revit-mcp` tools, with the deliberate non-carryovers (no target switching, no code execution) | Followed as the migration contract; §4.4 cites it per tool |
| `revit-mcp` PLAN §§6, 8, 9, 10 | Tool design rules, write safety (`op_id`, `dry_run`, journal, stamped identity), timeouts, channel, approval modes, refs, units, envelopes | Followed; repeated below only where the harness maps or constrains them |
| Contract 0.1 error codes | 22 codes with retry rules; server sends 16 of them plus `retryable`, `host_code`, `precondition` | Mapped 1:1 where names match (§4.7); the rest in the table |
| Column workflow (spec 0013) | `column_revit_update` writes by reference through the map with read-back, and reports the document unsaved | Unchanged; the new adapter serves the same steps. Specs 0007 and 0010 carry no Revit use (searched, no hits) |
| `revit-mcp` fake host | In-memory Revit model behind the same MCP surface (`serve --host-mode fake`), with per-op parity tests against the C# side | Tests run a synthetic fake under `tests/fakes/revit_mcp/` built from the documented input schemas and replies at the pinned commit (ADR-0037 item 3: no server code or fake is copied); the real binary in fake mode runs in the owner's local check (L1) **[changed: B-760]** |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Fake-mode server" is the synthetic fake under
`tests/fakes/revit_mcp/` started over stdio as a real process **[changed: B-760]**. "Fake-host workflow test" is a test block run by
the real engine with the real ports of this adapter against the fake-mode server.

### 3.1 Server section, allowlist, build check

- AC1. Given a `harness.toml` with `[servers.revit]` (`adapter = "revit-mcp"`, `command` of §4.2, a single
  `main` role serving harness classes `["session", "call", "long"]` with `call_timeout_s`, the server's
  `--timeout-*` flags in `args`, and a `build` pin `{ server_commit, uv_lock_sha256, version }`) **[changed: B-691]**,
  when loaded, then `ServersConfig` holds
  it; a second role, a missing harness timeout, a forbidden option or variable of §4.2, or
  `--include-unverified` on a live run gives `ConfigError` naming the key. Tests:
  `tests/unit/servers/test_config.py::test_revit_mcp_server_section`,
  `::test_revit_mcp_forbidden_options`.
- AC2. Given the allowlist data, when loaded, then every entry has the fields of 0002 AC16; any tool
  outside the closed list of §4.4 — including every `plans/*` tool, every `export_*` and `import_*` tool,
  `revit_delete_elements`, `revit_move_elements`, `revit_apply_central_sync` and any code-execution name —
  is refused at load; the role fingerprint computed from the fake-mode server's `tools/list` schemas equals
  the pinned value. Tests: `tests/unit/adapters/test_revit_mcp_allowlist.py::test_entries_complete`,
  `::test_escape_hatches_refused`, `tests/contract/test_revit_mcp_allowlist.py::test_against_fake_server`,
  `::test_fingerprints_from_server`.
- AC3. Given the build check (§4.3), when the checkout HEAD differs from the pinned commit, the `uv.lock`
  hash differs, a role fingerprint differs, the attached Revit year has no `src/revit_mcp/versions/<year>.toml` **[changed: B-760]**, or the
  fake-mode `tools/list` misses an allowlisted tool, then the check fails with a reason naming the cause;
  `ServerCheck.build` is `"<commit[:12]>+<lock sha256[:12]>"`. Tests:
  `tests/unit/servers/test_buildcheck.py::test_revit_mcp_pins`,
  `tests/workflow/servers/test_revit_mcp_session.py::test_build_check_reasons`.
- AC4. Given a configured `--host-instance`, then the bound instance reported by `revit_get_server_info`
  equals it; a second engine on the same instance gets `HOST_LOCKED`; no switching tool exists on the
  allowlist. Tests: `tests/workflow/adapters/test_revit_mcp_target.py::test_instance_pinned`,
  `tests/workflow/servers/test_revit_mcp_hostlock.py::test_pid_key`.

### 3.2 Replies, units, errors

- AC5. Given a reply, then it is parsed from `structuredContent` into kind, summary, data, `complete`,
  warnings and provenance (`tool: revit-mcp/<tool>`, `tool_version`, host with `program`, `version`, `pid`,
  `addin_version`, `document`, `model_id`, `model_revision`); a warning member is recorded as a contract
  warning, never as data. Test: `tests/unit/adapters/test_revit_mcp_replies.py::test_parse_envelope`.
- AC6. Given each error form of §4.7, then the mapped code, `retryable` and the applied/not-applied
  certainty are as tabled, including `CONFIRMATION_REQUIRED` on `DECLINED_IN_HOST`,
  `TIMEOUT_NO_EFFECT` only when the server never started the request, `TIMEOUT_UNKNOWN_OUTCOME` otherwise,
  `CONFLICT` on a document-guard mismatch, and a precondition name carried onto the contract error.
  Tests: `tests/unit/adapters/test_revit_mcp_errors.py::test_mapping_table` (parametrized).
- AC7. Given a metric-suffixed field, then its payload value is SI through `eng_contract.units`
  (`_mm` to `mm`, `_m2` to `m2`, `_m3` to `m3`, `_deg` to `deg`, `_kN` to `kN`, `_kNm`, `_kN_m`, `_kPa` as
  §4.6); a field with no entry in the suffix table is left out and listed as an `info` issue
  `PARAMETER_UNIT_UNMAPPED`. Tests:
  `tests/unit/adapters/test_revit_mcp_units.py::test_suffix_to_si`,
  `::test_unmapped_suffix_listed`.

### 3.3 State, identifiers, active document

- AC8. Given a model, when the state reader runs (§4.9), then it produces `harness.revit_status/1`,
  `harness.revit_levels/1`, `harness.revit_grids/1` and `harness.revit_structure/1` payloads that validate,
  every element carrying `unique_id` and 64-bit `element_id`; the revision equals the server's
  `model_revision`; lists page through `offset`/`limit` to completion. Tests:
  `tests/workflow/adapters/test_revit_mcp_state.py::test_kinds_and_ids`,
  `::test_revision_from_server`, `::test_paging_completes`.
- AC9. Given the state, then the fingerprint is the same for the same state read twice and in any element
  order, and differs after any change in the read set; it excludes the file save time. Test:
  `tests/property/test_revit_mcp_fingerprint.py::test_order_independent_and_edit_sensitive`.
- AC10. Given a model file, when first used, then its identity resolves per §4.9: the stamped `model_id`
  is the live identity; the working copy is registered `derived_from` the original; an engineer save keeps
  the identity and increments the revision; no path is stored. Tests:
  `tests/workflow/adapters/test_revit_mcp_session_ops.py::test_working_copy_identity`,
  `::test_engineer_save_registered`.
- AC11. Given a write, when called, then `revit_get_model_status` is read first and its `model_id` must
  equal the bound document's; a mismatch is `CONFLICT` (`model_open`) and nothing is sent. Test:
  `tests/workflow/adapters/test_revit_mcp_state.py::test_active_document_checked`.
- AC12. Given elements with all fields of the role map, then `model.frame_placements/1` and
  `model.sections/1` rows are produced for them; a column without a readable rotation, or a section whose
  roles are not all mapped, is left out and listed as an `info` issue (`ROTATION_UNAVAILABLE`,
  `SECTION_ROLES_UNMAPPED`), and stays in `harness.revit_structure/1`. A `usage` value the live check
  confirms maps framing to `beam` or `brace`, else `other` (Q7). Test:
  `tests/workflow/adapters/test_revit_mcp_state.py::test_neutral_kinds_complete_rows_only`.

### 3.4 Edits

- AC13. Given each write tool of §4.8, then the arguments sent equal the mapping: typed element, type and
  parameter references, `op_id` fresh per call and journaled, `confirm: true` on destructive tools, and a
  batch of at most 500 items. Tests:
  `tests/workflow/adapters/test_revit_mcp_edits.py::test_edit_mapping` (parametrized).
- AC14. Given `set_family_type_parameters` on a type, then the adapter reads the instances of that type
  (same epoch) and refuses with `CONFLICT` (nothing sent) unless the argument `expected_instances` equals
  them exactly. Test: `tests/workflow/adapters/test_revit_mcp_edits.py::test_shared_type_refused`.
- AC15. Given `create_family_type`, then the new name is checked against the family read and an existing
  name is refused `CONFLICT` before the call; the reply's created type id is returned. Test:
  `tests/workflow/adapters/test_revit_mcp_edits.py::test_duplicate_no_overrides`.
- AC16. Given a parameter reference, then `{"guid": ...}` or `{"builtin": ...}` resolves directly; a
  `{"name": ...}` reference must match exactly one parameter on each target in the prior read, be
  writable, and records a language-dependence warning; zero or several matches is `INVALID_ARGUMENT`
  (`field: parameter`) before any call. Test:
  `tests/workflow/adapters/test_revit_mcp_edits.py::test_parameter_resolution`.
- AC17. Given a write of a number, then it is sent in the metric unit of its suffix through
  `eng_contract.units`; a value whose suffix has no table entry raises `NotImplementedGap` and nothing is
  sent. Test: `tests/unit/adapters/test_revit_mcp_units.py::test_write_encoding`.

### 3.5 Reconciliation and read-back

- AC18. Given a timeout on each write tool, then `TIMEOUT_NO_EFFECT` is certain not applied and is never
  reconciled; any other failure first calls `revit_reconcile_operation` with the write's `op_id` and
  answers `applied` or `not_applied` from it, then verifies by reading per §4.10; a duplicate application
  of an idempotent setter is `applied`. Tests:
  `tests/workflow/adapters/test_revit_mcp_reconcile.py::test_timeout_then_server_reconcile`
  (parametrized), `::test_idempotent_retry_applied`.
- AC19. Given a write whose read-back differs from the request, then `check_model` gives
  `READBACK_MISMATCH` (error); given a read-back that cannot be read, `READBACK_UNAVAILABLE`; given an
  element missing after `revit_set_element_type`, an error issue `ELEMENT_MISSING`; given more Revit
  warnings than the pre-image, a warning issue `REVIT_WARNINGS_INCREASED`. Tests:
  `tests/workflow/adapters/test_revit_mcp_readback.py::test_mismatch`,
  `::test_check_model_issues`.
- AC20. Given the crash matrix (the engine killed at each write step, then resumed) against the fake-mode
  server, then the journal holds every step, no write is sent twice under one `op_id`, and `unknown`
  outcomes reach the engineer. Test: `tests/replay/test_revit_mcp_resume.py::test_crash_matrix`.

### 3.6 Session, ports

- AC21. Given a model file, when `working_copy` runs, then the copy's hash equals the original's,
  `revit_open_document` is called with the copy path, the reply's `model_id` differs from no other bound
  document, and the identity is `derived_from` the original; a workshared model is refused with
  `PRECONDITION_FAILED` (`model_open`) before any write. Tests:
  `tests/workflow/adapters/test_revit_mcp_session_ops.py::test_working_copy`,
  `::test_workshared_refused`.
- AC22. Given `save`, then `revit_save_document` runs and the revision is kept; given `save_as`, then
  `revit_save_document_as` runs under the new path and the identity records the lineage; given `restore`,
  then the named checkpoint is applied and later state is reported lost. Tests:
  `tests/workflow/adapters/test_revit_mcp_session_ops.py::test_save_and_save_as`,
  `::test_restore_checkpoint`.
- AC23. Given any run, then `started_instances` is empty and `close_started` does nothing: the adapter
  never starts, exits or closes Revit (there is no launch mode; Revit belongs to the engineer's session).
  Test: `tests/workflow/adapters/test_revit_mcp_session_ops.py::test_never_starts_or_closes`.
- AC24. Given the host lock, then it is keyed by program, pid and start time per 0002 §4.4.1; a second
  engine on the same instance gets `HOST_LOCKED`. Test:
  `tests/workflow/servers/test_revit_mcp_hostlock.py::test_pid_key`.

### 3.7 Kinds, recordings, doctor

- AC25. Given the allowlist, then the contract test starts the fake-mode server at the pinned commit and
  checks every allowlisted tool is listed with a matching schema; nothing under `tests/` ships in the
  built package. Tests: `tests/contract/test_revit_mcp_allowlist.py::test_against_fake_server`,
  `tests/unit/test_package_contents.py::test_revit_mcp_no_fakes_shipped`.
- AC26. Given recordings, then record mode drops model titles, paths, user names, and replaces `model_id`
  values with stable placeholders while normalizing `op_id` values for request matching; the adapter's
  contract tests pass on them. Tests: `tests/unit/servers/test_record.py::test_revit_mcp_sanitized`,
  `tests/contract/test_revit_mcp_recordings.py::test_adapter_on_recordings`.
- AC27. Given `eng-harness doctor` with a `[servers.revit]` section, then it reports the `uv` command and
  checkout, the commit and lock hashes against the pin, the role fingerprint, the bound instance pid and
  Revit year, the approval mode as not reported by the server (it lives in the add-in settings) and the
  allowed dirs from the `--allow-dir` flags in `args` **[changed: B-760]**, the open document's base name, and a `warn` when the
  `main` role's `call_timeout_s` is not greater than the `--timeout-long` value in `args` **[changed: B-691]**; a `fail` gives exit 1.
  Test: `tests/unit/test_doctor.py::test_revit_mcp_checks`.
- AC28. Given each Revit kind of §4.5 and the ref rules of §4.8, a valid fixture and one invalid fixture
  per rule (an unknown field, a unit-bearing field without its suffix, counts that do not match rows, an
  unsorted list) are validated and the invalid ones fail. Test:
  `tests/contract/test_revit_mcp_kinds.py::test_fixtures`.

## 4. Design

### 4.1 Package layout

`packages/eng-harness/src/eng_harness/adapters/revit/` gains the MCP files beside the Sasaah ones, selected
by adapter name (`sasaah-revit-mcp` keeps today's files; `revit-mcp` uses the new ones): `_allowlist_mcp.toml`,
`_replies_mcp.py`, `_errors_mcp.py`, `_units_mcp.py`, `_session_mcp.py`, `_edits_mcp.py`, `_state_mcp.py`,
`_reconcile_mcp.py`, `_checks_mcp.py`, `_toolport_mcp.py`. The shared modules (`adapters/_*.py`) are used as
0002 §4.1 lists. No new public module is created, so `pyproject.toml` needs no `public_modules` entry. The
calc `eng_harness/calcs/frame_element_map.py` and the kinds `eng_harness/kinds/revit.py` are unchanged.

### 4.2 `harness.toml`: the Revit server section

```toml
[servers.revit]
adapter = "revit-mcp"
command = "<absolute path to uv>"
args = ["run", "--project", "<absolute path to the revit-mcp checkout>", "revit-mcp", "serve",
  "--timeout-fast", "<s>", "--timeout-normal", "<s>", "--timeout-long", "<s>"]  # server-side timeouts live in args, not in section keys **[changed: B-691]**
checkout = "<absolute path to the revit-mcp checkout>"
host_instance = "<optional pid>"
toolsets = ["core", "read", "structure_read", "families", "file", "edit"]   # required **[changed: B-760]**; always passed as --toolsets (the server default enables plans); the allowlisted tools live in these six toolsets
workspace = "<run workspace>"
client_grace_s = <required>
max_restarts_per_run = 1                        # software setting
shutdown_grace_s = 10                           # software setting
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex of revit-mcp uv.lock>", version = "<server --version>" }  # **[changed: B-691]**
host_key = "revit"
audit_log = false                               # the server has no --audit-log option

[servers.revit.roles.main]                      # single main role with the harness classes **[changed: B-691]**
classes = ["session", "call", "long"]
call_timeout_s = <required>
```

Rules (in addition to 0002 §4.2): (1) no timeout has a default; the `main` role's `call_timeout_s` must
exceed the `--timeout-long` value in `args` by a margin the engineer chooses, because approval waits run
in the `long` class and the server's own timeout must fire before the harness backstop (the doctor warns
otherwise, AC27) **[changed: B-691]**.
(2) One role only (`single` topology, as IDEA in 0002 §4.2 rule 4): the server process binds one Revit
instance, so a second role cannot act on it; a second role is a `ConfigError`. (3) **[added]** The adapter
builds its own argv in `_launch_args.py`: `command` plus `args` (which already carry the three
`--timeout-*` flags) **[changed: B-691]** plus `--host-mode attach`, `--toolsets` always **[changed: B-760]**,
`--host-instance` when `host_instance` is set (a Revit process id) **[changed: B-760]**, `--workspace` when
`workspace` is set **[changed: B-760]**, `--allow-dir` belonging in `args` like the timeouts **[changed: B-760]**,
and `--plans-dir` only when the owner asks for saved plans. `--call-timeout-sec` and `--audit-log` are never
passed (the server has neither option); a harness that passes them fails at server start, which the
contract test covers. (4) **Forbidden**: `--include-unverified` on a live run (only `verified` tools run
against the owner's model; the fake surface lists everything), any `ENG_*` or `REVIT_MCP_*` variable set
outside the section, and `--host-mode fake` outside tests. (5) The checkout's `.git` must be present so
the build check can read HEAD; a checkout without one fails the check with a reason. (6) The engineer's
approval mode (`destructive`, `all_writes`, `none`) lives in the add-in settings inside Revit and no tool
reports it **[changed: B-760]**; the allowed directories are the server's `--allow-dir` flags in `args`
**[changed: B-760]**. The harness changes no Revit setting (A9) and only reports them in the doctor.

### 4.3 Build check (extends 0002 §4.3.4)

(1) `git rev-parse HEAD` in `checkout` equals `build.server_commit`. (2) SHA-256 of
`<checkout>/uv.lock` equals `build.uv_lock_sha256`, and the recorded `--version` equals `build.version`
**[changed: B-691]**. (3) The **tool-list fingerprint** of 0002 §4.3.4 item 4
over the allowlisted tools of the role equals the allowlist header's fingerprint; every allowlisted tool
must be listed by the fake-mode server at the pinned commit. (4) The attached Revit year has a
`src/revit_mcp/versions/<year>.toml` in the checkout **[changed: B-760]**, else `PRECONDITION_FAILED` with a message naming the supported
years. `ServerCheck.build` is `"<commit[:12]>+<lock sha256[:12]>"`. The Revit year and the server version
are recorded when the first model is bound.

### 4.4 Allowlist (column workflow)

Names are MCP names. `kind` and `class` as 0002 §4.5.1. The `class` column names harness classes
(`session` for server info, `call` for the rest); the server's `--timeout-*` flags travel in `args` and never
appear as harness classes **[changed: B-691]**. `confirm` is the harness mapping: `always` passes
`confirm: true`; `never` omits it. The `units` column names the wire suffix from §4.6. Migration source is
`revit-mcp` `docs/migration.md` (M/*) unless stated.

| Tool | Kind | Class | Effect and action | Confirm | Units | Result kind | Read-back |
|---|---|---|---|---|---|---|---|
| `revit_get_server_info` | session | session | read, plain | never | n/a | `harness.revit_status/1` (part) | n/a |
| `revit_get_model_status` | read | call | read, plain | never | mixed | `harness.revit_status/1` | n/a |
| `revit_list_levels` | read | call | read, plain | never | `_mm` | `harness.revit_levels/1` | n/a |
| `revit_list_grids` | read | call | read, plain | never | `_mm` | `harness.revit_grids/1` | n/a |
| `revit_list_elements` | read | call | read, plain | never | `_mm` | `harness.revit_structure/1` (part) | n/a |
| `revit_get_elements` | read | call | read, plain | never | mixed | `harness.revit_structure/1` (part) | n/a |
| `revit_get_element_parameters`, `revit_get_type_parameters` | read | call | read, plain | never | mixed | `harness.revit_structure/1` (part) | n/a |
| `revit_list_family_types`, `revit_list_families` | read | call | read, plain | never | n/a | `harness.revit_structure/1` (types) | n/a |
| `revit_list_structural_columns`, `revit_list_structural_framing` | read | call | read, plain | never | `_mm`, `_deg` | `harness.revit_structure/1` (part) | n/a |
| `revit_list_structural_section_types` | read | call | read, plain | never | `_mm` | `model.sections/1` input | n/a |
| `revit_find_elements`, `revit_list_worksets`, `revit_get_model_warnings`, `revit_get_project_units`, `revit_list_change_records`, `revit_get_change_impact` | read | call | read, plain | never | mixed | `harness.revit_structure/1` (part), `issues.model_check/1` input | n/a |
| `revit_open_document` | file | call | write, `open` | never | n/a | `harness.revit_status/1` | `revit_get_model_status` |
| `revit_create_family_type` | write | call | write, plain | never | n/a | `harness.revit_write_result/1` | `revit_list_family_types` |
| `revit_set_family_type_parameters` | write | call | write, plain | never | mixed | `harness.revit_write_result/1` | `revit_get_type_parameters` |
| `revit_set_element_parameters` | write | call | write, plain | never | mixed | `harness.revit_write_result/1` | `revit_get_element_parameters` |
| `revit_set_element_type` | write | call | write, plain | never | n/a | `harness.revit_write_result/1` | `revit_get_elements` |
| `revit_save_document` | file | call | write, `save` | never | n/a | `harness.revit_status/1` | `revit_get_model_status` |
| `revit_save_document_as` | file | call | write, `save` | never | n/a | `harness.revit_status/1` | `revit_get_model_status` |
| `revit_save_document_checkpoint`, `revit_apply_document_checkpoint`, `revit_list_document_checkpoints` | file | call | write, `save`/`restore` | always on apply | n/a | `harness.revit_status/1` | `revit_get_model_status` |
| `revit_reconcile_operation` | session | call | read, plain | never | n/a | reconcile evidence | n/a |
| `revit_check_model` | check | call | read, plain | never | n/a | `issues.model_check/1` | n/a |

Destructive tools (`revit_apply_document_checkpoint`, and the excluded deletes) pass `confirm: true`; the
in-Revit approval then follows the engineer's approval-mode setting. Non-destructive writes need no
`confirm` and open no dialog: the harness approval (engine) stays the front gate, and the `host_dialog`
machinery of 0011 is retired. The allowlist is **closed**: any tool not listed above — every `plans/*`
tool (the harness never runs server-side plans), every `export_*` and `import_*` tool,
`revit_delete_elements`, `revit_move_elements` and the other `edit` movers, `revit_close_document`,
`revit_set_active_document`, `revit_apply_central_sync` (central sync inside a run is never sent), and any
code-execution name — is refused at load (M/non-carryover and §14).

### 4.5 Replies, kinds and storage

Replies are MCP `structuredContent`: `{ok, kind: "revit.<suffix>/1", summary, data, complete, warnings,
provenance}`. Raw reply models ignore unknown members and record them. Kinds (all `harness.*` kinds are
registered already; no new kind is added):

| Kind | Content (units in field names) | From |
|---|---|---|
| `harness.revit_status/1` | `model_id` (stamped), path base name, `revit_version`, `dirty`, worksharing state, active view, `revision`, `addin_version`, server toolsets | `revit_get_server_info`, `revit_get_model_status`, open/save replies |
| `harness.revit_levels/1` | `levels`: `{unique_id, element_id, name, elevation_mm}` sorted by elevation | `revit_list_levels` |
| `harness.revit_grids/1` | `grids`: `{unique_id, element_id, name}` with curve data in `_mm` | `revit_list_grids` |
| `harness.revit_structure/1` | `elements`: `{unique_id, element_id, category: column or framing, family, type_id, type_name, level refs, location in `_mm`, rotation_deg or null, parameters: {role: value with unit}}`; `types`: `{type_id, family, name, instance_ids, parameters}` | lists, `get_elements`, parameter reads, family reads |
| `model.frame_placements/1` | the elements of `harness.revit_structure/1` with every field known (`id` is the `unique_id`, `section` is `<family>: <type>`, `story` the level name). `kind`: `column` for columns; framing follows the `usage` mapping of §4.8 when confirmed live (Q7), else `other` | derived (AC12) |
| `model.sections/1` | `frame_sections` `rectangular {b_mm, h_mm}` or `circular {D_mm}` for the types whose roles are all mapped, with dimensions from `revit_list_structural_section_types` where the live check confirms them (L6) | derived (AC12) |
| `harness.revit_write_result/1` | `tool`, `op_id`, `targets`, `changes` from the reply, `model_revision` | write replies |
| `issues.model_check/1` | read-back and integrity issues (§4.8) | `check_model`, read-back |

`model.stories/1` and `model.grid_system/1` are not produced (unchanged from 0011: levels carry no height,
and grids carry no visibility flag a contract kind could hold). Locations: every element carries
`unique_id` and 64-bit `element_id` in every reply (R-G12 closed). Rotation comes from the `rotation` role
or the section-type record, confirmed live (L6). Lists page with `offset`/`limit` (default 200, max 5000)
in deterministic element-id order; the adapter pages to completion.

### 4.6 Units

Every numeric wire field carries its suffix, and the schema names the unit. The adapter converts once, in
`_units_mcp.py`, through `eng_contract.units`:

| Suffix | Contract unit | Used for |
|---|---|---|
| `_mm` | `mm` | lengths, coordinates, elevations, diameters, offsets |
| `_m2`, `_m3` | `m2`, `m3` | areas, volumes |
| `_deg` | `deg` | rotations, angles |
| `_kN` | `kN` | forces |
| `_kNm` | `kN·m` | moments |
| `_kN_m` | `kN/m` | line loads, translational springs |
| `_kPa` | `kPa` | area loads |
| `_MPa`, `_kN_m3`, `_kg` | as named | stresses, density, mass (left out until a workflow needs them) |

Writes send metric values with the same suffixes; the server converts to internal units. A field whose
suffix has no table entry is left out with an `info` issue `PARAMETER_UNIT_UNMAPPED` (AC7); a write of
such a value raises `NotImplementedGap` (AC17). Small display floats (`lower_distance_mm` style) keep
three decimals.

### 4.7 Errors and timeouts

The server answers failure with `{ok: false, error: {code, message, field?, expected?, received?, hint?,
retryable, host_code?, host_messages?, op_id?, precondition?, incident_id?}}`, where `code` is one of the
16 PLAN §10 codes and `retryable` is authoritative except for `HOST_LOCKED`, which this harness never retries despite the server's `retryable: true`. A rule for every write: **only `TIMEOUT_NO_EFFECT`
proves that nothing was applied** (the server answers it when the request never started, including an
approval wait that outlasted the deadline). Every other failure of a write goes through
`revit_reconcile_operation` first (§4.10).

| Form | Contract code | Rule |
|---|---|---|
| `INVALID_ARGUMENT`, `OUT_OF_RANGE`, `UNIT_MISMATCH` | same code | certain not applied (validation precedes any host op); `field` carried |
| `NOT_FOUND` | `NOT_FOUND` | certain not applied on reads; on a write, reconcile (the target may have been replaced) |
| `CONFLICT` (same `op_id` with different inputs; document-guard mismatch; duplicate name) | `CONFLICT` | certain not applied; never retried; the op-id case names the first result |
| `PRECONDITION_FAILED` | Target: `PRECONDITION_FAILED` with the server `precondition` (`document_open`, `document_writable`, `view_active`, `elements_editable`, `local_workspace`, `path_allowed`). Until an `eng-contract` minor names the server's values: `document_open` maps to `PRECONDITION_FAILED` (`model_open`), the same precondition §6 uses for another document active; `local_workspace` passes through; `document_writable`, `view_active`, `elements_editable` and `path_allowed` map to `HOST_ERROR` with `host_code` set to the server precondition, never retried, certain not applied; missing or unknown precondition maps to `INTERNAL` with a new incident id **[changed: B-762]** | certain not applied |
| `CONFIRMATION_REQUIRED` (`host_code: DECLINED_IN_HOST`) | `CONFIRMATION_REQUIRED`, message "declined in Revit" | certain not applied; never retried; the engine escalates |
| `LIMIT_EXCEEDED` | `LIMIT_EXCEEDED` with the narrowing hint | page or split and retry |
| `HOST_NOT_CONNECTED` | `HOST_NOT_CONNECTED` | certain not applied (nothing was sent); retry rule `always` at the engine |
| `HOST_BUSY` (`queue full`, or a modal dialog with `host_code: MODAL_DIALOG`) | `HOST_BUSY` | certain not applied; retry `always`; no retry storm (engine backoff) |
| `HOST_LOCKED` | `HOST_LOCKED` | server marks `retryable: true`; the harness follows this table and never retries it: another driver holds the instance **[changed: B-762]** |
| `TIMEOUT_NO_EFFECT` | `TIMEOUT_NO_EFFECT` | certain not applied; never reconciled |
| `TIMEOUT_UNKNOWN_OUTCOME` | `TIMEOUT_UNKNOWN_OUTCOME` | reconcile (§4.10), never retried blind |
| `NOT_SUPPORTED_BY_VERSION` | `NOT_SUPPORTED_BY_VERSION` (gap id) | certain not applied; the operation is out of scope for that Revit year |
| `HOST_ERROR`, `INTERNAL` | `HOST_ERROR` / `INTERNAL` with `host_code` and `host_messages` | writes go to reconciliation; `incident_id` carried |

**Attended timeouts.** The harness call timeout (`main` role `call_timeout_s` + `client_grace_s`) is a
backstop; the server's per-class timeout fires first (§4.2 rule 1). After any timeout the host is treated
as wedged per 0002 §4.5.6: the epoch increases, and reads re-check units before the next step.

### 4.8 Edit kinds and parameter references

The column workflow writes type or parameter changes only. Targets are always references
(`harness.revit_structure/1` rows or `harness.frame_element_map/1` pairs); quantities (`b_mm`, `h_mm`,
`D_mm`, any length) are engineering quantities and must be references (engine invariant 2). The caller
argument shape of 0011 §4.8 (amendments B-614, B-617, B-629) is kept: `$ref` objects in `element_ids`,
`type_id`/`type_ids`/`source_type_id`, `value_mm` for lengths, with a stale write-result `type_id` accepted
per 0011 Q12.

| Edit kind | Tool and mapping | Status |
|---|---|---|
| Create a column type | `create_family_type(items[{family, name}], op_id)`; the new name is checked against the family read | implemented |
| Set a type parameter | `set_family_type_parameters(items[{type, parameters}], op_id)`; the parameter is a typed ref; one family per call; the shared-type exact-set rule (AC14) | implemented |
| Assign a type to columns | `set_element_type(items[{element, type}], op_id)`; the category check is the server's | implemented; identity by `unique_id` checked after the call (AC19) |
| Set an instance parameter | `set_element_parameters(items[{element, parameters}], op_id)` | implemented |
| Materials, rebar, loads, analytical model, delete, move, create | no allowlisted tool | **not implemented**; raises `NotImplementedGap` |

**Parameter references** (`_parameters_mcp.py`, the role map of `[servers.revit.parameters.<family>]` with
the 0011 roles `section_b`, `section_h`, `section_D`, `material`, `rotation`, `etabs_link`): `{"guid": ...}`
or `{"builtin": ...}` resolves directly and is language-independent (R-G8 closed for reads and writes); a
`{"name": ...}` reference resolves against the prior read and records a language-dependence warning. A
role that fails to resolve is `unmapped` and the dependent outputs are left out with an `info` issue. The
structural `usage` filter of `revit_list_structural_framing` feeds the framing `kind` mapping once L7
confirms its values; until then the kind stays `other`.

**Read-back and `check_model`.** After a write, the written items are read back with the read-back tool of
§4.4 and compared: a length within the design basis field `checks.readback_relative_tolerance_ratio`
(0002 G-2; never a constant here), other numbers for equality, a type assignment by `type_id` per
`unique_id`. The read-back is mandatory even though writes are atomic: it is independent verification, not
a second commit. `revit_check_model` runs on the touched scope and its fixed codes map to
`issues.model_check/1`: `ELEMENT_WITHOUT_TYPE`, `COLUMN_NOT_ATTACHED_TO_LEVEL`, `FRAMING_ZERO_LENGTH` and
the other PLAN §12 codes map 1:1 as errors or warnings by their severity; `HOST_WARNING` carries grouped
Revit warnings; `REVIT_WARNINGS_INCREASED` is added by the adapter when a warning type is new or more
frequent than in the pre-image; `MODEL_CHANGED_OUTSIDE` passes through from the server.

### 4.9 State reader, fingerprint, identity

`model_state` reads, in this order: server info; model status; levels; grids; the two structural lists
(`list_structural_columns`, `list_structural_framing`); details for all ids (`revit_get_elements` chunks);
parameters of the mapped roles for instances and types; family types; section types; worksets once per
binding; warnings. **Fingerprint**: `sha256(canonical_json(...))` over the raw replies restricted to the
read set (type id and name, each mapped parameter's value, location, level, `unique_id`, level and grid
data), sorted by `unique_id` or `element_id`; the file save time is excluded. **Revision**: the server's
`model_revision`, which counts every committed change including the engineer's (rolled-back trials do not
count); a revision jump with no adapter write since the last read is reported as `MODEL_CHANGED_OUTSIDE`.

**Identity** (ADR-0032, now with a typed stamp): the stamped `model_id` is the live identity and travels
no path. At first use the adapter still consults the harness-side store: a known stamped id resolves to
its identity; the working copy (saved under a new path with the same stamp) is registered under a new
identity with `derived_from` the original (AC10). When the engineer saves, the stamp is unchanged, so the
same identity is kept and only the revision moves (the 0011 same-fingerprint rule now holds by stamp).
`ElementId` and `UniqueId` are stable across in-memory edits and identical in a file and its copy, so
references stay valid until a save-as lineage or a replacement (checked by AC11 and AC19).

### 4.10 Reconciliation (server op first, then reading)

The server journals every write under its `op_id` (same key plus same inputs replays the first result;
different inputs are `CONFLICT`), and `revit_reconcile_operation(op_id)` settles a timed-out write as
`applied` or `not_applied` from the add-in journal. One call is atomic, so `partial` never comes from the
server. The adapter therefore reconciles in two steps. First, for any write failure other than
`TIMEOUT_NO_EFFECT`, call `revit_reconcile_operation` with the write's `op_id`. Second, verify by reading
with the recorded ledger target and pre-image (§4.12 of 0011, reused):

| Tool | `applied` | `not_applied` | `unknown` |
|---|---|---|---|
| Setters (`set_family_type_parameters`, `set_element_parameters`) | every target equals the requested value | every target equals the pre-image and the requested value differs from it | mixed, or a target unreadable |
| `set_element_type` | every element (by `unique_id`) has the requested type | every element has its pre-image type | mixed; an element not found by `unique_id` |
| `create_family_type` | a type of the requested name exists in the family and was absent in the pre-image | absent and absent before | present with other values |
| `revit_open_document`, `revit_save_document_as` | `model_status` path equals the file | another document is active | otherwise |

`revit_list_change_records` and `revit_get_change_impact` are extra evidence (the server tells which
elements it created). The result of a reconciled `applied` is built from the read, not from the lost
reply. Reads that need the Revit thread wait behind an open dialog (§4.7): a reconciliation that times
out is `unknown`, and the engineer decides.

### 4.11 Mapping ETABS frames to Revit elements, by reference

Unchanged from 0011 §4.11: the same calc `harness.frame_element_map`, the same inputs, basis fields and
method. The only new source is the `usage` field where the live check confirms it (Q7); the calc itself
does not change and no new golden case is added by this spec.

### 4.12 Ports (extends 0002 §4.5.9)

| Port method | Revit-MCP implementation |
|---|---|
| `preflight` | §4.3 |
| `acquire`, `release` | 0002 §4.4.1 lock keyed by program, pid and start time (pid from `server_info`; start time from the process inspector; replaces the pipe-name hash, which existed because Sasaah reports no pid) |
| `session_epoch` | increased on timeout, reconnect, server restart, revision jump without an adapter write |
| `locate`, `model_state` | the bound document if `model_status` `model_id` equals it; `loaded: false` otherwise; `HostInstance.pid` is the real pid **[added]** |
| `working_copy` | copy the file (hashes equal), `revit_open_document` with the copy path; checks of AC21; record identity. The copy stays open in Revit: `close_document` is not allowlisted (Q9) |
| `check_model`, `read_units`, `read_back`, `reconcile`, `supports_reconcile`, `preview` | §4.8, §4.6, §4.10; `reconcile` calls the server op first, then reads |
| `save` | `revit_save_document`; the revision is kept and the run report states the save |
| `save_as` | `revit_save_document_as`; lineage recorded |
| `restore` | `revit_apply_document_checkpoint` on the named checkpoint; later state is reported lost |
| `model_files` | the model file only |
| `started_instances`, `close_started` | empty; no-op |

**Write tool port.** `build_ports` dispatches on the adapter name: `sasaah-revit-mcp` keeps the 0011 port,
`revit-mcp` builds the MCP port of `_toolport_mcp.py` (same `AdapterToolPort` framework, same caller
shape, same ledger target and pre-send evidence as 0011 §4.12). The durable ledger target records the pid
and bound `model_id`. The permission-mode consequence moves with the tools: `work_on_copy` inserts a real
save after every write; `approve_each_write` works and the report states the save; file-copy promotion is
possible (save, then a later close outside this spec, Q9); `restore` after a host-state mismatch offers
`accept` (checkpoint) or `abandon`.

### 4.13 Tests without the host program

Unit, contract and workflow tests start the synthetic fake under `tests/fakes/revit_mcp/` as a real
stdio process through the harness launcher (POSIX in Linux CI, job objects on Windows) **[changed: B-760]**.
It serves exactly the allowlisted tools with the input schemas listed at the pinned commit (`schemas.json`),
whose fingerprint the allowlist header pins **[changed: B-760]**; it answers the documented reply shapes the
column scope needs and grows with the tasks that need more replies (collateral test edits, ADR-0036)
**[changed: B-760]**. Fault injection the server cannot express (an unanswered in-Revit approval, a wedged
Revit thread) stays in envelope unit tests and the live checks (§12), never by pretending **[changed: B-760]**.
Nothing under `tests/` ships (AC25) **[changed: B-760]**.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| Lengths, coordinates, elevations written (suffix `_mm`) | float | mm | finite | yes, engineering quantity | code-pack result or change set |
| `expected_instances` | list of element ids | | non-empty | no | the workflow (§4.8, Q4 of 0011 kept) |
| `compare.length_mm` | float | mm | ≥ 0 | basis field | design basis (0013 §2), no default |
| `mapping.offset_x_mm`, `_y_mm`, `_z_mm` | float | mm | finite | basis field | design basis or engineer, confirmed |
| `call_timeout_s`, `client_grace_s` (harness) and the server `--timeout-*` values in `args` | int/float | s | ≥ 1 / > 0 | no | `harness.toml`, required **[changed: B-691]** |
| `checks.readback_relative_tolerance_ratio` | float | 1 | > 0 | basis field | design basis (0002 G-2) |
| Outputs | envelopes of the kinds of §4.5 | canonical | | | adapter |

## 6. Errors

| Condition | Code | Fields |
|---|---|---|
| Tool not allowlisted; parameter unresolved or not writable; wrong reference shape | `INVALID_ARGUMENT` | `field` |
| Literal for an engineering quantity; reference errors; bounds | contract §5 codes | `field` |
| `unique_id` differs; shared type with other instances; type name exists; same `op_id` with different inputs | `CONFLICT` | message names counts, not other people's element data |
| Another document active; workshared model; stamped id unknown | `PRECONDITION_FAILED` (`model_open`) | message |
| Approval declined in Revit | `CONFIRMATION_REQUIRED` | message "declined in Revit" |
| Server and Revit errors, timeouts | §4.7 | as tabled |
| Batch over 500 items; unpageable reply | `LIMIT_EXCEEDED` | `received` |
| Edit kind without a tool; suffix without a table entry; operation a Revit year does not support | `NotImplementedGap` (`NOT_IMPLEMENTED`) | gap id |
| Build, fingerprint, option mismatch | `ServerCheck.ok` false → engine `SERVER_CHECK_FAILED` | `reason` |

## 7. Non-goals

- Any `revit-mcp` server or add-in change; the checkout is read-only to this work (Q1 aside, no dependency
  is added by this spec).
- Scripts, code execution, server-side `plans/*`, `export_*`/`import_*`, deletes, moves, or any escape
  hatch, including as a workaround for a gap.
- Creating, deleting or moving elements; levels and grids; family editing; materials, rebar, loads, the
  analytical model beyond later reads; sheets, views, export.
- Closing a document (Q9); workshared models; Revit years other than the pinned one.
- Writing the ETABS link into Revit (kept from 0011 Q5); classifying frames as columns; the column
  workflow and the ACI 318-14 column clauses (separate specs); engineering checks beyond read-back within
  a basis tolerance.
- Detecting engineer edits outside the read set except through the server revision.

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| The stamped `model_id` survives save-as, so two files share one stamp; the adapter binds the wrong lineage | R1 | `derived_from` registration on `save_as`/`working_copy` (§4.9); AC10, AC21; live test (L10) |
| A write times out after applying; reconciliation decides wrongly | R1 | Server op settles it first, then reading decides (§4.10); `unknown` goes to the engineer; AC18, AC20; live test (L5) |
| Writes land in the wrong document because the engineer switched the active one | R1 | `model_id` check before every call plus the server's own document guard (AC11); residual race told in the run report; L9 |
| A shared type changed for all its columns | R1 | AC14 rule; default flow creates a new type |
| A value written in the wrong unit | R1 | One suffix table, explicit units, mandatory read-back (AC7, AC17, AC19) |
| The owner changes the approval mode to `none` and an approved-but-wrong change applies silently | R1 | Harness approvals stay the front gate; doctor reports the mode; run report states it |
| The run blocks on an unanswered in-Revit approval (destructive tools) | R2 | `HOST_BUSY`, no retry storm; attended runs only for destructive steps; doctor and run report say so |
| Server behavior changes behind an unchanged schema | R1 | Commit plus lock-hash pin beside the fingerprint (§4.3) |
| The fake-mode server drifts from the live add-in | R2 | Contract test pins the fake-served tool set; live checks (§12) own the rest |
| Mapping pairs the wrong column | R1 | Calc unchanged; links never decide; engineer approves the map |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1, AC5 to AC7, AC17, AC26 (sanitizer), AC27, AC28 | Unit | `tests/unit/` |
| AC2, AC25, AC26, AC28 (kinds) | Contract (fake-mode server, markers `synthetic`, `recorded`) | `tests/contract/` |
| AC3, AC4, AC8 to AC16, AC18, AC19, AC21 to AC24 | Fake-host workflow (real engine, real fake-mode server processes) | `tests/workflow/` |
| AC20 | Replay (crash matrix) | `tests/replay/` |
| AC9 | Property (Hypothesis, derandomized in CI) | `tests/property/` |

Coverage floors 85% line and 75% branch (process/05 §2); mutation testing on `_errors_mcp.py`,
`_edits_mcp.py`, `_units_mcp.py` and `_reconcile_mcp.py` (R1).

## 10. Version impact

Part of `eng-harness` 0.1. New harness files for the `revit-mcp` adapter (with its pinned commit, lock
hash and fingerprints) are versioned with the package; a new `revit-mcp` build is a new allowlist header
and new recordings in a minor release. Changes to 0002 (the adapter-specific argv branch, the `single`
topology wording for Revit, `HostInstance.pid` now populated) are **[added]** in A1 and need an amendment
of 0002; plan T1 carries it. The Sasaah adapter files stay untouched.

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Tests start the real `revit-mcp` binary (fake mode) from a checkout; a pinned Python checkout as a test-only dependency needs a package ADR (A10) — or else a thin fake under `tests/fakes/` re-implements documented replies and drifts | Owner | Resolved by ADR-0037 item 3: a synthetic fake built from documented replies (B-760); the real binary runs in the owner's local check L1 **[changed: B-760]** |
| Q2 | Start form: `uv run --project <checkout>` against the pinned checkout versus an installed `revit-mcp` entry point | Owner | Checkout: only the checkout carries the verifiable pin (HEAD plus `uv.lock` hash). Revisit when the owner publishes the package |
| Q3 | Single `main` role serving the harness classes `session`, `call`, `long` **[changed: B-691]** | Owner | Accept: one process binds one instance; the backstop still guards every call |
| Q4 | Host lock keyed by program, pid and start time (0002 §4.4.1) instead of the pipe-name hash | Owner | Accept: the server reports the pid; reuse beats a Revit-specific helper |
| Q5 | `restore` maps to `revit_apply_document_checkpoint` (later state lost) rather than reopening a file | Owner | Accept for checkpoints the run created; file-level revert stays out of scope |
| Q6 | Rotation source (role parameter vs section-type record) and section dimensions from `revit_list_structural_section_types` | Owner | Confirm live (L6); rows without them stay out of the neutral kinds |
| Q7 | Framing `kind` from the `usage` filter (`beam`/`brace`) versus `other` | Owner | Map it once L7 confirms the values; no slope threshold in the adapter |
| Q8 | `plans/*` toolset denied (the harness never runs server-side plans) | Owner | Deny: plans execute tool sequences inside the server, outside the engine journal |
| Q9 | `revit_close_document` stays off the allowlist, so file-copy promotion still needs a later close step | Owner | Keep off for v1; a small later work item adds close plus promotion |
| Q10 | Approval mode `none` on a working copy for unattended runs | Owner | Allow only on copies the run opened, stated in the run report; never on the engineer's model |
| Q11 | An `eng-contract` minor adds `document_writable`, `view_active`, `elements_editable` and `path_allowed` to `Precondition`, or the owner accepts the interim `HOST_ERROR` mapping of section 4.7 **[changed: B-762]** | Owner | Add them in the next contract minor, with the etabs-mcp `model_path_ascii` and `host_visible` values |
| R-G1/R-G2 of 0011 | No save / close / revert under Sasaah | — | Closed by `save_document`, `save_document_as` and checkpoints; close stays Q9 |
| R-G3 of 0011 | No analytical model and no `check_model` | — | Closed for reads; analytical edits stay out of scope |
| R-G4/R-G5 of 0011 | No move; no material/rebar/load edits | — | Out of scope for the column workflow (movers exist but are not allowlisted) |
| R-G6 of 0011 | Raw internal doubles on writes | — | Closed: metric suffixes both directions (§4.6) |
| R-G7 of 0011 | Commit status ignored | — | Closed: `TransactionGroup` plus the failure handler; read-back kept as verification |
| R-G8 of 0011 | Parameters by display name | — | Closed for refs: `guid`/`builtin` preferred; `name` carries a warning |
| R-G9 of 0011 | Workshared copies unsafe | — | Kept: v1 refuses workshared models (AC21); sync is never sent |
| R-G10/R-G11 of 0011 | No journal; resend without idempotency | — | Closed: `op_id` journal, server reconcile op, change records |
| R-G12 of 0011 | Lists without `uniqueId`, capped, base level only | — | Closed: `unique_id` plus 64-bit `element_id` in every reply; paging to completion |
| R-G13 of 0011 | No server or add-in build id | — | Closed: `server_info` versions plus commit and lock-hash pin |
| R-G14 of 0011 | Identity cannot be stamped | — | Closed: stamped `model_id`; the harness store keeps the lineage |
| R-G15/R-G16 of 0011 | Column rotation, base/top; framing not classifiable | — | Progress: rotation and section records to confirm live (L6); `usage` to confirm (L7) |
| 0011 Q1/Q3/Q4 | Attended dialogs; two roles; shared-type rule | — | Dialogs gone for the column writes (harness approvals front); single role (Q3); shared-type rule kept |
| 0011 Q2 | Save/close tools as a project-lane request | — | Shrunk: the tools exist; only engine mode support and close (Q9) remain |
| 0011 Q5/Q6/Q8 | ETABS link write; origin offset; batch forwarders | — | Kept: no link write in v1; offset basis fields unchanged; forwarders do not exist here |
| A1 | **[added]** adapter-specific argv branch, `single` topology for Revit, populated `HostInstance.pid`, closed allowlist rule for this server, codes `READBACK_MISMATCH`, `READBACK_UNAVAILABLE`, `ELEMENT_MISSING`, `REVIT_WARNINGS_INCREASED` (kept from 0011), checkpoint save/restore | Owner | Accept with this spec. **[changed: B-760]** Six facts found against the server at the re-pinned commit `f07b31ec17d8c10f560000f48020027c79f8e858` (version `1.0.0rc1`): (1) no package ADR adds the real `revit-mcp` binary as a dev dependency (Q1), so tests use the synthetic fake of ADR-0037 item 3 and the real binary in fake mode runs in L1; (2) the 31 allowlisted tools all exist with those names but live in six toolsets — `core` (4), `read` (9), `structure_read` (3), `families` (4: `revit_list_family_types`, `revit_list_families`, `revit_create_family_type`, `revit_set_family_type_parameters`), `file` (9: `revit_get_project_units`, `revit_list_change_records`, `revit_get_change_impact`, `revit_open_document`, `revit_save_document`, `revit_save_document_as`, `revit_save_document_checkpoint`, `revit_apply_document_checkpoint`, `revit_list_document_checkpoints`) and `edit` (2: `revit_set_element_parameters`, `revit_set_element_type`) — so the old example hid 15; (3) the default toolsets without `--toolsets` are `core, read, structure_read, plans`, so `toolsets` is required non-empty and always passed; (4) the year files are at `src/revit_mcp/versions/<year>.toml`; (5) `--host-instance` and `--workspace` were spec'd but the merged T1 argv passes neither (`host_instance` was accepted only for the IDEA adapter); (6) no tool reports the add-in approval mode (`revit_get_server_info` data: `server_version`, `protocol_version`, `toolsets`, `connected`, `instances[{pid, revit_year, addin_version, channel, documents}]`, `capabilities`, `plans_count`) and the allowed directories are the repeatable server option `--allow-dir` (its `REVIT_MCP_ALLOWED_DIRS` variable is already forbidden by rule 4) |

Today's `sasaah-revit-mcp` adapter stays fully working beside the new one. It is retired — allowlist,
config wiring and docs — after the live check of §12 passes, by a later work item (lead
recommendation); this spec and its plan add without deleting.

## 12. Needs local test

No CI job runs Revit. The plan writes the steps into `docs/local-testing.md` and the record script under
`acceptance/scripts/`; the owner runs them on a copy of a structural model:

L1 the live `tools/list` of the `main` role against the allowlist fingerprint, the real binary in
`serve --host-mode fake` against the synthetic fake's `schemas.json` **[changed: B-760]**, the server and add-in
versions, the Revit year, the toolsets on, the approval mode and allowed dirs; L2 the reply fields of
every allowlisted read on a model with columns, framing, levels and grids (ids, suffixes, `model_id`,
`model_revision`); L3 `dry_run` on a setter: the change set, the rollback, the `dirty` flag; L4 the
approval: a destructive checkpoint apply with mode `destructive` (Yes, No, no answer) and what queued
calls do; L5 a killed call mid-write: `TIMEOUT_UNKNOWN_OUTCOME`, then `revit_reconcile_operation`, then
the read; L6 rotation, section dimensions, base and top, level of a column spanning stories; L7 framing
`usage` values; L8 type assignment: `ElementId`/`UniqueId` survival, joined framing; L9 active-document
behavior: a second open document, switching between calls, open on a copy, unsaved-changes refusal, a
workshared file; L10 save, save-as lineage (same stamp, derived identity) and the engineer's save; L11 an
engineer edit between two reads and the revision jump; L12 the owner's column families: names, GUIDs,
materials; L13 two Revit instances and `--host-instance`; L14 the mapping calc on a real ETABS and Revit
pair: offset, tolerance, ambiguity; L15 record mode on a copy, and the owner's review of recordings before
commit.
