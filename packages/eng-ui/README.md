# eng-ui

Desktop interface of the Eng-Agent harness: the seven v1 screens of doc 14 (home, run setup, run view, approval,
input request, audit log, settings) plus the sign-off screen, over a gateway port.

**State: demo data, not linked.** Every screen reads and writes through `eng_ui.gateway.HarnessGateway`. The only
implementation today is `eng_ui.demo.DemoGateway`, an in-memory gateway whose values are all marked `demo-`. No
engineering value, host program or harness file is touched. Linking to the harness is a separate step, listed in
[docs/linking.md](docs/linking.md), and comes after the parallel harness work is merged.

## Run it

| Purpose | Command |
|---|---|
| Native window (needs the `native` extra) | `uv run --package eng-ui --extra native eng-ui` |
| In the browser on 127.0.0.1 | `uv run --package eng-ui eng-ui --browser` |
| English labels | add `--lang en` (Arabic is the default and lays out right to left) |
| Fixed port | add `--port 8765` (a free port is picked otherwise) |
| Tests | `uv run --package eng-ui pytest packages/eng-ui -c packages/eng-ui/pyproject.toml` |
| Gate for this package | `uv run --package eng-dev-gate eng-gate check --package eng-ui` |

The server listens on 127.0.0.1 only. Each start makes a one-time launch token: the window (or the browser address
printed on start) opens `/?launch=<token>`, which sets an HttpOnly, SameSite=Strict session cookie. Any request
without that cookie, and any request whose Host is not a loopback name, gets 403 (`eng_ui.security`).

## Install on the engineer's Windows computer (packaging)

The interface installs as a uv tool, so the engineer never manages a virtual environment:

```
uv tool install "eng-ui[native] @ git+https://github.com/AbdulkareemSasah/Eng-Agent@<tag-or-commit>#subdirectory=packages/eng-ui"
```

- Pin a tag or commit, never a branch, so the installed build is the reviewed one.
- `eng-ui` is then on PATH. A Start menu shortcut points at `%USERPROFILE%\.local\bin\eng-ui.exe` (the uv tool bin
  folder); `uv tool update-shell` adds that folder to PATH once.
- The native window uses pywebview over Microsoft Edge WebView2, which ships with Windows 11. Without WebView2, run
  `eng-ui --browser`.
- Upgrade: `uv tool install --force` with the new tag. Remove: `uv tool uninstall eng-ui`.

The native window has not been tried on Windows yet (owner's local test, see `LOCAL-TESTING.md`).

## Design

Colors and fonts only, from the owner's Penpot library (his choice of 2026-12-16): `src/eng_ui/tokens.json` holds them
as design tokens, and `eng_ui.theme` turns them into CSS variables for light and dark mode and the Quasar brand colors.
`tests/test_theme.py` pins every value. Nothing else from that design system (layout, components) is used.

- The font files are not bundled; the CSS names IBM Plex Sans Arabic, IBM Plex Mono and Source Serif 4 and falls back to
  Segoe UI, Tahoma and Consolas when they are not installed. Bundling them is an owner decision (vendor files, OFL).
- Line height is 1.2 for every text style, as in the Penpot file. A body line height of 1.5 is an open owner decision.

## Layout

| Module | Role |
|---|---|
| `gateway.py` | The port: read models (frozen dataclasses), controls and answers. |
| `demo.py` | In-memory demo implementation with the same refusals the harness makes (stale approval, missing reason, field limits). |
| `screens/` | One module per screen; each takes the context and the route parameters. |
| `app.py` | Shell (header, navigation, language and dark mode), routes, `main()`. |
| `security.py` | Loopback and launch-token middleware. |
| `theme.py`, `tokens.json`, `i18n.py` | Colors and fonts, Arabic and English labels. |
