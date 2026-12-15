---
id: plan-b681-safe-mcp-adapter
issue: "B-681"
spec: packages/eng-harness/docs/specs/0017-safe-mcp-adapter.md
status: draft            # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (amendment B-356)
tasks:
  - id: T1
    # Supersedes plan 0008 T1 (server section, product resolution, fingerprint mechanics).
    # External base (already merged on build/v1; the writer checks with git ls-tree before
    # starting): plan 0002 T1, T6, T6b, T19a (config, build check, build_ports), engine 0001
    # T13, T15, T16, T16b, T19.
    # Amendment B-691 [changed: B-691]: this task also renames the merged etabs_mcp_commit pin
    # key to server_commit in servers/_config.py with the matching test expectations (the etabs
    # tests in tests/unit/servers/test_config.py and tests/unit/servers/test_buildcheck.py are
    # already in this task's files).
    title: safe-mcp server section, build pin, product resolution, adapter skeleton, core and file descriptors
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # build_ports: safe-mcp rule (single role, commit+lock+fingerprint)
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_loader.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_products.py"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_allowlist.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_safe_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_safe_mcp_section_rules"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_products.py::test_product_by_extension"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_safe_mcp_fingerprint"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_allowlist.py::test_core_and_file_entries"
    covers: [AC1, AC2, AC3, AC4]  # AC3: the allowlist file and test_core_and_file_entries are this task's (lead review, GC016)
    depends_on: []
  - id: T2
    # Supersedes plan 0008 T2. Implements the spec Q2 recommendation (harness-owned fake from the
    # documented replies and outputSchemas); a plan amendment swaps the double if the owner decides
    # otherwise. Later tasks extend the fake alongside the adapter code they cover.
    title: Harness-owned safe-mcp-shaped fake, core shapes and schema check
    files:
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/fakes/safe_mcp/schemas.json"
      - "packages/eng-harness/tests/contract/test_safe_mcp_recordings.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_safe_mcp_recordings.py::test_fake_matches_output_schemas"
    covers: [AC26]
    depends_on: [T1]
  - id: T3
    # Supersedes plan 0008 T3 (session operations, isolation, gap wiring). Holds the gap registry
    # (G1 to G9) and wires every gap of AC22; later tasks never rewire gaps, they replace the
    # design cases only (T11).
    title: Session operations for .FDB, launch ownership, op_id passthrough, isolation, gap entries
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_session_ops.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_gaps.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_isolation.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_idempotency.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_gaps.py"
      - "packages/eng-harness/tests/workflow/servers/test_guard.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_session_ops.py::test_working_copy_fdb"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_isolation.py::test_second_process_locked"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_idempotency.py::test_op_id_conflict"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_gaps.py::test_gaps_not_implemented"
    covers: [AC5, AC6, AC7, AC8, AC22]
    depends_on: [T1, T2]
  - id: T4
    # Supersedes plan 0008 T4 (table readers, sections, materials, soil supports).
    title: Read and tables descriptors, sections, materials and soil supports
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_reads.py"
      - "packages/eng-harness/src/eng_harness/_kinds.py"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_tables.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_tables.py::test_sections_and_materials"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_tables.py::test_soil_supports"
    covers: [AC11, AC12]
    depends_on: [T3]
  - id: T5
    # Supersedes plan 0008 T5 (model-state reader, fingerprint).
    title: Model-state reader, status, fingerprint, partial and unexpected replies
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_state.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_errors.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_state.py"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_replies.py"
      - "packages/eng-harness/tests/property/test_fingerprint.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_state.py::test_kinds_and_fingerprint"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_state.py::test_partial_raises"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_replies.py::test_unexpected_reply"
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_replies.py::test_offline_stub"
      - "packages/eng-harness/tests/property/test_fingerprint.py::test_safe_mcp_order_independent_and_edit_sensitive"
    covers: [AC9, AC10, AC13]
    depends_on: [T4]
  - id: T6
    # Supersedes plan 0008 T6 (joint-load import, pattern and combination edits).
    title: Joint-load import in batches, pattern and combination edits
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_edits.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_edits.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py::test_assign_joint_loads_mapping"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py::test_zero_row_clears"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py::test_missing_joint_no_partial_write"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_edits.py::test_patterns_and_combos"
    covers: [AC14, AC15, AC16]
    depends_on: [T5]
  - id: T7
    # Supersedes plan 0008 T6 (read-back, check_model, point-load reconciliation).
    title: Read-back, check_model mapping, server-plus-harness reconciliation
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_checks.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_reconcile.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_readback.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_reconcile.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_readback.py::test_load_mismatch"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_readback.py::test_punch_dimension_change_detected"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_readback.py::test_safe_mcp_integrity_issues"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_reconcile.py::test_reconcile_outcomes"
    covers: [AC17, AC18]
    depends_on: [T6]
  - id: T8
    # Supersedes plan 0008 T7 (long-role analysis, soil pressure, base and joint reactions).
    title: Analysis on the long class, soil pressure, base and joint reaction readers
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_analysis.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_results.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/_kinds.py"
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_analysis.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_analysis.py::test_long_class_save_first_and_locked"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py::test_soil_pressure_rows"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py::test_soil_pressure_paging"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py::test_soil_pressure_step_type_and_unique_key"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py::test_base_and_joint_reactions"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_results.py::test_analysis_status"
    covers: [AC19, AC20, AC21]
    depends_on: [T7]
  - id: T9
    # Supersedes plan 0008 T8 (recordings contract tests, end-to-end cycle, crash matrix,
    # local-testing list).
    title: Recordings contract tests, end-to-end cycle and crash matrix, local-testing list
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/record_safe_mcp.py"
      - "packages/eng-harness/tests/contract/test_safe_mcp_recordings.py"
      - "packages/eng-harness/tests/workflow/test_safe_mcp_cycle.py"
      - "packages/eng-harness/tests/replay/test_safe_mcp_resume.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/test_safe_mcp_cycle.py::test_cycle_steps"
      - "packages/eng-harness/tests/replay/test_safe_mcp_resume.py::test_crash_matrix"
      - "packages/eng-harness/tests/contract/test_safe_mcp_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/contract/test_safe_mcp_recordings.py::test_fake_matches_recordings"
    covers: [AC23, AC24, AC26]
    depends_on: [T8]
  - id: T10
    # New (lead recommendation, spec section 4.10): retires the CSI adapter path for SAFE after the
    # owner's live check passes. Not in plan 0008, which has no retirement task.
    title: Retire the CSI adapter path for SAFE after the live check passes
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_safe.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_safe_loads.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_safe_results.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_safe_state.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_safe_tables.toml"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_no_safe_in_csi_allowlist"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_csi_safe_product_refused"
    covers: [AC25]
    depends_on: [T9]
  - id: T11
    # Supersedes plan 0008 T9 (blocked slab-design readers). Starts only after the server ships the
    # host_design toolset and the owner records it; then the G1 gap tests are replaced because the
    # accepted behavior changes (a spec change, not a test changed to pass).
    title: Host slab design run and punching output (blocked until the server ships host_design)
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.safe_mcp (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_design.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_gaps.py"
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/_kinds.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_gaps.py"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_design.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_design.py::test_design_run_and_punching_rows"
    covers: [AC22]
    depends_on: [T8]
  - id: T12
    # Supersedes plan 0008 T10. Adds adapters/safe_mcp/_edits.py and _reconcile.py to r1_modules;
    # the shared reconcile helpers, if any are reused, are added by plan 0002 T24, which also owns
    # their tests. The guard test asserts the spec section 9 list is covered by a glob of
    # r1_modules, read from pyproject.toml through tomllib (** crosses directories, as in the gate).
    # Whichever of the sibling mutation tasks lands first creates test_mutation_scope.py and its
    # shared helper; the others add only their own test function. One module at a time: an unpushed
    # scratch commit adding a comment line to that module only, then
    # uv run eng-gate mutation --package eng-harness --base HEAD~1; the writer records each module's
    # score in the verification record and drops the commit. Measurement runs on Linux (CI, a Linux
    # cloud session, or WSL); a notice other than MU003 is not a score, and only a scored run with no
    # MU001 is at or above mutation_min. The independent reviewer re-runs the per-module measurement
    # on Linux and attaches its output to the pull request under "Review".
    title: "Mutation scope: the section 9 modules in r1_modules"
    files:
      - "packages/eng-harness/pyproject.toml"  # r1_modules entries for the listed modules only
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/contract/test_mutation_scope.py"  # adds test_spec_0017_section_9_modules_in_r1
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py"  # adapters/safe_mcp/_edits.py
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_reconcile.py"  # adapters/safe_mcp/_reconcile.py
    max_changed_lines: 50
    max_sessions: 1
    tests_first:
      - "packages/eng-harness/tests/contract/test_mutation_scope.py::test_spec_0017_section_9_modules_in_r1"
    covers: []  # section 9 mutation scope is not an AC; this plan's covers style lists ACs only
    depends_on: [T6, T7]  # T6 _edits.py; T7 _reconcile.py; external: plan 0002 T24 (shared reconcile helpers in r1_modules, which the guard asserts)
  - id: T13
    # Amendment (B-735, documents only): the footing cross-check (plan 0010 T11, spec 0010 Q36) reads the SAFE model
    # state through ctx.tool, but block code cannot import the T5 reader (spec 0001 §4.1.2); this task is the B-727
    # mirror for safe-mcp. Plan 0010 T11 waits for it; serving the stage's writes and result reads through ctx.tool
    # is plan task T14, which plan 0010 T11 also waits for (spec 0010 Q36).
    title: Composed read safe_read_model_state through ctx.tool for the footing cross-check
    files:
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_read_state_tool.py"  # new: the composed read over the T5 state reader (§4.4 kinds as parts); LIMIT_EXCEEDED and UNEXPECTED_REPLY rules
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_tools.py"  # new: SafeToolPort serving the composed read as adapter-local (the CSI _local pattern); T14 adds the allowlisted builders and readers
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"  # extend only with the shapes its tests need
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_read_state.py"  # new: parts, kinds and errors against the fake
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/pyproject.toml"  # R1 entry for the new module (a wrong-state read is R1, as the CSI read-state tool)
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_read_state.py::test_model_state_parts_and_kinds"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_read_state.py::test_partial_raises"
    covers: [AC9]  # serves the T5 state reader through ctx.tool; T5 covers the reader itself
    depends_on: [T5]
  - id: T14
    # Amendment (B-735, documents only): SafeToolPort serving the footing stage's tools through ctx.tool
    # (spec 0010 Q36, spec 0017 AC27, §4.11). T13 creates _tools.py with the composed local; this task adds the
    # allowlisted builders and readers over the merged T6 to T8 modules (no reimplementation). Refactor the T6
    # _edits.py writer into reusable prepare and single-batch-send operations while preserving its existing entrypoints;
    # only the T6 entrypoints and T14 adapter code invoke the private helpers, never plan 0010 T11. Each write batch is one
    # engine-journaled ctx.tool operation
    # and receives that call's op_id; no hidden batching or block-minted/manual op_id. plan 0010 T11 validates through T13 state.
    # Persist the pre-write punch-dimension snapshot through the existing durable ledger pre-image path. The allowlist
    # gains the served entries with the fingerprint re-pinned, and T1's test_core_and_file_entries is extended.
    title: SafeToolPort serving writes, save, analysis and result reads through ctx.tool
    files:
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_tools.py"  # SafeToolPort over T6 builders, T7 read-back/reconcile and T8 readers; serves the T13 local
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_edits.py"  # factor reusable validation/order/batch preparation and one-batch send with supplied op_id; preserve T6 entrypoints
      - "packages/eng-harness/src/eng_harness/adapters/safe_mcp/_allowlist.toml"  # one entry per served tool; fingerprint re-pinned
      - "packages/eng-harness/tests/fakes/safe_mcp/server.py"  # extend only with the shapes its tests need
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py"  # new: port serving through ctx.tool against the fake
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_loads.py"  # retain/focus T6 entrypoint and prevalidation coverage
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_edits.py"  # retain T6 pattern/combination entrypoint coverage
      - "packages/eng-harness/tests/unit/adapters/test_safe_mcp_allowlist.py"  # extend test_core_and_file_entries with the served tools (spec change, amendment B-735)
      - "packages/eng-harness/tests/fakes/safe_mcp/schemas.json"  # documented schemas of the served entries at the pinned commit (amendment B-811)
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"  # _SAFE_FINGERPRINT re-pinned with the allowlist (amendment B-811)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/pyproject.toml"  # R1 entry for the port module (wrong-tool serving is R1, as the CSI tool port)
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_write_tools_served"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_session_analysis_results_served"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_full_payload_invalid_late_row_sends_no_batch"  # extracted T14 preparation/helper, not T11 implementation
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_engine_step_per_batch_uses_journaled_ids"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_batch_op_id_reaches_transport_and_reconcile"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_ledger_append_failure_sends_nothing"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_toolport.py::test_uncertain_batch_reconcile_uses_durable_pre_image"
    covers: [AC27]
    depends_on: [T6, T7, T8, T13]  # T6 builders; T7 read-back/reconcile; T8 analysis and result readers; T13 owns _tools.py with the composed local
  - id: T15
    # Amendment (B-736, documents only): the safe-mcp dispatch branch of build_ports. The four B-736 wiring
    # tasks share adapters/__init__.py and land in plan order 0016, 0018, 0017, 0022.
    title: Wire the safe-mcp host port and SafeToolPort into build_ports
    files:
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # the safe-mcp dispatch branch beside the CSI and IDEA branches; run-specific host-port glue lives beside the dispatch (the _RevitRunHostPort precedent)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_build_ports.py"  # new: dispatch over the SAFE fake
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_build_ports.py::test_safe_section_wires_host_and_tool_ports"
      - "packages/eng-harness/tests/workflow/adapters/test_safe_mcp_build_ports.py::test_composed_read_served_through_build_ports"
    covers: [AC28]
    depends_on: [T3, T5, T6, T7, T8, T13, T14]  # T3 session operations with the T5 state reader for the host side; T6 to T8 builders, read-back, reconcile and result readers; T13 the composed local; T14 SafeToolPort; external: plan 0018 T11 (sap2000 wiring) lands first
---

# Implementation plan: SAFE through `safe-mcp`

## 1. Approach

The `safe-mcp` server already implements the safety the harness used to supply itself (op log,
idempotency, unit guard, instance lock, typed writes), so this plan adds a second adapter beside the
CSI one instead of a second product inside it. T1 fixes what may be said to the server (section shape,
build pin, fingerprint) because that is the safety boundary. T2 builds the test double the whole plan
runs against (the harness-owned fake, spec Q2). T3 fixes the session behavior (launch ownership,
working copy, the gap registry). T4 and T5 read; T6 and T7 write with read-back, check and
reconciliation, the part where a unit, sign or dimension error would reach an engineering result. T8
runs the analysis and reads results. T9 closes the loop end to end with recordings and the crash
matrix. T10 retires the old SAFE path after the owner's live check passes (lead recommendation).
T11 is blocked on the server's `host_design` toolset. T13 serves the composed SAFE model-state read that plan 0010
T11 calls through `ctx.tool`, and T14 serves the stage's writes, save, analysis and result reads through a new
`SafeToolPort` (amendment B-735). T15 wires the `safe-mcp` dispatch in `build_ports` over the merged session, state
reader, builders, reconcile, analysis and result readers and the T14 `SafeToolPort`, after the plan 0018 wiring task
(amendment B-736).

Every task is test-first: its first commit is `test:` with the tests in `tests_first`, failing on
`build/v1` ([process/05](../../../../design/process/05-testing-and-verification.md) §9). Each task
adds a `CHANGELOG.md` line. Tasks that share a source file are serialized by `depends_on`:
`_allowlist.toml` (T1, T3, T4, T5, T6, T7, T8, T11, T14; each task adds only its own entries and T1 owns the
header), `adapters/__init__.py` (T1 for the selection, T15 for the safe-mcp dispatch branch; lands after the plan
0018 wiring task), `_gaps.py` (T3, T11), `_kinds.py` (T4, T8, T11),
`tests/fakes/safe_mcp/server.py` (T2, then each task extends it only with the shapes its own tests
need), `test_safe_mcp_gaps.py` (T3, T11: T11 replaces the G1 cases because the accepted behavior
changes, a spec change, not a test changed to pass), `test_mutation_scope.py` (T12 with its siblings).

Reuse (spec §2): everything in plan 0002; the `safe-mcp` tool sources and `outputSchema`s as the shape
reference, never copied code.

## 2. Tasks

**T1 Section and build** (spec §4.1). `[servers.safe]` with `adapter = "safe-mcp"`, the `uv run
--project --no-sync --locked` start, the `{ server_commit, uv_lock_sha256, version }` build pin, the single `main`
role serving harness classes `session`, `call`, `long` with `call_timeout_s`, the server `--timeout-*` flags
in `args` **[changed: B-691]**, the `toolsets` rule (no `plans`,
`view`, or `host_design`), `host_mode` fixed to `launch`, and `[host_programs.safe]`; `.FDB`
resolution; the adapter skeleton with the loader; the allowlist header with the fingerprint over the
core and file entries; the build check comparing checkout HEAD, lock hash, and fingerprint. No server
or host program is started by its tests (fingerprint from the committed shape file until T2 wires the
fake's listing).

**T2 Fake** (spec §4.8, implementing the Q2 recommendation). Test code only: `tests/fakes/safe_mcp/`
serves the core and file shapes over stdio from `schemas.json` (a copy of the server's
`outputSchema`s for the served tools; the contract test keeps it equal to them), with an in-memory
model, `HOST_LOCKED` on a second bind, `CONFLICT` on a repeated `op_id` with different inputs, and
the faults the later tasks need. A plan amendment swaps the double if the owner decides Q2 otherwise;
until then no task depends on the `safe-mcp` checkout.

**T3 Session** (spec §4.2, AC5 to AC8, AC22). `working_copy` and `restore` for `.FDB` through the new
session operations; launch ownership and `close_started` (hidden exited, visible left open and
listed); `op_id` passed through on every write; the second-process `HOST_LOCKED` isolation test; the
gap registry with G1 to G9 ids and messages wired to their steps.

**T4 Reads** (spec §4.3 read and tables entries, §4.4 kinds for AC11 and AC12). The read/table
descriptors, the sections, materials, and soil-support readers with the unit-suffixed fields, and the
harness kinds they produce. No key is added whose source is not the server schema.

**T5 State** (spec §4.4, AC9, AC10, AC13). The state reader (grids, joints, areas, frames, load set,
assigned loads, soil supports, status), the fingerprint, `LIMIT_EXCEEDED` on `complete: false`, and
the `UNEXPECTED_REPLY` / `OFFLINE_STUB` mapping.

**T6 Loads** (spec §4.5, AC14 to AC16). Batched `safe_assign_joint_loads` import in `(joint, pattern)`
order with one `op_id` per call, the zero-row clearing rule with its warning, validation before the
first send, punching dimensions carried, and the pattern/combination mapping including `SuperDead`
and `range_add`.

**T7 Check and reconcile** (spec §4.5, §4.7, AC17, AC18). Assigned-loads read-back with the basis
tolerance, the punching-dimension comparison, the `safe_check_model` mapping, and reconciliation that
takes the server's `safe_reconcile_operation` answer as first evidence and then applies the
row-by-row read-back rules.

**T8 Analysis and results** (spec §4.6, AC19 to AC21). Long-class routing after the engine's save,
the `wrote` mark, the soil-pressure reader with group/footing filters (key uniqueness per
(`area`, `joint`, `case`, `step_type`)), the base and joint reaction readers, raw analysis status,
and the analysis-messages kind.

**T9 End to end** (spec AC23, AC24, AC26). The cycle test block through the real engine and fake
processes, the crash matrix at each write step, the recorded-reply contract tests (run on every
applicable committed recording under `acceptance/recordings` and on the synthetic recording produced
by record mode for that adapter), the record script gaining a `safe-mcp` scenario, and the SAFE part
of `docs/local-testing.md` (spec §12 L0 to L15).

**T10 Retirement (lead gate).** Starts only after the owner's live check passes. Removes the SAFE
product from the CSI adapter (entries, profile module, tables data, `[servers.csi_safe]`), refuses a
SAFE product on the CSI adapter, and keeps the 0008 suite green for ETABS and SAP2000.

**T11 Slab design (blocked).** Starts only after the server ships `host_design` and the owner records
it. Then: the design descriptors, readers, kinds, and the G1 gap tests replaced because the accepted
behavior changes. If the live check shows no allowlisted tool can run the SAFE designer, this task is
cancelled and G1 stays.

**T12 Mutation scope** (spec §9). Adds `adapters/safe_mcp/_edits.py` and `_reconcile.py` to
`r1_modules`; shared reconcile helpers, if reused, are added by plan 0002 T24, which also owns their
tests. The guard `test_mutation_scope.py::test_spec_0017_section_9_modules_in_r1` holds the spec
section 9 paths as a literal tuple and asserts that each matches a glob of `r1_modules`, read from
`pyproject.toml` through `tomllib`. Whichever sibling task lands first creates
`test_mutation_scope.py` and its shared helper; the others add only their own test function. No
exclusions, pragmas or lowered thresholds; no module may be removed from `r1_modules` to pass MU001.
The writer measures one module at a time as the task's front-matter comment states.

**T13 Composed read** (spec 0010 Q36; the B-727 mirror for `safe-mcp`, amendment B-735). One adapter-local composed
read, `safe_read_model_state`, over the T5 state reader: the §4.4 kinds (grids, joints, areas, frames, load set,
assigned loads, soil supports, sections, materials) and the status as parts, each stored as its own result with the
references in the summary; `LIMIT_EXCEEDED` on a page cut, `HOST_ERROR` (`UNEXPECTED_REPLY`) on a reply without its
rows. Served through a new `SafeToolPort` as adapter-local (the CSI `_local` pattern); serving the allowlisted writes
and result reads through the port is plan task T14, which plan 0010 T11 also waits for (spec 0010 Q36).

**T14 ToolPort** (spec 0010 Q36, spec 0017 AC27 and §4.11, amendment B-735). `SafeToolPort` in the `EtabsToolPort`
pattern over the merged T6 to T8 modules: reuse their argument validation, builders, read-back/check and reconciliation
mappings, analysis and result readers; do not reimplement them or change the public tool surface. A `ctx.tool` write
step corresponds to exactly one SAFE server write batch and one engine-journaled `op_id`, passed unchanged through the
adapter transport, SAFE request and `safe_reconcile_operation`; never mint a separate adapter ID, accept a manual ID
from block code, or hide multiple server batches behind one engine step. Keep `safe_assign_joint_loads` batches at the
existing maximum of 500 rows, in `(joint, pattern)` order, with all input rows validated before the first send.
`safe_define_load_combinations` uses the T7 read-back and reconcile. Factor `_edits.py` into private reusable preparation
(validation, `(joint, pattern)` ordering and ≤500-row chunking without a send) and single-batch send operations that
take the engine-supplied `op_id`; preserve `SafeEditWriter`'s existing public entrypoints and their behavior by routing
them through those operations. Private helper calls are limited to those T6 entrypoints and T14 adapter code (`_tools.py`);
plan 0010 T11 never imports or calls the private helper and cannot supply an `op_id`. T14 serializes one prepared neutral batch
with the existing `_item` conversion and sends precisely that batch.

For `safe_assign_joint_loads`, the plan 0010 T11 caller validates the whole typed `JointLoads` payload before the first `ctx.tool`
call using T13's composed state: reject duplicate `(joint, pattern)` keys, reject each missing joint or pattern before
any batch is sent, retain the per-zero-row `ZERO_LOAD_CLEARED` warning behavior, and retain `JointLoads` schema
validation of values. It then sorts and slices the neutral rows in `(joint, pattern)` order into batches of at most 500
without serializing host fields; each batch becomes one `ctx.tool` call. The adapter's private `_edits.py` operation
performs the existing wire conversion and single-batch send. plan 0010 T11 continues to depend on T14, while T14 does not depend
on plan 0010 T11, so there is no cycle and no added tool or unsupported prepare-only surface.

For each assignment batch, capture the pre-write `x_dim_mm` and `y_dim_mm` values by `(joint, pattern)` and durably
store that snapshot as the ledger pre-image before sending; reconciliation and resume use that recorded pre-image,
never a fresh post-write snapshot substituted as “before”. Use the frozen basis field
`checks.readback_relative_tolerance_ratio` for T7's existing load and dimension comparisons, including its existing
missing-tolerance behavior, and the SAFE status `locked` value for the existing `MODEL_LOCKED` check; reuse T7's issue
mappings and do not loosen comparison rules. A ledger append failure sends no write. The port also serves
`safe_save_model`, `safe_run_analysis` on the long class with `safe_get_analysis_status`, `safe_get_soil_pressures`,
`safe_get_base_reactions`, and the T13 composed read as adapter-local. The allowlist gains one entry per served tool
with the fingerprint re-pinned, and `test_core_and_file_entries` is extended. T14 workflow tests distinguish whole
payload validation before any engine step from one engine-journaled ID per transported batch, and cover same-ID
reconciliation, append failure before send, and durable pre-image retention after an uncertain outcome. Existing T6
load and pattern/combination tests remain in scope to pin the direct `SafeEditWriter` entrypoints. Keep T15's existing
order and dependency unchanged.

**T15 CLI wiring** (spec §3.8, AC28; amendment B-736). The `safe-mcp` dispatch branch in `build_ports`, beside
the CSI and IDEA branches: a server section with `adapter = "safe-mcp"` gets the run host port over the merged T3
session operations with the T5 state reader and the T14 `SafeToolPort` over the merged T6 builders, T7 read-back
and reconcile and T8 analysis and result readers with the T13 composed read, with the same `ServerManager`,
`ServerCheck` and lock shape as the CSI and IDEA branches; the single-server rule and the allowlist fingerprint
check stay as T1 fixed them. The run-specific host-port glue lives beside the dispatch (the `_RevitRunHostPort`
precedent in `adapters/__init__.py`). The `tests_first` pair fails at the merge base, because the dispatch guard
raises `ConfigError` for the adapter. Exact files are in the tasks list above.

## 3. Dependencies

- Runtime: none new (`mcp`, `eng-contract`, `pydantic` as in plan 0002). The server is driven as a
  process like any host program; `safe-mcp` is never imported. Development: none new (the Q2
  recommendation keeps the fake harness-owned; the `safe-mcp` checkout is the owner's live-test tool,
  not a build input).
- Work items: plan 0002 T1, T6, T6b, T19a (config, build check, build ports) and engine plan 0001 T13,
  T15, T16, T16b, T19 are merged on `build/v1` (the writer verifies with `git ls-tree` before T1
  starts); no cycle: plan 0002 waits for no task of this plan. T10 waits for the owner's live check
  (lead gate); T11 waits for the server's `host_design` toolset and owner recordings.
- Specs: `eng-contract` 0.1.0 merged. The footing workflow spec uses the kinds defined here, unchanged
  except the two additive notes of spec §4.10.
- Owner decisions that do not block T1 to T9: Q1 to Q8 of the spec (the recommendations are
  implemented). Q3 needs the `eng-contract` minor only for the final precondition names; the interim
  mappings ship in T5/T7.

## 4. Verification

- Local gate per task (`uv run eng-gate check` with `--package eng-harness --only
  imports,lint,format,forbidden,ratchet` at minimum; the full `eng-gate check` before pushing for
  review); the pull request links its CI run.
- Fake-host workflow tests run the SAFE-mode fake as a real process through the harness launcher
  (POSIX in Linux CI).
- Needs local test (spec §12, listed in `docs/local-testing.md`): everything that drives `safe-mcp`
  and SAFE, in particular the reply fields (L5), the soil-pressure pages and signs (L6, L7), the joint
  load semantics (L8), the analysis timeout (L10), and the server version pin (L0). No claim of a live
  result is made by any task.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; R1 review
  against the spec's units, read-back and reconciliation rules on T5, T7 and T8; the security lens on
  T1 (build pin and allowlist as the barriers) and T3 (launch ownership). Second-family review and
  owner approvals are `awaiting owner` (ADR-0028 §4).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its
dependants. T1 only adds an adapter, so its revert leaves ETABS and SAP2000 (and their pinned
fingerprints) untouched. T10's revert restores the CSI SAFE path; until T10 lands, the old path is
still the live one. Nothing here writes to a host program in CI. A wrong mapping is fixed forward in
the adapter; a server build the allowlist was not tested with is refused by the build check rather
than run.
