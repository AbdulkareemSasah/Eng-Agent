---
id: plan-b684-idea-statica-mcp-adapter
issue: "B-684"
spec: packages/eng-harness/docs/specs/0020-idea-statica-mcp-adapter.md
status: draft            # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (amendment B-356)
tasks:
  - id: T1
    title: The IDEA server section on the framework additions (routes, audit_log flag)
    # Supersedes plan 0014 T1 (sasaah-idea-mcp server section): same files, new adapter name,
    # build pin and flags; the Sasaah-specific options become refusals.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.servers (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_launch_args.py"
      - "packages/eng-harness/src/eng_harness/servers/_session.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_launch_args.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"
    max_changed_lines: 220
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_idea_statica_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_idea_statica_forbidden_options"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_idea_statica_service_url_loopback_only"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_idea_statica_env_keys_refused"
      - "packages/eng-harness/tests/unit/servers/test_launch_args.py::test_idea_statica_argv"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_idea_statica_launcher_receives_argv"
    covers: [AC1]
    depends_on: []
  - id: T2a
    title: Synthetic IDEA fake server (test-only) with core envelopes and schema check
    # Supersedes plan 0014 T2 in part: the fake models the new server's envelopes (status,
    # loading in canonical units, check_results) instead of Sasaah's; faults follow in T2b.
    files:
      - "packages/eng-harness/tests/fakes/idea_statica/**"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_synthetic_matches_recordings"
    covers: [AC18]
    depends_on: [T1]
  - id: T2b
    title: Synthetic IDEA fake faults (stale precondition, unsupported errors) and packaging check
    # Second half of plan 0014 T2: fault envelopes plus the check that the fake is not shipped.
    # B-780: the packaging test passes at the base (the fake exists since T2a), so it lands with the code (TF004, D-37).
    files:
      - "packages/eng-harness/tests/fakes/idea_statica/**"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_fault_envelopes"
    covers: [AC18]
    depends_on: [T2a]
  - id: T3a
    title: IDEA allowlist data (per-version serve sets) and argument models
    # Supersedes plan 0014 T3 in part: per-version served sets from the pinned coverage specs
    # replace the fixed 9-tool table; the build check follows in T3b.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_tools.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_server_info.py"
      - "packages/eng-harness/src/eng_harness/adapters/_allowlist.py"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_args.py"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_entries_match_classification"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_unsupported_refused"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_view_not_served"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py::test_against_coverage"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py::test_fingerprint_from_coverage"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_args.py::test_confirm_only_under_approval"
    covers: [AC2]
    depends_on: [T1, T2b]
  - id: T3b
    title: IDEA build check and unit header
    # Second half of plan 0014 T3: the fingerprint covers the served set for the connected
    # version, and the unit header declares the boundary units.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_idea_statica_pins"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_idea_statica_unsupported_listed_stops_run"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py::test_declared_units_and_status"
    covers: [AC3, AC13]
    depends_on: [T3a]
  - id: T4
    title: Error mapping, timeouts and licensing outcomes
    # Supersedes plan 0014 T4: the code table is the server envelope vocabulary (§4.8); the
    # stub/timeout split becomes read-TIMEOUT_NO_EFFECT vs write-TIMEOUT_UNKNOWN_OUTCOME.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_errors.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_errors.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_timeouts.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_license.py"
    max_changed_lines: 300
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_errors.py::test_mapping_table"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_timeouts.py::test_timeout_mapping"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_license.py::test_refusal_maps"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_license.py::test_hang_bounded"
    covers: [AC14, AC15, AC16]
    depends_on: [T3b]
  - id: T5
    title: Replies, harness kinds and the host-verdict mapping
    # Supersedes plan 0014 T5 in part: no stub guard (the server has no stub); verdict rules and
    # kinds are kept, reparsed from the new envelopes.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_replies.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_verdicts.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_verdicts.py"
      - "packages/eng-harness/tests/golden/test_idea_statica_verdicts.py"
      - "packages/eng-harness/tests/property/test_idea_statica_verdicts_props.py"
    max_changed_lines: 350
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_verdicts.py::test_no_status_upgrade"
      - "packages/eng-harness/tests/golden/test_idea_statica_verdicts.py::test_mapping_cases"
      - "packages/eng-harness/tests/property/test_idea_statica_verdicts_props.py::test_no_status_upgrade"
    covers: [AC10]
    depends_on: [T3b]
  - id: T6
    title: Working copy, route preconditions, HostPort methods and gap entries
    # Supersedes plan 0014 T6: same session discipline; preconditions become legacy21-host and
    # rest-service readiness; gaps become the version-unsupported refusals.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_session_ops.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_gaps.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_gaps.py"
    max_changed_lines: 350
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_working_copy_hash"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_out_path_new_and_distinct"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_no_path_outside_run_folder"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_legacy21_route_requires_host"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_rest_route_requires_ready_service"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_single_open_conflict"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_close_dirty_requires_confirm"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_session_ops.py::test_status_revision_lifecycle"
    covers: [AC4, AC5, AC6, AC12]
    depends_on: [T4, T5]
  - id: T7a
    title: Load plan and builder against the adopted server rule
    # Supersedes plan 0014 T7 in part: no unset map — the server §5.1 rule is adopted (Q6) with
    # harness ref guards; set_load_effects follows in T7b.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_load_map.toml"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_loads.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py"
      - "packages/eng-harness/tests/property/test_idea_statica_loads_props.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_refs_resolved_converted"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_literal_force_refused"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_stale_ref_refused"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_unmapped_member_refused"
      - "packages/eng-harness/tests/property/test_idea_statica_loads_props.py::test_structure_preserved"
    covers: [AC7]
    depends_on: [T6]
  - id: T7b
    title: set_load_effects with read-back inside the basis tolerance
    # Second part of plan 0014 T7: the write plus the read-back; joint loads follow in T7c.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_loads.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py::test_read_back_loads_canonical"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_set_load_effects_writes_new_file"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_readback_mismatch_detected"
    covers: [AC8, AC13]
    depends_on: [T7a]
  - id: T7c
    title: Joint loads, sidecar fingerprint checks and check_model
    # Last part of plan 0014 T7: the joint-link sidecar with fingerprint checks, check_model
    # for the adapter (the old synthetic map fixture stays until T12).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_loads.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_checks.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_joint_link_required"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_single_joint_typical_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_bundle_fingerprint_mismatch"
    covers: [AC9]
    depends_on: [T7b]
  - id: T8a
    title: Calculation (no server op_id) and host-verdict reads
    # Supersedes plan 0014 T8 in part: stub refusal becomes positive-shape assertion; the
    # stale precondition guards verdict reads; reconciliation follows in T8b.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_calculate.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_calculate.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_calculate.py::test_stale_results_precondition"
    covers: [AC10, AC11]
    depends_on: [T5, T7c]
  - id: T8b
    title: Reconciliation through idea_reconcile_operation probes
    # Second half of plan 0014 T8: reconcile uses the server op_id plus
    # idea_reconcile_operation probes with the harness read-back authoritative, and unknown
    # never re-runs.
    # B-783: a calculation has no server op_id; its timeout is TIMEOUT_NO_EFFECT and a status read decides it.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_reconcile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py::test_calculate_unknown_no_rerun"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py::test_set_load_effects_outcomes"
    covers: [AC11, AC15]
    depends_on: [T8a]
  - id: T9a
    title: IDEA tool port and build_ports dispatch
    # Supersedes plan 0014 T9a in part: same port shape; native/rest dispatch becomes
    # legacy21/rest dispatch; calculation and reconcile wiring follow in T9b.
    files:
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_toolport.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_ledger.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # only the idea-statica-mcp dispatch in build_ports
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_build_ports_dispatches_idea_by_route"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_load_preview_call_and_read_back"
    covers: [AC7, AC8]
    depends_on: [T8b]
  - id: T9b
    title: Calculation, check results and reconcile through the IDEA port
    # Second half of plan 0014 T9a: wire T8a calculation and check-result reads plus the
    # reconciler for supports_reconcile and reconcile, with op_id settlement through the
    # server reconcile tool.
    files:
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_toolport.py"
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py"
    max_changed_lines: 200
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_calculation_and_check_results_through_port"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_reconcile_lost_writes_through_port"
    covers: [AC10, AC11, AC15]
    depends_on: [T9a]
  - id: T10a
    title: End-to-end cycles and crash matrix with resume
    # Supersedes plan 0014 T9 in part: both routes are legacy21/rest against the new server;
    # resume restores the journaled binding; doctor and recordings follow in T10b.
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/_session_ops.py"  # only persistence and restoration of bindings and file hashes
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py"
      - "packages/eng-harness/tests/replay/test_idea_statica_resume.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py::test_legacy21_cycle_steps"
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py::test_rest_cycle_steps"
      - "packages/eng-harness/tests/replay/test_idea_statica_resume.py::test_crash_matrix"
    covers: [AC17]
    depends_on: [T8b, T9b]
  - id: T10b
    title: Recorded-reply contract tests, doctor section and local-testing steps
    # Second half of plan 0014 T9: the record script targets idea-statica-mcp; recorded-reply
    # contract tests, the doctor section, and the §12 steps L1 to L12 in docs/local-testing.md.
    # If another plan's task has not created docs/local-testing.md, T10b creates it with the
    # IDEA part only.
    # B-780: test_synthetic_matches_recordings passes since T2a, dropped from tests_first (TF004, D-37).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.doctor (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/doctor.py"  # only the IDEA checks
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/record_idea_statica.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py"
    max_changed_lines: 250
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/unit/test_doctor.py::test_idea_statica_section"
    covers: [AC18, AC19]
    depends_on: [T10a]
  - id: T11
    title: "Mutation scope: the section 9 modules in r1_modules"
    # Mirrors plan 0014 T10 (amendment B-601, decision D-46): the shared
    # test_mutation_scope.py guard gains the new section 9 module paths; existing unit tests are
    # strengthened until each listed module reaches mutation_min (80 %). No exclusions, no
    # lowered thresholds. Measured per module on Linux as in 0014 T10.
    files:
      - "packages/eng-harness/pyproject.toml"  # r1_modules entries for the listed modules only, amendment B-601
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/contract/test_mutation_scope.py"  # adds test_spec_0020_section_9_modules_in_r1
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_errors.py"
    max_changed_lines: 40
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_mutation_scope.py::test_spec_0020_section_9_modules_in_r1"
    covers: []
    depends_on: [T4, T8b]
  - id: T12
    title: Owner live checks L1 to L12 and old-adapter retirement
    # No plan 0014 equivalent as a task (its S-08 steps ran under B-677+); runs only on the
    # owner's machine with a licensed IDEA install, then removes the sasaah-idea-mcp adapter.
    files:
      - "packages/eng-harness/acceptance/logs/idea-statica-2026-12-*.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/*"  # only deletions of superseded sasaah modules
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py"  # test_old_adapter_retired turns green
    max_changed_lines: 150
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py::test_old_adapter_retired"
    covers: [AC20]
    depends_on: [T10b]
---

# Implementation plan: the `idea-statica-mcp` adapter

## 1. Approach

The adapter is data and mapping on the framework of [plan 0002](0002-servers-and-adapters.md),
in the structure of [plan 0014](0014-idea-adapter.md). Nothing is reused by copying. The
difference from plan 0014 is that the server is a compatible counterpart rather than an
opaque legacy: typed tools, real reads, a documented load rule, server-side write safety
(`op_id`, oplog, reconcile probes), and machine-readable per-version coverage. The plan is
therefore ordered by barriers: options and the served set first (T1 to T3b), then the mapping
tables (T4, T5), then the session and the one write family the workflows need (T6, T7a to
T7c), then calculation glue (T8a, T8b). T9a and T9b assemble the ports. T10a runs the cycles
and the crash matrix; T10b runs the recorded-reply tests and writes the local-test steps.
T11 holds the mutation scope. T12 is the owner's live session and the retirement of the old
adapter. The new modules live in `adapters/idea_statica_mcp/` beside the old `adapters/idea/` (B-780). Every task stays at or under 250 counted lines (lead review of B-684).

## 2. Tasks

**T1 Server section** (AC1). The `[servers.idea]` rules of spec §4.2: `adapter =
"idea-statica-mcp"`, the `single` topology, required `route` (`legacy21` or `rest`,
`auto` refused), loopback-only `service_url`, required `server_commit`, `uv_lock_sha256` and `version`,
harness timeouts (`client_grace_s`, `call_timeout_s`) with the server `--timeout-*` flags in `args`
**[changed: B-691]**, forbidden `--read-only`,
`--view-*`, other arguments and `ENG_*`/`IDEA_*` variables, `audit_log = false`.
The launcher argv of §4.2 with launcher-constant `--include-unverified` (spec Q2).

**T2a Fake core** (AC18 in part). The test-only fake of spec §4.12 with the core reply
shapes (status, loading in canonical units, check results) from `docs/tools.md` and the
coverage specs.

**T2b Fake faults** (AC18 in part). The fault envelopes (stale precondition, unsupported
errors) and the check that the fake is not packaged.

**T3a Allowlist and argument models** (AC2). The `_allowlist.toml` per-version serve sets
from the pinned coverage specs, the pinned fingerprint over the served set for the connected
version, and the argument models (`confirm` only under approval). This is the barrier against
unsupported tools, so the security lens reviews it.

**T3b Build check and unit header** (AC3, AC13 in part). `idea_get_server_info` facts in the
build check and the unit header with its statuses.

**T4 Errors, timeouts, licensing** (AC14 to AC16). The code table of §4.8, the read/write
timeout rule, and the licensing outcomes bounded by the backstop. Reconciliation of the
write-like tools is T8.

**T5 Replies, kinds, verdicts** (AC10 in part). The reply parser, the harness kinds (reused),
and the verdict mapping with its golden and property tests (no upgrade of a host status;
zero with true goes to the engineer). `_verdicts.py` is engineering content: it stays draft
and the owner reviews it.

**T6 Session, ports, gaps** (AC4 to AC6, AC12). Working copy and hashes, the route
preconditions, single-open `CONFLICT`, dirty-close confirm, `acquire`, `locate`, `save`,
`save_as` with lineage, `restore`, `read_units`, the model-status lifecycle, and the
`NotImplementedGap` entries.

**T7a Load plan** (AC7). The load plan and builder against the adopted server §5.1 rule
with harness ref guards. The old synthetic map fixture is not reused;
it stays with the old adapter until T12.

**T7b set_load_effects** (AC8, AC13 in part). `set_load_effects` with read-back inside the
basis tolerance.

**T7c Joint loads and check_model** (AC9). Joint-link sidecar handling with fingerprint
checks and `check_model` for the adapter.

**T8a Calculation** (AC10, AC11). `idea_run_calculation` with the `wait` flag (the server takes
no `op_id`; a queued run is decided by `analysis_current`, B-783) and `idea_get_check_results`
with the stale precondition and host verdicts out.

**T8b Reconciliation** (AC11, AC15 in part). Reconciliation through
`idea_reconcile_operation` probes with the harness read-back authoritative, and `unknown`
without re-run.

**T9a IDEA tool port and `build_ports` dispatch.** The IDEA tool port of spec §4.10 on the
shared `AdapterToolPort` framework. Assemble it with `IdeaHostPort` and the configured
route's allowlist in `build_ports`. Through the returned port, test route-specific
`describe`, the load `preview` with the plan, and native load `call` and `read_back`.

**T9b Calculation and reconcile through the port.** Wire T8a's calculation and check-result
reads and test that the matching tools return host verdicts through `call`. Wire the
reconciler for `supports_reconcile` and `reconcile`; test the load-write outcome from the
file and its read-back and the lost calculation's `unknown` outcome without a re-run.

**T10a End to end** (AC17). Both cycles and the crash matrix at every write step with
resume restoring the journaled binding.

**T10b Recordings, doctor, local testing** (AC18, AC19). Recorded-reply contract tests
(skipped with a reason until the owner commits recordings), the doctor section, the §12
steps L1 to L12 in `docs/local-testing.md`, and a record script under
`acceptance/scripts/`. If another plan's task has not created `docs/local-testing.md`, T10b
creates it with the IDEA part only.

**T11 Mutation scope** (mirrors plan 0014 T10, amendment B-601, decision D-46). Adds the
section 9 modules to `r1_modules`, adds
`test_mutation_scope.py::test_spec_0020_section_9_modules_in_r1`, and strengthens the existing
unit tests until each module reaches `mutation_min`. Whichever B-601 task lands first creates
`test_mutation_scope.py` and its shared helper; the others add only their own test function.

**T12 Owner live checks and retirement.** Runs only on the owner's machine with a licensed
IDEA install: §12 L1 to L12, recorded in `acceptance/logs/`. On a pass, removes the
superseded `sasaah-idea-mcp` adapter modules and turns `test_old_adapter_retired` green
(lead recommendation, spec Q7).

## 3. Dependencies

- Runtime: none new. Development: none new (Q1 recommends `tests/fakes/`, no package ADR).
- Plans: plan 0002 config/transport/allowlist/build-check/lock/guard/adapter-framework tasks
  before T1 and T3a of this plan; plan 0001 (engine ports, `NotImplementedGap`) before T6.
- Specs: `eng-contract` 0.1.0 merged and its `verdicts.set/1`, `forces.member_end/1` and
  `issues.model_check/1` kinds built before T7 runs a workflow.
- Owner decisions that do not block T1 to T10: Q1 to Q8 of the spec (the recommendations are
  implemented); the §12 live checks are T12.
- Calibration: `max_changed_lines` counts source plus tests honestly against merged sizes
  (the T7 analog B-306 landed 3,397 lines); test-heavy tasks therefore exceed 200 lines, and
  the excess is tests, not scope.

## 4. Verification

- Local gate per task (`uv run eng-gate check` once available; until then ruff, mypy strict
  and pytest with coverage from `packages/eng-harness/`); the pull request links its CI run.
- Fake-host workflow tests run the synthetic fake as a real process through the harness launcher.
- Needs local test (spec §12, listed in `docs/local-testing.md`): everything that drives
  `idea-statica-mcp`, the REST service, or the hidden calculator. No task claims a live result.
- Review: correctness, type-design, silent-failure and test lenses on every task; the security
  lens on T1 and T3 (options, allowlist); R1 review against the evidence rules on T5 (verdict
  mapping) and T7 (loads). Second-family review and owner approvals are `awaiting owner`
  (ADR-0028 §4).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its
dependants. T1, T3a and T3b only add a server section and an allowlist, so their revert leaves
the other adapters (and their pinned fingerprints) untouched. A wrong verdict rule or load rule is
fixed forward in the mapping; a server build the allowlist was not tested with is refused by
the build check rather than run. The old `sasaah-idea-mcp` adapter stays until T12, so every
task before T12 is additive.
