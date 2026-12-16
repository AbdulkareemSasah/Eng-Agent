# ADR-0001: NiceGUI and pywebview as the runtime dependencies of eng-ui

Status: Proposed · Date: 2026-12-16 · Deciders: owner

## Context
The owner asked on 2026-12-16 for the desktop interface of the harness to be built now on its own branch, complete,
with the link to the harness after the parallel harness work is merged. Doc 14 and ADR-0015 describe the interface as
part of the harness; ADR-0027 put it in phase 2. The desktop plan of 2026-12-16 recommended NiceGUI, pending spike S-09,
which has not run. Process/04 §7 requires an ADR for a runtime dependency.

The interface is built as its own workspace member, `packages/eng-ui`, so that it touches no harness file while the
other work is in progress. It can move into eng-harness (an `[ui]` extra) at linking.

Facts from `uv.lock` (read 2026-12-16):
- `nicegui` 3.19.0 brings 43 packages, among them FastAPI, Starlette, uvicorn, python-socketio, httpx, pydantic and
  docutils.
- `pywebview` 6.2.1 (optional extra `native`) brings pythonnet and clr-loader on Windows, the pyobjc frameworks on
  macOS, and bottle, proxy-tools and qtpy.
- The gate's license check passes for the whole closure except `docutils` 0.23.1, whose metadata reads
  "Public Domain; BSD License; GNU General Public License (GPL)". NiceGUI imports it only for `ui.restructured_text`,
  which eng-ui does not use.

## Decision (proposed)
1. Add `nicegui>=3,<4` as the runtime dependency of eng-ui, and `pywebview>=5,<7` as its optional `native` extra.
2. Record a license exception for `docutils` in `.gate/gate.yml`, as ADR-0005 of eng-harness does for cffi and regex,
   if the owner accepts it. Without it the `licenses` step of the gate fails for eng-ui.
3. Keep the interface on 127.0.0.1 with a per-start launch token (`eng_ui.security`).

## Alternatives
- A TypeScript front end (Tauri or Electron) over a local API: a second language and toolchain in a uv-only
  workspace; the plan left it to spike S-09.
- Flet or a Qt binding: further from the HTML/CSS tokens that come from Penpot, and Qt's licenses need their own review.

## Consequences
- The interface is plain Python, tested with NiceGUI's user simulation (no browser in CI).
- The docutils license is the owner's decision; until then the gate reports LC001 for this package.
- S-09 can still overturn the choice; only `app.py` and `screens/` depend on NiceGUI. `gateway.py` and `demo.py` do not.
- The three Penpot font families are committed as WOFF2 files under `src/eng_ui/static/fonts` (SIL OFL 1.1, 288 KB,
  only the weights the tokens use) and served by the app. They are not a Python dependency, but they are third-party
  files in the repository (AGENTS.md A11); keeping them there or moving them to a release asset is the owner's choice.
