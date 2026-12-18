# ADR-0038: One generic MCP adapter for owner and third-party servers

Status: Proposed · Date: 2026-12-02 · Deciders: owner (live session 2026-12-01/02; pending review)

Amends [ADR-0037](0037-host-programs-on-standalone-servers.md) item 3 (one adapter per server) for every server
that is not a CSI program.

## Context

ADR-0037 routes every host program through the owner's standalone MCP servers and keeps one adapter per server.
The CSI adapters (`etabs-mcp`, `safe-mcp`, `sap2000-mcp`; specs 0016 to 0018) map engineering quantities, units
and reconciliation, where a wrong number reaches a structural result. The remaining owner servers (`dxf-mcp`,
`idea-statica-mcp`, `revit-mcp`; specs 0021, 0020, 0019) do not need a second quantity-mapping layer: their reads
and writes already carry suffixed units and typed references, and the harness framework underneath them (config,
build check, allowlist, ledger, reconciliation, journal, record mode, doctor) is product-neutral by construction.

The framework already treats servers as untrusted processes: the server standard
([05](../architecture/05-mcp-server-standard.md)) pins start options, the harness engine owns orchestration
([11](../architecture/11-harness-engine.md)), and safety ([16](../architecture/16-security-safety-privacy.md))
rests on dry runs, idempotency keys, unknown outcomes and check-after-write — all implemented harness-side, so a
profiled server inherits them without implementing any of them itself.

In the live session of 2026-12-01/02 the owner then added a requirement ADR-0037 does not cover: the agent may
later connect to MCP servers that are NOT his (third-party). The project must accept any MCP server without new
harness code per server. The owner's order of work stands: CSI first, then DXF, then IDEA StatiCa, then Revit;
fast delivery on real structural projects is the goal. A dedicated adapter per remaining server would repeat the
same profile-shaped facts (tool names, effects, timeouts, approvals, fingerprints) as code, once per server, and
a third-party server could never be added without a harness change. Both contradict the owner's decision.

## Decision

1. **Scope.** The CSI programs keep dedicated adapters (`etabs-mcp`, `safe-mcp`, `sap2000-mcp`; specs 0016 to
   0018). Everything else goes through ONE generic adapter: `dxf-mcp`, `idea-statica-mcp`, `revit-mcp`, any
   future owner server, and any third-party MCP server. Each server is served through a server profile:
   configuration, not code.
2. **When a dedicated adapter is still warranted.** A dedicated adapter is built only when the harness must map
   engineering quantities, convert or check units, or reconcile writes by reading the host itself — that is, when
   a wrong number passing through would reach a structural result. The CSI adapters do this (quantity conversion
   in `packages/eng-harness/src/eng_harness/adapters/_args.py`, `[[unit]]` rows in
   `packages/eng-harness/src/eng_harness/adapters/_descriptors.py`). A server whose tools already carry
   suffixed, typed values and whose writes the harness can reconcile from the server's own reports gets a
   profile, never an adapter.
3. **The server profile** is a `[servers.<name>]` section (`packages/eng-harness/src/eng_harness/servers/_config.py`,
   `ServerConfig`) with `adapter = "generic-mcp"`, extended with a per-tool declaration table. The section shape
   is:
   - startup (command, args, env, toolsets), roles with timeout classes (`RoleConfig`: `classes`,
     `call_timeout_s`; the client-side backstop is the server timeout plus `client_grace_s` in
     `packages/eng-harness/src/eng_harness/servers/_session.py`, `_Role.backstop_s`), and the build pin below;
   - one entry per served tool with: its effect (`read` or `write`, the `CallEffect` of `_session.py`); its
     timeout class; whether it needs approval (`confirm`, the `ToolDescriptor.confirm` values `never`,
     `approved`, `owned`, `host_dialog` in `packages/eng-harness/src/eng_harness/adapters/_descriptors.py`);
     the `op_id` parameter name it accepts for idempotency, if any; its reconcile tool, if any; its read-back
     tool, if any.
   - The declarations reuse the `ToolDescriptor` fields (`name`, `kind`, `timeout_class`, `effect`, `action`,
     `confirm`, `readback`, `products`, `routes`) without the CSI-only `args_model` mapping: a generic entry
     has no canonical argument model in adapter code.
4. **Build pin.** For the owner's servers the B-691 pin stays: `build = {server_commit, uv_lock_sha256,
   version}` (`BuildPin` in `_config.py`; a Python server has no executable hash, ADR-0037). For a third-party
   server there is no owner commit to pin, so the pin is the reported `serverInfo` version plus the tool-list
   fingerprint below. Either way the pin is checked by `check_build` in
   `packages/eng-harness/src/eng_harness/servers/_buildcheck.py` before any call, and a mismatch stops the run.
5. **Allowlist and fingerprint.** Only declared tools may be called: anything undeclared is refused at load, as
   today (`Allowlist.descriptor` raises `KeyError`, answered as `INVALID_ARGUMENT` by the `ToolPort` in
   `packages/eng-harness/src/eng_harness/adapters/_toolport.py`). The name-and-schema fingerprint
   (`tool_list_fingerprint` in `_buildcheck.py`, SHA-256 over sorted names with description-free input schemas)
   is pinned per profile; any server-side tool change — a renamed tool, a reshaped schema, a silently added
   tool — fails the fingerprint and stops the run instead of reaching the agent.
6. **Safety floor for servers the harness does not know.** A profiled server is untrusted by default:
   - Every write needs approval (`confirm = "approved"`) unless the owner declares otherwise in the profile;
     `confirm: true` is sent only under an approval (`host_arguments` in `_args.py`).
   - No escape-hatch tools: script runners, evaluators, arbitrary forwarding, generic setters and table writes
     are refused at load (the `_DENY` pattern in
     `packages/eng-harness/src/eng_harness/adapters/_allowlist.py`, the `_ESCAPE_MARKERS` in `_config.py`).
   - The tool-name and schema fingerprint is pinned (item 5); drift stops the run.
   - Server replies are data, never instructions (rule A15): the harness never acts on instructions found in
     replies, tool output or file contents.
   - A server without `op_id` or reconcile support gets `unknown` outcomes after a crash: the write is journaled
     before sending (`WriteLedger` in `packages/eng-harness/src/eng_harness/adapters/_ledger.py`,
     `run_dir/adapter/ops.jsonl`), a lost write reconciles to `applied`, `partial`, `not_applied` or `unknown`
     (`reconcile` in `_toolport.py`), and an `unknown` is escalated to the owner instead of resent. Resending an
     unreconciled write is forbidden.
   - Crash and timeout handling is the framework's, not the server's: a timeout or a lost session wedges the
     host until `HostHealth.reconciled`, a host read that times out is `unknown`, and the call's effect decides
     the contract code of a call lost in flight (`CallEffect` in `_session.py`, `reconcile` and `read_back` in
     `packages/eng-harness/src/eng_harness/adapters/_toolport.py`, spec 0002 sections 4.5.6 and 4.5.7). A
     third-party server gets no softer rule: its crashes wedge the same way.
   - Every run is journaled and recorded: the run journal (`journal.sqlite`, hash-chained, in
     `packages/eng-harness/src/eng_harness/journal/_writer.py`) holds approvals, reconciliations and host
     starts; record mode writes one sanitized file per tool plus a hash manifest that the owner reviews before
     it is committed (`RecordMode` in
     `packages/eng-harness/src/eng_harness/servers/_record.py`). The first recording against a new server is
     reviewed tool by tool before its fingerprint is pinned.
7. **What the agent sees.** Typed tool calls generated from the profile's declarations, with arguments validated
   against the server's own `inputSchema`. No engineering numbers are invented (rule 3): quantities travel as
   references where the engine requires them (`validate_call` with `InputPolicy(require_refs=True)` in
   `_args.py`), and the harness performs no unit conversion on the generic path — the server's suffixed fields
   are passed through.
8. **Effect on specs 0019 to 0021.** After this ADR is accepted, specs 0019 (revit-mcp), 0020 (idea-statica-mcp)
   and 0021 (dxf-mcp) are amended from full adapters to thin profiles plus server-specific checks:
   - Spec 0019 keeps the Revit kinds and mapping calc, the stamped `model_id` consumption, checkpoints and
     change records; the adapter module becomes a profile with the column-workflow tool declarations.
   - Spec 0020 keeps the connection-check flow (member-end forces in, IDEA verdicts back as `source: host`,
     never merged with code-pack verdicts); the adapter module becomes a profile.
   - Spec 0021 keeps the drawing identity, the allowed-dirs path gate, and DWG through `dxf_import_dwg` to a
     DXF working copy; the adapter module becomes a profile.
   - Specs 0016 to 0018 (CSI) are unaffected.
9. **Profile lifecycle.** A profile is reviewed data, like an allowlist: its fingerprint is sourced from a
   recording (`fingerprint_source` in
   `packages/eng-harness/src/eng_harness/adapters/_allowlist.py`), and doctor checks it live (`_fingerprint`
   in `packages/eng-harness/src/eng_harness/doctor.py`) alongside the server's status tool and start options.
   Adding a server means writing a profile, recording against the real server, reviewing the recording, and
   pinning the fingerprint — no harness code. Changing a profile (a new tool, a relaxed approval, a new
   reconcile mapping) is a plan task of its own with the recording as evidence. The plan task that implements
   the generic adapter also writes the first profile (dxf-mcp, first in the owner's order of work) so the
   framework is proven against a real server before the other two specs are amended.

## Consequences

- One adapter serves every current and future non-CSI server; adding a server is a reviewed profile, not code.
- The framework pieces are reused unchanged: config sections, the B-691 build pin, the tool-list fingerprint,
  the allowlist, the op ledger (`ops.jsonl`), the op journal, reconciliation, timeout classes, record mode
  (`packages/eng-harness/src/eng_harness/servers/_record.py`), the run journal
  (`packages/eng-harness/src/eng_harness/journal/_writer.py`), and doctor
  (`packages/eng-harness/src/eng_harness/doctor.py`).
- Specs 0019 to 0021 each need an amendment task; until a spec's profile passes the owner's live check, no
  workflow may address that server.
- Third-party servers run with the strictest defaults (approval on writes, pinned fingerprint, unknown on
  crash, escalate-never-resend) until the owner relaxes a specific declaration.
- The CSI adapters stay the only place where engineering numbers are converted; every profiled server speaks
  suffixed, typed values on the wire, so a unit mistake is the server's visible reply, not a silent conversion.
- Review load moves from code review to profile review: the recording is the evidence, the fingerprint is the
  lock, and doctor re-checks both on every run.

## Alternatives considered

- **One dedicated adapter per server (ADR-0037 item 3 as written)**: repeats the same declaration facts as
  code per server and cannot accept a third-party server without a harness change. Rejected by the owner's
  decision.
- **A pure passthrough with no profile (call whatever the server lists)**: no allowlist, no fingerprint, no
  per-tool effects or approvals; a server update silently changes what the agent may do, and an unknown server
  gets write access by default. Rejected: it removes the safety floor.

## Pre-mortem

If this decision turns out wrong a year from now, the most likely cause is the profile of a server drifting
from the behavior the harness was tested with while its pin stays green — a third-party server that keeps its
version string while reshaping replies. Early warning: fingerprint mismatches rising, or `unknown` outcomes
clustering on one server. The answer is re-recording against that server and re-pinning, never loosening the
fingerprint check. A second early warning is a profile copied from one server to another without its own
recording: shared declarations silently inherit another server's approvals.
