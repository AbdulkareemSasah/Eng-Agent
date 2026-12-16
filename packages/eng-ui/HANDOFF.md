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
app is proven to run without the harness. The gate fails on two things that are not eng-ui's:
`imports` (149 IM006 errors in other packages, none in eng-ui) and `secrets` (see open decision 1).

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
5. Whether the interface ships as `packages/eng-ui` (today) or an `eng-harness[ui]` extra.
6. The items in "Gaps that need a spec or ADR first" above.
7. ADR-0002 (eng-harness as the optional `harness` extra) is `Proposed`; it does not decide 5.
8. How the interface's modes (dry run, trial, production) map to the harness's `PermissionMode` and `RunClass`: no
   spec pairs them, so the linked `start_run` waits for this.

## Decisions taken by the coordinator for the owner to confirm (2026-12-16, owner away)

- Stop choices: the gateway states the stop modes it supports (`stop_modes()`) and the run screen offers only those.
  The demo still pauses and cancels; the linked gateway only pauses, since the harness has no cancel, and refuses a
  cancel with a message that says so.
- The demo's refusal messages stay in English, as harness text is not translated by design.
- Server values: a linked server entry carries variable names only and no argument value; arguments are revealed per
  server on request, held only by the open editor, and a save keeps every value left unchanged byte-identical.
- Server secrets, profile and tool-declaration edits, re-pinning, dry run, retry and take-over stay refused when
  linked, as lane 22's gap list records.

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
