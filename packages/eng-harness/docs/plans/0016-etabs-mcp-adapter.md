---
id: plan-b680-etabs-mcp-adapter
issue: "B-680"
spec: packages/eng-harness/docs/specs/0016-etabs-mcp-adapter.md
status: draft            # draft | approved (approving this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (plans 0008/0012 pattern)
tasks:
  - id: T1
    title: etabs-mcp server section, build pin, single topology and error pass-through
    files:
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/__init__.py"  # amendment B-688: the new package
      - "packages/eng-harness/src/eng_harness/servers/_session.py"  # amendment B-688: the build label tolerates a pin with no executable (spec 4.2)
      - "packages/eng-harness/tests/unit/adapters/test_etabs_errors.py"  # amendment B-688: the error table tests
      - "packages/eng-harness/tests/workflow/servers/test_session.py"  # amendment B-688: the build label case
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.etabs_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # build_ports selects the adapter by the section's adapter value
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_errors.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/unit/adapters/test_toolport.py"
      - "packages/eng-harness/tests/contract/test_etabs_allowlist.py"
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_etabs_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_etabs_mcp_forbidden_options"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_etabs_mcp_single_topology"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_etabs_mcp_fingerprint_definition"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_etabs_entries_complete"
      - "packages/eng-harness/tests/unit/adapters/test_toolport.py::test_etabs_not_allowlisted"
    covers: [AC1, AC2, AC3, AC7]
    depends_on: []
  - id: T2
    title: Synthetic etabs fake and its schema check
    files:
      - "packages/eng-harness/tests/fakes/etabs_mcp/**"
      - "packages/eng-harness/tests/contract/test_etabs_allowlist.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 150
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/contract/test_etabs_allowlist.py::test_fake_schemas_match_documented"
      - "packages/eng-harness/tests/unit/test_package_contents.py::test_etabs_fake_not_shipped"
    covers: [AC18]
    depends_on: [T1]
  - id: T3
    title: Session lifecycle, HostPort open/save/restore/status and .EDB routing
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.etabs_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_transition.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"  # the etabs-mcp engine stop of AC2
      - "packages/eng-harness/tests/workflow/servers/test_guard.py"  # parametrized over the new adapter
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session.py::test_launch_records_instance"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session.py::test_attach_never_closed"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session.py::test_visible_launch_kept"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_etabs_mcp_build_mismatch_stops_run"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_etabs_crash_restart_attaches"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session_ops.py::test_working_copy_edb"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_session_ops.py::test_save_conflict_and_results_flag"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_transition.py::test_edb_routes_to_etabs_mcp"
    covers: [AC4, AC5, AC6, AC8, AC20]
    depends_on: [T1, T2]
  - id: T4
    title: Model-state reader with frame details and typed materials, fingerprint, check_model
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.etabs_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_state.py"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_replies.py"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_checks.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_state.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_checks.py"
      - "packages/eng-harness/tests/property/test_fingerprint.py"
    max_changed_lines: 350
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_state.py::test_kinds_and_fingerprint"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_state.py::test_status_identity_and_revision"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_state.py::test_missing_and_omitted_fields"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_checks.py::test_check_model_issues"
      - "packages/eng-harness/tests/property/test_fingerprint.py::test_etabs_order_independent_and_edit_sensitive"
    covers: [AC9, AC10, AC11, AC12]
    depends_on: [T2]
  - id: T5
    title: Edits with op_id pass-through, read-back and reconcile through the server report
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.etabs_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_tools.py"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_edits.py"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_reconcile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_edits.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_reconcile.py"
    max_changed_lines: 350
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_edits.py::test_edit_kinds"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_edits.py::test_unsupported_not_retried"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_reconcile.py::test_outcomes_per_tool"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_reconcile.py::test_long_tools_unknown_without_proof_of_end"
    covers: [AC13, AC14]
    depends_on: [T3, T4]
  - id: T6
    title: Analysis, results and host-design readers
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.etabs_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_tools.py"  # T6 may only merge the result-reader tokens, argument models and readers (the plan 0008 T7 pattern); T5 owns the edit builders
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_analysis.py"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_analysis.py::test_save_first_and_locked"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py::test_result_kinds"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py::test_stale_analysis_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py::test_design_results_raw"
    covers: [AC15, AC16]
    depends_on: [T5]
  - id: T7
    title: Recordings contract tests, crash matrix, doctor rows, local-testing list
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/record_etabs_mcp.py"
      - "packages/eng-harness/src/eng_harness/doctor.py"  # etabs-mcp doctor rows for AC19 (amendment B-713)
      - "packages/eng-harness/tests/contract/test_etabs_recordings.py"
      - "packages/eng-harness/tests/workflow/test_etabs_cycle.py"
      - "packages/eng-harness/tests/replay/test_etabs_resume.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
      - "packages/eng-harness/tests/windows/test_doctor_windows.py"
      - "packages/eng-harness/tests/unit/servers/test_record.py"
    max_changed_lines: 250
    max_sessions: 3
    # Amendment B-723: the cycle and crash-matrix tests exercise T5 and T6, merged before T7, so they pass at the
    # merge base (TF004); they stay in T7's files as ordinary tests, outside tests_first.
    tests_first:
      - "packages/eng-harness/tests/contract/test_etabs_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/contract/test_etabs_recordings.py::test_synthetic_matches_recordings"
      - "packages/eng-harness/tests/unit/test_doctor.py::test_etabs_mcp_checks_and_output"
      - "packages/eng-harness/tests/unit/servers/test_record.py::test_etabs_sanitized_and_manifest"
    covers: [AC17, AC19]
    depends_on: [T6]
  - id: T8
    title: "Documents: plans 0010 and 0013 wait for the new reader task instead of plan 0002 T25"
    files:
      - "packages/eng-harness/docs/plans/0010-design-isolated-footing.md"  # T9 waits for this plan's T4 (was: plan 0002 T25)
      - "packages/eng-harness/docs/plans/0013-column-workflow.md"  # T10b/T11 wait for this plan's T4 (was: plan 0002 T25)
    max_changed_lines: 50
    max_sessions: 1
    tests_first: []
    covers: []
    depends_on: [T4]
  - id: T9
    title: Owner live checks, gap closure record and CSI ETABS retirement
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"  # the §12 runs, recorded by the owner
      - "packages/eng-harness/src/eng_harness/adapters/csi/_allowlist.toml"  # T9 may only remove the ETABS entries and re-pin the ETABS fingerprint (AC21)
      - "packages/eng-harness/tests/contract/test_csi_allowlist.py"
    max_changed_lines: 100
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_csi_allowlist.py::test_etabs_entries_retired"
    covers: [AC21]
    depends_on: [T7, T8, T11, T12, T14]  # T11: the cycle's ETABS path (spec Q9); T12: its edits, save and restore (spec 4.11); T14: design results stored as harness.csi_design_results/1 for the cycle's host verdicts (spec AC28, amendment B-830); the CSI ETABS entries retire only once the cycle no longer calls csi_* on an ETABS run (amendments B-727, B-731)
  - id: T10
    title: Composed reads etabs_read_model_state and etabs_read_analysis_messages through EtabsToolPort
    files:
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_read_state_tool.py"  # new: the two composed reads over the T4 reader and etabs_read_table (spec 4.10)
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_tools.py"  # serve the two tools as adapter-local (the CSI _local pattern); T5 owns the edit builders, T6 the result readers
      - "packages/eng-harness/src/eng_harness/_kinds.py"  # register harness.etabs_analysis_messages/1 (rows as read); the store needs the entry
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_read_state.py"  # new: parts, messages and errors against the synthetic fake
      - "packages/eng-harness/pyproject.toml"  # R1 entry for the new module (the CSI read-state tool is R1: silent wrong-state risk)
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_read_state.py::test_model_state_parts_and_kinds"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_read_state.py::test_analysis_messages_stored"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_read_state.py::test_truncated_and_missing_rows"
    covers: [AC22, AC23, AC24]
    depends_on: [T4, T6]
  - id: T11
    title: Edit cycle on etabs-mcp through the adapter-keyed tool-name map (spec Q9)
    files:
      - "packages/eng-harness/src/eng_harness/workflows/model_edit_cycle/_cycle.py"  # the map and every csi_* call site through it; block versions move with the edit
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"  # regenerated entries of the changed blocks (spec 0001 4.2)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/unit/edit_cycle/test_tool_names.py"  # new: the map resolves every name the cycle calls on both adapter columns
      - "packages/eng-harness/tests/workflow/edit_cycle/test_etabs_cycle.py"  # new: read_state on a .EDB run through the etabs-mcp names against the synthetic fake
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/edit_cycle/test_tool_names.py::test_etabs_names"
      - "packages/eng-harness/tests/unit/edit_cycle/test_tool_names.py::test_csi_names_unchanged"
      - "packages/eng-harness/tests/workflow/edit_cycle/test_etabs_cycle.py::test_read_state_through_etabs_tools"
    covers: [AC25]
    depends_on: [T10]
  - id: T12
    title: "Edit-cycle edits, save and restore on etabs-mcp (spec 4.11)"
    files:
      - "packages/eng-harness/src/eng_harness/workflows/model_edit_cycle/_cycle.py"  # the per-item edit dispatch gains the adapter-keyed etabs column (T5 tool plus etabs-shaped arguments); the T11 mapped names stand
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_tools.py"  # serve the two session operations through the port beside it (the CSI SESSION_TOOLS pattern), delegating to the T3 HostPort session ops, which stay unchanged
      - "packages/eng-harness/src/eng_harness/blocks.lock.json"  # regenerated entries of the changed blocks (spec 0001 4.2)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/unit/edit_cycle/test_etabs_edit_args.py"  # new: each item kind selects the T5 tool with etabs-shaped arguments on the etabs column; the CSI column is unchanged
      - "packages/eng-harness/tests/workflow/edit_cycle/test_etabs_cycle.py"  # T11's file: the edit, save and restore path on a .EDB run through the synthetic fake
    max_changed_lines: 300
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/edit_cycle/test_etabs_edit_args.py::test_etabs_edit_names_and_args"
      - "packages/eng-harness/tests/workflow/edit_cycle/test_etabs_cycle.py::test_edits_through_etabs_tools"
      - "packages/eng-harness/tests/workflow/edit_cycle/test_etabs_cycle.py::test_save_and_restore_through_port"
    covers: [AC26]
    depends_on: [T11]
  - id: T13
    # Amendment (B-736, documents only): the etabs-mcp dispatch branch of build_ports. The four B-736 wiring
    # tasks share adapters/__init__.py and land in plan order 0016, 0018, 0017, 0022, so this task is first.
    title: Wire the etabs-mcp host port and tool port into build_ports
    files:
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # the etabs-mcp dispatch branch beside the CSI and IDEA branches
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_build_ports.py"  # new: dispatch over the synthetic fake
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_build_ports.py::test_etabs_section_wires_host_and_tool_ports"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_build_ports.py::test_composed_read_served_through_build_ports"
    covers: [AC27]
    depends_on: [T3, T5, T6, T10]  # T3 EtabsHostPort; T5 and T6 EtabsToolPort builders and readers; T10 the composed reads
  - id: T14
    # Amendment (B-830, documents only): host design results as raw CSI rows (spec Q10, AC28, 4.7). The edit cycle's
    # step 14 harness.host_design_verdicts accepts only harness.csi_design_results/1; the sap2000-mcp adapter already
    # stores its design results under that kind, raw, never a verdict (spec 0018), and this task does the same for
    # etabs_get_design_results. The assertion of etabs.design_results/1 in tests/workflow/test_etabs_cycle.py follows
    # this spec change: it is the spec change, not a weakened test.
    title: Host design results as harness.csi_design_results/1 (spec AC28)
    files:
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_tools.py"  # a RESULT_READERS entry storing the rows as harness.csi_design_results/1, raw (spec 4.7)
      - "packages/eng-harness/src/eng_harness/adapters/etabs_mcp/_allowlist.toml"  # the result_kind of etabs_get_design_results becomes harness.csi_design_results/1
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py"  # the new AC28 test
      - "packages/eng-harness/tests/workflow/test_etabs_cycle.py"  # its assertion of the stored kind follows this spec change (see the comment above)
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"  # pins the allowlist row of etabs_get_design_results, whose result_kind follows the allowlist change above
    max_changed_lines: 80
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_etabs_results.py::test_design_results_stored_as_csi_rows"
    covers: [AC28]
    depends_on: [T6, T11]  # T6: the result readers; T11: the cycle's design-results step that reads the stored rows (spec Q9)
---

# Implementation plan: ETABS through etabs-mcp

## 1. Approach

The CSI adapter of plan 0002 already carries everything server-neutral, so this plan adds one server in the order
of risk. T1 fixes what may be called on `etabs-mcp` (server section, build pin, single topology, the allowlist shape
and the error table), which is the safety boundary. T2 extends the test-only fake so every later task runs against a
real fake process with the documented reply shapes. T3 wires the session lifecycle that has no CSI counterpart
(startup flags instead of launch tools, launch identification from the server record, close by server stop, crash
restart by re-attach) together with the HostPort open/save/restore/status reads. T4 reads: the model-state mapping
with frame details and typed materials, the fingerprint and the check_model codes. T5 writes: the edit mapping with
`op_id` pass-through, read-back and reconciliation through the server's report. T6 runs the analysis and reads
results. T7 closes the loop end to end with recordings and the crash matrix. T8 is documents-only and moves the plan
0010 and 0013 waits from 0002 T25 to this plan's T4. T9 is the owner's live check, which closes H-G11, H-G12 and
S12-G8 on the recorded replies and retires the CSI ETABS profile. T10 serves the T4 reader and the analysis
messages to `ctx.tool` as adapter-local composed reads (amendment B-727; plan 0010 T9 and plan 0013 T11 wait for
it, since block code cannot import the reader directly). T11 maps the edit cycle's `csi_*` calls onto the
`etabs-mcp` names; T12 carries the cycle's edits with etabs-shaped arguments and serves its save and restore steps
through the port (amendment B-731). T9 waits for both, since the retirement must not strand the cycle without an
ETABS path.

Every task is test-first: its first commit is `test:` with the tests in `tests_first`, failing on `build/v1`
(process/05 §9). Each task adds a `CHANGELOG.md` line. No public module is added (everything is internal), so
`[tool.eng-gate] public_modules` gains only the internal-module entries in the 0008/0012 pattern. Tasks that share a
source file are serialized by `depends_on`: `adapters/__init__.py` (T1 for the adapter selection, T13 for the
etabs-mcp dispatch branch; the four B-736 wiring tasks of plans 0016, 0018, 0017 and 0022 share it and land in that
order), `_allowlist.toml` (T1; T9 for the retirement only),
`adapters/etabs_mcp/_tools.py` (T5 for the edit builders, T6 for the result readers only, T10 for the
composed-read serving),
`tests/contract/test_etabs_allowlist.py` (T1, T2), `test_session.py` and `test_guard.py` (T3).

Reuse (spec §2): everything in plan 0002; the `etabs-mcp` documentation and the generated `docs/tools.md` at the
pinned commit as the only source of reply shapes, never copied code.

## 2. Tasks

**T1 Separation** (spec §4.2, §4.4, §4.8). `[servers.<name>]` with `adapter = "etabs-mcp"`, the build pin
`{ server_commit, uv_lock_sha256, version }` **[changed: B-691]**, the `single`-topology refusal of a second role, the `plans`
refusal, the timeout requirements; `build_ports` selects the adapter by the section's `adapter` value; the
`etabs-mcp` allowlist header with the pinned tool-list fingerprint; the error pass-through table of §4.8 (with the
interim mappings for `host_owned` and the minor-less `model_path_ascii`/`host_visible` rows, which a later
`eng-contract` minor completes). Before starting, the writer lists the enabled toolsets' catalog with
`etabs-mcp --list-tools --include-unverified` at the pinned commit and checks every allowlisted entry against it.

**T2 Fake** (spec §4.9). Test code only: `tests/fakes/etabs_mcp/` serves the allowlisted surface with the documented
envelope shape and the behaviors the adapter relies on (single-instance binding, `model_locked` after analysis,
`host_owned` in attach mode, `NOT_SUPPORTED_BY_VERSION` for the V-04 shapes, paging, R-1 omissions, the four control
faults). No `etabs-mcp` import anywhere in it. The contract test keeps its tool list equal to the documented
schemas, and the packaging test keeps it out of the built package.

**T3 Session** (spec §4.3, §4.4, AC20). Launch identification from the server's instance record confirmed by the
process inspector; attach by pid; the harness host lock keyed by pid and start time; `close_started` by server stop
for launched instances and never for attached ones; visible launches with `--keep-host-on-exit` reported left
running; crash restart by re-attach with epoch and wedge rules; `open_original`, `working_copy`, `restore`,
`etabs_save_model` with `CONFLICT` and the results-survival flag; `.EDB` routing to the new adapter while the CSI
adapter keeps SAFE and SAP2000.

**T4 State** (spec §4.5). The reader: stories, grids, joints with restraints, frames joined with details (kind,
joints, rotation), sections with `dims_mm` and area `thickness_mm`, typed materials with R-1 omissions as `info`
issues, load set with assigned loads, status with the server's `model_id`/`model_revision`; the fingerprint and its
property test; `UNEXPECTED_REPLY` for unmappable rows; the check_model code mapping.

**T5 Edits** (spec §4.6). The edit mapping with `dry_run` first and `op_id` pass-through; `NOT_SUPPORTED_BY_VERSION`
never retried; read-back at the next `check_model`; reconciliation through `etabs_reconcile_operation` with the
report stored as evidence; analysis and design keep the `unknown` rule.

**T6 Analysis and results** (spec §4.7). Synchronous `etabs_run_analysis` with the engine save first, `saved_to`
journaled, `locked` read after; status polling only after a timeout; the results readers to their neutral kinds with
the `analysis_current` refusal passed through; design results raw with `source: host`; tables as the typed-read
fallback with field maps; the EG-1 combination-list caveat as a gap test.

**T7 End to end** (spec AC17, AC19, §12). The cycle test block through the real engine and fake processes, the crash
matrix at each write step, the recorded-reply contract tests (run on every applicable committed recording under
`acceptance/recordings` and on the synthetic recording produced by record mode; the real server is verified only
once the owner commits a recording, the B-573 pattern), the record script gaining an `etabs-mcp` scenario, the
doctor rows, and the spec §12 list in `docs/local-testing.md`.

**T8 Plan dependencies (documents only).** Moves the plan 0010 T9 wait and the plan 0013 T10b/T11 wait from 0002 T25
to this plan's T4, naming the new reader task in their `depends_on` comments. No source file is listed: if the lead
prefers to do this in a follow-up amendment, T8 is dropped and T9 depends on T7 only.

**T9 Live check and retirement (owner-gated).** Starts only after the owner has run the §12 list and committed the
recordings. Then: the reply spellings are pinned in the mapping (H-G11, H-G12, S12-G8 close for ETABS on the recorded
evidence), the gap tests they replace are updated because the accepted behavior changes (a spec change, never a test
changed to pass), and the CSI allowlist loses its ETABS entries with the ETABS fingerprint re-pinned (AC21). If the
live check shows that a gap cannot close, this task records that instead and the gap stays. T9 also waits for T11
(amendment B-727) and T12 (amendment B-731): the entries retire only once the edit cycle edits, saves and restores
through `etabs-mcp`. It also waits for T14 (amendment B-830): the cycle's host verdicts read design results that
ETABS reaches through `etabs-mcp`.

**T10 Composed reads** (spec §4.10, AC22 to AC24; amendment B-727). The two adapter-local tools over the T4 reader
(state) and `etabs_read_table` (messages): the eight neutral kinds plus the status kind as the parts of the first,
the rows-as-read messages kind of the second; `LIMIT_EXCEEDED`, `UNEXPECTED_REPLY` and the reader's own errors;
served by `EtabsToolPort` beside the port like the CSI `_local` entries. The `_kinds.py` registration the store
needs and the R1 entry for the new module join this task.

**T11 Edit cycle on etabs-mcp** (spec Q9, AC25; amendment B-727). The adapter-keyed tool-name map for every `csi_*`
name `_cycle.py` calls (`csi_read_model_state`, `csi_save_model`, `csi_open_revision`, `csi_run_analysis`,
`csi_design_run`, `csi_read_analysis_messages`, `csi_results_story_drifts`, `csi_design_results`), with the
`etabs-mcp` column from T10 (reads), T5 (edits) and T6 (analysis and results) and the §4.4 session operations (save,
restore by open); `_cycle.py` calls `ctx.tool` with the mapped name selected by the run's server section adapter.
The map is data keyed by adapter-name strings, so block code still imports no adapter. On the `etabs-mcp` column
step 13 reads its combinations from `model.load_set/1` (no name-lists kind is stored).

**T12 Edit-cycle edits, save and restore on etabs-mcp** (spec §4.11, AC26; amendment B-731). The per-item edit
dispatch in `_cycle.py` gains the adapter-keyed etabs column: each change-set item kind selects the §4.6 `etabs_*`
tool with etabs-shaped canonical arguments built in the cycle from the same resolved references (plain data matching
the T5 canonical models; the CSI column is unchanged). The two session operations are served through `EtabsToolPort`
beside the port (the CSI `SESSION_TOOLS` pattern), delegating to the T3 HostPort save and restore, so the T11
mapped names work through `ctx.tool` unchanged. Exact files are in the tasks list above.

**T13 CLI wiring** (spec §3.12, AC27; amendment B-736). The `etabs-mcp` dispatch branch in `build_ports`, beside
the CSI and IDEA branches: a server section with `adapter = "etabs-mcp"` gets the `EtabsHostPort` over the merged
T3 session operations and the `EtabsToolPort` over the merged T5 builders and T6 readers with the T10 composed
reads, with the same `ServerManager`, `ServerCheck` and lock shape as the CSI and IDEA branches; the single-server
rule and the allowlist fingerprint check stay as T1 fixed them. The `tests_first` pair fails at the merge base,
because the dispatch guard raises `ConfigError` for the adapter. Exact files are in the tasks list above.

**T14 Host design results as `harness.csi_design_results/1`** (spec §4.7, AC28, Q10; amendment B-830). A
`RESULT_READERS` entry in `_tools.py` stores the `etabs_get_design_results` rows as `harness.csi_design_results/1`,
raw and unchanged, never a verdict, and the allowlist's `result_kind` for the tool becomes that kind, so the edit
cycle's step 14 `harness.host_design_verdicts` reads an etabs-mcp run's design results as it reads a CSI run's (the
sap2000-mcp pattern of spec 0018); shear-wall and slab results stay raw. The new test fails at the base, where the
rows store as `etabs.design_results/1`. The assertion of that kind in `tests/workflow/test_etabs_cycle.py` follows
this spec change: it is the spec change, not a weakened test. Exact files are in the tasks list above.

## 3. Dependencies

- Runtime: none new (`mcp`, `eng-contract`, `pydantic` as in plan 0002). Development: none new (spec Q4: the committed
  fake replaces an `etabs-mcp` dependency; no package ADR is filed).
- Work items: plan 0002 T1 (config), T6b (build check), T7 (guard) and T19a (`build_ports`) merged before T1 of this
  plan, because T1 adapts `build_ports` and T3 writes the engine stop next to the CSI one. Engine plan 0001 tasks as
  for plan 0002 T19a where the real engine runs (T3, T7). The `eng-contract` minors for `model_path_ascii` and
  `host_visible` (spec Q6) are an external track: until they land, the interim mapping of §4.8 holds.
- First live run: T1 to T7 run ETABS-free (fake only) and are off no live path; T9 is the owner's session.
- Ordering (amendments B-727, B-731): T10 runs after T4 (the reader) and T6 (the table read it composes); T11 runs after
  T10; T12 runs after T11; T9 runs after T12 (the cycle's ETABS path, edits with it).
- Ordering (amendment B-736): T13 wires the `etabs-mcp` dispatch in `build_ports` after T3, T5, T6 and T10; it is
  first of the four B-736 wiring tasks, which share `adapters/__init__.py` and land in plan order 0016, 0018, 0017,
  0022.
- Ordering (amendment B-830): T14 stores the design results as `harness.csi_design_results/1` after T6 (the result
  readers) and T11 (the cycle's design-results step); T9 runs after T14.
- Owner decisions that do not block T1 to T7: Q1 to Q8 of the spec (the recommendations are implemented).

## 4. Verification

- Local gate per task (`uv run --package eng-dev-gate eng-gate check --package eng-harness --only
  imports,lint,format,forbidden,ratchet` after `uv sync --all-packages`); the pull request links its CI run.
- Fake-host workflow tests run the etabs fake as a real process through the harness launcher (POSIX in Linux CI;
  the fake runs on both systems).
- Needs local test (spec §12, listed in `docs/local-testing.md`): everything that drives `etabs-mcp` and ETABS, in
  particular the launch and close behavior (L1, L9), the reply spellings (L4), reconciliation (L5), design results
  (L7), paths (L8) and the fake-host route (L12). No claim of a live result is made by any task before T9.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; R1 review against the
  spec's units, read-back and reconciliation rules on T4, T5 and T6; the security lens on T1 (allowlist as the
  barrier) and T3 (close only what was started). Second-family review and owner approvals are `awaiting owner`
  (ADR-0028 §4).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its dependants. T1 changes
the `build_ports` adapter selection: its revert restores the CSI-only selection, and the plan 0002 suite (with the
tests T1 adapts) is its regression test. Nothing here writes to a host program in CI. A wrong reply field is fixed
forward in the mapping data; a server pin the allowlist was not tested with is refused by the build check rather
than run.
