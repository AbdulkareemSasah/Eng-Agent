---
id: plan-b682-sap2000-mcp-adapter
issue: "B-682"
spec: packages/eng-harness/docs/specs/0018-sap2000-mcp-adapter.md
status: draft            # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (same reason as plan 0008/0012 amendment B-356)
tasks:
  - id: T1
    title: Adapter registration, sap2000 server section, build pin and allowlist header
    # Supersedes plan 0012 T1 (SAP2000 product section, profile, allowlist entries and pinned
    # fingerprint on the CSI adapter): this task registers the new top-level adapter instead and does
    # not touch the CSI adapter or its products.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for the new eng_harness.adapters.sap2000_mcp modules (as B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_allowlist.toml"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/adapters/test_products.py"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_allowlist.py"
    max_changed_lines: 180
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_sap2000_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_sap2000_mcp_single_topology_required"
      - "packages/eng-harness/tests/unit/adapters/test_products.py::test_product_by_extension_sap2000_mcp"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_sap2000_mcp_entries_match_coverage_table"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_unlisted_tools_refused_for_sap2000_mcp"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_allowlist.py::test_fingerprint_from_tool_reference"
    covers: [AC1, AC2, AC3, AC5]
    depends_on: []
  - id: T2
    title: Synthetic sap2000-mcp fake and its schema check
    # Supersedes plan 0012 T2 (synthetic SAP2000 mode of the CSI fake): this fake answers in the
    # documented sap.* reply shape instead of the Sasaah shape.
    files:
      - "packages/eng-harness/tests/fakes/sap2000_mcp/**"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_allowlist.py"
    max_changed_lines: 120
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_allowlist.py::test_fake_schemas_match_reference"
    covers: [AC23]
    depends_on: [T1]
  - id: T3
    title: Session operations for .SDB, launch lifecycle, close_started and product isolation
    # Supersedes plan 0012 T3 (session operations and gaps on the CSI adapter): launch-mode start,
    # provenance-based started_instances and server-stop closing replace the target-based guard.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_session_ops.py"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_errors.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_isolation.py"
      - "packages/eng-harness/tests/workflow/servers/test_guard.py"
    max_changed_lines: 180
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_session_ops.py::test_working_copy_sdb"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_session_ops.py::test_close_started_stops_server"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_isolation.py::test_epochs_independent"
    covers: [AC4, AC6, AC7, AC8]
    depends_on: [T1, T2]
  - id: T4
    title: Model-state reader with suffix units, declared absences, fingerprint and check model
    # Supersedes plan 0012 T4 (table data and model-state reader with declared absences): the
    # reader maps suffixed replies and provenance instead of the units token and CsiModel fields.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_state.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_state.py"
      - "packages/eng-harness/tests/property/test_fingerprint.py"
    max_changed_lines: 180
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_state.py::test_kinds_and_fingerprint"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_state.py::test_declared_absences"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_state.py::test_paging_and_limit"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_state.py::test_check_model_findings"
      - "packages/eng-harness/tests/property/test_fingerprint.py::test_sap2000_mcp_order_independent_and_edit_sensitive"
    covers: [AC9, AC10, AC11, AC21]
    depends_on: [T3]
  - id: T5
    title: Batched edits with op_id, dry_run, typed read-back and server-side reconcile
    # Supersedes plan 0012 T5 (add-frame edit with reply naming and geometry reconciliation): the
    # outcome source is sap_reconcile_operation with the same op_id, not geometry matching.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_edits.py"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_reconcile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_edits.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_reconcile.py"
    max_changed_lines: 190
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_edits.py::test_add_frames_batched_with_op_id"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_edits.py::test_dry_run_validates_without_mutating"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_edits.py::test_typed_readback_edits"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_edits.py::test_unreadable_edits_are_gaps"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_reconcile.py::test_reconcile_outcomes"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_reconcile.py::test_op_id_conflict"
    covers: [AC12, AC13, AC14, AC15, AC16]
    depends_on: [T4]
  - id: T6
    title: Analysis with run cases, result readers and host design runs and results
    # Supersedes plan 0012 T6 (analysis, result readers, design run and results): run-case
    # selection is a served tool here, and design rows stay raw host output.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_analysis.py"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_results.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_analysis.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_results.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_design.py"
    max_changed_lines: 190
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_analysis.py::test_run_cases_then_long_analysis"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_results.py::test_reply_kinds_and_units"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_design.py::test_steel_run_and_raw_results"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_design.py::test_concrete_non_beam_gap"
    covers: [AC17, AC18, AC19]
    depends_on: [T4]
  - id: T7
    title: Table readers, record-mode scripts, contract tests on recordings, doctor rows, local-testing part
    # Supersedes the recordings, doctor and local-testing part of plan 0012 T7: typed table
    # readers keyed by the owner-recorded SAP2000 keys, plus the sap2000-mcp doctor rows.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/sap2000_mcp_*.py"
      - "packages/eng-harness/acceptance/scripts/record_sap2000_mcp.py"  # record script, named as for etabs and safe (amendment B-722)
      - "packages/eng-harness/src/eng_harness/servers/_record.py"  # per-recording title-rule switch, spec 0018 §4.9 (amendment B-722)
      - "packages/eng-harness/tests/unit/servers/test_record.py"  # amendment B-722
      - "packages/eng-harness/tests/unit/test_doctor.py"  # the sap2000-mcp doctor rows (amendment B-722)
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_tables.py"
      - "packages/eng-harness/src/eng_harness/doctor.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_tables.py"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_recordings.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_tables.py::test_typed_table_reads"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_recordings.py::test_synthetic_matches_recordings"
    covers: [AC20, AC23]
    depends_on: [T5, T6]
  - id: T8
    title: End-to-end block and crash matrix on the synthetic fake
    # Supersedes the cycle and crash-matrix part of plan 0012 T7: same-op_id resume without a
    # repeated write, against the sap.* fake.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/test_sap2000_mcp_cycle.py"
      - "packages/eng-harness/tests/replay/test_sap2000_mcp_resume.py"
    max_changed_lines: 120
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/test_sap2000_mcp_cycle.py::test_cycle_steps"
      - "packages/eng-harness/tests/replay/test_sap2000_mcp_resume.py::test_crash_matrix"
    covers: [AC22]
    depends_on: [T5, T6]
  - id: T9
    title: Owner live checks L0-L13, recorded keys and first verified acceptance
    # Owner-run only (no host program in CI): L0 live listing and fingerprint, L1-L13, commit of
    # recordings, fingerprint_source becomes recording. Supersedes the live part of plan 0012 T7.
    files:
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/recordings/sap2000-mcp-**"
      - "packages/eng-harness/src/eng_harness/adapters/sap2000_mcp/_allowlist.toml"
    max_changed_lines: 60
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_sap2000_mcp_recordings.py::test_adapter_on_recordings"
    covers: [AC3, AC20, AC23]
    depends_on: [T7, T8]
  - id: T10
    title: Retire the 0012 SAP2000 product after the live check passes (owner-gated)
    # New (no 0012 counterpart): removes the CSI adapter's SAP2000 product (profile, allowlist
    # entries, fingerprint entry, tables file, tests) once the owner accepts T9. Never both products
    # on one host_key while it lands.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_sap2000.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_sap2000_state.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_sap2000_edits.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_sap2000_results.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/_sap2000_tables.toml"
      - "packages/eng-harness/src/eng_harness/adapters/csi/products/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/csi/_allowlist.toml"
      - "packages/eng-harness/tests/unit/adapters/test_sap2000_tables.py"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_*.py"
      - "packages/eng-harness/tests/workflow/test_sap2000_cycle.py"
      - "packages/eng-harness/tests/replay/test_sap2000_resume.py"
      - "packages/eng-harness/tests/contract/test_csi_recordings.py"
      - "packages/eng-harness/docs/local-testing.md"
    max_changed_lines: 190
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_no_sap2000_product_entries"
    covers: []
    depends_on: [T9]
  - id: T11
    # Amendment (B-736, documents only): the sap2000-mcp dispatch branch of build_ports. The four B-736 wiring
    # tasks share adapters/__init__.py and land in plan order 0016, 0018, 0017, 0022.
    title: Wire the sap2000-mcp host port and tool port into build_ports
    files:
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # the sap2000-mcp dispatch branch beside the CSI and IDEA branches; run-specific host-port glue lives beside the dispatch (the _RevitRunHostPort precedent)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_build_ports.py"  # new: dispatch over the synthetic fake
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_build_ports.py::test_sap2000_section_wires_host_and_tool_ports"
      - "packages/eng-harness/tests/workflow/adapters/test_sap2000_mcp_build_ports.py::test_write_tool_served_through_build_ports"
    covers: [AC24]
    depends_on: [T3, T4, T5]  # T3 session operations with the T4 state reader for the host side; T5 SapToolPort; external: plan 0016 T13 (etabs wiring) lands first
---

# Implementation plan: SAP2000 through sap2000-mcp (B-682)

## 1. Approach

Build a new top-level adapter for the `sap2000-mcp` server, reusing the engine ports, units, journal, host lock and
record-mode machinery unchanged; only the server configuration, the allowlist file, the reply mapping (suffixed
quantities, envelope, provenance) and the reconciliation source (`sap_reconcile_operation` with the step's `op_id`)
are new. Host-free tasks come first (T1–T8 run in CI against the synthetic fake of §4.11 route A); the owner's live
checks close the work last (T9), and the 0012 CSI product is removed only after the owner accepts them (T10,
owner-gated). No task touches the shared CSI adapter except T10's removal, and no task adds a dependency.

## 2. Tasks

T1 registers the adapter (`adapter = "sap2000-mcp"`), the `[servers.sap2000]` section with the `single`-topology
rule (one `main` role, harness classes `session`/`call`/`long`) and the `{ server_commit, uv_lock_sha256, version }`
build pin **[changed: B-691]**, `.SDB` product resolution, and the allowlist file with the fingerprint
computed from the served tools of the generated reference. T2 builds the synthetic fake from the documented replies
with fault injection and the schema check against the reference. T3 wires the launch-mode session (open, save,
save-as lineage, close, server-stop closing, guard parametrization, isolation). T4 builds the state reader
(suffix-to-canonical units, name/label identity, stories absent, fingerprint, `sap_check_model`). T5 builds the
batched edits with adapter-generated `op_id`s, `dry_run`, typed read-back, gaps for unreadable edits, and the
reconcile path with `CONFLICT` handling. T6 builds analysis (run cases first, `long` class, lock reporting),
paged result readers in canonical units, and raw design run and results with the concrete-non-beam gap. T7 adds the
read-only table readers, the record-mode scripts, the contract tests that run on owner-committed recordings, the
doctor rows and the local-testing part. T8 runs the end-to-end block and the crash matrix (same-`op_id` resume,
no repeated write). T9 is owner-run: L0–L13, recorded table keys, committed recordings, and the fingerprint source
flip to `recording`. T10 removes the 0012 SAP2000 product once T9 passes, and only then.

**T11 CLI wiring** (spec §3.7, AC24; amendment B-736). The `sap2000-mcp` dispatch branch in `build_ports`,
beside the CSI and IDEA branches: a server section with `adapter = "sap2000-mcp"` gets the run host port over
the merged T3 session operations with the T4 state reader and the `SapToolPort` over the merged T5 builders,
with the same `ServerManager`, `ServerCheck` and lock shape as the CSI and IDEA branches; the `single`-topology
rule and the allowlist fingerprint check stay as T1 fixed them. The run-specific host-port glue lives beside the
dispatch (the `_RevitRunHostPort` precedent in `adapters/__init__.py`). The `tests_first` pair fails at the merge
base, because the dispatch guard raises `ConfigError` for the adapter. Exact files are in the tasks list above.

## 3. Dependencies

No new runtime or development dependency. The synthetic fake (route A) needs none; the deferred real-server
fake-mode route (spec Q3) needs a package ADR first and is outside this plan.
- Ordering (amendment B-736): T11 wires the `sap2000-mcp` dispatch in `build_ports` after T3, T4 and T5 and after
  the plan 0016 wiring task T13; the four B-736 wiring tasks share `adapters/__init__.py` and land in plan order
  0016, 0018, 0017, 0022.

## 4. Verification

Local gate (`uv run eng-gate check --package eng-harness`); fake-host scenarios for every AC; contract tests on
committed recordings; Hypothesis fingerprint properties derandomized in CI. Live acceptance needs the owner machine
with SAP2000 26 and the §12 checks L0–L13 before any release claim.

## 5. Rollback

Each task is one pull request and reverts independently while T9 is open (nothing live depends on the new adapter
yet). After T9, rollback is the §4.12 coexistence rule in reverse: re-enable the 0012 product section and remove
the 0018 server section; recordings stay committed and valid for a re-land.
