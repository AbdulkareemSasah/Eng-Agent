---
id: spec-0022-generic-mcp-adapter
issue: "B-718"
status: draft        # draft | approved (approving this file's own pull request)
size: large
risk: [r1]
---

# Spec 0022: eng-harness, one generic MCP adapter with reviewed server profiles

Package: `eng-harness` (import package `eng_harness`) · Author: agent identity (bootstrap mode,
[ADR-0028](../../../../design/docs/adr/0028-build-v1-in-this-repository.md) §4) · Date: 2026-12-02

This spec implements [ADR-0038](../../../../design/docs/adr/0038-generic-mcp-adapter.md) decision 2 to 5, 7, 9
and 11: one generic adapter (`adapter = "generic-mcp"`) serves every non-CSI MCP server, owner or third-party,
through a reviewed server profile. The CSI adapters stay as they are. The `dxf-mcp` profile is the first one,
to prove the framework. Tool facts come from a read-only reading of the `dxf-mcp` checkout
(the sibling checkout `../dxf-mcp`, read-only): `README.md`, `docs/tools.md` (generated from
the tool registry, 55 tools in seven toolsets) **[changed: B-870]**, `src/dxf_mcp/` (`config.py`, `registry.py`, `responses.py`,
`server.py`, `executor.py`, `tools/read.py`, `tools/file.py`, `tools/convert.py`, `tools/define.py`,
`tools/edit_add.py`, `tools/edit_modify.py`, `tools/export_image.py`, `tools/plans.py`, `tools/core.py`,
`safety/identity.py`, `safety/session.py`, `safety/ledger.py`, `safety/paths.py`, `safety/write_safety.py`).
Timeout classes and annotations below are quoted from `docs/tools.md` at the read commit
`2811d7651824d21063d6fc208aa4433722a80826` (branch `feat/dxf-mcp-v1`, version `0.1.0`, `uv.lock`
SHA-256 `d17f8e7810ffeee90cde2493dabed728b41cec2d076029f33cd1f038db6b0d0b`) **[changed: B-870]**. The contract API is
[eng-contract spec 0001](../../../eng-contract/docs/specs/0001-eng-contract-0.1.md)
("contract §n"); the engine ports are in [spec 0001](0001-engine.md) ("engine §n"). Everything here that needs
the real server is "needs local test" (§12). Details the architecture leaves open are marked **[added]** and
listed in §11. The house style follows spec 0016, which added ETABS on `etabs-mcp`.

This spec supersedes spec 0021 as the implementation path for `dxf-mcp`: no dedicated `dxf-mcp` adapter module
is built. What spec 0021 decides and survives is carried over and marked **[from 0021]**: the drawing identity,
the allowed-dirs path gate, and DWG through `dxf_import_dwg` to a DXF working copy.

## 1. Problem

Each remaining owner server (`dxf-mcp`, `idea-statica-mcp`, `revit-mcp`, specs 0021, 0020, 0019) would otherwise
repeat the same declaration facts as code, once per server: tool names, effects, timeouts, approvals,
fingerprints. A third-party MCP server could never be added without a harness change at all. Both contradict
the owner's decision in the live session of 2026-12-01/02 (ADR-0038): one generic adapter serves every
non-CSI server through a reviewed server profile, and adding a server means writing a profile, recording
against the real server, reviewing the recording, and pinning the fingerprint — no harness code. The first
profile must be `dxf-mcp`, first in the owner's order of work (CSI, then DXF, then IDEA StatiCa, then Revit),
so the framework is proven against a real server before the other two specs are amended.

## 2. Reuse research

| Candidate | Finding | Decision |
|---|---|---|
| 0002 framework (config, build check, allowlist, ledger, reconciliation, journal, record mode, doctor) | Product- and server-neutral except the host-instance lock, the launch/attach lifecycle and reconciliation by reading | Reused unchanged; this spec adds the profile file and the generic ToolPort, and removes the per-server argument models |
| CSI adapter pattern (`adapters/etabs_mcp/_allowlist.toml`, `_errors.py`, `_toolport.py`) | The allowlist shape (header with pinned fingerprint, entries with kind, timeout class, effect, action, confirm, readback, products), the escape-hatch deny list, the `KeyError`-to-`INVALID_ARGUMENT` refusal | The profile file reuses the shape, minus the CSI-only `args_model` mapping; the generic ToolPort reuses the refusal |
| `dxf-mcp` catalog (`docs/tools.md`, generated) | 55 tools in seven toolsets (`core` 4, `read` 21, `file` 3, `convert` 4, `define` 5, `edit` 12, `plans` 6) at commit `2811d7651824d21063d6fc208aa4433722a80826` **[changed: B-870]**; every quantity unit-suffixed; every tool annotated `readOnly`/`destructive`/`idempotent`; server timeout classes `fast`/`normal`/`long` (config defaults 10 s, 60 s, 600 s; conversion 120 s) | The profile is chosen tool by tool (§4.7); `plans` is never enabled |
| `dxf-mcp` safety layer (`safety/identity.py`, `session.py`, `ledger.py`, `paths.py`, `write_safety.py`, `server.py`, `executor.py`) | `drawing_id` sessions (cap 8, `LIMIT_EXCEEDED`), file fingerprints, write-ahead op ledger with `op_id` idempotency, `applied`/`not_applied`/`unknown` reconciliation, allowed-dirs path gate, `op_id` extracted from params when present | The harness consumes the drawing identity, passes its `op_id` through, and stores the server's reconcile report as evidence (§4.5); **[from 0021]** |
| S-12 inventory and the 0002 gaps | H-G8 names the unrouted drawing entries; the DXF start lives in 0002 AC31/AC32 | §11 says which half this work replaces after the live recording (drawing reads and routing), same split as spec 0021 §11 |

## 3. Acceptance criteria

Test paths are relative to `packages/eng-harness/`. "Synthetic generic fake" is the test-only MCP server of
§4.8, run as a real process over stdio and driven by a test profile. "Fake-host workflow test" is a test
block run by the real engine with the real generic `ToolPort` against the synthetic fake.

### 3.1 Profile file and loading

- AC1. Given a profile file `src/eng_harness/adapters/generic_mcp/profiles/<name>.toml` with the schema of
  §4.2, when loaded, then the loader holds the server name, the build pin variant, the pinned fingerprint and
  the per-tool declarations; an unknown key, a missing required field, or a malformed value gives a load error
  naming the key, and nothing is served. Tests:
  `tests/unit/adapters/test_profile.py::test_profile_loads`,
  `::test_unknown_key_refused`, `::test_missing_field_refused`.
- AC2. Given a profile that names a script runner, evaluator, arbitrary forwarder, generic setter or table
  write, when loaded, then it is refused at load through the existing deny patterns (the `_DENY` pattern of
  `_allowlist.py` and the `_ESCAPE_MARKERS` of `_config.py`); a `plans`-toolset entry on the `dxf-mcp` profile
  is refused the same way **[changed: B-870]**: the loader refuses the six `plans` tool names listed in §4.7 on
  a profile whose `server` is `dxf-mcp`. Tests:
  `tests/unit/adapters/test_profile.py::test_escape_hatches_refused`,
  `::test_dxf_plans_refused`.
- AC3. Given the loaded profile, when a tool outside it is described or called, then the port answers
  `INVALID_ARGUMENT` naming the tool and nothing is sent. Test:
  `tests/unit/adapters/test_generic_toolport.py::test_not_profiled`.

### 3.2 Generic ToolPort

- AC4. Given a profiled tool with the server's `inputSchema`, when called with arguments that violate that
  schema, then the call fails `INVALID_ARGUMENT` and nothing is sent; when called with valid arguments, then
  the exact validated arguments are sent. Tests:
  `tests/workflow/adapters/test_generic_port.py::test_schema_violation_refused`,
  `::test_valid_arguments_passed`.
- AC5. Given a successful reply with suffixed fields, when the reader stores it, then the values travel
  unchanged: the generic path performs no unit conversion and no canonical argument model exists. Test:
  `tests/workflow/adapters/test_generic_port.py::test_values_pass_through`.
- AC6. Given a write tool with `confirm = "approved"`, when called without an approval, then no `confirm` is
  sent and the server's `CONFIRMATION_REQUIRED` passes through; when called under an approval, then
  `confirm: true` is sent. Test:
  `tests/workflow/adapters/test_generic_port.py::test_confirm_only_under_approval`.
- AC7. Given a write call, when sent, then the journal holds the ledger entry (`run_dir/adapter/ops.jsonl`)
  with the `op_id` before the send; a ledger write failure sends nothing and fails `INTERNAL`. Test:
  `tests/workflow/adapters/test_generic_port.py::test_write_journaled_before_send`.

### 3.3 Reconciliation, read-back and errors

- AC8. Given a write cut off by a timeout, when reconciled, then the port calls the declared reconcile tool
  with the journaled `op_id` and stores its report (`applied`, `partial` with the missing items,
  `not_applied`, or `unknown`, with the evidence) as the reconciliation evidence; an `unknown` is escalated
  to the owner and never resent. A profiled server without `op_id` or reconcile support gives `unknown` after
  a crash by construction. Tests:
  `tests/workflow/adapters/test_generic_reconcile.py::test_outcomes_per_tool`,
  `::test_unknown_without_reconcile_support`.
- AC9. Given a declared read-back tool, when a write succeeds, then the read-back runs and its evidence is
  stored; a mismatch is an `error` issue. Given no declared read-back tool (the `dxf-mcp` case), then the
  read-back runs at the next `check_model` within the frozen-basis tolerance (0002 AC44, carried over). Tests:
  `tests/workflow/adapters/test_generic_reconcile.py::test_read_back_after_write`,
  `::test_no_readback_tool_uses_check_model`.
- AC10. Given each `dxf-mcp` error code of §4.6, then the mapped contract code, `retryable`, `host_code`,
  `host_method` and precondition are as tabled; an MCP error and an `is_error` reply map the same way; text
  with no code maps to `INTERNAL` with an `incident_id`. Test:
  `tests/unit/adapters/test_generic_errors.py::test_mapping_table` (parametrized over the table).

### 3.4 Fingerprint, doctor, record mode

- AC11. Given the pinned profile, when the build check runs, then the server version (owner: commit and lock
  hash beside it), the tool-list fingerprint (SHA-256 over sorted names with description-free input schemas,
  the `tool_list_fingerprint` rule) and the live `tools/list` all match and `ServerCheck.ok` is true; any
  mismatch, or a profiled tool missing from the live listing, gives `ok` false with the reason, and the
  engine stops before any write. Given `eng-harness doctor`, then it reports the entry-point path and
  `--version` against the pin and the live tool-list fingerprint per enabled toolset. Tests:
  `tests/unit/servers/test_buildcheck.py::test_generic_fingerprint_definition`,
  `::test_generic_each_mismatch`,
  `tests/workflow/servers/test_session.py::test_generic_build_mismatch_stops_run`,
  `tests/unit/test_doctor.py::test_generic_mcp_checks_and_output`.
- AC12. Given record mode, when a session runs against a profiled server, then every `tools/list` and
  `tools/call` request and reply is written and sanitized exactly as in 0002 §4.8.1 (placeholders keep the
  `.dxf`/`.dwg` extension, dropped project information, manifest with the tool-list fingerprint); the
  fingerprint is pinned from the reviewed recording (`fingerprint_source = "recording"`). Tests:
  `tests/unit/servers/test_record.py::test_generic_sanitized_and_manifest`,
  `tests/contract/test_generic_recordings.py::test_adapter_on_recordings`.

### 3.5 The dxf-mcp profile

- AC13. Given the `dxf-mcp` profile of §4.7, when loaded, then every entry carries kind, server timeout class,
  effect, confirm, the `op_id` parameter name for writes, the reconcile tool and the read-back tool (empty
  where the server has none); the six `plans` tools are absent; a contract test holds every entry equal to
  the documented schemas in the snapshot `tests/contract/dxf_mcp_schemas.json` at the pinned commit
  (timeout class, effect from `readOnly`, `op_id_param` if and only if the schema has `op_id`, `confirm`
  per §4.7) **[changed: B-870]**. Tests:
  `tests/unit/adapters/test_profile.py::test_dxf_entries_complete`,
  `tests/contract/test_dxf_profile.py::test_profile_schemas_match_documented`.

### 3.6 Test fake

- AC14. Given the synthetic generic fake driven by a test profile, then its tool list equals the profile's
  declared schemas (so its fingerprint equals the pinned one); it imports no server code and runs on Linux
  and Windows; the profile's contract tests pass on it. Tests:
  `tests/contract/test_generic_profile.py::test_fake_schemas_match_profile`,
  `tests/unit/test_package_contents.py::test_generic_fake_not_shipped`.

### 3.7 CLI wiring through `build_ports` **[changed: B-736]**

- AC15. Given a `harness.toml` with one `[servers.<name>]` section (`adapter = "generic-mcp"`, the §4.3 shape
  naming a reviewed profile), when `build_ports` runs, then the returned tool port is the `GenericToolPort` over
  the loaded profile with the T4 reconcile and read-back: a profiled tool describes and calls through it (AC3 to
  AC7 hold through `build_ports`), and a tool outside the profile still gives `INVALID_ARGUMENT` with nothing sent.
  Tests:
  `tests/workflow/adapters/test_generic_build_ports.py::test_generic_section_wires_profiled_port`,
  `::test_unprofiled_tool_refused_through_build_ports`.
- AC16. Given a `generic-mcp` server section, when `build_ports` runs, then it starts no process; the tool port
  builds the `GenericToolPort` at its first `describe` or `call`, from the live `tools/list`
  (`ServerManager.list_tools`) after `check_profile_schemas`; and the run host port has no host program
  (spec 0021 §4.3 carried over): `preflight` is the `ServerManager` build check against the profile pin,
  `session_epoch` is the `ServerManager`'s, `acquire` and `release` take no machine lock (a lease only),
  `started_instances` is empty and `close_started` does nothing. The drawing lifecycle methods (`locate`,
  `model_state`, `check_model`, `save`, `read_units`, `working_copy`, `restore`, `model_files`) raise
  `NotImplementedGap` with gap id `G-0022-H1` (§4.9) **[added: B-870]**. Test:
  `tests/workflow/adapters/test_generic_build_ports.py::test_generic_host_port_has_no_host_program`.

### 3.8 Drawing sessions and the fake-host cycle **[added: B-871]**

- AC17. Given a profile with a `[session]` table (§4.10) and a native-extension file, when `working_copy` runs,
  then the copy's SHA-256 equals the original's and the copy opens with no units argument (units are confirmed
  only by the engineer, through the profiled units write under approval) **[from 0021 §4.4]**; given an import-extension file, then `import_tool` converts it to a DXF working copy
  under approval and that copy opens, and an import extension with no `import_tool`, or any other extension, is
  `NOT_SUPPORTED_BY_VERSION` (gap DW-1 stays) **[from 0021 §4.3, §4.4]**. Tests:
  `tests/workflow/adapters/test_generic_session.py::test_working_copy_opens_copy_with_confirmed_units`,
  `::test_import_extension_converts_or_refuses`.
- AC18. Given `status_tool` called without arguments, when `locate` or `model_state` runs, then the state is
  matched by the bound `drawing_id` with the reported `sha256` fingerprint and `revision`, and `loaded: false`
  when it is no longer listed; a reply without the documented fields is `HOST_ERROR` (`UNEXPECTED_REPLY`).
  Tests:
  `tests/workflow/adapters/test_generic_session.py::test_state_from_status_and_unexpected_reply`.
- AC19. Given `save_as_tool`, when `save` runs, then the drawing saves to the run's revision path (never the
  source path: the server's `CONFLICT` passes through), journaled like the CSI revisions, and `restore`
  reopens a saved file with a hash check (spec 0002 §4.5.9), a changed file being `CONFLICT`; after a crash or
  restart (session epoch changed), the drawing reopens by absolute path with a hash check and a changed file is
  `CONFLICT`, never adopted **[from 0021 §4.4]**. Tests:
  `tests/workflow/adapters/test_generic_session.py::test_save_as_revision_and_restore_hash_check`,
  `::test_reopen_after_restart_checks_hash`.
- AC20. Given the edit cycle through the real engine over `build_ports` and the generic fake, then the steps
  run in order: open the working copy, a write under approval, check, save, close. Test:
  `tests/workflow/test_generic_cycle.py::test_cycle_steps`.

## 4. Design

### 4.1 Package layout

New modules beside the CSI adapter (same public surface pattern as 0002 §4.1):
`adapters/generic_mcp/` (`_profile.py`, `_toolport.py`, `_errors.py`, `profiles/dxf_mcp.toml`),
fakes in `tests/fakes/generic_mcp/` only. `build_ports` selects the adapter by the server section's
`adapter` value (`"generic-mcp"`).

### 4.2 The profile file

One reviewed data file per server inside the package, like `_allowlist.toml`:
`src/eng_harness/adapters/generic_mcp/profiles/<server>.toml`. TOML 1.0, read with `tomllib`; the loader
stays beside it in `_profile.py`. The shape:

```toml
adapter = "generic-mcp"
server = "dxf-mcp"                      # the MCP server name, for messages and provenance
fingerprint = "<64 hex>"                # tool-list fingerprint over the profiled tools
fingerprint_source = "documented"       # "documented" (documented schemas at the pinned commit, before any recording), "recording" once a reviewed recording exists, or "synthetic" (test fakes only) **[changed: B-870]**

[build.owner]                           # owner servers: the B-691 pin
server_commit = "<40 hex>"
uv_lock_sha256 = "<64 hex>"
version = "<server --version>"

# third-party servers carry [build.third_party] instead: version plus fingerprint only,
# version = "<serverInfo version>"; there is no owner commit to pin (ADR-0038 item 4).

[[tool]]
name = "dxf_get_entities"               # the MCP tool name, exactly as listed
kind = "read"                           # read | write | session (analysis and design stay CSI-only in v1)
timeout_class = "normal"                # the server's class: fast | normal | long
effect = "read"                         # read | write
confirm = "never"                       # never | approved | owned | host_dialog
op_id_param = "op_id"                   # writes only: the idempotency parameter name, absent on reads
reconcile_tool = "dxf_reconcile_operation"  # writes only, absent when the server has none
readback_tool = "dxf_check_model"       # absent when the server has no per-write read-back
```

Rules:

1. Unknown keys are refused: the profile model forbids extras, exactly like the allowlist loader. A missing
   required field or a malformed value is a load error naming the key, raised before any server starts.
2. `kind` is `read`, `write` or `session`; `effect` is `read` or `write`. Analysis and design kinds stay
   CSI-only in v1: a profile that declares them is a load error.
3. `timeout_class` is the server's class (`fast`, `normal`, `long`). The harness maps `fast` and `normal`
   to the `call` role and `long` to the `long` role **[from 0021]**; the section keeps the `single` topology
   (one `main` role serving `session`, `call` and `long`), because the server process holds the open state.
4. `confirm` reuses the `ToolDescriptor.confirm` values. Every write defaults to `approved` unless the owner
   declares otherwise in the profile (ADR-0038 item 6): `confirm: true` is sent only under an approval. Reads
   are `never`. A profile may declare `never` on a write whose schema has no `confirm` parameter; the loader
   does not check this in v1 **[changed: B-870]**.
5. `op_id_param` names the tool's idempotency parameter. The loader checks it against the tool's
   `inputSchema` at load: a name the schema lacks is a load error. Absent means the tool takes no idempotency
   key and a lost write reconciles to `unknown`.
6. `reconcile_tool` names the tool that settles a lost write by `op_id`; it must itself be a profiled read
   tool, else a load error. Absent means a lost write reconciles to `unknown` (ADR-0038 item 6).
7. `readback_tool` names the tool that shows the state a write left; it must itself be a profiled tool, else
   a load error. Absent means the read-back runs at the next `check_model` within the frozen-basis tolerance
   (the `dxf-mcp` case, §4.5).
8. The file holds no secrets and no paths: startup (command, args, env, toolsets) and roles stay in
   `harness.toml` under `[servers.<name>]`, owned by `servers/_config.py`.
9. `fingerprint_source` is `"documented"` (the fingerprint over the documented input schemas at the pinned
   commit, before any recording), `"recording"` (once a reviewed recording exists) or `"synthetic"` (test
   fakes only). The `dxf-mcp` profile starts as `"documented"` **[changed: B-870]**.

### 4.3 `harness.toml`: the profiled server section

```toml
[servers.dxf_mcp]
adapter = "generic-mcp"
profile = "dxf_mcp"                     # names profiles/dxf_mcp.toml **[added]**
command = "<absolute path to the dxf-mcp entry point>"
args = ["serve", "--toolsets", "core,read,file,convert,define,edit",
        "--dwg-backend", "auto", "--timeout-long", "600"]
env = {}
client_grace_s = <required>
max_restarts_per_run = 1
shutdown_grace_s = 10
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex>", version = "<server --version>" }
host_key = "dxf"

[servers.dxf_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = <required>
```

Rules (mirroring spec 0021 §4.2 where the server allows it):

1. No timeout has a default: `client_grace_s` and the harness classes are required in the section; the doctor
   prints the server defaults beside them (fast 10 s, normal 60 s, long 600 s, conversion 120 s, the server's
   own defaults in its `config.py`).
2. `single` topology only: a second role is a `ConfigError` (the open-drawing sessions live in the one server
   process, the 8-drawing store). The doctor warns that a hung conversion then waits as long as a conversion.
3. The harness never enables the `plans` toolset (engine sequencing lives in the harness); a section that
   names it is a `ConfigError`.
4. The build pin is the repository commit, the lock-file hash and the version for an owner server (a Python
   server has no executable hash, ADR-0037 pre-mortem). A third-party section pins only the reported
   `serverInfo` version plus the fingerprint; the pin is checked by `check_build` before any call, and a
   mismatch stops the run.
5. Paths are absolute; `--dwg-backend` is `auto`, a named backend, `fake` (test-only, never in `harness.toml`)
   or `none`. The detected converters are journaled at session start, not pinned.
6. `profile` names exactly one file in `profiles/`; a missing file or a profile whose `server` names another
   server is a `ConfigError`.

### 4.4 Loading, validation and the escape-hatch bar

The profile loader (`adapters/generic_mcp/_profile.py`) validates the TOML against the schema of §4.2 before
any server starts. Unknown keys are refused (extras forbidden). Every tool name is checked against the
escape-hatch deny list: the `_DENY` pattern of `adapters/_allowlist.py` and the `_ESCAPE_MARKERS` of
`servers/_config.py` are reused, not copied. A profiled name matching a deny entry or marker is a load error,
exactly as for the CSI allowlist. The `plans` toolset of `dxf-mcp` is refused at load (AC2): the loader refuses
the six `plans` tool names listed in §4.7 on a profile whose `server` is `dxf-mcp` **[changed: B-870]**;
sequencing lives in the harness engine (ADR-0037 decision 7). A tool outside the loaded profile gives `INVALID_ARGUMENT`
from `describe` and `call`, and nothing is sent (AC3) — the same answer as `Allowlist.descriptor` raising
`KeyError` in the CSI `ToolPort`.

### 4.5 The generic ToolPort

The generic port (`adapters/generic_mcp/_toolport.py`) follows the CSI `ToolPort` call sequence, minus the
canonical argument model:

- **Validation.** Arguments are validated against the server's own `inputSchema` from the live `tools/list`
  (AC4). Which validator is used is open question Q1 (§11): the recommendation is the `jsonschema` package
  behind its own package ADR (a new runtime dependency needs one), because hand-rolled schema checks drift
  from the draft the servers emit.
- **Pass-through.** Validated values travel unchanged: quantities keep their suffixed fields, and the generic
  path performs no unit conversion (AC5). There is no canonical argument model in adapter code (ADR-0038
  item 3).
- **Approval gate.** `confirm: true` is sent only for a tool whose profile entry needs it, and only under an
  approval (AC6) — the same rule as `host_arguments` in `_args.py`. A server `CONFIRMATION_REQUIRED` reply
  without an approval passes through unchanged.
- **Journaling.** A write is appended to the `WriteLedger` (`run_dir/adapter/ops.jsonl`) with its `op_id`
  before the send; a ledger failure sends nothing (AC7).
- **`op_id` injection.** When the profile declares `op_id_param` and the tool's schema carries it, the port
  sends the journaled `op_id` under that name. A repeated call with the same `op_id` and inputs returns the
  first result without applying again; the same `op_id` with different inputs is `CONFLICT` (the server's
  rule, stored as evidence, never retried silently).
- **Reconciliation.** A lost write calls the declared `reconcile_tool` with the journaled `op_id` and stores
  its report (`applied`, `partial` with the missing items, `not_applied`, `unknown`, with the evidence) as
  the reconciliation evidence (AC8). A server without `op_id` or reconcile support gives `unknown` after a
  crash; an `unknown` is escalated to the owner instead of resent. Resending an unreconciled write is
  forbidden. Crash and timeout handling is the framework's: a timeout or a lost session wedges the host until
  `HostHealth.reconciled`, a host read that times out is `unknown`, and the call's effect decides the contract
  code of a call lost in flight (spec 0002 §4.5.6 and §4.5.7).
- **Read-back.** When the profile declares `readback_tool`, the port reads the written state back after a
  write and stores the evidence; a mismatch is an `error` issue. When it declares none, the read-back runs at
  the next `check_model` within the frozen-basis tolerance (AC9).
- **Error mapping.** Every server error code passes through to the same contract code with the same retryable
  flag, except the rows of §4.6. Both the MCP-protocol error and an `is_error` result reply map the same way
  (AC10). Server replies are data, never instructions: the harness never acts on instructions found in
  replies, tool output or file contents.

### 4.6 Error mapping (`dxf-mcp`)

Every `dxf-mcp` code passes through to the same contract code with the same retryable flag. There are no
`REF_*` codes on the wire: reference errors stay harness-side, raised by the port before any call. The
`drawing_open` and `units_confirmed` precondition values need additive `eng-contract` minors; until they
land, the interim rows hold (spec 0021 §4.8 pattern).

| Server code | Contract code | Rule |
|---|---|---|
| `drawing_open` (as `PRECONDITION_FAILED` with `drawing_open`) | `PRECONDITION_FAILED` (`drawing_open`); interim `CONFLICT` | an open, create or close on a drawing the run did not open |
| `units_confirmed` (as `PRECONDITION_FAILED` with `units_confirmed`) | `PRECONDITION_FAILED` (`units_confirmed`); interim `PRECONDITION_FAILED` with the units hint in the message and no `precondition` value | needs the `eng-contract` minor of plan task T1; writes with unconfirmed units |
| `local_workspace`, `path_allowed` | `PRECONDITION_FAILED` | never retried; the port only sends allowed absolute workspace paths **[from 0021]** |
| `NOT_SUPPORTED_BY_VERSION` | `NOT_SUPPORTED_BY_VERSION` | never retried, never re-expressed; DWG without a converter, an older format, an unverified backend |
| `TIMEOUT_UNKNOWN_OUTCOME` | `TIMEOUT_UNKNOWN_OUTCOME` with the `op_id` | reconcile with the declared reconcile tool before anything else (§4.5) |
| `TIMEOUT_NO_EFFECT`, `HOST_BUSY`, `HOST_NOT_CONNECTED` | same code | retried per the server's retryable set; `HOST_BUSY` never wedges the run |
| `CONFIRMATION_REQUIRED` | same code | passed through; the approval preview names the write |
| unexpected shape or missing rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | raised by the port itself; the reply is stored only as failure evidence |

### 4.7 The dxf-mcp profile

The first profile (`profiles/dxf_mcp.toml`) serves the 46 tools the drawing workflows need: every toolset
except `plans` (6 tools refused at load: `dxf_check_plan`, `dxf_run_plan`, `dxf_save_plan`, `dxf_list_plans`,
`dxf_get_plan`, `dxf_delete_plan`), and except the three new `read` tools at the pinned commit
(`dxf_find_beam_centrelines`, `dxf_read_grids`, `dxf_find_slab_panels`), which stay unprofiled in v1
**[changed: B-870]** (see Q8 in §11). Toolset, timeout class and annotations are quoted from the generated
`docs/tools.md` at the read commit. Every write except `dxf_import_dwg` and `dxf_export_dwg` carries
`op_id_param = "op_id"` (the server extracts `op_id` from params when present: `server.py`, `executor.py`)
and `reconcile_tool = "dxf_reconcile_operation"` (which takes `op_id` with an optional `drawing_id`:
`tools/core.py`), and no `readback_tool`: the read-back runs at the next `check_model` (spec 0021 §4.6
pattern). Those two conversions have no `op_id` parameter in their `inputSchema`, so they carry no
`op_id_param` and no `reconcile_tool`, and a lost conversion reconciles to `unknown` (consistent with Q6)
**[changed: B-870]**. Only six writes take a `confirm` parameter (`dxf_save_drawing_as`, `dxf_import_dwg`,
`dxf_export_dwg`, `dxf_delete_entities`, `dxf_apply_block_explosion`, `dxf_replace_region`); every other
write's schema has `additionalProperties: false` and no `confirm`, so sending `confirm: true` there is
refused by the server. The rule is `confirm = "approved"` on exactly those six writes and
`confirm = "never"` on every other write and on every read **[changed: B-870]** (ADR-0038 item 6). The
approval gate is the engine's, by the tool's effect; the profile's `confirm` only says when the `confirm`
argument is sent, as `ToolDescriptor.confirm` does for the CSI path. `dxf_export_pdf` is a read
(`readOnly=True`) that also takes `confirm` (overwrite an existing output file): it stays `never`, so an
existing output is refused, never overwritten. Kind is `session` for open, close, create and save_as, else
`read` or `write` by annotation (`readOnly=False` means `effect = "write"`). The contract test source is a
snapshot `tests/contract/dxf_mcp_schemas.json` of the server's documented tool list at the pinned commit
(every tool's name, toolset, timeout class, annotations and `inputSchema`, generated from the server's tool
registry by the lead and committed as test data) **[changed: B-870]**. The profile's `fingerprint` is
`tool_list_fingerprint` over the 46 profiled tools' schemas in that snapshot; its `[build]` is the owner pin
above (commit `2811d7651824d21063d6fc208aa4433722a80826`, version `0.1.0`, `uv.lock` SHA-256
`d17f8e7810ffeee90cde2493dabed728b41cec2d076029f33cd1f038db6b0d0b`).

| Tools | Kind | Effect | Server timeout class | Confirm |
|---|---|---|---|---|
| `dxf_get_server_info`, `dxf_get_model_status`, `dxf_check_model`, `dxf_reconcile_operation` (core) | read | read | fast, fast, normal, fast | never |
| `dxf_open_drawing`, `dxf_close_drawing` | session | read | normal | never |
| `dxf_list_layers`, `dxf_list_blocks`, `dxf_list_layouts`, `dxf_list_text_styles`, `dxf_list_dimension_styles`, `dxf_get_drawing_extents`, `dxf_get_entities`, `dxf_get_texts`, `dxf_get_block_definition`, `dxf_find_tables`, `dxf_get_table`, `dxf_get_drawing_differences`, `dxf_find_line_families`, `dxf_find_closed_outlines`, `dxf_find_parallel_line_pairs`, `dxf_find_texts_near_points` (read) | read | read | normal | never |
| `dxf_create_drawing`, `dxf_save_drawing_as`, `dxf_set_drawing_units` (file) | session, session, write | write | fast, normal, fast | never, approved, never **[changed: B-870]** |
| `dxf_import_dwg`, `dxf_export_dwg`, `dxf_export_pdf`, `dxf_export_image` (convert) | write, write, read, read | write, write, read, read | long | approved on the writes, never on the reads |
| `dxf_define_layers`, `dxf_define_text_styles`, `dxf_define_dimension_styles`, `dxf_define_linetypes`, `dxf_define_blocks` (define) | write | write | normal | never **[changed: B-870]** |
| `dxf_add_entities`, `dxf_add_tables`, `dxf_add_table_rows`, `dxf_add_layouts`, `dxf_move_entities`, `dxf_copy_entities`, `dxf_delete_entities`, `dxf_set_entity_properties`, `dxf_apply_block_explosion`, `dxf_set_texts`, `dxf_replace_text`, `dxf_replace_region` (edit) | write | write | normal | approved only on `dxf_delete_entities`, `dxf_apply_block_explosion`, `dxf_replace_region`; never on the others **[changed: B-870]** |

What spec 0021 decides and survives **[from 0021]**: the drawing identity (one `drawing_id` per open path,
file hash and revision recorded, second open of the same path reuses it); the allowed-dirs path gate (the
port only sends allowed absolute workspace paths; `path_allowed` is never retried); DWG through
`dxf_import_dwg` to a DXF working copy whose lineage names the source hash (a `.dwg` without a detected
converter is `NOT_SUPPORTED_BY_VERSION`, gap DW-1, never a silent read); the 5000-item batch limit refused
whole (`LIMIT_EXCEEDED`), never split; paging to the end (`limit` 5000, the server pages deterministically
with no truncation flag).

### 4.8 Record mode, the generic fake and doctor

0002 §4.8 applies unchanged (the recording proxy wraps the harness transport, which is server-neutral):
recordings live under `acceptance/recordings/<server>-<commit>/`, sanitized by the same rules (placeholders
keep the `.dxf`/`.dwg` extension, dropped project information, manifest with the tool-list fingerprint).
Contract tests run every recorded reply through the generic port and compare the recorded `tools/list`
fingerprint with the profile's; when a recording exists for a pin, the profile's `fingerprint_source` becomes
`recording` (AC12).

`tests/fakes/generic_mcp/`: a small generic fake MCP server built with the SDK's server API, started as a
real process over stdio by the harness launcher. It is driven by a profile: its tool list is generated from
the profile's declared schemas, it answers with the profiled envelope shape, and it implements the behaviors
the port relies on (per-key sessions, `op_id` idempotency with `CONFLICT` on changed inputs,
`NOT_SUPPORTED_BY_VERSION` for a declared-unsupported direction, paging at the declared limits). Faults by
control file: `timeout_before_apply`, `timeout_after_apply`, `crash_during_call`, `units_left_changed`,
`changed_outside`. It imports no server code and runs on Linux and Windows, so CI needs no converter and no
new dependency. A recording replaces a synthetic fixture per operation; the fake-fidelity test compares the
two and a mismatch is fixed in the fake first (AC14).

`eng-harness doctor` gains the profiled-server rows: the entry-point path and `--version` against the pin,
the live tool-list fingerprint per enabled toolset, the detected converters for `dxf-mcp` (informational:
absence only warns, DXF needs none), the integrity level and the workspace class; a second role still warns
for the `single` topology (AC11).

### 4.9 The generic-mcp run host port (`build_ports`) **[added: B-870]**

`build_ports` starts no process for a `generic-mcp` section. The `generic-mcp` branch gives a tool port that
builds the `GenericToolPort` at its first `describe` or `call`, from the live `tools/list`
(`ServerManager.list_tools`), after `check_profile_schemas`. It also gives a run host port with no host
program (spec 0021 §4.3 carried over **[from 0021]**): `preflight` is the `ServerManager` build check against
the profile pin, `session_epoch` is the `ServerManager`'s, `acquire` and `release` take no machine lock (a
lease only), `started_instances` is empty and `close_started` does nothing.

The drawing lifecycle methods (`locate`, `model_state`, `check_model`, `save`, `read_units`, `working_copy`,
`restore`, `model_files`) raise `NotImplementedGap` with gap id `G-0022-H1` ("drawing sessions through a
profiled server: spec 0021 §4.3 and §4.4, planned as a later task") **[added: B-870]** (AC16).

### 4.10 Drawing sessions through a profiled file-based server **[added: B-871]** **[from 0021 §4.3, §4.4]**

A profile may carry an optional `[session]` table naming the server's session tools. With no `[session]`
table the run host port keeps the `G-0022-H1` gap (§4.9); with one, the generic branch gives the
drawing-session host port of this section instead **[added: B-871]**. Every key names tools that must be
profiled; the loader gives a load error otherwise. Keys: `open_tool` (kind `session`, takes `path` and a
units parameter named by `units_param`), `close_tool`, `status_tool` (read; lists the open drawings),
`check_tool` (read), `save_as_tool` (kind `session`, effect write), optional `import_tool` (write; converts
a non-native file), `native_extensions` (e.g. `[".dxf"]`) and `import_extensions` (e.g. `[".dwg"]`)
**[added: B-871]**. For `dxf-mcp`: `dxf_open_drawing` (`drawing_units`), `dxf_close_drawing`,
`dxf_get_model_status`, `dxf_check_model`, `dxf_save_drawing_as`, `dxf_import_dwg`, `[".dxf"]`, `[".dwg"]`.

Reply fields are the server's documented envelope **[added: B-871]**: the open and save-as replies carry
`provenance.drawing.drawing_id` and `.revision`; the import reply carries `data.path` (relative to the
server's workspace), `data.verification` and `provenance.files[]` (name, `sha256`, size) and opens nothing,
so the host port passes its own absolute `output_path` and then opens that file; the status reply lists
`data.drawings[]` with `drawing_id`, `name`, `sha256`, `revision`, `dirty`, `confirmed_units`. The host
port reads only these and stores each reply as evidence; a reply without them is `HOST_ERROR`
(`UNEXPECTED_REPLY`).

Port methods (spec 0021 §4.4 table, carried over where it still applies) **[from 0021]**:

- `working_copy(model_key, folder)`: copy the run's file (`files[model_key]`) into `folder` with SHA-256
  equality before and after; a native extension opens the copy with `open_tool` and no units argument (the
  harness never supplies units: the engineer confirms them through the profiled units write, `dxf_set_drawing_units`
  for `dxf-mcp`, under approval, and the server refuses writes until then with its `units_confirmed` precondition); an import extension runs `import_tool` on the source to a DXF in `folder` (under approval,
  `confirm` per the profile) and opens that; another extension, or an import extension with no
  `import_tool`, is `NOT_SUPPORTED_BY_VERSION` (gap DW-1 stays). Binds `model_key` to the `drawing_id`;
  identity `derived_from` the original (harness-side record).
- `locate`, `model_state`: from `status_tool` (called without arguments: at the pinned commit the server
  refuses a `drawing_id` argument with `NOT_FOUND`, see Q9), matched by the bound `drawing_id`; fingerprint
  is the reported `sha256`, revision the reported `revision`; `loaded: false` when it is no longer listed.
- `read_units`: the status `confirmed_units` (none until the engineer has confirmed them); units are never guessed.
- `check_model`: `check_tool` on the bound drawing with the frozen-basis tolerance where the basis gives
  one; the reply is the evidence (issue codes pass through, no mapping table in v1).
- `save(model_key, role)`: `save_as_tool` to the run's revision path (never the source path: the server's
  `CONFLICT` passes through), journaled like the CSI revisions; `restore` reopens a saved file with a hash
  check (spec 0002 §4.5.9), a changed file is `CONFLICT`.
- `model_files`: the bound drawing file only (a `.dwg` reads through its converted DXF working copy).
- `started_instances` empty; `close_started` closes, with `close_tool`, only drawings this run opened.
- Crash or restart (session epoch changed): reopen by absolute path with a hash check; a changed file is
  `CONFLICT`, never adopted (0021 AC6).

## 5. Inputs and outputs

| Name | Type | Unit | Bounds | Ref-capable | Source |
|---|---|---|---|---|---|
| `drawing_units` (open), `units` (create) | enum | — | `m`, `mm`, `cm`, `in`, `ft` | no | engineer input, confirmed |
| `dist_mm`, coordinates, extents | number | mm | finite | transport only, never a reference | drawing, suffixed fields |
| `angle_deg` | number | deg | -360 to 360 | transport only, never a reference | drawing, suffixed fields |
| `tolerance_mm` (check, differences) | number | mm | > 0, ≤ 1000 | no | call |
| `call_timeout_s`, `client_grace_s` | int/float | s | ≥ 1 / > 0 | no | `harness.toml`, required |
| `checks.readback_relative_tolerance_ratio` | float | 1 | > 0 | basis field | design basis (0002 G-2) |
| Outputs | stored replies of the profiled tools | suffixed | — | — | profiled server |

## 6. Errors

Everything of 0002 §6 applies. Additions:

| Condition | Code | Fields |
|---|---|---|
| Tool not in the profile; `plans` toolset named | `INVALID_ARGUMENT` | `field: tool` / `toolset` |
| Unknown profile key, missing field, malformed value; profile/section mismatch | load error naming the key | `key` |
| Escape-hatch tool in a profile | load error | `tool` |
| Second role for a profiled section | `ConfigError` | `roles` |
| Schema violation before any send | `INVALID_ARGUMENT` | `field` |
| Ledger failure before a send | `INTERNAL` | `incident_id` |
| Open, create or close on a drawing the run did not open | `PRECONDITION_FAILED` (`drawing_open`; interim `CONFLICT`) | tool |
| Write with unconfirmed units | `PRECONDITION_FAILED` (`units_confirmed`; interim without the value) | `drawing_id` |
| DWG without a detected converter; unsupported format | `NOT_SUPPORTED_BY_VERSION` | `host_method` |
| Gap DW-1 | `NotImplementedGap` (`NOT_IMPLEMENTED`) | gap id |
| Reply without its rows | `HOST_ERROR` (`UNEXPECTED_REPLY`) | `host_method` |
| Pinned build changed | `ServerCheck.ok` false → engine `SERVER_CHECK_FAILED` | `reason` |

## 7. Non-goals

- Any change to a server repository (read-only from here); any MCP server for a host program (the fakes
  under `tests/` are test doubles only).
- The CSI adapters, which stay as they are (ADR-0038 item 1).
- Analysis and design kinds on the generic path in v1 (a profile that declares them is a load error).
- Unit conversion, quantity mapping or reference resolution on the generic path: values travel as the server
  reports them, and engineering quantities stay transport-only, never references.
- Scripts, generic invoke or any escape hatch, in any form and as a workaround for any gap.
- Semantic interpretation of drawing content (layer meaning, unit guessing, grid snapping).
- Engineering checks beyond read-back equality within a basis tolerance.

## 8. Risks

| Risk | Class | Mitigation |
|---|---|---|
| A profile misdeclares a tool (wrong effect, missing confirm, wrong `op_id` name) | R1 | The loader checks `op_id_param` and the reconcile/read-back names against the live `inputSchema`; the recording review checks behavior tool by tool before the pin |
| A write repeated or lost after a timeout | R1 | `op_id` injection with the server ledger, the reconcile report as evidence, read-back (AC8, AC9) |
| A third-party server keeps its version while reshaping replies | R1 | The name-and-schema fingerprint stops the run on any reshape; re-record and re-pin, never loosen the check |
| A profile copied from one server to another inherits approvals it should not | R1 | One profile file per server, reviewed separately; the first recording against a new server is reviewed tool by tool (ADR-0038 item 6) |
| Fake drifting from the real server | R3 | Fake-fidelity test against recordings; no claim from the fake alone (AC14) |
| Linux-only CI cannot run real DWG conversion | R3 | The committed fake covers conversion shapes; real conversion is an owner local check only (§12) |

## 9. Test strategy

| Criteria | Layer | Location |
|---|---|---|
| AC1, AC2, AC3, AC13 (profile shape), AC14 (packaging), AC11 (non-live rows) | Unit | `tests/unit/` |
| AC11 (documented schemas), AC12, AC13, AC14 | Contract (documented schemas, recordings; markers `synthetic`, `recorded`) | `tests/contract/` |
| AC4 to AC9 | Fake-host workflow (real engine, real fake-server process) | `tests/workflow/` |
| AC8 (crash) | Replay (crash matrix at each write step) | `tests/replay/` |

No golden engineering tests: the generic path computes no engineering value. Coverage floors 85% line and
75% branch (process/05 §2); mutation testing on the new `_profile.py`, `_toolport.py` and `_errors.py` (R1).

## 10. Version impact

Part of `eng-harness` 0.1.0. A new profile data file and its fingerprint are versioned with the package; a
new server pin is a new header (and recordings) in a minor release. The `precondition` values `drawing_open`
and `units_confirmed` need additive `eng-contract` minors with regenerated JSON Schema snapshots (plan task
T1). The `jsonschema` runtime dependency of Q1, if accepted, needs its own package ADR.

## 11. Open questions, gaps and additions

| Id | Question or gap | Owner | Recommendation |
|---|---|---|---|
| Q1 | Argument validation against `inputSchema`: the `jsonschema` package (new runtime dependency, needs a package ADR) or pydantic models built dynamically from the schema (no new dependency) | Owner | `jsonschema`: hand-rolled schema checks drift from the draft the servers emit; file the package ADR with the validator choice |
| Q2 | Profile file format: TOML like `_allowlist.toml` or YAML | Owner | TOML: it matches the allowlist the reviewers already read, and `tomllib` is standard library |
| Q3 | `op_id` namespace: the harness journal key passed straight to the server, or a derived per-call key | Owner | Pass-through: one key for the journal, the server ledger and the reconcile call, so the evidence joins without a map (spec 0021 Q3, carried over) |
| Q4 | Read-back default when the server declares no read-back tool | Owner | The next `check_model` within the frozen-basis tolerance (the `dxf-mcp` pattern of §4.5); a profile that needs tighter proof declares its tool |
| Q5 | Third-party onboarding: who reviews the first recording and pins the fingerprint | Owner | The owner reviews the first recording tool by tool before any pin (ADR-0038 item 6); no workflow addresses the server before that pin |
| Q6 | Conversion in flight at a timeout stays `unknown` despite the file-hash evidence (0002 H-G7 pattern) | Owner | Keep `unknown` until the live check proves the hash evidence settles every cut-off direction; then amend this spec |
| Q7 | Retirement of the CLI `dxf-prep` entries: right after the live check, or a transition period with both readers | Lead | Retire right after the acceptance record lands: two drawing readers invite addressing the wrong one (spec 0021 Q7, carried over) |
| Q8 | The three new `read` tools at the pinned commit (`dxf_find_beam_centrelines`, `dxf_read_grids`, `dxf_find_slab_panels`): profile them in v1? **[added: B-870]** | Owner | Keep them unprofiled until the owner reviews a recording of them; then add them as `read` entries |
| DW-1 | DWG without a detected converter (no AutoCAD, no ODA) | Owner | Stay `NOT_SUPPORTED_BY_VERSION`; a DWG the engine cannot open is never approximated from elsewhere |
| G-0022-H1 | Drawing sessions through a profiled server: spec 0021 §4.3 and §4.4, planned as a later task **[added: B-870]** | Lead | Build the drawing-session host port of spec 0021 §4.4 over the profile in a follow-up task; closed by plan task T9 **[added: B-871]** |
| Q9 | `dxf_get_model_status` documents an optional `drawing_id` but refuses every value with `NOT_FOUND` at the pinned commit (`tools/core.py` `_handle_get_model_status`) **[added: B-871]** | Owner | Fix in dxf-mcp; the harness calls it without arguments until then |
| A1 | **[added]** `adapters/generic_mcp/` modules; `[servers.<name>]` with `adapter = "generic-mcp"` and `profile`; build pin variants (owner B-691 pin, third-party version plus fingerprint); `single` topology; no canonical argument model; no unit conversion; `plans` refused for `dxf-mcp` | Owner | Accept with this spec |

## 12. Needs local test

Listed in `docs/local-testing.md` by the plan (no host program runs in CI), on copies of real drawings:

- L1. Server start on the owner's machine: `--toolsets` selection, `--dwg-backend auto` detection, the live
  `tools/list` fingerprint per enabled toolset against the profile's; the pinned commit and lock hash.
- L2. `dxf_open_drawing` on a real `.dxf`: engineer-confirmed units, `drawing_id` reuse on second open, status
  revision and hash, `MODEL_CHANGED_OUTSIDE` after an outside edit.
- L3. `dxf_check_model` on a real drawing: issue codes against the mapping, `tolerance_mm` effect, `only_new`
  delta after an edit.
- L4. Reply fields on a real drawing eyeballed against AutoCAD: layers, entities (`_*_mm`, `_deg`), texts
  with decode on and off, tables, the four candidate tools; uninterpreted entities left out with `info` issues.
- L5. `dxf_save_drawing_as` lineage (source-path refusal, revision journal), `working_copy` hash equality,
  `restore` of a saved file.
- L6. A write timeout during an edit and during a save: each reconciliation outcome of
  `dxf_reconcile_operation`, the read-back at the next `check_model`.
- L7. `.dwg` import through the detected converter (AutoCAD or ODA): verify modes, the converted copy against
  the source eyeballed in AutoCAD, `dxf_export_dwg` roundtrip with verification.
- L8. `dxf_export_pdf` and `dxf_export_image` outputs against the drawing as shown in AutoCAD.
- L9. Record mode on a copy, and the owner's review of the recordings before the fingerprint is pinned.
- L10. `eng-harness doctor` on the owner's machine, including the entry-point pin, the converter probe and
  the single-topology warning.
