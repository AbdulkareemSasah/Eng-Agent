# Proposal: runs that need two server sections (owner decision)

Lane 18, 2026-12-16. Status: **option A built**. This is the coordinator's decision of 2026-12-16, taken while the owner slept, under his instruction to decide what serves the project; it is not the owner's decision.

## Decision taken, and how to undo it

- **Built: option A.** Composite ports inside `build_ports` (`adapters/_routing.py`), used only when the configuration has more than one server section. A single-section run takes exactly today's code path.
- **Model to server:** by the model file's extension, by default. An explicit `[model_servers]` table in the configuration overrides it. A model that maps to no configured section, or to more than one, is refused before anything is sent.
- **`min_server_builds`:** keyed by adapter name. Preflight finds sections by adapter, and two sections of the same adapter are refused until that case is specified.
- **Options B and C stay open to the owner.**
  - To move to **B** (the engine passes the host key to model-keyed `HostPort` methods): replace the model map in `RoutedHostPort` with the engine's host key. The workflows do not change.
  - To move to **C** (two runs per workflow): remove the multi-section branch of `build_ports` so it refuses again, and split the two workflows.
  - Either way, the commits of `lane/18-multi-server` are the ones to revert. They touch `adapters/_routing.py`, the multi-section branch of `adapters/__init__.py`, the `[model_servers]` configuration key, the preflight lookup and the doctor rows.

## The gap

`column_revit_update` and `isolated_footing_design` need two host programs in one run:
- `column_revit_update` (spec 0013 §4.6 R1 to R9) reads ETABS through etabs-mcp, then writes Revit. R1 asks for the build check "for both servers".
- `isolated_footing_design` (spec 0010 §4.7) pins `min_server_builds = {"etabs-mcp", "safe-mcp"}`, and its SAFE stage (§4.9) runs after the ETABS reads.

`build_ports` cannot assemble either for a real run:
- `adapters/__init__.py` refuses more than one `[servers.*]` section ("CSI port wiring requires one server section", B-138).
- Spec 0002 §4.1 defines `build_ports` as returning one `tool_port` and one `host_port`.

The column tests pass only on an in-memory stand (`tests/workflow/column_design/_revit_stand.py`). That stand maps each model key to a host by hand.

## What the specs already settle (no decision needed)

- **Configuration is plural.** `[servers.<name>]` tables in `ServersConfig` carry a `host_key` each (spec 0002 §4.2). `ServerManager` already serves several sections, with one build check per role (§4.3.4).
- **The engine is host-keyed** (spec 0001 §4.10):
  - `ToolInfo.host_key` names the host of every tool.
  - `acquire`, `release`, `session_epoch`, `started_instances` and `close_started` take a `host_key`.
  - Invariant 10 (one driver per host instance) leases per `host_key`.
  - The journal records `host_key` on every tool step and in `model_bound` (spec 0001 §4.8).
- **What lacks a host:** the model-keyed `HostPort` methods (`locate`, `model_state`, `check_model`, `save`, `read_units`, `working_copy`, `restore`, `model_files`) carry no host key. A composite port therefore cannot tell which server owns a model. This is the one real gap.
- **The `min_server_builds` key mismatch:**
  - Workflows key it by adapter name (`"etabs-mcp"`).
  - `ServerManager.preflight` looks it up by section name (`role.server`).
  - So today a section must be named exactly like its adapter.

## Options

**A. Composite ports in `build_ports`; the model-to-server map comes from the run's `files`.**
- Each adapter declares its model file extensions: `.edb` etabs-mcp, `.fdb` safe-mcp, `.sdb` sap2000-mcp, `.rvt` revit-mcp, `.ideaCon` idea-statica-mcp, `.dxf` dxf-mcp.
- `build_ports` builds one port pair per section and wraps them in a routed tool port (tool to section by allowlist) and a routed host port (by `host_key`; by model key through the map).
- A model whose extension matches no section, or more than one, is refused before the run.
- Cost:
  - Spec 0002 amendment: §4.1 return value, the routing rules, and the preflight key rule.
  - Doctor rows per section.
  - About 400 lines of code plus fake-host tests for the two workflows.
- No engine or protocol change. Journals stay compatible.

**B. The engine passes the host key to the model-keyed methods.**
- Spec 0001 amendment: `locate(model_key, host_key)` etc. The engine already knows the pair at bind time (`_hostsafety.bind`).
- Cleanest routing. But it changes the `HostPort` protocol of nine host ports and their tests, plus resume and replay paths that lane 17 is changing now.
- Cost: largest; touches every adapter.

**C. Two runs per workflow (spec 0013 Q1 extended).**
- The ETABS part ends in a stored record. The Revit or SAFE part is a second run that reads that record instead of ETABS.
- Changes:
  - Spec 0013 AC24 and AC26: the lineage would end at the record, not at an ETABS read in the same run.
  - Spec 0010 §4.9: the SAFE stage becomes its own workflow.
- Cost: workflow and spec rework, two approvals and two journals. No port work.

## Recommendation

Choose **A**:
- No protocol change.
- It refuses any model it cannot route.
- It fits the `files` mapping the command line already fills (spec 0002 §4.1 keyword 3, spec 0006 §4.2.2).

Two smaller rulings come with it:
1. **Preflight keys.** `min_server_builds` stays keyed by adapter name, and preflight maps each section to its adapter. Otherwise section names stay tied to adapter names, and two sections of one adapter could never share a run.
2. **Permission mode.** One run keeps one permission mode. `column_revit_update` already requires `approve_each_write` (spec 0013 AC23), so the ETABS reads in the same run are unaffected.

## What this branch builds (common to A, B and C's port side)

- **`adapters/_routing.py`.** A routed tool port and a routed host port. Neither is wired into `build_ports`. Rules:
  - Each tool is served only by the one section whose allowlist names it. A name listed by two sections is refused at construction. An unknown tool is refused with nothing sent.
  - Host-keyed methods go to the section with that `host_key`. `close_started` reaches only the section that started the instances.
  - Model-keyed methods go through an explicit model-to-section map given at construction. An unmapped model is refused with a `NOT_IMPLEMENTED` gap naming this proposal.
  - Approval and path gates stay inside each section's own port, unchanged.
- **`build_ports` with several sections** still refuses, but with a message that names the gap instead of "CSI port wiring". Single-section behaviour is unchanged.

## Owner decisions

1. Option A, B or C.
2. If A: model-to-server by file extension (recommended), or an explicit `[models.<key>] server = "<section>"` table.
3. The `min_server_builds` key: adapter name (recommended) or section name.
