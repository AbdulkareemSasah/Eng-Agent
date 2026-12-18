---
id: plan-b683-revit-mcp-adapter
issue: "B-683"
spec: packages/eng-harness/docs/specs/0019-revit-mcp-adapter.md
status: draft            # draft | approved (approved only by merging this file's own pull request)
size: standard
risk: [r1, r2, r3]  # r2 from the kinds fixtures of T5; r3 from the pyproject.toml r1_modules entry of T15
tasks:
  - id: T1
    # Supersedes plan 0011 for the new adapter path: T1 (framework branches for this server only),
    # T4 (build check and pipe: replaced by the commit/lock pin and the adapter argv). Not superseded:
    # plan 0011 T12 (the frame_element_map calc, unchanged) and the shared 0002 framework both adapters use.
    # Further supersede notes live on the tasks that replace them (T2 for 0011 T2/T3, T3 for 0011 T5,
    # T4 for 0011 T5/T5b, T5 for 0011 T6, T6 for 0011 T7, T7 for 0011 T11, T8 for 0011 T8, T9 for 0011 T9,
    # T10 for 0011 T10, T11 for 0011 T14b/T15, T12 for 0011 T13, T13 for 0011 T14, T15 for 0011 T16).
    title: Revit-MCP server section, adapter argv and build check
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_launch_args.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_session.py"
    max_changed_lines: 170
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_revit_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_revit_mcp_forbidden_options"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_revit_mcp_pins"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_session.py::test_build_check_reasons"
    covers: [AC1, AC3]
    depends_on: []
  # Added by B-760: facts 3 to 5 of the amendment (toolsets required and always passed, host_instance and workspace in the argv, versions under src/revit_mcp/).
  - id: T1b
    title: Revit-MCP argv and build-check corrections found against the server
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_launch_args.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_session.py"
    max_changed_lines: 80
    max_sessions: 1
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_revit_mcp_toolsets_and_instance"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_session.py::test_argv_toolsets_instance_workspace"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_session.py::test_versions_under_package"
    covers: [AC1, AC3, AC4]
    depends_on: [T1]
  - id: T2
    # Supersedes plan 0011 T2 (synthetic fake: the fake-mode server replaces it) and T3 (Sasaah allowlist); the synthetic fake of ADR-0037 item 3 (B-760).
    title: Revit-MCP allowlist data and pinned role fingerprints
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_allowlist_mcp.toml"
      - "packages/eng-harness/tests/fakes/revit_mcp/**"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_allowlist.py"
      - "packages/eng-harness/tests/contract/test_revit_mcp_allowlist.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 120
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_allowlist.py::test_entries_complete"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_allowlist.py::test_escape_hatches_refused"
      - "packages/eng-harness/tests/contract/test_revit_mcp_allowlist.py::test_against_fake_server"
      - "packages/eng-harness/tests/contract/test_revit_mcp_allowlist.py::test_fingerprints_from_server"
      - "packages/eng-harness/tests/unit/test_package_contents.py::test_revit_mcp_no_fakes_shipped"
    covers: [AC2, AC25]
    depends_on: [T1]
  - id: T3
    # Supersedes plan 0011 T5 in part (replies and units; errors move to T4).
    title: Revit-MCP reply parsing and unit suffix mapping
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_replies_mcp.py"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_units_mcp.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_replies.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_units.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_replies.py::test_parse_envelope"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_units.py::test_suffix_to_si"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_units.py::test_unmapped_suffix_listed"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_units.py::test_write_encoding"
    covers: [AC5, AC7, AC17]
    depends_on: [T2]
  - id: T4
    # Supersedes plan 0011 T5 and T5b in part (error table for the new envelope).
    title: Revit-MCP error and timeout mapping
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_errors_mcp.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_errors.py"
    max_changed_lines: 140
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_errors.py::test_mapping_table"
    covers: [AC6]
    depends_on: [T2]
  - id: T5
    # Supersedes plan 0011 T6 in part (the role map becomes typed references; the kinds stay unchanged).
    title: Revit-MCP parameter references and kinds fixtures
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_parameters_mcp.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_parameters.py"
      - "packages/eng-harness/tests/contract/test_revit_mcp_kinds.py"
      - "packages/eng-harness/tests/data/kinds/revit_mcp/**"
    max_changed_lines: 130
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_parameters.py::test_role_map_rules"
      - "packages/eng-harness/tests/contract/test_revit_mcp_kinds.py::test_fixtures"
    covers: [AC16, AC28]
    depends_on: [T3]
  - id: T6
    # Supersedes plan 0011 T7 (state reader for the new tools, revision and neutral kinds).
    title: Revit-MCP state reader, fingerprint and neutral kinds
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_state_mcp.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py"
      - "packages/eng-harness/tests/property/test_revit_mcp_fingerprint.py"
    max_changed_lines: 190
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py::test_kinds_and_ids"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py::test_revision_from_server"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py::test_paging_completes"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py::test_active_document_checked"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_state.py::test_neutral_kinds_complete_rows_only"
      - "packages/eng-harness/tests/property/test_revit_mcp_fingerprint.py::test_order_independent_and_edit_sensitive"
    covers: [AC8, AC9, AC11, AC12]
    depends_on: [T5]
  - id: T7
    # Supersedes plan 0011 T11 (session operations, identity and host lock for the new server).
    title: Revit-MCP session operations, stamped identity and pid-keyed lock
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_session_mcp.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_hostlock.py"
    max_changed_lines: 190
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_working_copy"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_working_copy_identity"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_engineer_save_registered"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_workshared_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_save_and_save_as"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_restore_checkpoint"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_session_ops.py::test_never_starts_or_closes"
      - "packages/eng-harness/tests/workflow/servers/test_revit_mcp_hostlock.py::test_pid_key"
    covers: [AC10, AC21, AC22, AC23, AC24]
    depends_on: [T6]
  - id: T8
    # Supersedes plan 0011 T8 (edit kinds for op_id/confirm/typed references).
    title: Revit-MCP edit kinds, value encoding and write preconditions
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_edits_mcp.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py"
    max_changed_lines: 190
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py::test_edit_mapping"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py::test_shared_type_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py::test_duplicate_no_overrides"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py::test_parameter_resolution"
    covers: [AC13, AC14, AC15, AC16]
    depends_on: [T6]
  - id: T9
    # Supersedes plan 0011 T9 (read-back and check_model for the new server codes).
    title: Revit-MCP read-back and check_model wiring
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_checks_mcp.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_readback.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_readback.py::test_mismatch"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_readback.py::test_check_model_issues"
    covers: [AC19]
    depends_on: [T8]
  - id: T10
    # Supersedes plan 0011 T10 (server-op-first reconciliation) and the crash-matrix part of T15.
    title: Revit-MCP server-op reconciliation and crash matrix
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/revit/_reconcile_mcp.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_reconcile.py"
      - "packages/eng-harness/tests/replay/test_revit_mcp_resume.py"
    max_changed_lines: 180
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_reconcile.py::test_timeout_then_server_reconcile"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_reconcile.py::test_idempotent_retry_applied"
      - "packages/eng-harness/tests/replay/test_revit_mcp_resume.py::test_crash_matrix"
    covers: [AC18, AC20]
    depends_on: [T9]
  - id: T11
    # Supersedes plan 0011 T14b and the wiring part of T15 (dispatch by adapter name, same port framework).
    title: Revit-MCP tool port, model binder and build_ports dispatch
    files:
      - "packages/eng-harness/src/eng_harness/adapters/revit/_toolport_mcp.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_toolport.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_toolport.py::test_build_ports_dispatches_revit_mcp"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_toolport.py::test_write_preview_call_and_read_back"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_toolport.py::test_reconcile_lost_write_through_tool_port"
    covers: [AC13, AC18, AC19, AC20]
    depends_on: [T10, T7]
  - id: T12
    # Supersedes plan 0011 T13 (record scenario for the new envelope and identity).
    title: Revit-MCP record mode scenario, sanitizer and record script
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_record.py"
      - "packages/eng-harness/acceptance/recordings/README.md"
      - "packages/eng-harness/acceptance/scripts/record_revit_mcp.py"
      - "packages/eng-harness/tests/fakes/recorded/**"
      - "packages/eng-harness/tests/unit/servers/test_record.py"
      - "packages/eng-harness/tests/contract/test_revit_mcp_recordings.py"
    max_changed_lines: 140
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_record.py::test_revit_mcp_sanitized"
      - "packages/eng-harness/tests/contract/test_revit_mcp_recordings.py::test_adapter_on_recordings"
    covers: [AC26]
    depends_on: [T11]
  - id: T13
    # Supersedes plan 0011 T14 (doctor checks for the new server).
    title: Doctor checks for the Revit-MCP server
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/doctor.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
    max_changed_lines: 110
    max_sessions: 1
    tests_first:
      - "packages/eng-harness/tests/unit/test_doctor.py::test_revit_mcp_checks"
    covers: [AC27]
    depends_on: [T1, T2]
  - id: T14
    title: Instance pinning, local-testing document and retirement note
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_target.py"
    max_changed_lines: 100
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_target.py::test_instance_pinned"
    covers: [AC4]
    depends_on: [T11, T7, T12, T13, T1b]
  - id: T15
    # Supersedes plan 0011 T16 (mutation scope for the new modules).
    title: "Mutation scope: the section 9 modules in r1_modules"
    files:
      - "packages/eng-harness/pyproject.toml"
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/contract/test_mutation_scope.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_errors.py"
      - "packages/eng-harness/tests/workflow/adapters/test_revit_mcp_edits.py"
      - "packages/eng-harness/tests/unit/adapters/test_revit_mcp_units.py"
    max_changed_lines: 60
    max_sessions: 1
    tests_first:
      - "packages/eng-harness/tests/contract/test_mutation_scope.py::test_spec_0019_section_9_modules_in_r1"
    covers: []
    depends_on: [T3, T4, T8, T10]
---

# Implementation plan: the `revit-mcp` adapter

## 1. Approach

The adapter is a second Revit module beside the Sasaah one of [plan 0011](0011-revit-adapter.md): the 0002
framework (server manager, build check, allowlist loader, envelopes, ledger, `HostPort` and `ToolPort`
shells, identity, record mode, doctor) is reused, and this plan adds only what `revit-mcp` needs. The
Sasaah adapter files stay untouched, and both adapters coexist until the live check passes (spec §11).
Risky and shared parts come first. T1 extends the shared config, argv builder and build check with the
adapter-specific branch (the only shared-code task, so it lands first and carries the CSI suite as its
regression proof). The allowlist (T2) comes next, then the parsing everything depends on: replies and
units (T3), errors (T4), parameter references (T5). The state reader (T6) precedes the writes because every
write verifies the active document against a read. Session operations (T7) and edit kinds (T8) run side by
side in dependency order, followed by read-back (T9) and reconciliation (T10), in the order the engine
needs them (server settle, then read). The tool port (T11) assembles the tested pieces on the shared
framework. Recordings (T12) and the doctor (T13) are independent of the port. T14 pins the instance,
writes the local-testing document (spec §12, L1 to L15) and records the retirement note for the Sasaah
adapter. T15 extends the mutation scope to the new R1 modules.

Every task is test-first ([process/05](../../../../design/process/05-testing-and-verification.md) §9): its
first commit holds the tests of `tests_first`, and they fail on `build/v1`. `max_changed_lines` counts
non-test code, as in plan 0011; the budgets stay under 200 because the framework, the kinds and the
mapping calc already exist (merged Revit tasks measured 400 to 670 source lines for the same scope built
from scratch). If a task measures over, it is split by a plan amendment in its own reviewed pull request,
not given a bigger budget. Nothing in this plan needs a host program in CI: every workflow test drives the
synthetic fake of T2 (ADR-0037 item 3, B-760), which later tasks extend as collateral test edits
(ADR-0036) **[changed: B-760]**.

R1 content in bootstrap mode ([ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md)
§4): no calc is added or changed, so no verification record or owner approval is needed; the parameter
role map ships as data. No task edits a protected path except `docs/local-testing.md` (T14) and
`tests/contract/test_mutation_scope.py` alongside `pyproject.toml` (T15, R1 review as in plan 0011 T16).

## 2. Tasks

**T1 Config and build check** (spec §4.2, §4.3). `[servers.revit]` for `adapter = "revit-mcp"`: checkout
key, single `main` role with harness classes `session`/`call`/`long` and `call_timeout_s`, server `--timeout-*`
flags in `args`, `{ server_commit, uv_lock_sha256, version }` build pin **[changed: B-691]**, required and
forbidden options, the adapter-specific argv branch (no `--call-timeout-sec`, no `--audit-log`), and the
commit/lock/fingerprint checks. The plan 0002 suite that reads these structures changes only in how it constructs them, never in
what it expects.

**T1b Argv and build-check corrections** (spec §4.2, §4.3) **[changed: B-760]**. Requires a non-empty
`toolsets` and always passes `--toolsets` (the server default enables `plans`), passes `--host-instance`
when `host_instance` is set and `--workspace` when `workspace` is set, and reads the Revit year files
under `src/revit_mcp/versions/`.

**T2 Allowlist** (spec §4.4). The closed allowlist entries with kind, class, effect, confirm, units,
result kind and read-back, the deny-at-load rule, and the role fingerprint header pinned from the
synthetic fake of T2 at the pinned commit (`schemas.json`) (ADR-0037 item 3, B-760) **[changed: B-760]**;
later tasks extend the fake as collateral test edits (ADR-0036) **[changed: B-760]**.

**T3 Replies and units** (spec §4.5, §4.6). The `structuredContent` envelope parser with the provenance
block, and the suffix table with conversions through `eng_contract.units`.

**T4 Errors** (spec §4.7). The 16-code mapping with `retryable`, preconditions, `host_code` passthrough
and the write-certainty rule (only `TIMEOUT_NO_EFFECT` is certain; everything else reconciles).

**T5 References and kinds** (spec §4.5, §4.8). Typed parameter references (`guid`/`builtin` direct, `name`
with warning), the family role map loader with statuses, and the kinds contract fixtures.

**T6 State** (spec §4.5, §4.9). The reader (server info, model status, levels, grids, structural lists,
details, role parameters, types, section types, worksets, warnings), paging to completion, the server
revision, the fingerprint, and the neutral kinds for complete rows.

**T7 Session** (spec §4.9, §4.12). `working_copy` with its checks, save and save-as with lineage,
checkpoint save/apply/list, the stamped-identity rules with `derived_from`, the workshared refusal, the
empty `started_instances`, and the pid-keyed host lock.

**T8 Edits** (spec §4.8). `op_id`/`confirm` builders, batch sizing to 500, typed references, the
shared-type exact-set rule, duplicate-name refusal, parameter resolution from the prior read.

**T9 Read-back and checks** (spec §4.8). Mandatory read-back per tool, the tolerance rule, and the
`check_model` code mapping with the adapter-added warning codes.

**T10 Reconciliation** (spec §4.10). Server-op-first settlement, per-tool read rules, change-record
evidence, the crash matrix against real fake-mode processes (the synthetic fake of T2, ADR-0037 item 3,
B-760) **[changed: B-760]**; this task extends the fake as a collateral test edit (ADR-0036) **[changed: B-760]**.

**T11 Tool port** (spec §4.12). Dispatch by adapter name in `build_ports`, the MCP host and tool ports on
the shared `AdapterToolPort` framework, preview from arguments and pre-image, attended and lost-write
settlement, the pid-and-`model_id` ledger target.

**T12 Recordings** (spec §4.13). The Revit-MCP record scenario (titles, paths, user names, `model_id`
placeholders, `op_id` normalization), the sanitizer test, the recorded-reply contract tests, and the
record script for the owner's local run.

**T13 Doctor** (AC27). Commit and lock-hash checks, fingerprint, instance pid and Revit year, approval
mode, allowed dirs, open document base name, and the backstop warning.

**T14 Wiring and documents** (AC4, spec §12). The instance-pinning test through the assembled ports, the
Revit-MCP section of `docs/local-testing.md` (L1 to L15), and the retirement note for the Sasaah adapter
after the live check passes.

**T15 Mutation scope** (spec §9). Adds the four `_mcp` modules to `r1_modules`, adds the guard test, and
strengthens the existing tests until each module reaches the floor, measured per module as plan 0011 T16
states. No source module is listed: the work strengthens tests only.

## 3. Dependencies

- Runtime: none new (`mcp`, `eng-contract`, `pydantic` as in plan 0011). Development: the synthetic
  fake of T2 under `tests/fakes/revit_mcp/`, built from documented replies only (Q1 resolved by
  ADR-0037 item 3, B-760) **[changed: B-760]**; no package ADR and no pinned checkout are needed for
  tests, and the real binary in fake mode runs in the owner's local check L1 **[changed: B-760]**.
  Later tasks extend the fake as collateral test edits (ADR-0036) **[changed: B-760]**.
- The 0002 framework and the 0011 kinds and calc exist; no engine or calc-framework dependency is added.
- Spec 0004 (design basis template) needs no change: the offset and tolerance basis fields are reused.
- Owner decisions that do not block T1 to T13: the spec's Q1 to Q10 (the recommendations are
  implemented). The owner's live checks (§12) run after T14.

## 4. Verification

- Local gate per task (`uv run eng-gate check` with the harness profile); the pull request links its CI run.
- Fake-host workflow tests run the synthetic fake of T2 (ADR-0037 item 3, B-760) **[changed: B-760]** as
  a real process through the harness launcher (POSIX in Linux CI); later tasks extend the fake as
  collateral test edits (ADR-0036) **[changed: B-760]**.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; the security
  lens on T1 and T2 (the argv branch and the deny-at-load rule are the barrier against server-side plans
  and exports); R1 review of T6 to T10 against the spec's revision, read-back and reconciliation rules.
  Second-family review and owner approvals are `awaiting owner` (ADR-0028 §4).
- Needs local test (spec §12, listed in `docs/local-testing.md` by T14): everything that drives real
  Revit. No task claims a live result.

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its dependants.
T1 changes shared structures: its revert restores the Sasaah-only shapes, and the plan 0002 suite is its
regression test. The Revit-MCP allowlist is data: a wrong entry is fixed forward, and a `revit-mcp`
build the allowlist was not tested with is refused by the build check rather than run. Nothing here
writes to Revit in CI.
