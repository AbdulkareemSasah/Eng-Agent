---
id: plan-b718-generic-mcp-adapter
issue: "B-718"
spec: packages/eng-harness/docs/specs/0022-generic-mcp-adapter.md
status: draft            # draft | approved (approving this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (plans 0008/0012 pattern)
tasks:
  - id: T1
    title: Profile schema and loader, generic-mcp server section, build pin variants
    # Supersedes plan 0021 T1 (the dedicated dxf-mcp server section and allowlist header become the profile).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.generic_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"  # adapter generic-mcp, profile key, pin variants
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"  # third-party pin without a commit
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # build_ports selects the adapter by the section's adapter value
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/__init__.py"  # amendment B-724: the new package
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_profile.py"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_profile_loads"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_unknown_key_refused"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_missing_field_refused"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_escape_hatches_refused"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_generic_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_generic_fingerprint_definition"
    covers: [AC1, AC2]
    depends_on: []
  - id: T2
    title: Synthetic generic fake driven by a test profile
    # Supersedes plan 0021 T2 (the dxf-only synthetic fake becomes the profile-driven generic fake).
    files:
      - "packages/eng-harness/tests/fakes/generic_mcp/**"
      - "packages/eng-harness/tests/contract/test_generic_profile.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_generic_profile.py::test_fake_schemas_match_profile"
      - "packages/eng-harness/tests/unit/test_package_contents.py::test_generic_fake_not_shipped"
    covers: [AC14]
    depends_on: [T1]
  - id: T3
    title: Generic ToolPort validation, pass-through, approval gate and journaling
    # Supersedes the ToolPort halves of plan 0021 T3 to T6 (validation, pass-through, confirm, ledger).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.generic_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/adr/0006-jsonschema.md"  # the Q1 validator dependency ADR (amendment B-721)
      - "uv.lock"  # the direct jsonschema requirement (amendment B-721)
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_toolport.py"
      - "packages/eng-harness/tests/unit/adapters/test_generic_toolport.py"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py"
    max_changed_lines: 250
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_generic_toolport.py::test_not_profiled"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py::test_schema_violation_refused"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py::test_valid_arguments_passed"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py::test_values_pass_through"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py::test_confirm_only_under_approval"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_port.py::test_write_journaled_before_send"
    covers: [AC3, AC4, AC5, AC6, AC7]
    depends_on: [T1, T2]
  - id: T4
    title: Reconcile, unknown outcomes, read-back and error mapping
    # Supersedes plan 0021 T6 (op_id pass-through, read-back and reconcile through the server report).
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.generic_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_errors.py"
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_toolport.py"  # T4 extends the T3 port with reconcile and read-back only
      - "packages/eng-harness/tests/unit/adapters/test_generic_errors.py"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_reconcile.py"
      - "packages/eng-harness/tests/replay/test_generic_resume.py"
    max_changed_lines: 250
    max_sessions: 3
    # Amendment B-742: test_no_readback_tool_uses_check_model passes at the merge base (TF004); it stays in
    # T4's test file as a regression test, covered by the task's other tests, outside tests_first.
    # Amendment B-747: test_unknown_without_reconcile_support also passes at the merge base (TF004 on the gate's
    # own run); it leaves tests_first and lands after the test commit, like the B-742 test.
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_generic_reconcile.py::test_outcomes_per_tool"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_reconcile.py::test_read_back_after_write"
      - "packages/eng-harness/tests/unit/adapters/test_generic_errors.py::test_mapping_table"
      - "packages/eng-harness/tests/replay/test_generic_resume.py::test_crash_matrix"
    covers: [AC8, AC9, AC10]
    depends_on: [T2, T3]
  - id: T5
    title: Doctor rows, record mode and recordings contract tests
    # Supersedes plan 0021 T7 in part (doctor rows and record mode for a profiled server).
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/doctor.py"  # profiled-server doctor rows for AC11
      - "packages/eng-harness/tests/contract/test_generic_recordings.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
      - "packages/eng-harness/tests/windows/test_doctor_windows.py"
      - "packages/eng-harness/tests/unit/servers/test_record.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"  # the generic engine stop of AC11
    max_changed_lines: 200
    max_sessions: 2
    # Amendment B-744: test_buildcheck.py::test_generic_each_mismatch passes at the merge base (the T1 build check
    # already gives each mismatch reason; gate TF004), so it leaves tests_first and lands after the test commit.
    # Amendment B-751: test_adapter_on_recordings, test_generic_sanitized_and_manifest and
    # test_generic_build_mismatch_stops_run also pass at the merge base (T1 to T4 already serve them; TF004), so they
    # leave tests_first and land after the test commit as regression tests.
    tests_first:
      - "packages/eng-harness/tests/unit/test_doctor.py::test_generic_mcp_checks_and_output"
    covers: [AC11, AC12]
    depends_on: [T1, T3]
  - id: T6
    title: The dxf-mcp profile with its contract tests
    # Supersedes plan 0021 T1 (allowlist header), T4 and T5 (reader and candidate mappings become declarations).
    # Amendment B-870: at the pinned commit the profile starts as fingerprint_source "documented" and the loader
    # refuses the six plans names on a dxf-mcp profile, so T6 also touches _profile.py; the documented schemas
    # snapshot is the contract test source and lands as test data (not counted in the line budget).
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_profile.py"  # amendment B-870: the "documented" fingerprint source and the dxf-mcp plans refusal
      - "packages/eng-harness/tests/contract/dxf_mcp_schemas.json"  # amendment B-870: the documented schemas snapshot
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/profiles/dxf_mcp.toml"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py"  # the dxf entry and plans-refusal tests of AC2 and AC13
      - "packages/eng-harness/tests/contract/test_dxf_profile.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_dxf_entries_complete"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py::test_dxf_plans_refused"
      - "packages/eng-harness/tests/contract/test_dxf_profile.py::test_profile_schemas_match_documented"
    covers: [AC13]
    depends_on: [T1, T2, T4]
  - id: T7
    title: Owner live checks, gap closure record and CLI dxf-prep retirement
    # Supersedes plan 0021 T7 in its live-check half and T8 (the dxf-prep retirement row is carried over).
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"  # the §12 runs, recorded by the owner
      - "packages/eng-harness/acceptance/scripts/record_generic_mcp.py"
      - "packages/eng-harness/src/eng_harness/adapters/cli/_allowlist.toml"  # T7 may only remove the dxf-prep entries
      - "packages/eng-harness/tests/contract/test_cli_allowlist.py"
    max_changed_lines: 100
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_cli_allowlist.py::test_dxf_prep_entries_retired"
    covers: []
    depends_on: [T5, T6, T10]
  - id: T8
    # Amendment (B-736, documents only): the generic-mcp dispatch branch of build_ports. The four B-736 wiring
    # tasks share adapters/__init__.py and land in plan order 0016, 0018, 0017, 0022, so this task is last.
    # Amendment B-870: the lazy tool port and the run host port of spec §4.9 (AC16) land here too, about 60 more
    # lines in adapters/__init__.py, so the budget rises from 150 to 220.
    title: Wire the generic-mcp profile-driven port into build_ports
    files:
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # the generic-mcp dispatch branch beside the CSI and IDEA branches
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_build_ports.py"  # new: dispatch over the generic fake
    max_changed_lines: 220
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_generic_build_ports.py::test_generic_section_wires_profiled_port"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_build_ports.py::test_unprofiled_tool_refused_through_build_ports"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_build_ports.py::test_generic_host_port_has_no_host_program"
    covers: [AC15, AC16]
    depends_on: [T1, T3, T4]  # T1 profile loader and section; T3 GenericToolPort; T4 reconcile and read-back; external: plan 0017 T15 (safe wiring) lands first
  - id: T9
    # Amendment B-871: the drawing-session host port over a profiled file-based server (spec §4.10), closing G-0022-H1.
    title: Drawing-session host port over a profiled server (closes G-0022-H1)
    files:
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_profile.py"  # the [session] table
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/_hostport.py"  # new: the drawing-session host port
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # the generic branch uses it when the profile has [session]
      - "packages/eng-harness/src/eng_harness/adapters/generic_mcp/profiles/dxf_mcp.toml"  # its [session] table
      - "packages/eng-harness/pyproject.toml"  # public_modules entry if the gate needs one for the new module, as T1 did
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/tests/fakes/generic_mcp/**"  # the fake gains a status tool and a save-as tool with the dxf reply shape
      - "packages/eng-harness/tests/contract/test_generic_profile.py"
      - "packages/eng-harness/tests/unit/adapters/test_profile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_build_ports.py"
    max_changed_lines: 300
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py::test_working_copy_opens_copy_with_confirmed_units"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py::test_import_extension_converts_or_refuses"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py::test_state_from_status_and_unexpected_reply"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py::test_save_as_revision_and_restore_hash_check"
      - "packages/eng-harness/tests/workflow/adapters/test_generic_session.py::test_reopen_after_restart_checks_hash"
    covers: [AC17, AC18, AC19]
    depends_on: [T6, T8]
  - id: T10
    # Amendment B-871: the fake-host drawing cycle and the spec §12 list in docs/local-testing.md.
    title: Fake-host drawing cycle and the §12 local-testing list
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"  # the spec §12 L1 to L10 list, each with the exact owner steps
      - "packages/eng-harness/tests/workflow/test_generic_cycle.py"
    max_changed_lines: 120
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/test_generic_cycle.py::test_cycle_steps"
    covers: [AC20]
    depends_on: [T9]
---

# Implementation plan: generic MCP adapter and the dxf-mcp profile

## 1. Approach

Plan 0021 built one dedicated adapter for `dxf-mcp`; ADR-0038 replaces that with one generic adapter plus a
first profile, so this plan supersedes plan 0021 T1 to T7 (the adapter-module work becomes profile data plus
the generic port) and re-plans its T8 live check and CLI-retirement row as T7 below. Plan 0021 itself is not
edited: it stays as the superseded record. The 0002 framework already carries everything server-neutral, so
this plan adds the profile layer in risk order. T1 fixes what may be served (profile schema and loader, the
`generic-mcp` server section, the owner and third-party pin variants, the escape-hatch bar), which is the
safety boundary. T2 builds the profile-driven test fake so every later task runs against a real fake process
with declared reply shapes. T3 wires the generic ToolPort (validation against `inputSchema`, pass-through
with no conversion, the approval gate, journaling before send). T4 writes the settlement half (op_id
injection, reconcile with `unknown` escalation, read-back, error mapping) with the crash matrix. T5 closes
the loop on observability (doctor rows, record mode, the build-mismatch engine stop). T6 writes the first
real profile (`dxf-mcp`, first in the owner's order of work) with its contract tests against the documented
schemas at the pinned commit. T7 is the owner's live check, which closes the drawing-read half of plan 0002
T16 and the drawing-routing half of T19b on the recorded replies and retires the CLI `dxf-prep` entries.

Settlement of plan 0021 (amendment B-871): this plan superseded plan 0021 T1, T2 and the ToolPort halves of
T3 to T6; of the rest, nothing remains to build for 0021 T4 and T5 reader and candidate mappings (reads pass
through the profile unchanged, spec §4.5 and §7: no canonical model), 0021 T6 edits, batch limit, read-back
and reconcile (T3 and T4), 0021 T7 conversion hashing (the server reports each output's SHA-256 and size in
the reply's file provenance, which passes through), the crash matrix (T4 `test_generic_resume.py`), the
recordings contract tests and the doctor rows (T5), or 0021 T8 (T7); 0021 AC20 (both drawing readers in one
run) is not carried over, because a `generic-mcp` section refuses `[cli_tools.*]` like every standalone
branch and T7 retires `dxf-prep`; still to build are T9, the drawing-session host port (0021 T3's HostPort
half, closing gap `G-0022-H1`), and T10, the fake-host drawing cycle (0021 T7 `test_cycle_steps`) and the
spec §12 list in `docs/local-testing.md` (T5's prose promised it but its files did not list that document).

Every task is test-first: its first commit is `test:` with the tests in `tests_first`, failing on `build/v1`
(process/05 §9). Each task adds a `CHANGELOG.md` line. No public module is added (everything is internal), so
`[tool.eng-gate] public_modules` gains only the internal-module entries in the 0008/0012 pattern. Tasks that
share a source file are serialized by `depends_on`: `adapters/__init__.py` (T1 for the adapter selection,
T8 for the generic-mcp dispatch branch; lands after the plan 0017 wiring task), `pyproject.toml` (T1, T3, T4),
`adapters/generic_mcp/_toolport.py` (T3 for the port, T4 for reconcile and read-back only),
`test_profile.py` (T1, T6), `test_session.py` (T5). No task of this plan edits plan 0021: the supersede
comments on T1 to T7 name the replaced work, and the un-replaced halves (`etabs-model/build`, other
`cli_tools` routing) stay where they are.

Reuse (spec §2): everything in plan 0002; the `dxf-mcp` documentation and the generated `docs/tools.md` at
the pinned commit as the only source of reply shapes, never copied code.

## 2. Tasks

**T1 Separation** (spec §4.2, §4.3, §4.4). The profile schema and loader with extras forbidden, the
`[servers.<name>]` section with `adapter = "generic-mcp"` and `profile`, the owner pin
(`server_commit`, `uv_lock_sha256`, `version`) and the third-party pin (version plus fingerprint), the
`single`-topology refusal of a second role, the `plans` refusal, the timeout requirements; `build_ports`
selects the adapter by the section's `adapter` value; the escape-hatch bar reusing the existing deny
patterns; the `eng-contract` minors for `drawing_open` and `units_confirmed` start here as an external track
(spec Q-table has no owner decision blocking T1 to T6: the recommendations are implemented). Before starting,
the writer lists the `dxf-mcp` catalog with `--list-tools` at the read commit and checks the planned profile
entries against it.

**T2 Fake** (spec §4.8). Test code only: `tests/fakes/generic_mcp/` serves a test profile's declared surface
with the declared envelope shape and the behaviors the port relies on (per-key sessions, `op_id` idempotency
with `CONFLICT` on changed inputs, `NOT_SUPPORTED_BY_VERSION` for a declared-unsupported direction, paging,
the five control faults). No server import anywhere in it. The contract test keeps the fake's tool list equal
to the profile's declared schemas, and the packaging test keeps it out of the built package.

**T3 Port** (spec §4.5). Validation against the live `inputSchema` (with the Q1 validator ADR filed when the
validator needs its dependency); pass-through with no conversion and no canonical model; `confirm: true` only
under an approval; the ledger entry with the `op_id` before the send; unprofiled tools refused with
`INVALID_ARGUMENT` and nothing sent.

**T4 Settlement** (spec §4.5, §4.6). `op_id` injection under the declared parameter name; reconciliation
through the declared reconcile tool with the report stored as evidence; `unknown` on servers without
reconcile support, escalated and never resent; read-back after a write, or at the next `check_model` when no
read-back tool is declared; the error mapping table with MCP-error and `is_error` replies mapping the same
way; the crash matrix at each write step.

**T5 Observability** (spec §4.8, AC11, AC12). The build check over the profile pin (commit and lock hash for
owner servers, version plus fingerprint for third-party), the fingerprint over sorted names with
description-free schemas, the engine stop on mismatch; the doctor rows for a profiled server (entry-point
path and version, live fingerprint per toolset, converter probe for `dxf-mcp`, integrity level, workspace
class, single-topology warning); record mode with the `.dxf`/`.dwg` sanitizer rules and the manifest; the
spec §12 list in `docs/local-testing.md`; the record script gaining a profiled-server scenario.

**T6 Profile** (spec §4.7). The `dxf_mcp.toml` profile with the 46 tool declarations of §4.7 (kind, server
timeout class, effect, confirm, `op_id` parameter, reconcile tool, read-back tool), the six `plans` tools
absent; the entry-completeness test and the `plans`-refusal test; the contract test holding every entry equal
to the documented schemas at the pinned commit. The profile starts with `fingerprint_source = "documented"`
over the snapshot `tests/contract/dxf_mcp_schemas.json` of the documented schemas at that commit (amendment
B-870). This task writes profile data only: no port change. It keeps
what spec 0021 decides and survives (drawing identity, allowed-dirs gate, DWG through `dxf_import_dwg`),
drops the adapter module, and names spec 0021 as superseded in its commit message.

**T7 Live check and retirement (owner-gated).** Starts only after the owner has run the §12 list and committed
the recordings, and reviewed the first recording tool by tool before the fingerprint is pinned. Then: the
reply spellings are pinned in the profile on the recorded evidence, the gap tests they replace are updated
because the accepted behavior changes (a spec change, never a test changed to pass), and the CLI allowlist
loses its `dxf-prep` entries while `etabs-model/build` stays for the later DXF-to-ETABS workflow. If the live
check shows that a gap cannot close, this task records that instead and the gap stays.

**T8 CLI wiring** (spec §3.7, AC15; amendment B-736). The `generic-mcp` dispatch branch in `build_ports`, beside
the CSI and IDEA branches: a server section with `adapter = "generic-mcp"` loads its reviewed profile through the
T1 loader and gets the `GenericToolPort` over the merged T3 port with the T4 reconcile and read-back, with the same
`ServerManager`, `ServerCheck` and lock shape as the CSI and IDEA branches; the single-server rule and the
profile fingerprint check stay as T1 fixed them. The `tests_first` pair fails at the merge base, because the
dispatch guard raises `ConfigError` for the adapter. The branch starts no process: its tool port builds the
`GenericToolPort` lazily at the first `describe` or `call`, and its run host port has no host program, with
the drawing lifecycle methods raising `NotImplementedGap` `G-0022-H1` (spec §4.9, amendment B-870). Exact
files are in the tasks list above.

**T9 Drawing sessions** (spec §4.10, AC17 to AC19; amendment B-871). The profile gains an optional
`[session]` table naming a profiled file-based server's session tools; with no `[session]` table the run
host port keeps the `G-0022-H1` gap. The new `_hostport.py` implements the spec 0021 §4.4 Port methods that
still apply over those tools (working copy with confirmed units or import conversion, status and units,
check, save-as revision and hash-checked restore, reopen after restart), and the generic branch uses it when
the profile has `[session]`; the `dxf_mcp.toml` profile gains its table, and the generic fake gains a status
tool and a save-as tool with the dxf reply shape. Exact files are in the tasks list above.

**T10 Drawing cycle** (spec AC20, §12; amendment B-871). The fake-host drawing cycle through the real engine
over `build_ports` and the generic fake (open working copy, a write under approval, check, save, close), and
the spec §12 L1 to L10 list in `docs/local-testing.md`, each with the exact owner steps. T7's live check runs
only after this task, so its `depends_on` gains T10.

## 3. Dependencies

- Runtime: none new (`mcp`, `eng-contract`, `pydantic` as in plan 0002); the Q1 validator (`jsonschema`) is a
  development-or-runtime decision with its own package ADR, filed in T3 when the recommendation is accepted.
  Development: none new (the committed generic fake replaces a `dxf-mcp` dependency; no package ADR is filed).
- Work items: plan 0002 T1 (config), T6b (build check), T7 (guard) and T19a (`build_ports`) merged before T1
  of this plan, because T1 adapts `build_ports` and T5 writes the engine stop next to the CSI one. Engine plan
  0001 tasks as for plan 0002 T19a where the real engine runs (T3, T4). The `eng-contract` minors for
  `drawing_open` and `units_confirmed` (spec §4.6) are an external track: until they land, the interim mapping
  of §4.6 holds.
- First live run: T1 to T6 run converter-free (fake only) and are off no live path; T7 is the owner's session.
- Ordering (amendment B-736): T8 wires the `generic-mcp` dispatch in `build_ports` after T1, T3 and T4 and after
  the plan 0017 wiring task T15; the four B-736 wiring tasks share `adapters/__init__.py` and land in plan order
  0016, 0018, 0017, 0022.
- Ordering (amendment B-871): T9 edits `adapters/__init__.py` after T8 (its `depends_on` is `[T6, T8]`), T10
  depends on T9, and T7's `depends_on` gains T10 so the owner's live check runs after the full drawing path exists.
- Owner decisions that do not block T1 to T6: Q1 to Q7 of the spec (the recommendations are implemented).

## 4. Verification

- Local gate per task (`uv run --package eng-dev-gate eng-gate check --package eng-harness --only
  imports,lint,format,forbidden,ratchet` after `uv sync --all-packages`); the pull request links its CI run.
- Fake-host workflow tests run the generic fake as a real process through the harness launcher (POSIX in Linux
  CI; the fake runs on both systems).
- Needs local test (spec §12, listed in `docs/local-testing.md`): everything that drives `dxf-mcp` with real
  drawings and converters, in particular DWG conversion (L7), reply spellings (L4), reconciliation (L6),
  exports (L8) and the record review (L9). No claim of a live result is made by any task before T7.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; R1 review against
  the spec's units, read-back and reconciliation rules on T3, T4 and T6; the security lens on T1 (profile as
  the barrier) and T3 (send nothing unapproved, journal first). Second-family review and owner approvals are
  `awaiting owner` (ADR-0028 §4).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its dependants. T1
changes the `build_ports` adapter selection: its revert restores the CSI-only selection, and the plan 0002
suite (with the tests T1 adapts) is its regression test. T6's revert removes the profile file and its tests;
nothing here writes to a host program in CI. A wrong reply field is fixed forward in the profile data; a
server pin the profile was not tested with is refused by the build check rather than run. T9's revert removes
the `[session]` table and the drawing-session host port and restores the `G-0022-H1` gap in the generic
branch. T10's revert removes only the cycle test and the `docs/local-testing.md` list, leaving the drawing
path itself in place.
