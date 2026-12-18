# eng-ui

Desktop interface of the Eng-Agent harness, over a gateway port:

- **Work:** home, workflow catalog, run setup (workflow, template, design basis by section with its source and the
  engineer's confirmation of each section, model file, permission mode), run view (the run's goal and the agent's task
  list with each task's state, steps with their inputs, results and checks, a folded panel per step with how the agent
  worked: the rule, the tool calls and results, the model's reasoning when the provider returns it, and the decision;
  pause and cancel, retry, take over, the question after an interrupted write; it follows a live run and redraws only
  when something changed), the ask card inline in the run and on its own page (choices with a note each and the
  agent's suggestion marked but never preselected, numbers with unit and limits, long text, a file that goes to the
  run folder), approval, sign-off with a written reason for every check that does not pass, previews (a drawing or
  sheet as SVG, PNG, JPEG or PDF with pan and zoom; the model in 3D with the changed members marked), the results
  browser across runs, notifications (a bell with the unread count, a page, and desktop alerts by kind), the HTML
  report (a draft until signed), and the audit journal with search, filters and CSV export.
- **Engineering of a run** (tabs of the run view): the members the run changed, before and after, by the agent or the
  engineer; D/C per member with before and after, drift per story against its limit, displacement, settlement and soil
  pressure against theirs, and program warnings; every check with its clause and status, each calculation step by step
  (inputs, cited constants, formula, numbers, result, the check line) and the calculation note to read or download;
  the programs and whether their models agree (ETABS to SAFE to Revit), the model revisions and restore; the agent's
  work (who works now, the leader's plan and the executor's sub-tasks, results and reviews, raw tool calls, the
  assumptions log with source and confidence, the gates and where the agent stopped and why, the timeline with machine
  time and time waiting on the engineer, the task log); quantities before and after, the section and reinforcement
  schedule, and the alternatives of a decision point; and the run's tokens and cost by step, role and provider. The 3D
  model view colors members by the changes or by D/C.
- **Usage and cost:** tokens and cost over a period by provider, model, role and run, a spend limit with an alert, the
  engineer's own price per provider on its page, and the agent team (one model, or a leader with executors) on the
  decision models page.
- **Skills:** the library of skills (folders with a `SKILL.md`, shaped like the owner's eng-skills repository): where
  each came from and its version, its triggers, the servers and programs it names and whether they are here, enabled or
  not; adding skills from a folder (one skill or a whole set, read in place), a `SKILL.md` file or a repository; a
  skill's page with its text and reference files, its checks, its links to workflows and to the leader and executor
  roles, and the runs that loaded it; and, inside a run, which skill was loaded or skipped, when, by whom and why.
- **Projects and the platform:** projects (a folder each, opened from the top bar's switcher): create one, link model,
  drawing and connection files in place or drop them in to copy, see a linked file that went missing, the project's runs
  and its outputs (calc notes, reports, previews, and the files sasaah-calc-note writes to `calcnote-out`); a run starts
  in the open project. The platform page lists every part (the harness, the six program servers with their real tool
  counts, eng-skills, calc-note, design-core, the Sasaah add-ins and Synapse), how far this interface reaches each, and
  the commit it was read at.
- **Getting around and looking after the copy:** a command palette (Ctrl+K, or the search in the top bar) over screens,
  commands, projects, runs, servers and their 891 catalog tools, skills, workflows and providers; keyboard shortcuts
  (F1 lists them); the interface's log with level and search, a diagnostics file (versions, the system check, the
  settings without secrets, the log) saved on this computer; the about page; the settings saved to and loaded from a
  JSON file with no key or secret; working offline (local providers and servers only); a banner with Reconnect when
  the harness cannot be reached; a screen that fails shows an error card with Try again instead of a blank window; the
  home page offers the runs that stopped during a write.
- **Setup:** MCP servers (add any stdio, HTTP or SSE server, its variables or headers and secret values, test it, declare each tool's
  effect and approval, pin the tool-list fingerprint, see drift; the owner's six servers show their real tools by
toolset from each repository's `docs/tools.md`, with a toolset switch per group, a searchable and filtered tool table,
and the declaration of any tool in a dialog), installed engineering programs (a read-only scan of
  this computer), model providers (any provider at any address, in the OpenAI-compatible or the Anthropic-compatible API style, and
  Jev for decisions; keys go to the keyring), decision models (which
  provider serves each role, local only, the policy of every decision point, release from shadow with a record),
  first-run guide, profile, system check, and settings (workspace, default mode, language).

**State: demo data, not linked.** Every screen reads and writes through `eng_ui.gateway.HarnessGateway`. The only
implementation today is `eng_ui.demo.DemoGateway`, an in-memory gateway whose values are all marked `demo-`, with the
same refusals the harness makes. No engineering value, host program, key store or harness file is touched. One part is
real: the program scan (`eng_ui.hosts`) reads the Windows registry's uninstall entries, read only; on another system it
finds nothing and the demo list stands in. A program found is shown as "not tested live" until a live acceptance
record exists (ADR-0019). Linking to the harness is a separate step, listed in
[docs/linking.md](docs/linking.md), and comes after the parallel harness work is merged.

## Run it

The short way (Windows): double-click `packages\eng-ui\eng-ui.cmd`. It syncs the locked environment and starts
the app in a native window with no gateway option. The first time, pick any project folder (مجلد المشروع) on
the first screen — an empty folder is fine, nothing is needed in it beforehand — and the app remembers it
(`projects.json` in the app's own data folder), so later starts open there on their own. The app's own settings
live in its data folder too: one `harness.toml` there, created with the harness defaults on first start and
named to every gateway by `ENG_HARNESS_CONFIG`, so Settings reads and writes that file and never a
`harness.toml` in a project folder. Your project's own files stay where they are; what the system writes for a
project goes in its `.eng` working folder inside it. If the folder you picked already holds a `harness.toml`,
Home offers once to import it into the app's settings (your file is left exactly as it is). Demo data is never
offered on a screen; it is reachable only by the developer flag `--gateway demo`.

The long way, by hand:

| Purpose | Command |
|---|---|
| Native window (needs the `native` extra) | `uv run --locked --no-sync --package eng-ui --extra native eng-ui` |
| In the browser on 127.0.0.1 | `uv run --package eng-ui eng-ui --browser` |
| Demo data (developer flag only; no screen offers it) | add `--gateway demo` |
| Harness explicitly | add `--gateway harness` (with no project folder it asks on the first screen) |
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
| `gateway.py` | The port: read models (frozen dataclasses), controls, answers, and the setup of servers, providers and decision models. |
| `demo.py` | In-memory demo runs with the same refusals the harness makes (stale approval, missing reason, field limits, unconfirmed basis). |
| `demo_system.py` | In-memory demo of servers (ADR-0037, ADR-0038), providers (spec 0009, ADR-0012), decision policy (spec 0005), profile, workspace and the system check. |
| `hosts.py` | Read-only scan of the installed engineering programs and the server that drives each. |
| `screens/` | One module per screen; each takes the context and the route parameters. |
| `app.py` | Shell (start-side bar: brand, new run, grouped navigation, what waits on you, profile; top bar: the open project, search, server states, model roles, check; the link and offline banners), routes with the error card around every screen, `main()`. |
| `security.py` | Loopback and launch-token middleware. |
| `engineering.py`, `demo_engineering.py` | Read models of a run's engineering, usage and team; the demo's computed engineering data (SI units, all marked demo). |
| `screens/run_engineering.py`, `screens/usage.py` | The engineering tabs of a run and the calculation note; the usage page. |
| `theme.py`, `tokens.json`, `static/fonts/`, `i18n.py`, `i18n_setup.py`, `i18n_engineering.py` | Colors, fonts and their usage rules; Arabic and English labels. |
| `screens/ask.py`, `screens/previews.py`, `screens/notifications.py` | The ask card; the drawing and model viewer, the sandboxed byte route and the results browser; the bell, the notification page and desktop alerts. |
| `demo_previews.py` | The demo's drawings (SVG, PNG, PDF) and model frames, all marked DEMO. |
| `skills.py`, `demo_skills.py`, `screens/skills.py`, `i18n_skills.py` | Reading and checking a skill (read only, never installed); the demo library from eng-skills at `c8ce35d` and the runs' skill loads; the skills screens and the run's skills tab; their labels. |
| `catalog.py`, `data/tool_catalog.json` | The six servers' real tools (891) by toolset, read or write, destructive or not, at the commit each was read from. |
| `projects.py`, `demo_projects.py`, `screens/projects.py` | Projects, their files and outputs; the demo projects; the projects screens. |
| `ecosystem.py`, `screens/ecosystem.py` | The platform's parts and how far the interface reaches each; the platform page. |
| `palette.py`, `screens/palette.py` | What the command palette finds (pure); the palette dialog and the keyboard shortcuts. |
| `applog.py`, `settings_file.py`, `version.py`, `screens/maintenance.py`, `i18n_workspace.py` | The interface's in-memory log, the settings file (no secrets), this copy's version; the logs, about and diagnostics; their labels. |
| `screens/_common.py` | Shared pieces: page header, card, note, state pill, the four button kinds, tables. |
