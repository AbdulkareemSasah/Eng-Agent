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
  - id: T2
    title: Synthetic IDEA fake server (test-only), its faults and its schema check
    # Supersedes plan 0014 T2: the fake models the new server's envelopes (status, loading in
    # canonical units, check_results, stale precondition, unsupported errors) instead of Sasaah's.
    files:
      - "packages/eng-harness/tests/fakes/idea_statica/**"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 550
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_synthetic_matches_recordings"
      - "packages/eng-harness/tests/unit/test_package_contents.py::test_idea_statica_fake_not_shipped"
    covers: [AC18]
    depends_on: [T1]
  - id: T3
    title: IDEA allowlist data (per-version serve sets), argument models, build check and unit header
    # Supersedes plan 0014 T3: per-version served sets from the pinned coverage specs replace the
    # fixed 9-tool table; the fingerprint covers the served set for the connected version.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/__init__.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_tools.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_server_info.py"
      - "packages/eng-harness/src/eng_harness/adapters/_allowlist.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_args.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"
    max_changed_lines: 450
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_entries_match_classification"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_unsupported_refused"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_idea_statica_view_not_served"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py::test_against_coverage"
      - "packages/eng-harness/tests/contract/test_idea_statica_allowlist.py::test_fingerprint_from_coverage"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_idea_statica_pins"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_idea_statica_unsupported_listed_stops_run"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_args.py::test_confirm_only_under_approval"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py::test_declared_units_and_status"
    covers: [AC2, AC3, AC13]
    depends_on: [T1, T2]
  - id: T4
    title: Error mapping, timeouts and licensing outcomes
    # Supersedes plan 0014 T4: the code table is the server envelope vocabulary (§4.8); the
    # stub/timeout split becomes read-TIMEOUT_NO_EFFECT vs write-TIMEOUT_UNKNOWN_OUTCOME.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_errors.py"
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
    depends_on: [T3]
  - id: T5
    title: Replies, harness kinds and the host-verdict mapping
    # Supersedes plan 0014 T5 in part: no stub guard (the server has no stub); verdict rules and
    # kinds are kept, reparsed from the new envelopes.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_replies.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_verdicts.py"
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
    depends_on: [T3]
  - id: T6
    title: Working copy, route preconditions, HostPort methods and gap entries
    # Supersedes plan 0014 T6: same session discipline; preconditions become legacy21-host and
    # rest-service readiness; gaps become the version-unsupported refusals.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_session_ops.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_gaps.py"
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
  - id: T7
    title: Load plan, set_load_effects, joint loads, read-back and check_model
    # Supersedes plan 0014 T7: no unset map — the server §5.1 rule is adopted (Q6) with harness
    # ref guards and read-back; the synthetic map fixture is deleted.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_load_map.toml"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_loads.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_checks.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py"
      - "packages/eng-harness/tests/property/test_idea_statica_loads_props.py"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py"
    max_changed_lines: 600
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_refs_resolved_converted"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_literal_force_refused"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_stale_ref_refused"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_loads.py::test_unmapped_member_refused"
      - "packages/eng-harness/tests/property/test_idea_statica_loads_props.py::test_structure_preserved"
      - "packages/eng-harness/tests/unit/adapters/test_idea_statica_units.py::test_read_back_loads_canonical"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_set_load_effects_writes_new_file"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_readback_mismatch_detected"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_joint_link_required"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_single_joint_typical_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_loads.py::test_bundle_fingerprint_mismatch"
    covers: [AC7, AC8, AC9, AC13]
    depends_on: [T6]
  - id: T8
    title: Calculation, host-verdict reads and reconciliation
    # Supersedes plan 0014 T8: stub refusal becomes positive-shape assertion; reconcile uses the
    # server op_id plus idea_reconcile_operation probes with the harness read-back authoritative.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entries (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_calculate.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_reconcile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_calculate.py"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py"
    max_changed_lines: 400
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_calculate.py::test_stale_results_precondition"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py::test_calculate_unknown_no_rerun"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_reconcile.py::test_set_load_effects_outcomes"
    covers: [AC10, AC11, AC15]
    depends_on: [T5, T7]
  - id: T9
    title: IDEA tool port and build_ports dispatch
    # Supersedes plan 0014 T9a: same port shape; native/rest dispatch becomes
    # legacy21/rest dispatch with op_id settlement through the server reconcile tool.
    files:
      - "packages/eng-harness/src/eng_harness/adapters/idea/_toolport.py"
      - "packages/eng-harness/src/eng_harness/adapters/idea/_ledger.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # only the IDEA dispatch in build_ports
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py"
    max_changed_lines: 450
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_build_ports_dispatches_idea_by_route"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_load_preview_call_and_read_back"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_calculation_and_check_results_through_port"
      - "packages/eng-harness/tests/workflow/adapters/test_idea_statica_toolport.py::test_reconcile_lost_writes_through_port"
    covers: [AC7, AC8, AC10, AC11, AC15]
    depends_on: [T8]
  - id: T10
    title: End-to-end cycles, crash matrix, recorded-reply contract tests, doctor section and local-testing steps
    # Supersedes plan 0014 T9: both routes are legacy21/rest against the new server; the record
    # script targets idea-statica-mcp; T9a dependency becomes T9 above.
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.doctor (amendment B-356)
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/doctor.py"  # only the IDEA checks
      - "packages/eng-harness/src/eng_harness/adapters/idea/_session_ops.py"  # only persistence and restoration of bindings and file hashes
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/record_idea_statica.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py"
      - "packages/eng-harness/tests/replay/test_idea_statica_resume.py"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py"
    max_changed_lines: 450
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py::test_legacy21_cycle_steps"
      - "packages/eng-harness/tests/workflow/test_idea_statica_cycle.py::test_rest_cycle_steps"
      - "packages/eng-harness/tests/replay/test_idea_statica_resume.py::test_crash_matrix"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/contract/test_idea_statica_recordings.py::test_synthetic_matches_recordings"
      - "packages/eng-harness/tests/unit/test_doctor.py::test_idea_statica_section"
    covers: [AC17, AC18, AC19]
    depends_on: [T8, T9]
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
    depends_on: [T4, T8]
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
    depends_on: [T10]
---

# Implementation plan: the `idea-statica-mcp` adapter

## 1. Approach

The adapter is data and mapping on the framework of [plan 0002](0002-servers-and-adapters.md),
in the structure of [plan 0014](0014-idea-adapter.md). Nothing is reused by copying. The
difference from plan 0014 is that the server is a compatible counterpart rather than an
opaque legacy: typed tools, real reads, a documented load rule, server-side write safety
(`op_id`, oplog, reconcile probes), and machine-readable per-version coverage. The plan is
therefore ordered by barriers: options and the served set first (T1 to T3), then the mapping
tables (T4, T5), then the session and the one write family the workflows need (T6, T7), then
calculation glue (T8). T9 assembles the ports. T10 runs the cycles, the crash matrix, and the
recorded-reply tests, and writes the local-test steps. T11 holds the mutation scope. T12 is
the owner's live session and the retirement of the old adapter.

## 2. Tasks

**T1 Server section** (AC1). The `[servers.idea]` rules of spec §4.2: `adapter =
"idea-statica-mcp"`, the `single` topology, required `route` (`legacy21` or `rest`,
`auto` refused), loopback-only `service_url`, required `idea_statica_commit` and
`uv_lock_sha256`, required timeouts with no defaults, forbidden `--read-only`,
`--view-*`, other arguments and `ENG_*`/`IDEA_*` variables, `audit_log = false`.
The launcher argv of §4.2 with launcher-constant `--include-unverified` (spec Q2).

**T2 Fake** (AC18 in part). The test-only fake of spec §4.12 with all faults, reply shapes
from `docs/tools.md` and the coverage specs, and the check that it is not packaged.

**T3 Allowlist, argument models, build check** (AC2, AC3, AC13 in part). The `_allowlist.toml`
per-version serve sets from the pinned coverage specs, the pinned fingerprint over the served
set for the connected version, `idea_get_server_info` facts in the build check, the argument
models (`confirm` only under approval), and the unit header with its statuses. This is the
barrier against unsupported tools, so the security lens reviews it.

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

**T7 Loads** (AC7 to AC9, AC13 in part). The load plan and builder against the adopted server
§5.1 rule, `set_load_effects` with read-back inside the basis tolerance, joint-link sidecar
handling with fingerprint checks, and `check_model` for the adapter. The old synthetic map
fixture is deleted.

**T8 Calculation** (AC10, AC11, AC15 in part). `idea_run_calculation` with the `wait` flag
and `op_id`, `idea_get_check_results` with the stale precondition and host verdicts out,
reconciliation through `idea_reconcile_operation` probes with the harness read-back
authoritative, and `unknown` without re-run.

**T9 IDEA tool port and `build_ports` dispatch.** The IDEA tool port of spec §4.10 on the
shared `AdapterToolPort` framework. Assemble it with `IdeaHostPort` and the configured
route's allowlist in `build_ports`. Through the returned port, test route-specific
`describe`, the load `preview` with the plan, and native load `call` and `read_back`.
Wire T8's calculation and check-result reads and test that the matching tools return host
verdicts through `call`. Wire the reconciler for `supports_reconcile` and `reconcile`; test
the load-write outcome from the file and its read-back and the lost calculation's `unknown`
outcome without a re-run.

**T10 End to end** (AC17 to AC19). Both cycles, the crash matrix at every write step with
resume restoring the journaled binding, recorded-reply contract tests (skipped with a reason
until the owner commits recordings), the doctor section, the §12 steps L1 to L12 in
`docs/local-testing.md`, and a record script under `acceptance/scripts/`. If another plan's
task has not created `docs/local-testing.md`, T10 creates it with the IDEA part only.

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
  before T1 and T3 of this plan; plan 0001 (engine ports, `NotImplementedGap`) before T6.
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
dependants. T1 and T3 only add a server section and an allowlist, so their revert leaves the
other adapters (and their pinned fingerprints) untouched. A wrong verdict rule or load rule is
fixed forward in the mapping; a server build the allowlist was not tested with is refused by
the build check rather than run. The old `sasaah-idea-mcp` adapter stays until T12, so every
task before T12 is additive.
