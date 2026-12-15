---
id: spec-0020-idea-statica-mcp-adapter
issue: "B-684"
status: draft        # draft | approved (approved only by merging this file's own pull request)
size: large
risk: [r1]
---

# Spec 0020: eng-harness, the `idea-statica-mcp` adapter (Connection checks)

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-01

This spec adds the adapter for `idea-statica-mcp`, the owner's standalone MCP server for IDEA
StatiCa Connection, to the framework of [spec 0002](0002-servers-and-adapters.md) ("0002 §n").
It follows the owner's live-session decision of 2026-12-01 (recorded by
[ADR-0037](../../../../design/docs/adr/0037-owner-mcp-servers.md)): the harness reaches every
host program through the owner's standalone MCP servers, built to be compatible with Eng-Agent,
instead of the Sasaah servers of ADR-0024. The trigger was the first live ETABS recording, where
the Sasaah server marks a server-launched instance `launched: false` as soon as a call carries a
`target`. This adapter therefore carries no `target`: every host operation addresses an open
project and connection GUIDs, and open and close go through the server's own session tools.

Tool facts come from a read-only reading of the server checkout at commit
`5c154b5ae0a8c4c2052a2f7662b98c3c0a6c2ce1` (branch `main`, `uv.lock` SHA-256
`ea32fd9a434b67fa3870c6c32437b620de4ed8f9b13bae662662082a176132f9`; the tree is dirty
with four modified files, so the pin is a candidate until the owner names a clean commit in
§12 L1): `README.md`, `SUPPORT.md`, `docs/migration.md`, `docs/tools.md` (generated from the
registry; 51 tools in 9 toolsets), `src/idea_statica_mcp/` (CLI, config, tool registry, host
backends, write-safety pipeline), and the server's own `--list-tools` output run without the
host program installed. In this document `S/` is that checkout (paths never copied). The
contract API is [eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md)
("contract §n"). Nothing here was run against IDEA StatiCa; the server itself reports zero
live-verified tools on every version (`SUPPORT.md`, `acceptance/GATES.toml`), so everything
that drives the program is "needs local test" (§12).

Details the architecture leaves open are marked **[added]** and listed in §11.

## 1. Problem

The first IDEA use is a connection check: take the member-end forces ETABS computed
([04](../../../../design/docs/architecture/04-tool-contract.md) §6 `forces.member_end/1`),
put them into an IDEA connection by reference, let IDEA run its own code checks, and bring
IDEA's verdicts back as `source: host` verdicts that are never merged with code-pack verdicts.
Spec 0014 documents why the Sasaah route cannot do this: project-model edits never reach a real
calculation, the stub invents utilizations, and reads describe Sasaah defaults.

The owner's server answers each of those points by construction:

1. **Loads reach the calculation.** `idea_set_load_effects` stores declared IDEA member-local
   internal forces and calls the documented 21.1 `UpdateLoadingFromJson` operation; the bridge
   maps any return other than `OK` to `HOST_ERROR` (`docs/migration.md` M4). `idea_apply_joint_loads`
   reads linked `sasaah.joint/1` bundles with source-fingerprint checks.
2. **No stub exists.** The server never returns synthetic check numbers; without a connected
   host, host operations return `HOST_NOT_CONNECTED` (`README.md`).
3. **Reads describe the host model.** Reads (`idea_get_connection`, `idea_list_load_effects`,
   materials, members, operations) parse host JSON into canonical boundary units (kN, kN·m, mm).
4. **No escape hatches.** There is no script, eval, or arbitrary-forwarding tool; geometry is
   authored only through templates or IOM import, which is what the public IDEA API supports.
5. **Ownership is explicit.** Vendor processes are server-started and server-owned: the legacy21
   PowerShell bridge runs in a `KILL_ON_JOB_CLOSE` job object, and the REST service is stopped
   only when the server started it (`started_by_us`).

The adapter must therefore serve the implemented tools per connected version, refuse the
version-unsupported ones with `NOT_SUPPORTED_BY_VERSION`, keep the harness-side working-copy,
lineage, read-back, and reconciliation discipline of spec 0014, and mark the rest
`NotImplementedGap`, never improvise.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0002 framework (allowlist data, build check, error mapping, ledger, reconciliation, `ToolPort`, `HostPort`) | Product-neutral; `single` role topology is allowed (0002 §4.2 rule 2); record mode (§4.8) and doctor (§4.9) apply at the MCP boundary unchanged | Reused unchanged except the **[added]** items A1 (§11) |
| Spec 0014 and plan 0014 (Sasaah IDEA adapter) | Session discipline (working copy, `derived_from`, `out_path` new and distinct, no path outside the run folder), verdict rules (host-only, no upgrade, zero-with-true to the engineer), crash matrix, record/doctor shape | Followed for structure and session rules; the Sasaah tool table, stub guard, and load-map distrust do not transfer (see below) |
| `docs/migration.md` (58 legacy tools mapped) | The complete legacy-to-new mapping with per-version support and reasons; the fixed §5.1 force conversion rule with reference tests | The served set is derived from it; the §5.1 rule is adopted as server-documented (Q6) |
| `docs/tools.md` (generated catalog) | Per-tool toolset, timeout class, output kind, annotations, and 21/24/26 support | The allowlist source of truth beside the coverage TOMLs; the fingerprint covers it |
| Server coverage specs (`specs/coverage/*.toml`) | Machine-readable per-version implemented/unsupported status plus `gaps.toml` reasons | Pinned with the build; the build check enforces the served set from them |
| 0014 `NotImplementedGap` mechanism and `tests/fakes/` pattern | Gaps raise without sending; the fake is a real stdio MCP process from documented replies | Reused; the new fake models the new server's replies (T2) |
| FakeHost (`host/fake.py`) | In-memory HostPort for the server's own tests; injectable only in-process, with no CLI flag for stdio | Not reused over MCP; documents the reply shapes the harness fake copies (Q1) |
| 08 §§1-2 typed-tool target | Met in substance: typed tools, `check_model`, host verdicts with `source: host`, no server-side compliance judgments | No workaround needed |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Synthetic IDEA fake" is the test-only MCP
server of §4.12, a real process over stdio; "fake-host workflow test" runs the real engine with
the real `ToolPort` and `HostPort` against it.

### 3.1 Server section, allowlist, build check

- AC1. Given a `harness.toml` with `[servers.idea]` (`adapter = "idea-statica-mcp"`, one `main`
  role with harness classes `["session", "call", "long"]` and `call_timeout_s`, `route`, `service_url`,
  `host_instance`, required `client_grace_s`, the server's `--timeout-*` flags in `args`), when loaded, then it is
  accepted; a second role, `--read-only`, a `service_url` whose host is not loopback, a missing
  `route`, a missing `server_commit`, a missing `uv_lock_sha256`, a missing `version`, or any `ENG_*`,
  `IDEA_*` key in `env` gives a load error naming the field **[changed: B-691]**. Tests:
  `tests/unit/servers/test_config.py::test_idea_statica_server_section`,
  `::test_idea_statica_forbidden_options`, `::test_idea_statica_service_url_loopback_only`,
  `::test_idea_statica_env_keys_refused`,
  `tests/unit/servers/test_launch_args.py::test_idea_statica_argv` (entry point, toolsets,
  host mode, timeouts, workspace, `--include-unverified`; no `--audit-log`),
  `tests/workflow/servers/test_session.py::test_idea_statica_launcher_receives_argv`.
- AC2. Given the allowlist data, when loaded, then exactly the served tools of §4.4 for the
  connected version are served, each with the fields of 0002 AC16 plus `routes`; unsupported,
  view, and unknown tools are refused without sending (unsupported with
  `NOT_SUPPORTED_BY_VERSION`, the rest with `INVALID_ARGUMENT` and `field: tool`); any name
  containing `script`, `invoke`, or `eval` is refused at load. Tests:
  `tests/unit/adapters/test_allowlist.py::test_idea_statica_entries_match_classification`,
  `::test_idea_statica_unsupported_refused`, `::test_idea_statica_view_not_served`,
  `tests/contract/test_idea_statica_allowlist.py::test_against_coverage` (the classes
  partition the 51 registered names per version).
- AC3. Given a started server, when the build check of 0002 §4.3.4 runs with the IDEA items of
  §4.3, then it passes only if `server_commit`, `uv_lock_sha256`, `version`, the tool-list **[changed: B-691]**
  fingerprint over the served set for the connected version, `idea_get_server_info.backend`,
  and the coverage `verified` flags hold as recorded; a listed unsupported tool or a fingerprint
  mismatch stops the run before any write. Tests:
  `tests/contract/test_idea_statica_allowlist.py::test_fingerprint_from_coverage`,
  `tests/unit/servers/test_buildcheck.py::test_idea_statica_pins`,
  `tests/workflow/servers/test_session.py::test_idea_statica_unsupported_listed_stops_run`.

### 3.2 Session, files, routes

- AC4. Given an `.ideaCon` model, when `working_copy` runs, then the file is copied into the
  run folder (hash before and after equal), the model identity is `derived_from` the original
  (ADR-0032), and every path passed to the server is inside the run folder; `out_path` is
  always a new file distinct from `path`; `confirm: true` is set only under an approval; no
  tool overwrites its input except `idea_save_project` with backup (§4.10). Tests:
  `tests/workflow/adapters/test_idea_statica_session_ops.py::test_working_copy_hash`,
  `::test_out_path_new_and_distinct`, `::test_no_path_outside_run_folder`,
  `tests/unit/adapters/test_idea_statica_args.py::test_confirm_only_under_approval`.
- AC5. Given route `legacy21`, when `idea_open_project` returns anything other than a live
  open session, or the selected IDEA version is absent, then `HOST_NOT_CONNECTED` is raised
  before any calculation and the project is closed; given route `rest`, when the auto-started
  service never becomes ready, or a configured `service_url` is unreachable, then the same
  code. Tests:
  `tests/workflow/adapters/test_idea_statica_session_ops.py::test_legacy21_route_requires_host`,
  `::test_rest_route_requires_ready_service`.
- AC6. Given a second `idea_open_project` while one project is open in the same server
  process, when it runs, then `CONFLICT` is raised and nothing is sent; closing a dirty
  project without `confirm: true` raises `CONFIRMATION_REQUIRED`. Tests:
  `tests/workflow/adapters/test_idea_statica_session_ops.py::test_single_open_conflict`,
  `::test_close_dirty_requires_confirm`.

### 3.3 Loads by reference

- AC7. Given a load plan with `$ref`s to `forces.member_end/1` rows, when the plan is built
  for `idea_set_load_effects`, then member references resolve to host member ids, forces are sent unchanged in the server's boundary units kN and kN·m (the server converts them to N and N·m
  with the exact factors of §4.6) **[changed: B-780]**, and anything else (literal forces,
  stale or wrong-kind refs, unmapped members) is refused before sending. Tests:
  `tests/unit/adapters/test_idea_statica_loads.py::test_refs_resolved_converted`,
  `::test_literal_force_refused`, `::test_stale_ref_refused`, `::test_unmapped_member_refused`
  plus property test `test_structure_preserved`.
- AC8. Given a successful `idea_set_load_effects`, when the read-back runs, then
  `idea_list_load_effects` returns the effects in canonical units within the basis tolerance
  (`checks.readback_relative_tolerance_ratio`); a mismatch raises the read-back issue and the
  write is reconciled, not silently kept. Tests:
  `tests/workflow/adapters/test_idea_statica_loads.py::test_set_load_effects_writes_new_file`,
  `::test_readback_mismatch_detected`.
- AC9. Given a joint bundle, when `idea_apply_joint_loads` runs without a stored sidecar, then
  the server's `NOT_FOUND` names the missing link **[changed: B-783]**; a single-joint update
  against a typical connection is refused; a bundle whose SHA-256 differs from the fingerprint
  the stored link records (read with `idea_get_joint_link`) is refused by the harness with
  `CONFLICT` before sending, because the server records a fresh fingerprint on apply and reports
  a stale one only in `idea_check_model` **[changed: B-783]**. Tests:
  `tests/workflow/adapters/test_idea_statica_loads.py::test_joint_link_required`,
  `::test_single_joint_typical_refused`, `::test_bundle_fingerprint_mismatch`.

### 3.4 Calculation, verdicts, model status

- AC10. Given `idea_get_check_results` on a stale revision, when it runs, then
  `PRECONDITION_FAILED (analysis_current)` is raised before any verdict is read; given fresh
  results, the verdicts are host-only `verdicts.set/1` with `source: host`, `ratio` from the
  host value, limit 1.0, and no status upgrade. Tests:
  `tests/workflow/adapters/test_idea_statica_calculate.py::test_stale_results_precondition`,
  `tests/unit/adapters/test_idea_statica_verdicts.py::test_no_status_upgrade`,
  `tests/golden/test_idea_statica_verdicts.py::test_mapping_cases`.
- AC11. Given `idea_run_calculation` (only `connection_ids` and `wait`; the server returns no
  `op_id` and runs the calculation as a non-mutating host call), when it is queued with
  `wait: false`, then the harness decides completion by reading `analysis_current` from
  `idea_get_model_status`; when it times out, the server's `TIMEOUT_NO_EFFECT`
  (`host_method: calculate`) is kept, the calculation outcome is `unknown` until a status read
  decides it, and the harness never re-runs it automatically **[changed: B-783]**.
  Tests: `tests/workflow/adapters/test_idea_statica_reconcile.py::test_calculate_unknown_no_rerun`.
- AC12. Given `idea_get_model_status`, when read, then `model_id` is stable across calls,
  `model_revision` bumps once per applied write, `dirty` clears only on `idea_check_model`,
  and `analysis_current` clears on every write. Tests:
  `tests/workflow/adapters/test_idea_statica_session_ops.py::test_status_revision_lifecycle`.

### 3.5 Units

- AC13. Given the unit header, when loaded, then it declares boundary units kN, kN·m, mm, MPa,
  deg with the exact factors of §4.6; every read maps its unit-suffixed fields to eng-contract
  kinds; no harness conversion invents a factor. Tests:
  `tests/unit/adapters/test_idea_statica_units.py::test_declared_units_and_status`,
  `::test_read_back_loads_canonical`.

### 3.6 Errors, timeouts, licensing

- AC14. Given each server error of §4.8, when mapped, then the contract code and fields of the
  table hold, including `op_id` on `TIMEOUT_UNKNOWN_OUTCOME` and `host_code`/`host_method` on
  `HOST_ERROR`. Tests: `tests/unit/adapters/test_idea_statica_errors.py::test_mapping_table`.
- AC15. Given a read tool that times out, when it ends, then `TIMEOUT_NO_EFFECT`; given
  `idea_set_load_effects` or `idea_apply_joint_loads` timing out, then `TIMEOUT_UNKNOWN_OUTCOME`
  with the `op_id` and the host is treated as wedged for that model until reconcile decides;
  a calculation timeout follows AC11 **[changed: B-783]**. Tests:
  `tests/unit/adapters/test_idea_statica_timeouts.py::test_timeout_mapping`,
  `tests/workflow/adapters/test_idea_statica_reconcile.py::test_set_load_effects_outcomes`.
- AC16. Given a license refusal, when any host call runs, then `HOST_NOT_CONNECTED` names the
  seat hint and the call is retryable only after the owner frees a seat; a hung call stays
  bounded by the backstop and resolves `TIMEOUT_UNKNOWN_OUTCOME`. Tests:
  `tests/workflow/adapters/test_idea_statica_license.py::test_refusal_maps`,
  `::test_hang_bounded`.

### 3.7 End to end, recordings, doctor

- AC17. Given both routes, when the full cycle (open, loads, calculate, verdicts, save-as,
  close) runs with a crash injected at each write step, then resume restores the journaled
  binding, reconciles without duplicate writes, and finishes or reports `unknown` per §4.8.
  Tests: `tests/workflow/test_idea_statica_cycle.py::test_legacy21_cycle_steps`,
  `::test_rest_cycle_steps`, `tests/replay/test_idea_statica_resume.py::test_crash_matrix`.
- AC18. Given committed recordings, when the contract tests run on them, then the adapter
  passes on every recording and the synthetic fake matches the recorded shapes and codes;
  the fake's schemas equal the documented reply shapes and the fake is not packaged. Tests:
  `tests/contract/test_idea_statica_recordings.py::test_adapter_on_recordings`,
  `::test_synthetic_matches_recordings`,
  `tests/unit/test_package_contents.py::test_idea_statica_fake_not_shipped`.
- AC19. Given the doctor, when it runs, then it prints the pinned commit and lock hash, the
  `idea_get_server_info` facts (backend, selected version, verified flags, discovered
  versions), the route prerequisites, and the single-role timeout bounds; any failure exits 1.
  Tests: `tests/unit/test_doctor.py::test_idea_statica_section`.
- AC20. Given the old `sasaah-idea-mcp` adapter modules, when the live check of §12 passes,
  then they are removed and every reference resolves to this adapter; before that they stay
  untouched. Test: `tests/contract/test_idea_statica_allowlist.py::test_old_adapter_retired`
  (fails until the retirement task lands).

## 4. Design

### 4.1 Layout

The adapter lives in the new package `packages/eng-harness/src/eng_harness/adapters/idea_statica_mcp/`, beside the
spec 0014 modules in `adapters/idea/`, which stay untouched until the retirement of AC20 **[changed: B-780]**: `_allowlist.toml`, `_tools.py`, `_errors.py`, `_replies.py`,
`_session_ops.py`, `_toolport.py`, `_reconcile.py`, `_calculate.py`, `_checks.py`, `_loads.py`,
`_gaps.py`, `_verdicts.py`, `_load_map.toml`, plus `_server_info.py` **[added]** (server-info
and coverage-fingerprint parsing) and `_ledger.py` (durable write targets, kept from T9a).
`kinds/idea.py` is reused unchanged.

### 4.2 Server section

`[servers.idea]`:

- `adapter = "idea-statica-mcp"`. One role: `roles.main` with classes
  `["session", "call", "long"]`. The server holds a single open project per process, so a
  second role is refused (0002 §4.2 rule 2, `single` topology).
- `route` is required: `legacy21` (IDEA 21.1, hidden-calculator bridge) or `rest` (24.x/26.x,
  Connection REST service). `auto` is refused: the run must name the backend it tested.
- `service_url`: required for `rest` without an installed service, loopback-only; refused for
  `legacy21`. `host_instance`: optional install directory or version, absolute path when a
  directory.
- Required timeouts with no defaults (0002 §4.2 rule 1): the harness timeouts `client_grace_s` and
  the `main` role's `call_timeout_s`, and the server timeouts passed as `--timeout-fast`, `--timeout-normal`,
  `--timeout-long` in `args`. Server defaults are named, never used: 10, 60, 7200 **[changed: B-691]**.
- `build = { server_commit, uv_lock_sha256, version }` (§4.3) **[changed: B-691]**.
- `host_key = "idea"`. `[host_programs.idea]` names the IDEA product for the host lock; the
  harness never launches IDEA executables directly — the server discovers and starts them.
- Forbidden: `--read-only` (no such flag; saves are governed by `confirm`), `--include-unverified`
  as an operator flag (the launcher always passes it, §4.3; operators cannot toggle it),
  `--view-*` flags, any other argument, and any `ENG_*` or `IDEA_*` key in `env`: the launcher
  builds the argv and the run folder workspace; option passing by environment is refused.
- `audit_log` stays `false`: the server keeps its own JSONL audit trail in its workspace; the
  harness ledger (§4.10) is the run record. **[added]**

The launcher runs one server process per run: `uv run --project <idea_statica_path>
idea-statica-mcp --toolsets <sets> --host-mode <route> [--host-instance <dir>]
[--service-url <url>] --timeout-fast <s> --timeout-normal <s> --timeout-long <s>
--workspace <run> --log-level warning --include-unverified`, or the installed
`idea-statica-mcp` entry point with the same argv (Q3). `<idea_statica_path>` is the pinned
checkout. No `--audit-log` is built.

### 4.3 Build check

The 0002 §4.3.4 items with the IDEA rows:

1. `server_commit` equals the allowlist pin, `uv_lock_sha256` equals the hash of the
   server's `uv.lock` at that commit, and `version` equals the recorded `idea_get_server_info` version
   (candidate pin in §1; re-pinned at a clean commit in §12 L1) **[changed: B-691]**.
2. `idea_get_server_info` recorded: server version, backend, selected version, verified flags,
   discovered versions, capability flags.
3. Tool-list fingerprint over the served set for the connected version, computed from the
   pinned coverage specs (descriptions stripped as in 0002); every served tool listed; a listed
   unsupported or unknown tool fails the check.
4. `verified` flags recorded per tool: `false` everywhere today, so the check records — but
   does not require — verification; no live result is ever claimed from an unverified tool.
5. `ServerCheck.build` is `"<commit[:12]>+<lock[:12]>"`. Failure gives `ServerCheck(ok=False)`
   and the engine reports `SERVER_CHECK_FAILED` before any write.

The launcher always passes `--include-unverified`: with zero verified tools, omitting it would
list only `core` on a connected host (server listing rule) and the run could do nothing. The
flag is therefore a launcher constant, not an operator choice; the build check, not the flag,
is the barrier. **[added]**

### 4.4 Tool allowlist

Serve rule **[added]**: every tool the pinned coverage spec marks `implemented` for the
connected version is served, except the `view` toolset, which is not served (no workflow
consumer; Q4). Tools marked `unsupported` for the connected version are refused with
`NOT_SUPPORTED_BY_VERSION` naming the `gaps.toml` reason; unknown names are refused with
`INVALID_ARGUMENT` (`field: tool`). Nothing containing `script`, `invoke`, or `eval` exists
in the registry.

Served sets at the pinned commit:

- 21.x (`legacy21`, 28 tools): `core` 4 (`idea_check_model`, `idea_get_model_status`,
  `idea_get_server_info`, `idea_reconcile_operation`); `file` 7 (`idea_open_project`,
  `idea_close_project`, `idea_create_project`, `idea_export_iom`, `idea_import_iom`,
  `idea_save_project`, `idea_save_project_as`); `read` 10 (all but `idea_list_templates`);
  `edit` 2 (`idea_set_load_effects`, `idea_delete_load_effects`); `link` 2
  (`idea_apply_joint_loads`, `idea_set_joint_link`); `analysis` 1 (`idea_run_calculation`);
  `results` 2 (`idea_get_check_results`, `idea_get_stress_strain_results`).
- 24.x/26.x (`rest`, 44 tools): all of the above plus `define` 5, the remaining `edit` 7,
  `idea_create_connection_from_joint` stays refused everywhere, `idea_list_templates`,
  `idea_export_connection_template`, `idea_export_report`, `idea_get_connection_stiffness`;
  `idea_apply_pass_fail_split` and `idea_apply_library_link_repair` stay refused everywhere
  (server-side workflow gaps, not single operations). The `view` 4 are unsupported on REST by
  the server and not served on 21.x by this adapter.

Server classes map to harness classes once: server `fast` (status/list/info/close checks) and `normal`
(all other reads and writes) → harness `call`; server `long` (`idea_run_calculation`, 7200 named
seconds) → harness `long` **[changed: B-691]**.
`confirm` is required for every `destructive: true` tool and for `idea_save_project` over the
original and `idea_close_project` while dirty; `dry_run` previews with zero host effect;
`op_id` (1 to 128 characters) is generated per write for idempotency; batch limit 500.

### 4.5 Replies, kinds, verdicts

`_replies.py` parses the server envelopes: path reduction to base names, `TEXT_LIMIT` cut,
`parse_status/project/loading/check_raw` into `harness.idea_*/1`. There is no stub to guard:
the server has no offline fallback, so the 0014 stub markers are not carried over **[changed: B-780]** and AC10 asserts the
positive shape instead. `_verdicts.py` keeps the 0014 rules unchanged: host-only
`verdicts.set/1`, `source: host`, `ratio` from the host value with limit 1.0, statuses
`PASS`/`FAIL`/`ERROR`/`NOT_APPLICABLE` mapped without upgrade, governing check from the
highest ratio, kernel messages verbatim, empty results to `PRECONDITION_FAILED`, and the
zero-with-true case to the engineer. `kinds/idea.py` is reused unchanged.

### 4.6 Units

Boundary units are the server's declared boundary units: force kN, moment kN·m, length and
section dimensions mm, stress MPa, angle deg; internal units N, N·m, m, Pa, rad with exact
factors 1000, 1000, 1000, 1000000, 180/π. The unit header declares these with the same unit
status convention as 0014 (`declared` for reads, `missing` nowhere: every served load path
carries units, closing IG-1). `idea_get_connection` plates/bolts/welds arrive in mm;
`idea_get_check_results` governing `value` is a percent with `ratio` beside it (percent is
presentation; the verdict uses `ratio`).

### 4.7 Loads, map, builder

The §5.1 force conversion rule (member-local internal forces, numeric `absPosition`,
member-axis projection, ETABS row-major local-to-global convention) is implemented inside the
server and covered by its reference tests (`docs/migration.md` M4). The harness therefore
adopts the server rule instead of keeping its own unset map: `_load_map.toml` records
`status = "server-documented"` with the server commit, and the builder sends declared
member-end forces with member references the server resolves (Q6). The harness keeps its own
guards: refs must resolve to `forces.member_end/1` rows, literals/stale/kind mismatches are
refused, only force fields change, and the read-back through `idea_list_load_effects` within
the basis tolerance closes every write. `idea_apply_joint_loads` carries the bundle
fingerprints and the typical-connection single-joint refusal.

### 4.8 Errors and timeouts

Every `idea-statica-mcp` error code passes through to the same contract code with the same retryable flag
(`HOST_BUSY`, `HOST_WEDGED`, `HOST_LOCKED`, `UNIT_MISMATCH` included), except the rows below **[changed: B-780]**.

| Server signal | Contract error code | Fields |
|---|---|---|
| No open project (`MODEL_OPEN`) | `PRECONDITION_FAILED` | `precondition: model_open` |
| Unknown connection GUID (incl. numeric ids) | `NOT_FOUND` (`HOST_ERROR` with `CHANNEL_FAULTED` stays a host fault below) | `field: identifier` |
| Service unreachable, REST start failed, license seat refused | `HOST_NOT_CONNECTED` | `retryable`, seat hint |
| License seat missing on REST (`PRECONDITION_FAILED` with `precondition: license_seat`) **[changed: B-780]** | `HOST_NOT_CONNECTED` | `retryable`, seat hint |
| Tool unsupported on the connected version | `NOT_SUPPORTED_BY_VERSION` | reason from `gaps.toml` |
| Hidden tool called | `NOT_FOUND` | hint to enable the toolset |
| Validation failure | `INVALID_ARGUMENT` / `OUT_OF_RANGE` / `LIMIT_EXCEEDED` | `field` |
| Stale results read | `PRECONDITION_FAILED` | `precondition: analysis_current` |
| Host operation failed (`IDEA_*`, kernel errors) | `HOST_ERROR` | `host_code`, `host_method`, `retryable: false` |
| Destructive without confirm, dirty close without confirm | `CONFIRMATION_REQUIRED` | `field: confirm` |
| Idempotent replay conflict | `CONFLICT` | `op_id` |
| Read timeout | `TIMEOUT_NO_EFFECT` | — |
| Write timeout | `TIMEOUT_UNKNOWN_OUTCOME` | `op_id` |
| Calculation timeout (non-mutating in the server) | `TIMEOUT_NO_EFFECT` | `host_method: calculate`; outcome `unknown` until a status read, never re-run (AC11) |
| No code matched (bug) | `INTERNAL` | `incident_id` |

Timeouts: reads and `idea_run_calculation` resolve timeouts to `TIMEOUT_NO_EFFECT` (the server
runs the calculation as a non-mutating call and takes no `op_id`); writes resolve to
`TIMEOUT_UNKNOWN_OUTCOME` with `op_id` and reconcile through `idea_reconcile_operation` (§4.10)
**[changed: B-783]**. After any host timeout the server answers `HOST_WEDGED` until the stuck
call returns; the harness treats the model as wedged until reconcile (writes) or a status read
(calculations) decides **[changed: B-783]**. `idea_calculate`-style always-unknown has no
equivalent: probes and status reads decide (§4.10) **[changed: B-783]**.

### 4.9 Licensing

The server reports license state in the host selection (`selection.license`); its REST backend reports a missing
seat as `PRECONDITION_FAILED` with `precondition: license_seat`, which the contract has no precondition for
**[changed: B-780]**. The adapter maps every seat refusal to `HOST_NOT_CONNECTED`
with a hint naming the seat, retryable only after the owner frees a seat; hangs stay bounded
by the backstop and resolve as timeouts above. No seat is ever acquired or held by the
harness beyond the open project.

### 4.10 Ports

`IdeaHostPort` methods: `preflight` (§4.3), `session_epoch` (bumped on timeout, crash,
restart, reconnect), `acquire`/`release` of lock `idea:<hash of service_url or working
copy>` (0002 §4.4.1), `locate`/`model_state` (bound-file vs open-project checks),
`working_copy` (hash-guarded copy, `derived_from`, host never launched by the harness),
`open`, `save` (journal bound file; `idea_save_project` only with backup and confirm),
`save_as` (staging and atomic replace; lineage to the new path), `restore` (hash-checked
rebind else `CONFLICT`), `read_units` (fixed §4.6 declaration), `model_files` (bound file),
`check_model` (server integrity set plus harness read-back issues), `started_instances`
(server child PID and backend, from the launcher and `server_info`), `close_started` (close
project, then stop the server process; owned vendor processes die with it — bridge job
object, owned REST service — while a configured `service_url` is left running),
`describe`/`call`/`preview`/`read_back`/`supports_reconcile`/`reconcile` per §§4.4/4.7/4.8.
Reconciliation is by reading: probable writes are confirmed through `idea_reconcile_operation`
probes plus the harness read-back; `applied`/`partial`/`not_applied` follow the server
verdicts, `unknown` never re-runs silently. Durable pre-send ledger targets use the run
`run_output/1` with `value.observed` and `value.sent` pre-images; resume restores the last
journaled binding before reconcile.

### 4.11 Permission modes

The server has no permission flag: every write is governed by `dry_run`/`confirm`/`op_id` in
the call. The harness therefore never passes a mode; approvals map to `confirm: true` on the
approved call only (§4.4, AC4).

### 4.12 Fake and recordings

The test-only fake is a real stdio MCP process under `tests/fakes/idea_statica/` built from
the documented reply shapes (`docs/tools.md`, coverage specs): open/status/save/close,
loading lists in canonical units, `check_results` with PASS/FAIL/ERROR and kernel messages,
stale-revision precondition, unsupported-tool errors, and the fault set (service unreachable,
timeout on write, timeout on calculate, license refused, license hang, unexpected shape,
zero connections). Record mode (0002 §4.8) proxies `tools/list` and `tools/call` with the
same reductions; contract tests run on all committed recordings; `fingerprint_source`
becomes `recording` on replays.

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `connection_id` | string (GUID) | — | non-empty, not numeric | no | run |
| `load_effect` | 6-DOF member-end forces | kN, kN·m | finite | yes (`forces.member_end/1`) | ETABS via plan |
| `check verdict` | `verdicts.set/1` item | ratio | 0..1 typical, limit 1.0 | no | host |
| `model_revision` | integer | — | ≥ 0, monotonic | no | server session |

## 6. Errors

The table of §4.8; all other failures are `INTERNAL` with `incident_id`. No error path sends
a second write.

## 7. Non-goals

- The `view` toolset (native screenshots): no workflow consumes images; record mode is the
  evidence path. Revisit only if a review workflow needs captures (Q4).
- Server-side geometry authoring beyond templates/IOM: the public API does not offer it.
- A harness-side stub or synthetic result under any name.
- Touching the old `sasaah-idea-mcp` adapter before the §12 live check passes (AC20).

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| Zero verified tools: every call runs unverified code paths | r1 | `--include-unverified` is a launcher constant, the build check records verified flags, and no live result is claimed until §12 passes |
| Dirty server pin (four modified files at the candidate commit) | r1 | Re-pin at a clean commit in §12 L1; the build check refuses anything else |
| 21.x supports no `define`/`edit` writes beyond loads | r1 | Refused with `NOT_SUPPORTED_BY_VERSION`; workflows needing them wait for the REST live check |
| REST endpoint shapes are owner-unverified assumptions (server V-05) | r1 | Served but gated behind the §12 REST checks; failures map to `HOST_ERROR`, never guessed |

## 9. Test strategy

| Criterion | Test layer | Test name (planned) |
|---|---|---|
| Server section, argv, pins | unit + workflow | AC1–AC3 tests |
| Session, files, routes | workflow | AC4–AC6 tests |
| Loads and joint links | unit + property + workflow | AC7–AC9 tests |
| Verdicts and status lifecycle | unit + golden + workflow | AC10–AC12 tests |
| Units | unit | AC13 tests |
| Errors, timeouts, licensing | unit + workflow | AC14–AC16 tests |
| Cycles, crash resume, recordings, doctor | workflow + replay + contract | AC17–AC19 tests |
| Old adapter retired | contract | AC20 test |

## 10. Version impact

Minor: new adapter behind the existing `[servers.idea]` section shape; the old modules are
removed only after the live check (AC20). No contract change.

## 11. Open questions, gaps, and additions

| Question | Owner | Answer (recommendation) |
|---|---|---|
| Q1. Fake over MCP as a dev dependency (needs a package ADR) vs `tests/fakes/` from documented replies? | Owner | Recommend `tests/fakes/`: the server exposes no fake-mode CLI and FakeHost injects only in-process; a fake from documented replies needs no ADR and follows plan 0014 T2. |
| Q2. `--include-unverified` in runs while zero tools are verified? | Owner | Recommend yes as a launcher constant: without it only `core` lists on a connected host; the build check (not the flag) is the barrier, and verified flags are recorded per tool. |
| Q3. `uv run --project <pin>` vs installed entry point? | Owner | Recommend `uv run --project` at the pinned checkout for development and the installed `idea-statica-mcp` entry point with identical argv for runs; §12 L1 confirms both. |
| Q4. Serve the `view` toolset? | Owner | Recommend no: no workflow consumes screenshots; revisit if a review workflow needs captures. |
| Q5. Serve REST-only writes before the REST live check? | Owner | Recommend they stay refused (`NOT_SUPPORTED_BY_VERSION` on 21.x) and gated behind §12 REST checks on 24/26. |
| Q6. Adopt the server §5.1 load rule without a harness-owned unset map? | Owner | Recommend yes: the rule is server-documented with reference tests; the harness keeps ref guards and read-back; the owner live check (§12 L4) still confirms numbers. |
| Q7. Retire the old adapter immediately? | Lead | Recommend retirement after the live check passes (AC20); before that it stays untouched. |
| Q8. Server `op_id` reconcile vs harness reconciliation by reading? | Owner | Recommend both: pass `op_id` through every write for idempotency, use `idea_reconcile_operation` as evidence, keep the harness read-back authoritative. |

Gaps closed from spec 0014: IG-1 (loads carry canonical units), IG-3 (edits reach the
calculation through documented operations), IG-4 in part (host-side creation from IOM works;
empty creation stays `NOT_SUPPORTED_BY_VERSION` on 21.x), IG-5 (REST reads describe the host
model), IG-6 (`check_model` and stress-strain results exist), IG-7 (server version and build
id recorded). Still open: IG-2 in part (sign rule is server-documented, owner live check
pending), IG-8 (`forcesPercentageOnSegments`: the server merges into proven loading JSON —
owner confirms in §12 L4), IG-9 (`position`/`beamSegmentId` mapping inside server loading —
owner confirms in §12 L4), C1/C2 (resolved: no unreachable-result path, no catalog conflict),
A1 (kept: `routes`, `audit_log = false`, single topology, unit header; `LOADS_UNCONFIRMED_MAP`
replaced by `status = "server-documented"` with the server commit).

**[added]** A1: launcher-constant `--include-unverified`; `audit_log = false` with the
server-owned audit trail; `started_instances`/`close_started` ownership semantics of §4.10;
per-version served sets from the pinned coverage specs; `_server_info.py`.

## 12. Needs local test

- L1. Re-pin at a clean server commit; run `--version`, `--list-tools` with and without
  `--include-unverified`, on each installed IDEA version; confirm both launch forms (Q3).
- L2. Open/save/save-as/close cycle on a copy; dirty-close confirm; backup contents; repeated
  open/close in one server process; double-open `CONFLICT`.
- L3. `get_model_status` lifecycle: revision bumps, dirty/analysis transitions, `check_model`
  clearing dirty, outside-change warning.
- L4. Load write and read-back against the IDEA UI and IOM: units, member mapping, sign rule
  (IG-2/IG-8/IG-9), zero-effect handling.
- L5. Joint-link round trip: sidecar write/read, bundle fingerprint mismatch, typical-connection
  single-joint refusal.
- L6. Calculation and verdicts vs the IDEA UI: governing check, zero/absent values,
  multi-connection, kernel-error text; stale precondition.
- L7. Timeout behavior and cleanup for `idea_set_load_effects` and `idea_run_calculation`;
  reconcile of an unknown outcome.
- L8. Unsupported-tool refusals per version with reasons; hidden-tool `NOT_FOUND`.
- L9. Licensing: no-seat error text and timing, hang bounded by the backstop.
- L10. REST route: auto-started service vs configured `service_url`; owned service stops,
  configured URL left running; IOM export/import round trip.
- L11. `export_report` and `get_connection_stiffness` on 24/26; `export_connection_template`
  and `list_templates` on 24/26.
- L12. IOM create/import path on 21.x (`CreateConProjFromIOM`); empty create refused.
