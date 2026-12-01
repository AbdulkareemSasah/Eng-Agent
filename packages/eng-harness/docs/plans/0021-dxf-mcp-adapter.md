---
id: plan-b687-dxf-mcp-adapter
issue: "B-687"
spec: packages/eng-harness/docs/specs/0021-dxf-mcp-adapter.md
status: draft            # draft | approved (approving this file's own pull request)
size: large
risk: [r1, r3]  # r3 from the public_modules entries in pyproject.toml (plans 0008/0012 pattern)
tasks:
  - id: T1
    title: dxf-mcp server section, build pin, single topology and error pass-through
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.dxf_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/servers/_config.py"
      - "packages/eng-harness/src/eng_harness/servers/_buildcheck.py"
      - "packages/eng-harness/src/eng_harness/adapters/__init__.py"  # build_ports selects the adapter by the section's adapter value
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_allowlist.toml"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_errors.py"
      - "packages/eng-harness/tests/unit/servers/test_config.py"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py"
      - "packages/eng-harness/tests/unit/adapters/test_toolport.py"
      - "packages/eng-harness/tests/contract/test_dxf_allowlist.py"
    max_changed_lines: 200
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_dxf_mcp_server_section"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_dxf_mcp_forbidden_options"
      - "packages/eng-harness/tests/unit/servers/test_config.py::test_dxf_mcp_single_topology"
      - "packages/eng-harness/tests/unit/servers/test_buildcheck.py::test_dxf_mcp_fingerprint_definition"
      - "packages/eng-harness/tests/unit/adapters/test_allowlist.py::test_dxf_entries_complete"
      - "packages/eng-harness/tests/unit/adapters/test_toolport.py::test_dxf_not_allowlisted"
    covers: [AC1, AC2, AC3, AC7]
    depends_on: []
  - id: T2
    title: Synthetic dxf fake and its schema check
    files:
      - "packages/eng-harness/tests/fakes/dxf_mcp/**"
      - "packages/eng-harness/tests/contract/test_dxf_allowlist.py"
      - "packages/eng-harness/tests/unit/test_package_contents.py"
    max_changed_lines: 120
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_dxf_allowlist.py::test_fake_schemas_match_documented"
      - "packages/eng-harness/tests/unit/test_package_contents.py::test_dxf_fake_not_shipped"
    covers: [AC18]
    depends_on: [T1]
  - id: T3
    title: Drawing sessions, HostPort open/working-copy/restore/status and .dxf/.dwg routing
    # Supersedes plan 0002 T19b in part (drawing-file routing moves to the dxf-mcp server; cli_tools routing for etabs-model/build stays)
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.dxf_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session_ops.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_transition.py"
      - "packages/eng-harness/tests/workflow/servers/test_session.py"  # the dxf-mcp engine stop of AC2
      - "packages/eng-harness/tests/workflow/servers/test_guard.py"  # parametrized over the new adapter
    max_changed_lines: 200
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session.py::test_info_journaled_no_host"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session.py::test_open_records_identity"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session.py::test_dwg_converts_with_converter"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session.py::test_dwg_without_converter_refused"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_dxf_mcp_build_mismatch_stops_run"
      - "packages/eng-harness/tests/workflow/servers/test_session.py::test_dxf_crash_restart_reopens"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session_ops.py::test_working_copy_dxf"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_session_ops.py::test_save_as_lineage_and_revision"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_transition.py::test_drawing_routes_to_dxf_mcp"
    covers: [AC4, AC5, AC6, AC8, AC20]
    depends_on: [T1, T2]
  - id: T4
    title: Read-only drawing-state reader (layers, entities, blocks, text), kinds and fingerprint
    # Supersedes plan 0002 T16 in part (drawing reads move to the dxf-mcp reader; etabs-model/build stays on the CLI adapter)
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.dxf_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_state.py"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_replies.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_state.py"
      - "packages/eng-harness/tests/property/test_fingerprint.py"
    max_changed_lines: 200
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_state.py::test_status_identity_and_revision"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_state.py::test_kinds_and_fingerprint"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_state.py::test_missing_and_omitted_fields"
      - "packages/eng-harness/tests/property/test_fingerprint.py::test_dxf_order_independent_and_edit_sensitive"
    covers: [AC9, AC11, AC12]
    depends_on: [T2]
  - id: T5
    title: Tables, geometry candidates, differences and check_model
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.dxf_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_state.py"  # T5 extends the T4 reader with tables and candidates only
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_checks.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reads.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_checks.py"
    max_changed_lines: 200
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reads.py::test_table_and_candidates"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reads.py::test_differences"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_checks.py::test_check_model_issues"
    covers: [AC10, AC13]
    depends_on: [T4]
  - id: T6
    title: Edits with op_id pass-through, read-back and reconcile through the server report
    files:
      - "packages/eng-harness/pyproject.toml"  # public_modules entry for eng_harness.adapters.dxf_mcp
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_tools.py"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_edits.py"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_reconcile.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_edits.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reconcile.py"
    max_changed_lines: 200
    max_sessions: 3
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_edits.py::test_edit_kinds"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_edits.py::test_batch_limit_not_split"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reconcile.py::test_outcomes_per_tool"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_reconcile.py::test_read_back_after_reconcile"
    covers: [AC14, AC15]
    depends_on: [T3, T4]
  - id: T7
    title: Conversion, recordings contract tests, crash matrix, doctor rows, local-testing list
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"
      - "packages/eng-harness/acceptance/scripts/record_dxf_mcp.py"
      - "packages/eng-harness/src/eng_harness/adapters/dxf_mcp/_convert.py"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_convert.py"
      - "packages/eng-harness/tests/workflow/test_dxf_cycle.py"
      - "packages/eng-harness/tests/replay/test_dxf_resume.py"
      - "packages/eng-harness/tests/contract/test_dxf_recordings.py"
      - "packages/eng-harness/tests/unit/test_doctor.py"
      - "packages/eng-harness/tests/windows/test_doctor_windows.py"
      - "packages/eng-harness/tests/unit/servers/test_record.py"
    max_changed_lines: 150
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_convert.py::test_export_files_hashed"
      - "packages/eng-harness/tests/workflow/adapters/test_dxf_convert.py::test_export_dwg_verify"
      - "packages/eng-harness/tests/contract/test_dxf_recordings.py::test_adapter_on_recordings"
      - "packages/eng-harness/tests/contract/test_dxf_recordings.py::test_synthetic_matches_recordings"
      - "packages/eng-harness/tests/workflow/test_dxf_cycle.py::test_cycle_steps"
      - "packages/eng-harness/tests/replay/test_dxf_resume.py::test_crash_matrix"
      - "packages/eng-harness/tests/unit/test_doctor.py::test_dxf_mcp_checks_and_output"
      - "packages/eng-harness/tests/unit/servers/test_record.py::test_dxf_sanitized_and_manifest"
    covers: [AC16, AC17, AC19]
    depends_on: [T5, T6]
  - id: T8
    title: Owner live checks, gap closure record and CLI dxf-prep retirement
    files:
      - "packages/eng-harness/CHANGELOG.md"
      - "packages/eng-harness/docs/local-testing.md"  # the §12 runs, recorded by the owner
      - "packages/eng-harness/src/eng_harness/adapters/cli/_allowlist.toml"  # T8 may only remove the dxf-prep entries (AC21)
      - "packages/eng-harness/tests/contract/test_cli_allowlist.py"
    max_changed_lines: 100
    max_sessions: 2
    tests_first:
      - "packages/eng-harness/tests/contract/test_cli_allowlist.py::test_dxf_prep_entries_retired"
    covers: [AC21]
    depends_on: [T7]
---

# Implementation plan: DXF and DWG drawings through dxf-mcp

## 1. Approach

The CLI adapter of plan 0002 already carries everything server-neutral, so this plan adds one file-based server
in risk order. T1 fixes what may be called on `dxf-mcp` (server section, build pin, single topology, the
allowlist shape and the error table), which is the safety boundary. T2 extends the test-only fake so every later
task runs against a real fake process with the documented reply shapes. T3 wires the drawing lifecycle that has
no host-program counterpart (server-info journaling, open by path with confirmed units, DWG conversion or refusal,
crash-restart reopen, working copy and save-as lineage) together with the `.dxf`/`.dwg` routing. T4 reads first:
the layers, entities, blocks and text reader with the fingerprint (the read-only access the brief asks for
first). T5 adds the tables, geometry candidates, differences and the check_model codes. T6 writes: the edit
mapping with `op_id` pass-through, read-back and reconciliation through the server's report. T7 runs conversion
and closes the loop end to end with recordings and the crash matrix. T8 is the owner's live check, which closes
the drawing-read half of plan 0002 T16 and the drawing-routing half of T19b on the recorded replies and retires
the CLI `dxf-prep` entries.

Every task is test-first: its first commit is `test:` with the tests in `tests_first`, failing on `build/v1`
(process/05 §9). Each task adds a `CHANGELOG.md` line. No public module is added (everything is internal), so
`[tool.eng-gate] public_modules` gains only the internal-module entries in the 0008/0012 pattern. Tasks that share
a source file are serialized by `depends_on`: `_allowlist.toml` (T1), `_state.py` (T4 for the reader, T5 for
tables and candidates only), `test_dxf_allowlist.py` (T1, T2), `test_session.py` and `test_guard.py` (T3).
No task of this plan edits plan 0002: the supersede comments on T3 and T4 name the replaced halves, and the
un-replaced halves (`etabs-model/build`, other `cli_tools` routing) stay where they are.

Reuse (spec §2): everything in plan 0002; the `dxf-mcp` documentation and the generated `docs/tools.md` at the
pinned commit as the only source of reply shapes, never copied code.

## 2. Tasks

**T1 Separation** (spec §4.2, §4.4, §4.8). `[servers.<name>]` with `adapter = "dxf-mcp"`, the build pin
`{ server_commit, uv_lock_sha256, version }` **[changed: B-691]**, the `single`-topology refusal of a second role, the `plans`
refusal, the timeout requirements (including the conditional convert fingerprint); `build_ports` selects the
adapter by the section's `adapter` value and by `.dxf`/`.dwg` extension; the `dxf-mcp` allowlist header with the
pinned tool-list fingerprint; the error pass-through table of §4.8 (with the interim mapping for `drawing_open`
and the minor-less `units_confirmed` row, which a later `eng-contract` minor completes). Before starting, the
writer lists the enabled toolsets' catalog with `dxf-mcp --list-tools` at the pinned commit and checks every
allowlisted entry against it.

**T2 Fake** (spec §4.9). Test code only: `tests/fakes/dxf_mcp/` serves the allowlisted surface with the
documented envelope shape and the behaviors the adapter relies on (per-`drawing_id` sessions, `UNITS_CONFIRMED`
on unconfirmed writes, `CONFLICT` on source-path save and changed `op_id` inputs, `NOT_SUPPORTED_BY_VERSION`
for DWG without a converter, paging, the five control faults). No `dxf-mcp` import anywhere in it. The contract
test keeps its tool list equal to the documented schemas, and the packaging test keeps it out of the built
package.

**T3 Session** (spec §4.3, §4.4, AC20). Server-info journaling with no host lifecycle; open by absolute path with
engineer-confirmed units and `drawing_id` reuse; DWG conversion with a detected converter and refusal without
one (DW-1); crash restart by reopen with hash check and epoch rules; `open_original`, `working_copy`, `restore`,
`dxf_save_drawing_as` with `CONFLICT` and the revision journal; `.dxf`/`.dwg` routing to the new adapter while
the CLI adapter keeps `etabs-model/build`.

**T4 State** (spec §4.5). The read-only reader first: drawing info, entities with `_*_mm`/`_deg`, texts with
decode, status with the server's `drawing_id`/revision/hash; the fingerprint and its property test;
`UNEXPECTED_REPLY` for unmappable rows, omission with `info` for uninterpreted entities.

**T5 Candidates** (spec §4.5). Tables with decode, the four geometry-candidate tools raw, differences, and the
check_model code mapping with `tolerance_mm` and `only_new`.

**T6 Edits** (spec §4.6). The edit mapping with `dry_run` first and `op_id` pass-through; batches over the limit
refused whole, never split; read-back at the next `check_model`; reconciliation through
`dxf_reconcile_operation` with the report stored as evidence; conversions in flight keep the `unknown` rule.

**T7 End to end** (spec AC16, AC17, AC19, §12). Conversion (import with verify modes, export with verification,
PDF and image exports hashed); the cycle test block through the real engine and fake processes, the crash matrix
at each write step, the recorded-reply contract tests (run on every applicable committed recording under
`acceptance/recordings` and on the synthetic recording produced by record mode; the real server is verified only
once the owner commits a recording, the B-573 pattern), the record script gaining a `dxf-mcp` scenario, the
doctor rows, and the spec §12 list in `docs/local-testing.md`.

**T8 Live check and retirement (owner-gated).** Starts only after the owner has run the §12 list and committed
the recordings. Then: the reply spellings are pinned in the mapping on the recorded evidence, the gap tests they
replace are updated because the accepted behavior changes (a spec change, never a test changed to pass), and the
CLI allowlist loses its `dxf-prep` entries (AC21). The `etabs-model/build` entry stays for the later
DXF-to-ETABS workflow. If the live check shows that a gap cannot close, this task records that instead and the
gap stays.

## 3. Dependencies

- Runtime: none new (`mcp`, `eng-contract`, `pydantic` as in plan 0002). Development: none new (spec Q4: the
  committed fake replaces a `dxf-mcp` dependency; no package ADR is filed).
- Work items: plan 0002 T1 (config), T6b (build check), T7 (guard) and T19a (T19b for routing) merged before T1
  of this plan, because T1 adapts `build_ports` and T3 writes the engine stop next to the CLI one. Engine plan
  0001 tasks as for plan 0002 T19a where the real engine runs (T3, T7). The `eng-contract` minors for
  `drawing_open` and `units_confirmed` (spec Q5) are an external track: until they land, the interim mapping of
  §4.8 holds.
- First live run: T1 to T7 run converter-free (fake only) and are off no live path; T8 is the owner's session.
- Owner decisions that do not block T1 to T7: Q1 to Q7 of the spec (the recommendations are implemented).

## 4. Verification

- Local gate per task (`uv run --package eng-dev-gate eng-gate check --package eng-harness --only
  imports,lint,format,forbidden,ratchet` after `uv sync --all-packages`); the pull request links its CI run.
- Fake-host workflow tests run the dxf fake as a real process through the harness launcher (POSIX in Linux CI;
  the fake runs on both systems).
- Needs local test (spec §12, listed in `docs/local-testing.md`): everything that drives `dxf-mcp` with real
  drawings and converters, in particular DWG conversion (L7), reply spellings (L4), reconciliation (L6),
  exports (L8) and the fake-backend route (L12). No claim of a live result is made by any task before T8.
- Review: correctness, Python, type-design, silent-failure and test lenses on every task; R1 review against the
  spec's units, read-back and reconciliation rules on T4, T5 and T6; the security lens on T1 (allowlist as the
  barrier) and T3 (close only what was opened). Second-family review and owner approvals are `awaiting owner`
  (ADR-0028 §4).

## 5. Rollback

Each task is one squash-merged pull request into `build/v1`; reverting it removes it and its dependants. T1
changes the `build_ports` adapter selection: its revert restores the CLI-only drawing routing, and the plan 0002
suite (with the tests T1 adapts) is its regression test. T3's revert restores `dxf-prep` routing for drawings;
T8's revert restores the retired CLI entries. Nothing here writes to a host program in CI. A wrong reply field
is fixed forward in the mapping data; a server pin the allowlist was not tested with is refused by the build
check rather than run.
