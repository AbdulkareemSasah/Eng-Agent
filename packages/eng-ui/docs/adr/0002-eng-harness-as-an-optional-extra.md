# ADR-0002: eng-harness as the optional `harness` extra of eng-ui

Status: Proposed · Date: 2026-12-16 · Deciders: owner

This ADR does not decide how the interface ships. Open decision 5 of `HANDOFF.md` (eng-ui as its own package, or an
`eng-harness[ui]` extra) stays with the owner. This ADR only lets the linking work run on a branch until then.

If the owner chooses an `eng-harness[ui]` extra instead, these things change:
- the `harness` extra and its `[tool.uv.sources]` entry leave `packages/eng-ui/pyproject.toml`; eng-harness gains a
  `ui` extra that names nicegui (and pywebview under `native`), and ADR-0001's dependencies move with it;
- `eng_ui.harness_link` moves into eng-harness (for example `eng_harness.ui`), and the import direction stays the
  same: the interface imports the harness, never the reverse;
- the `eng-ui` command becomes an entry point of eng-harness, and `--gateway harness` becomes its default;
- the `demo` gateway stays as the test double of the screens.

## Context
The coordinator opened the linking work on 2026-12-16 with the owner's permission (lane 22 builds the harness side,
this lane the interface side). The real `HarnessGateway` implementation is written in eng-ui over eng-harness's public
surface, because eng-harness must not depend on eng-ui or NiceGUI. eng-ui does not depend on eng-harness today
(`packages/eng-ui/pyproject.toml` lists only nicegui and the pywebview extra). Process/04 §7 and AGENTS.md A10 require
an ADR for a dependency.

eng-harness is a member of this uv workspace, not a third-party package: it adds no license, no download and no
supply-chain risk beyond what the workspace already holds.

## Decision (proposed)
1. Add the optional extra `harness = ["eng-harness"]` to eng-ui, with `eng-harness = { workspace = true }` under
   `[tool.uv.sources]`. The runtime dependencies of eng-ui stay nicegui alone, so the demo app runs without the harness.
   eng-ui also names `pydantic>=2.14,<3` (eng-harness's own range) as a runtime dependency. It adds nothing to an
   install, since nicegui already requires pydantic, but the gate's imports step counts only declared runtime
   dependencies, and the harness's ports take pydantic types: a provider key is handed to the credential store as a
   `SecretStr`, and inputs are `JsonValue`. Only `eng_ui.harness_link` and the harness tests import it. It adds no
   package to `uv.lock`: the lock change is eng-ui's own metadata only (the declared requirement), and pydantic's
   locked version and closure are unchanged.
2. Every `eng_harness` import sits in one module, `eng_ui.harness_link`, imported only when the real gateway is
   selected (`eng-ui --gateway harness`). A test scans the package for any other `eng_harness` import.
3. The demo gateway stays the default. Selecting the real gateway without the extra stops with a clear message that
   names the extra, never a traceback.
4. The test suite runs every screen test with `eng_harness` made unimportable, which proves the demo app needs no
   harness; only `tests/test_harness_link.py` imports it.
5. The tests command becomes `uv run --package eng-ui --extra harness pytest packages/eng-ui/tests -q`. The gate builds
   the workspace with `--all-packages`, so it already has the harness.

## Alternatives
- A required dependency on eng-harness: simpler, but it would make the demo app need the harness, and it reads as a
  packaging decision the owner has not made.
- Waiting for the owner's packaging decision: it would block the linking work for no gain, since moving one module and
  one extra later is small.
- A plug-in entry point (the harness registers a gateway factory): needs eng-harness to know about eng-ui's port,
  which reverses the import direction.

## Consequences
- `uv.lock` records the extra (its own commit).
- Until the real gateway serves a method, it raises `GatewayError` naming the method and saying it is not linked yet;
  nothing is invented to fill a screen.
