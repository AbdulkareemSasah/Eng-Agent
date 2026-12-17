# ADR-0002: eng-ui is its own package above the harness, with eng-harness and eng-contract as dependencies

Status: Accepted · Date: 2026-12-17 · Deciders: the coordinator, under the owner's delegation of 2026-12-17

Accepted on 2026-12-17: decided by the coordinator under the owner's delegation of 2026-12-17, the owner may reverse
it. This is option (a) of open decision 5 of `HANDOFF.md`. It replaces the Proposed version of 2026-12-16 (eng-harness
as an optional `harness` extra of eng-ui).

## Context
The linking work (lane 22 for the harness side, this lane for the interface side) put the real `HarnessGateway`
implementation, `eng_ui.harness_link.LinkedGateway`, in eng-ui over eng-harness's public surface, because eng-harness
must not depend on eng-ui or NiceGUI. The Proposed version of this ADR named eng-harness as an optional extra and left
the packaging to the owner, with two options: (a) eng-ui stays its own package above the harness; (b) the interface
moves into eng-harness as an `eng-harness[ui]` extra.

The gate's `imports` step counts only `[project].dependencies`, so the optional extra gave 46 IM003 findings
(eng_harness and eng_contract imported but not declared). It also gave 38 IM001 findings, because eng-ui declared the
harness profile and layer 4, and a layer-4 package may not import another layer-4 package.

eng-harness and eng-contract are members of this uv workspace, not third-party packages: they add no license, no
download and no supply-chain risk beyond what the workspace already holds. Process/04 §7 and AGENTS.md A10 require an
ADR for a dependency; this is it.

## Decision
1. eng-ui stays its own workspace package, `packages/eng-ui`, above the harness. It imports eng-harness and
   eng-contract; neither imports eng-ui.
2. `eng-harness` and `eng-contract` are runtime dependencies of eng-ui in `[project].dependencies`, each with a
   `{ workspace = true }` entry under `[tool.uv.sources]`. The optional `harness` extra is removed. eng-ui still names
   `pydantic>=2.14,<3`, since the harness's ports take pydantic types (`SecretStr`, `JsonValue`); it adds no package
   to `uv.lock`.
3. Every `eng_harness` import sits in one module, `eng_ui.harness_link`, imported only when the harness gateway is
   selected (`eng-ui --gateway harness`). A test scans the package for any other `eng_harness` import.
4. The demo gateway stays the default. Every test but the harness ones runs with `eng_harness` made unimportable, which
   proves the demo app never loads the harness. If the harness is missing from an install, `--gateway harness` stops
   with a message that says how to install it, never a traceback.
5. eng-ui is phase 2 per ADR-0028 §3 and may live in `build/v1`; the linked gateway stays opt-in behind
   `--gateway harness` (decision 3 of `HANDOFF.md`, decided the same way).
6. eng-ui's place in the gate's layer order is a product package, outside the numbered layers (spec 4.10, Q9). The gate
   has no product profile yet, so eng-ui keeps `profile = "harness"` and `layer = 4` until it does. The gate change is
   draft #792 (`gate/product-profile`, lane 15), which only the owner merges. Once it is merged, eng-ui sets
   `profile = "product"` and `layer = "product"`; that change waits on a one-commit branch stacked on this one.

## Alternatives
- (b) The interface inside eng-harness as an `eng-harness[ui]` extra: puts NiceGUI, pywebview and the screens' tests
  in the harness package, and the harness's floors (mutation, coverage) would then cover screen code.
- Keep the optional extra: the gate counts only declared runtime dependencies, so IM003 stays.
- A plug-in entry point (the harness registers a gateway factory): needs eng-harness to know about eng-ui's port,
  which reverses the import direction.

## Consequences
- Installing eng-ui installs eng-harness and eng-contract. The demo app still never imports them.
- The tests and type-check commands need no extra: `uv run --package eng-ui pytest packages/eng-ui/tests -q`.
- `uv.lock` records the two dependencies in eng-ui's own entry; no package is added or changes version.
- Until the gate has a product profile, the `imports` step reports the IM001 findings of a layer-4 package importing
  layer 4; IM003 is gone.
- Until the real gateway serves a method, it raises `GatewayError` naming the method and saying it is not linked yet;
  nothing is invented to fill a screen.
