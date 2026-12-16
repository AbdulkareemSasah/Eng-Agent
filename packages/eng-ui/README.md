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
| Light mode | add `--theme light` (dark is the default; the switch in the sidebar changes it while running) |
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

Colors and fonts from the owner's Penpot library "Sasaah Agent" (his choice of 2026-12-16: colors and fonts only, no
Sasaah Agent screens or components). `src/eng_ui/tokens.json` holds them as design tokens; `eng_ui.theme` turns them
into CSS variables for light and dark mode, one class per text style, and the Quasar brand colors.
`tests/test_theme.py` pins every value and checks that the stylesheet uses no color outside the tokens.

The usage rules written on the library's boards are applied to every screen:

- Coral acts (the one primary action per view), blue informs (links, notes, focus), green, amber and red are states.
- A state is a dot or an icon plus its word, never color alone.
- Focus is a 2px blue ring; a disabled control is 40% opacity.
- IBM Plex Sans Arabic speaks the interface in both scripts; IBM Plex Mono carries identifiers, file names, times and
  data; Source Serif 4 is for English display text only.
- Surfaces follow the token roles: page on `bg`, cards on `surface` with a 1px `border`, headers and insets on
  `surface-2`, dialogs and menus on `raised`.

Fonts are bundled in `src/eng_ui/static/fonts` (see the README there for source and license: SIL Open Font License 1.1)
and served by the app itself, so the window looks the same with no internet and nothing installed. Line height is 1.2
for every text style, as in the Penpot file; a body line height of 1.5 is an open owner decision.

## Layout

| Module | Role |
|---|---|
| `gateway.py` | The port: read models (frozen dataclasses), controls and answers. |
| `demo.py` | In-memory demo implementation with the same refusals the harness makes (stale approval, missing reason, field limits). |
| `screens/` | One module per screen; each takes the context and the route parameters. |
| `app.py` | Shell (start-side bar: brand, new run, navigation, what waits on you, servers, mode and language), routes, `main()`. |
| `security.py` | Loopback and launch-token middleware. |
| `theme.py`, `tokens.json`, `static/fonts/`, `i18n.py` | Colors, fonts and their usage rules; Arabic and English labels. |
| `screens/_common.py` | Shared pieces: page header, card, note, state pill, the four button kinds, tables. |
