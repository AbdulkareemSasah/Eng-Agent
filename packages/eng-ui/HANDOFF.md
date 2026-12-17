# HANDOFF: eng-ui (the desktop interface)

Where to pick up the desktop interface work. Read this file, then `README.md`, `docs/linking.md` and
`docs/adr/0001-nicegui-and-pywebview.md`, then the repository's `AGENTS.md`.

- Repository: `AbdulkareemSasah/Eng-Agent`
- Branch: `claude/project-thread-nrxa23` (17 commits on top of `build/v1`; `build/v1` has moved 2 harness commits
  since, which touch no eng-ui file)
- Last commit before this file: `94b633e7`
- State: **demo data, not linked to the harness.** Every screen goes through `eng_ui.gateway.HarnessGateway`; the only
  implementation is `eng_ui.demo.DemoGateway` (in memory, all values marked demo). One part is real: the read-only scan
  of installed engineering programs (`eng_ui.hosts`).
- No pull request is open. None may be opened or merged without the owner's yes.
- Linking branch: `feat/eng-ui-harness-gateway` (from `babff326`). `eng-ui --gateway harness` selects the real gateway
  (`eng_ui.harness_link.LinkedGateway`, optional extra `eng-ui[harness]`, ADR-0002 Proposed) over lane 22's public
  harness surface. It serves runs (start, resume, pause, readers, approvals, inputs, sign-off, all bound to the hash
  the screen drew), workflows and the design basis, the shell's reads, and the setup writes through
  `eng_harness.settings` (keys in the credential store only). What the harness lacks is refused in words; the rest
  refuses with "not linked to the harness yet", and the screens show that note in place. A whole run is tested through
  the screens over `eng_harness.testing`. The demo stays the default.
- Known limit: a server argument is shown only when the engineer presses Show arguments for that server, and a value
  that names no credential (a positional secret) is then visible, since it cannot be told apart from any other value.

## Rules (the owner's, on top of AGENTS.md)

1. Do not merge into `build/v1`, `develop` or `main`, and do not open a pull request, until the owner says so.
2. Every change goes on a branch: keep working on `claude/project-thread-nrxa23`, or branch from it with a neutral,
   technical name. Never force-push.
3. No secrets, keys or client data in code, files, commits or notes.
4. Tests first: a `test(eng-ui): ...` commit, then the `feat(eng-ui): ...` commit. Commit trailer:
   `Work-Item: B-NNN (awaiting owner: desktop interface)`.
5. No new dependency without an ADR (A10). No invented engineering values (A2): demo numbers stay marked demo.
6. The gate's ratchet refuses `noqa`, `type: ignore`, `pragma` and pytest skips without an issue and expiry.
7. Do not touch protected paths (`.gate/`, contracts, test oracles, engineering content) unless the owner asks.
8. The model provider stays swappable: providers are any address in the OpenAI-compatible or Anthropic-compatible
   API style, never one named vendor.

## Commands (uv only)

```bash
uv sync
uv run eng-ui --browser                     # the app on demo data, in the browser
uv run eng-ui                               # native window (needs pywebview; Windows: WebView2)
uv run --package eng-ui --extra harness pytest packages/eng-ui/tests -q
uv run ruff format packages/eng-ui && uv run ruff check packages/eng-ui
uv run --package eng-ui --extra harness mypy packages/eng-ui/src packages/eng-ui/tests
uv run --package eng-dev-gate eng-gate check --package eng-ui
```

Expected today: 374 tests pass on `feat/eng-ui-harness-gateway` (301 on `claude/project-thread-nrxa23`). (This file
first said 289: a miscount. The tree at `25dfe25a` collects and passes 279, and the owner took 279 as the baseline;
item 5 below added 22.) Every test but `tests/test_harness_link.py` runs with `eng_harness` unimportable, so the demo
app is proven to run without the harness. The gate fails on two steps. `secrets`: see open decision 1. `imports`: on
`claude/project-thread-nrxa23`, 149 IM006 errors in other packages and none in eng-ui; on
`feat/eng-ui-harness-gateway`, also 63 eng-ui findings at `117934f0`, because eng-ui imports eng-harness (see open
decision 5).
An earlier version of this file said the linking branch had no eng-ui import findings; that was read from output
filtered for IM006 only, and was wrong. Gate steps are reported from their full output.

## What is done (on demo data)

- Shell: start-side bar with grouped navigation, a top bar with the open project, search, server states and model
  roles; Arabic (right to left) and English; light and dark; the owner's Penpot colors and fonts (fonts bundled).
- Work: home, workflows, run setup with the design basis, run view (goal, tasks, steps, the agent's thinking, the
  ask card, approval, sign-off, recovery after an interrupted write), previews of drawings and models in 3D, results,
  notifications, audit.
- Engineering tabs of a run: changes, D/C per member, drifts and limits, checks with step-by-step calculations and the
  calc note, the programs' sync and revisions, the agent's work (leader and executor), quantities and usage.
- Usage and cost per period, provider, model, role and run, with a spend limit.
- Setup: MCP servers (stdio, HTTP, SSE; secrets in the keyring; tool declarations; fingerprint pinning; the owner's
  six servers with their real 891 tools by toolset), installed programs, providers by API style, decision models and
  the agent team, skills (from eng-skills), profile, doctor, first-run guide, settings.
- Projects: create, link files in place or drop them in, missing files, runs, outputs (with sasaah-calc-note's
  `calcnote-out`), switcher in the top bar.
- Platform page (`/ecosystem`): every repository of the platform and how far the interface reaches it.
- Care: command palette (Ctrl+K), shortcuts (F1), the interface's log, a diagnostics file, about, settings file
  without secrets, offline mode, lost-link banner with Reconnect, an error card around every screen.

## What is left, in order

1. **The owner's decisions** (below). Ask; do not decide them.
2. **Process records** (`docs/linking.md` item 6): a `B-NNN` entry in `BUILD-STATUS.md` and the package's entry in
   `.gate/agents.yml`. These are protected or shared files: only when the owner asks.
3. **Linking to the harness**, once the parallel harness work is merged into `build/v1`: `docs/linking.md` items
   1 to 24, each its own work item. Start with items 1 to 4 (run layer, a real `HarnessGateway`, workflows and
   templates, settings writers). The screens should not change; only `main()` switches gateway.
4. **Gaps that need a spec or ADR first** (do not build them before the owner decides): HTTP/SSE server transports
   and the Anthropic-compatible provider style in the harness (item 5), token counts per call (spec 0009, item 15),
   leader and executor models (item 16), skills loading (item 19), running `calcnote` from the interface and linking
   `sasaah-design-core` (item 20).
5. **Review left from the critic's pass**: done on 2026-12-16 except one part. Screenshots of every screen in
   Arabic dark and English light (installed Edge, headless, Playwright run outside the project) led to the fixes in
   `tests/test_accessibility.py`: keyboard reach and roles for every click-only element, names for icon-only
   buttons, number and unit order in right-to-left tables, plain numbers without exponents, run setup offering the
   open project's model files, filter pills, the top bar, wrapping table columns and a keyboard link in every table
   row that opens something. Left: translating the demo's refusal messages is the owner's decision (today in
   English; harness text is not translated by design).
6. **Windows check** (item 7): the owner runs the native window on Windows 11 with a real run on a copy of a model.
   Host programs are driven only in the owner's session (A19).

## Open decisions for the owner

1. The gate's `secrets` step (rule `credential-assignment`) flags three commits; none holds a real secret, and each
   is fixed in the tree: `5b373833` (`demo_engineering.py:71`, a variable named like a token), `c8b075af`
   (`tests/test_harness_settings.py:250`, the test TOML's env entry named like a token, fingerprint `b845d5b842d6`)
   and `53634dda` (`HANDOFF.md:101`, this item quoting that line, fingerprint `ca11bdbc45c4`). A squash merge clears
   all three; an allow entry in `.gate/gate.yml` must list each fingerprint. Credential-looking test values and
   quotes of them are built from parts or described in words from now on.
2. ADR-0001 (NiceGUI and pywebview) is `Proposed`; the docutils license exception is already in `.gate/gate.yml` with
   his consent.
3. ADR-0027 keeps phase 1 read-only (approve, reject, sign) and ADR-0028 puts the interface in phase 2: the screens
   that write settings and the model view go beyond that.
4. Bundled font files under `static/fonts/` (OFL): whether they count as vendor files under A11.
5. Whether the interface ships as `packages/eng-ui` (today) or an `eng-harness[ui]` extra. The gate's `imports` step
   decides part of it: `uv run --package eng-dev-gate eng-gate check --all --only imports` on
   `feat/eng-ui-harness-gateway` at `117934f0` reports 63 eng-ui findings, in `src/eng_ui/harness_link.py` and the
   harness test files (each later harness test file adds its own; a first count of 82 was taken on a working tree
   that also held the uncommitted `tests/test_harness_engineering.py`, which alone adds 19):
   - IM001, 27: "eng-ui (layer 4) must not import eng-harness (layer 4)". Rule: `checks/imports.py` `_layer_ok`
     allows importing a lower layer only (or a declared layer-3 package of the same layer); a non-integer layer is
     outside the order. Both packages declare `layer = 4` in `[tool.eng-gate]`.
   - IM003, 27: "eng-harness is imported but not a declared dependency of eng-ui". Rule: the check reads
     `[project].dependencies` only; the optional `harness` extra does not count.
   - IM002, 9: "'eng_harness.runs' (and `settings`, `answers`, `server_probe`, `testing`) is not in public_modules
     of eng-harness". Rule: an import must name a module listed in the target's `public_modules`.
   Options, for the owner:
   - (a) eng-ui leaves the layer order: `packages/eng-ui/pyproject.toml` `[tool.eng-gate] layer` becomes a
     non-integer product layer; eng-harness moves from the `harness` extra into `[project].dependencies` (ADR-0002
     changes from an extra to a dependency, and the demo app then installs the harness); lane 22 adds `runs`,
     `settings`, `answers`, `server_probe` and `testing` to `public_modules` in `packages/eng-harness/pyproject.toml`.
   - (b) the interface moves into eng-harness as an `eng-harness[ui]` extra (ADR-0002 lists what moves), so its
     imports are within one package; eng-harness's `public_modules` still names the interface's public modules.
   - (c) a change to the gate's rule (protected, `tools/eng-dev-gate`).
   The gateway's code is the same under (a) and (b). Recount at `79b69caf` (after batch B), same command: 91
   findings, all in eng-ui (IM001 37, IM002 11, IM003 43, of which 6 are eng-contract, imported by batch B for the
   harness's kind models: under (a) eng-ui also declares eng-contract). Every other package has none.
6. The items in "Gaps that need a spec or ADR first" above.
7. ADR-0002 (eng-harness as the optional `harness` extra) is `Proposed`; it does not decide 5.
8. How the interface's modes (dry run, trial, production) map to the harness's `PermissionMode` and `RunClass`: no
   spec pairs them, so the linked `start_run` waits for this.
9. What an engineer signs. A sign-off in the harness binds only the preview the workflow passes to it
   (`shown_sha256` is the hash of that preview, stored as `harness.approval_preview/1`). It carries no run outcome,
   no check counts and no open items. The interface shows the request's title and the whole preview before the
   button, and says so when it holds nothing, but it cannot add what the harness does not give. Read from the source
   of the shipped workflows (`packages/eng-harness/src/eng_harness/workflows`):

   | Workflow | Sign-off preview items | What the engineer does not see there |
   |---|---|---|
   | `model_edit_cycle` (`sign_off_run`, `_finish.py`) | one item per run output (its label and result ref); one item per verdict that is not a pass (subject, check id, status; no ref) | the run outcome; how many checks passed; each exception's numbers and calculation trace (no ref on the item); open requests |
   | `isolated_footing_design` (`__init__.py`) | footing schedule, design and status (label and ref); one item per verdict that is not a pass (no ref) | the same as above; the SAFE cross-check's own result, except through those refs |
   | `footing_safe_cross_check` (SAFE stage, `_safe.py`) | no sign-off: its one approval is for writing loads and combinations to SAFE | there is no sign-off of this stage |
   | `column_design` (ETABS stage) | no sign-off request at all | the run ends with no sign-off by the engineer in the harness |
   | `column_revit_update` (`_revit.py`) | one item, "Revit column update", with the plan and read-back refs; models ETABS and Revit | the column verdicts and any exception, the read-back status, except through those refs |
   | `blank` template | a design-basis template, not a workflow: no sign-off | not applicable |

   The fix is in the workflows or the engine (for example, sign-off items for the verdict counts, each failed or
   needs-engineer check with the ref of its trace, and the open requests), and needs a spec decision. Nothing in the
   harness was changed for this.

## Decisions taken by the coordinator for the owner to confirm (2026-12-16, owner away)

- Stop choices: the gateway states the stop modes it supports (`stop_modes()`) and the run screen offers only those.
  The demo still pauses and cancels; the linked gateway only pauses, since the harness has no cancel, and refuses a
  cancel with a message that says so.
- The demo's refusal messages stay in English, as harness text is not translated by design.
- Server values: a linked server entry carries variable names only and no argument value; arguments are revealed per
  server on request, held only by the open editor, and a save keeps every value left unchanged byte-identical.
- Server secrets, profile and tool-declaration edits, re-pinning, dry run, retry and take-over stay refused when
  linked, as lane 22's gap list records.

## Trying the linked app

On your Windows machine, from a clone of this repository with the branch checked out
(`git fetch origin feat/eng-ui-harness-gateway` then `git switch feat/eng-ui-harness-gateway`), in PowerShell:

```powershell
uv sync --all-packages
$env:ENG_WORKSPACE = "D:\path\to\your\workspace"   # the folder that holds your harness.toml
uv run --package eng-ui --extra harness eng-ui --gateway harness --browser
```

Leave out `--browser` for the native window. To go back to demo data, start it without the gateway option:
`uv run --package eng-ui eng-ui --browser` (the demo needs no workspace and touches nothing).

What works when linked:
- **Runs:** the run list and each run's steps, gates and timeline. Starting a run, and its approvals, data requests
  and sign-off, are answered on the screens, each answer bound to what the screen showed. Pause and resume work.
- **A run's engineering:** the changes, verdicts with their calculation traces, drifts, design basis, design summary,
  model check and footing schedule, as the harness stored them.
- **Records:** the audit log and the report the harness wrote.
- **Setup:** servers and providers from your `harness.toml`. Server variable values are not shown; arguments only on
  "Show arguments". Editing an existing server's command, arguments and variables, providers and their keys (stored in
  the Windows credential store, never in the file), your name, the default permission mode and local-only all write
  through the harness's own writer, which keeps `harness.toml.bak` and your original file as `harness.toml.orig`.
- **Checks:** the harness doctor (without starting servers), the installed-programs scan, and about.

What says "not linked" (or is refused in words): usage and cost, the agent team, skills, previews, quantities,
creating or opening other projects, restore, retry and take-over, cancel (the harness only pauses), dry run (every
permission mode of the harness writes), server secrets, tool declarations and fingerprint pinning (reviewed edits),
and testing all servers at once. The table below lists every method.

Before your first run, mind this:
- A run started here is a real harness run in your own session: it drives your real servers and, through them, your
  host programs. Make the first try a trial run (it writes to a working copy) on a copy of a model.
- "Test" on a server starts that server once to list its tools. For etabs-mcp in `--host-mode launch` (and revit-mcp
  in launch mode) that starts the host program itself, a hidden ETABS for each test. A server that attaches to a
  running program cannot be tested from here at all, so a run cannot bind the same instance.
- The interface writes only `work_on_copy` or `approve_each_write` as the default mode. An `autonomous_logged`
  default already in your file is shown by name and left as it is until you choose another.

## The linked gateway, method by method

52 served, 7 refused in words, 39 not linked (of 98); the item is docs/linking.md's.

| Method | Item | Linked | Note |
|---|---|---|---|
| `workspace` | 1 | served |  |
| `workflows` | 3 | served |  |
| `runs` | 2 | served |  |
| `run` | 2 | served |  |
| `approval` | 2 | served |  |
| `input_request` | 2, 9 | served |  |
| `audit` | 24 | served | journal events, safe fields only |
| `settings` | 4 | served |  |
| `design_basis` | 3 | served |  |
| `report_html` | 12, 13 | served | the report the harness wrote, or why there is none |
| `previews` | 12 | not linked | the harness has no export result kind yet (item 12) |
| `preview` | 12 | not linked | the harness has no export result kind yet (item 12) |
| `start_run` | 1 | served |  |
| `run_modes` | 1 | served | dry run hidden (ADR-0007) |
| `stop_modes` | 1 | served |  |
| `request_stop` | 1 | served | pause only; cancel refused in words |
| `resume` | 1 | served |  |
| `retry_step` | 14 | not linked |  |
| `take_over` | 14 | not linked |  |
| `answer_approval` | 2 | served | bound to the hash shown |
| `answer_input` | 2, 9 | served | bound to the hash shown |
| `attach_file` | 9 | not linked |  |
| `answer_reconcile` | 9 | not linked |  |
| `sign_off` | 2 | served | bound to the hash shown; exceptions refused in words |
| `set_default_mode` | 4 | served | work_on_copy or approve_each_write only (ADR-0007) |
| `open_workspace` | 20 | not linked |  |
| `profile` | 4 | served |  |
| `save_profile` | 4 | served | the name only; a role is refused in words |
| `setup_state` | 4 | served |  |
| `finish_setup` | 4 | not linked | no field in harness.toml |
| `doctor` | 24 | served | eng_harness.doctor with no_servers |
| `servers` | 21 | served | variable names only, no argument value |
| `server` | 21 | served | variable names only, no argument value |
| `save_server` | 4 | served | edits an existing stdio section; new, remote and headers refused in words |
| `remove_server` | 4 | served |  |
| `reveal_server_args` | 4 | served | on Show arguments only |
| `set_server_enabled` | 4 | refused in words |  |
| `set_server_secret` | 5 | refused in words |  |
| `delete_server_secret` | 5 | not linked |  |
| `test_server` | 4 | served | on the button only; attach-mode servers refused before any process |
| `declare_tool` | 4, 21 | refused in words |  |
| `set_server_toolsets` | 21 | refused in words |  |
| `pin_fingerprint` | 4 | refused in words |  |
| `check_servers` | 8, 21 | refused in words | each server is tested from its own page |
| `programs` | 4 | served | eng_ui.hosts, this computer only |
| `scan_programs` | 4 | served | eng_ui.hosts, this computer only |
| `notices` | 8 | served | open requests of readable runs |
| `mark_read` | 8 | served |  |
| `notify_prefs` | 8 | served |  |
| `set_notify_prefs` | 8 | served |  |
| `providers` | 4 | served | whether a key is set (key_status), never the key |
| `save_provider` | 4, 5 | served | edits an existing provider; new and Anthropic-style refused in words |
| `remove_provider` | 4 | served |  |
| `set_key` | 4 | served |  |
| `delete_key` | 4 | served |  |
| `test_provider` | 4 | served |  |
| `decisions` | 4 | served |  |
| `assign_role` | 4 | served | only the role that already holds it; moving refused in words |
| `set_local_only` | 4 | served |  |
| `set_point_policy` | 4 | not linked | no field in harness.toml: policies live in the workflows |
| `release_point` | 4 | refused in words |  |
| `return_to_shadow` | 4 | not linked |  |
| `run_engineering` | 13 | served | kinds with a payload model, copied; absent kinds absent; statuses as given |
| `restore_revision` | 14 | not linked |  |
| `usage` | 15 | not linked |  |
| `prices` | 15 | not linked |  |
| `set_price` | 15 | not linked |  |
| `clear_price` | 15 | not linked |  |
| `budget` | 15 | not linked |  |
| `set_budget` | 15 | not linked |  |
| `period_start` | 15 | not linked |  |
| `team` | 16 | served |  |
| `set_team` | 16 | not linked |  |
| `skills` |  | not linked |  |
| `skill` |  | not linked |  |
| `skill_file` |  | not linked |  |
| `add_skill` |  | not linked |  |
| `set_skill_enabled` |  | not linked |  |
| `set_skill_links` |  | not linked |  |
| `remove_skill` |  | not linked |  |
| `validate_skill` |  | not linked |  |
| `validate_skills` |  | not linked |  |
| `skill_loads` |  | not linked |  |
| `projects` | 20 | served | the workspace is the one project |
| `project` | 20 | served |  |
| `active_project` | 20 | served |  |
| `create_project` | 20 | not linked |  |
| `open_project` | 20 | not linked |  |
| `link_project_file` | 20 | not linked |  |
| `add_project_file` | 20 | not linked |  |
| `unlink_project_file` | 20 | not linked |  |
| `forget_project` | 20 | not linked |  |
| `connection` | 22 | served |  |
| `reconnect` | 22 | served |  |
| `set_offline` | 22 | not linked |  |
| `export_settings` | 23 | not linked |  |
| `import_settings` | 23 | not linked |  |
| `about` | 24 | served |  |

Quantities, alternatives, Revit warnings, SAFE settlement and the tool-call oplog have no public payload model in the harness yet, so `run_engineering` shows them as absent.

## Where things are

| Path | What |
|---|---|
| `src/eng_ui/gateway.py` | The port every screen uses; the contract a real harness gateway implements. |
| `src/eng_ui/demo*.py` | The demo gateway and its seeded data. |
| `src/eng_ui/app.py` | Shell, routes (`SCREENS`, each wrapped by `guarded`), `main()`. |
| `src/eng_ui/screens/` | One module per screen. |
| `src/eng_ui/i18n*.py` | Labels, Arabic and English; every key has both. |
| `src/eng_ui/catalog.py`, `data/tool_catalog.json` | The six servers' real tools at the commits named in the file. |
| `docs/linking.md` | Every step to link the interface to the harness. |
| `tests/` | NiceGUI user-simulation tests; `test_workspace.py` crawls every route. |
