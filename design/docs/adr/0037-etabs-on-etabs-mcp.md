# ADR-0037: ETABS is driven through `etabs-mcp`

Status: Proposed · Date: 2026-12-01 · Deciders: owner (pending)

Amends [ADR-0024](0024-harness-on-existing-sasaah-servers.md) for ETABS only.

## Context

ADR-0024 decided that the harness is an MCP client of the Sasaah servers and that no new host servers are built.
Since then two things changed.

First, the first live recording against real ETABS showed that the Sasaah CSI server cannot carry the harness edit
cycle. `CsiToolService.NeedModel` attaches on every call that carries a non-empty `target`
(`Sasaah/02_Engines/Sasaah.Csi.Engine/CsiToolService.cs:321-330`), and `CsiSession.Attach` ends that re-attach with
`Adopt(..., launched: false)` (`Sasaah/02_Engines/Sasaah.Csi.Engine/CsiSession.cs:193-194`). The harness CSI adapter
sends `target` (`product`, `pid`) on every call (`packages/eng-harness/src/eng_harness/adapters/csi/_session_ops.py`,
`_target`). The launched-only guards then refuse the cycle's own calls: `OpenModel` attaches first and guards second,
so `csi_open_model` is refused with `not_launched_by_server` on an instance the server itself launched
(`CsiToolService.cs:568-582`, with the ordering stated in the comment there); `ExitLaunchedInstance` refuses the same
way (`CsiSession.cs:340-342`). Spec 0002 already names this as the local check §12 item (7a): after a timeout the next
call re-attaches with `launched: false` and `csi_exit` is refused. The live recording turned that check into a
finding: on real ETABS the edit cycle would fail at the open.

Second, the owner built `etabs-mcp` for Eng-Agent. In the live session of 2026-12-01 the owner said, in Arabic:
«انقل الى etabs mcp لاني بنيته ليكون متوافق بشكل خاص مع eng agent» ("move to etabs-mcp, because I built it to be
specifically compatible with eng agent"). The local checkout (read only, `../etabs-mcp/`) was reviewed: `README.md`,
`PLAN.md` (all 903 lines), `docs/tools.md`, `docs/migration-from-csi.md` (which maps every `csi_*` tool the harness
uses to an `etabs_*` tool and lists the unit-suffixed reply fields), `docs/eng-agent-migration.md` (its open decision
D-01), `SUPPORT.md`, and `src/etabs_mcp/` (host modes, `host/fake.py`, `host/session.py`, the tool registry,
` safety/identity.py`, `safety/oplog.py`, `safety/reconcile.py`, `safety/state.py`, `tools/read.py`). The catalog was
listed with `uv run --project ../etabs-mcp etabs-mcp --list-tools` and with `--list-tools --include-unverified
--toolsets` over all fourteen toolsets. `etabs-mcp` follows the platform's server standard (design 05) and tool
contract (design 04) in shape: closed error vocabulary, unit-suffixed fields, `dry_run` with `op_id`, an op ledger
with deterministic names, `applied` / `partial` / `not_applied` reconciliation, a host lock per instance, and
`model_id` with `model_revision` persisted in the workspace state. Its current limit is stated in its own
`SUPPORT.md`: every milestone is implemented on fake only and no live acceptance record exists yet.

## Decision

1. ETABS is driven through `etabs-mcp` (the owner's server), over MCP only. This amends ADR-0024 for ETABS: item 1 of
   that decision no longer names ETABS under `sasaah-csi-mcp`, and item 4 (05, 06, ADR-0007 and ADR-0008 as the target
   for the Sasaah servers) is met for ETABS by `etabs-mcp` itself.
2. SAFE and SAP2000 stay on `sasaah-csi-mcp` until the owner decides otherwise. That future move is a lead decision in
   the owner queue, not part of this decision.
3. The harness never imports `etabs-mcp` code. It reaches the server over MCP only (`packages/eng-harness/AGENTS.md`
   "May import": `eng-contract` and no other package). No code is copied between the repositories (the owner's rule
   O-2 in the `etabs-mcp` plan).
4. The contract, the engine, the journal and the workflows are unchanged. `etabs-mcp` v1 speaks no `eng-contract`
   (its open decision D-01), so the new adapter wraps its replies into envelopes and resolves references exactly as
   the CSI adapter does for the Sasaah replies.
5. Spec 0002 task T25 is superseded for ETABS: the `csi_frame_details` reader is not built. Gaps H-G11 (frame detail
   fields), H-G12 (typed material fields) and S12-G8 (typed section reads) close through the typed `etabs-mcp` reads
   (`etabs_get_frame_details`, `etabs_list_materials`, `etabs_list_frame_sections`, `etabs_list_area_sections`) after
   the owner's live recording confirms their reply fields; the recording, not the fake, is the evidence.
6. ADR-0032's harness-side identity store is not built for ETABS. `etabs-mcp` returns `model_id` and `model_revision`
   from `etabs_get_model_status` and persists the revision in `<workspace>/.eng/state/models/<model_id>.json` with
   by-path pointers (`src/etabs_mcp/safety/identity.py`); the harness consumes the two values for staleness and
   provenance and keeps no identity store of its own for ETABS. The stamp remains best-effort (live ETABS 22.7.0 never
   returns the project-information item, L-001), so cross-session identity rests on the server's workspace-side record.
7. The `plans` toolset of `etabs-mcp` is never enabled by the harness: multi-step sequencing belongs to the harness
   engine. The `view` toolset is not adopted in v1.

## Consequences

- A new adapter (`etabs-mcp`) is specified (spec 0016) and planned (plan 0016) on top of spec 0002's framework: server
  configuration, host lock, record mode, doctor and the contract wrapping stay as specified there.
- The Sasaah CSI adapter keeps serving SAFE and SAP2000 unchanged. Its ETABS product profile is retired only after the
  owner's live check of the new adapter passes (lead recommendation in spec 0016).
- The harness keeps one adapter per server (ADR-0024 item 2, unchanged): the ETABS adapter lists `etabs_*` tools, so a
  Sasaah change can no longer alter ETABS behavior without failing the new adapter's contract tests.
- New `eng-contract` minors are needed for precondition values `etabs-mcp` already reports (`model_path_ascii`,
  `host_visible`); until they land, the adapter maps them as spec 0016 states.
- The live recording for ETABS is re-scoped: the `csi_frame_details` recording (spec 0002 §12 item 14) is dropped and
  the `etabs-mcp` recording list of spec 0016 §12 takes its place.

## Alternatives considered

- **Fix the Sasaah re-attach** (keep the target across calls, or stop sending `target` on open/save): changes the
  owner's daily-use server to suit one client, against the owner's explicit direction to move. Rejected.
- **Keep the CSI adapter for ETABS and work around the refusal**: any workaround replays the launch or drops the
  target, which the server orders against (attach first, guard second). Rejected.
- **Copy `etabs-mcp` reply code or the fake into the harness**: the owner's rule O-2 forbids shared code between the
  repositories; the harness test fake is built from documented replies only. Rejected.

## Pre-mortem

If this decision turns out wrong a year from now, the most likely cause is `etabs-mcp` drifting away from the replies
the adapter was tested with while its version pins stay green (a Python server has no executable hash). Early warning:
contract tests on recordings failing, or the tool-list fingerprint changing without a pinned commit change. The build
pin therefore names the repository commit and the lock-file hash, not only the version.
