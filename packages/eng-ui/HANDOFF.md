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
- No pull request is merged. A draft pull request may be opened; a merge needs the coordinator's go by number, green
  CI and the reviewer's clearance (owner's delegation of 2026-12-17), and the gate change below needs the owner.
- Branch: `lane/23-desktop-interface`, a re-cut of `feat/eng-ui-harness-gateway` (tree of `f9545f4d` for
  `packages/eng-ui`, plus the packaging change of ADR-0002). It starts from `lane/22-engine-settings` with
  `lane/22-testing-kit` and `build/v1` merged in. The old branches `claude/project-thread-nrxa23` and
  `feat/eng-ui-harness-gateway` stay, unchanged.
- **The gate's product profile** (the owner's step; the gate is protected and a checker change is not taken under
  the delegation): done, #792 (`gate/product-profile`) was merged into `build/v1` on 2026-12-17. It adds a
  `product` profile outside the numbered layers. In `tools/eng-dev-gate/src/eng_dev_gate/config/floors.py`, one more
  `FLOORS` entry:
  `"product": Floor("product", 85, 75, False),`
  and in `tools/eng-dev-gate/src/eng_dev_gate/config/package_config.py`, `"product"` added to the `profile` literal:
  `profile: Literal["contract", "server", "codes", "harness", "tool", "product"]`.
  #792 also makes `checks/imports.py` refuse any import of a product package, and adds tests; its
  `test_existing_profiles_unchanged` accepts eng-ui as absent, `("harness", 4)` or `("product", "product")` (head
  `8a1e1379`), so #792 and this branch merge in either order. eng-ui then sets, in its own `[tool.eng-gate]`,
  `profile = "product"` and `layer = "product"`: done on this branch, in one commit that touches only
  `packages/eng-ui/pyproject.toml`. Checked on 2026-12-17 with #792 at `8a1e1379`: the `imports` step passes with no
  findings, and the gate's `test_config.py` and `test_imports.py` pass (84). Before it, as a harness package at
  layer 4, eng-ui had 38 IM001 findings and nothing else.
- Linking: `eng-ui --gateway harness` selects the real gateway (`eng_ui.harness_link.LinkedGateway`, ADR-0002
  Accepted: eng-harness and eng-contract are runtime dependencies) over lane 22's public harness surface. It serves
  runs (start, resume, pause, readers, approvals, inputs, sign-off, all bound to the hash
  the screen drew), workflows and the design basis, the shell's reads, and the setup writes through
  `eng_harness.settings` (keys in the credential store only). What the harness lacks is refused in words; the rest
  refuses with "not linked to the harness yet", and the screens show that note in place. A whole run is tested through
  the screens over `eng_harness.testing`. The demo is reachable only by the explicit developer flag `--gateway demo`
  (lane 15 below): no screen offers it by choice.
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
uv run --package eng-ui pytest packages/eng-ui/tests -q
uv run ruff format packages/eng-ui && uv run ruff check packages/eng-ui
uv run --package eng-ui mypy packages/eng-ui/src packages/eng-ui/tests
uv run --package eng-dev-gate eng-gate check --package eng-ui
```

Expected today: 444 tests pass on `lane/23-desktop-interface` (443 on `feat/eng-ui-harness-gateway` at `f9545f4d`,
plus the test that eng-harness and eng-contract are declared dependencies). (This file first said 289: a miscount. The
tree at `25dfe25a` collects and passes 279, and the owner took 279 as the baseline.) Every test but the
`tests/test_harness_*.py` files runs with `eng_harness` unimportable, so the demo app is proven to run without the
harness. With the product profile the gate's `imports` step has no eng-ui finding (before it, 38 IM001); no IM002 or
IM003 is left. The `secrets` step has nothing to flag on this branch's own
commits (decision 1).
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

1. **The decisions** (below): taken on 2026-12-17 under the owner's delegation, except the gate change, which is the
   owner's alone, and decision 9.
2. **Process records** (`docs/linking.md` item 6): a `B-NNN` entry in `BUILD-STATUS.md` and the package's entry in
   `.gate/agents.yml`. These are protected or shared files: only when the owner asks.
3. **Linking to the harness**, once the parallel harness work is merged into `build/v1`: `docs/linking.md` items
   1 to 24, each its own work item. Start with items 1 to 4 (run layer, a real `HarnessGateway`, workflows and
   templates, settings writers). The screens should not change; only `main()` switches gateway.
4. **Gaps that need a spec or ADR first** (they stay unbuilt: decided by the coordinator under the owner's delegation
   of 2026-12-17, the owner may reverse it; do not build them before a spec or ADR): HTTP/SSE server transports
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

## Decisions

Taken on 2026-12-17. Each one marked so was decided by the coordinator under the owner's delegation of 2026-12-17,
the owner may reverse it.

1. The gate's `secrets` step (rule `credential-assignment`) flagged three commits of `feat/eng-ui-harness-gateway`:
   `5b373833`, `c8b075af` and `53634dda`. None held a real secret, and the tree was already fixed. **Decided** (by
   the coordinator under the owner's delegation of 2026-12-17, the owner may reverse it): no allow entry in
   `.gate/gate.yml`; the work is re-cut on `lane/23-desktop-interface` in a few new commits, none of which holds the
   three flagged lines, and the old branches stay as they are. Credential-looking test values and quotes of them are
   built from parts or described in words.
2. ADR-0001 (NiceGUI and pywebview). **Decided** (by the coordinator under the owner's delegation of 2026-12-17, the
   owner may reverse it): Accepted. The docutils license exception in `.gate/gate.yml` was the owner's own decision of
   2026-12-16; this branch carries that entry unchanged from `feat/eng-ui-harness-gateway`.
3. ADR-0027 keeps phase 1 read-only, and the setup screens and the model view go beyond that. **Decided** (by the
   coordinator under the owner's delegation of 2026-12-17, the owner may reverse it): eng-ui is phase 2 per ADR-0028
   and may live in `build/v1`; the linked gateway stays opt-in behind `--gateway harness`, the demo the default.
4. Bundled font files under `static/fonts/`. **Decided** (by the coordinator under the owner's delegation of
   2026-12-17, the owner may reverse it): they are third-party files under A11, kept in the repository (the owner's
   decision of 2026-12-16). Checked on 2026-12-17: each family has its SIL OFL 1.1 text beside it
   (`OFL-IBM-Plex-Sans-Arabic.txt`, `OFL-IBM-Plex-Mono.txt`, `OFL-Source-Serif-4.txt`, each the full license with
   its copyright line), `static/fonts/README.md` names the source and license of every file, and the gate's
   `licenses` step passes.
5. How the interface ships. **Decided** (by the coordinator under the owner's delegation of 2026-12-17, the owner may
   reverse it): option (a), recorded in ADR-0002 (Accepted). eng-ui stays its own package above the harness;
   eng-harness and eng-contract are runtime dependencies in `[project].dependencies`; every `eng_harness` import
   stays in `eng_ui.harness_link`, loaded only when the harness gateway is chosen; the demo stays the default and is
   tested without the harness. The gate's `imports` step, from its full output
   (`uv run --package eng-dev-gate eng-gate check --all --only imports`) on this branch: 38 IM001 findings, all in
   eng-ui ("eng-ui (layer 4) must not import eng-harness (layer 4)", 15 in `src/eng_ui/harness_link.py`, 23 in the
   test files), no IM002 (lane 22 listed the modules in `public_modules`), no IM003 (the dependencies are declared),
   none in any other package. No change inside eng-ui can clear IM001: the gate's profiles are contract, server,
   codes, harness and tool, with layers 1 to 4 and `tool`; `_layer_ok` refuses a layer-4 package importing layer 4,
   and refuses any import from a `tool` package. The gate needed a `product` profile: #792, merged on 2026-12-17; eng-ui
   now declares `profile = "product"` and `layer = "product"`, and the step has no eng-ui finding.
6. The items in "Gaps that need a spec or ADR first" above. **Decided** (by the coordinator under the owner's
   delegation of 2026-12-17, the owner may reverse it): they stay unbuilt.
7. ADR-0002. **Decided** (by the coordinator under the owner's delegation of 2026-12-17, the owner may reverse it):
   rewritten for option (a) of decision 5 and Accepted (`docs/adr/0002-eng-ui-above-the-harness.md`; the Proposed
   version named eng-harness as an optional extra).
8. How the interface's modes map to the harness's `PermissionMode` and `RunClass`. Settled by eng-harness ADR-0007
   (interface run modes), Accepted by the coordinator under the owner's delegation of 2026-12-17 (lane 22): `trial`
   writes to a working copy, `production` asks approval for each write, and `autonomous_logged` is never
   reached from the interface. The linked `start_run` follows it (`interface_run_settings` in eng-harness).
9. What an engineer signs. Not decided on 2026-12-17: it stays open, for a spec decision on the harness side.
   A sign-off in the harness binds only the preview the workflow passes to it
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
- Server secrets, profile and tool-declaration edits, re-pinning and dry run stay refused when linked, as lane 22's
  gap list records. Retry and take-over are linked (see "Decided for v1" below).

## Decided for v1, owner may change

- SAFE first bind (lane 18, night item 2): a run's SAFE host port opens the run's known `.FDB` on the instance it
  launched the first time the model is located (spec 0017 AC6: runs open files only on instances they launched); a
  bound instance that died is never reopened implicitly. Found by the footing walk over the fake server processes.
- SAFE launch adoption (lane 18): when the server already started its SAFE before the run's first launch, the run
  adopts the instance the server names only if it started at or after that server process; an instance the engineer
  opened by hand before is refused as before (CONFLICT). Unproven on a real SAFE: only the owner's machine shows it.
- Footing walk (lane 18): `packages/eng-harness/tests/fakes/footing_walk.py` writes the walk's harness.toml with
  `[servers.etabs_mcp]`/`[servers.safe_mcp]` sections for the synthetic fakes (wiring agreed with lane 22); synthetic
  test inputs only, never a project's values; `tests/fakes/README-footing-walk.md` says how to open it in the app.
- Layout (owner's order of 2026-12-17, like the agent desktop apps): the side bar holds New run, Home, Projects,
  Results, the runs (waiting ones first) and one Settings entry; everything that configures is a section of Settings
  (`_SETTINGS` in `app.py`, a section the gateway refuses as not linked is not listed); anything about one run is
  inside the run. The app opens on the run waiting on the engineer, else the latest run. A new screen follows the
  same rule; the side bar grows only by the owner's choice.
- Decision points in the first real runs: the engineer answers them. A decision model answers in shadow over the
  OpenAI-compatible style (39386d62, d430b2be); the engineer decides; the Anthropic style does not answer yet. The app
  says so on the Decision models page and shows the model's suggestion at the decision point. Decided by the coordinator.
- Done (lane 22): the decision role's wire format over the OpenAI-compatible style, one JSON answer with the choice, a
  confidence and the reason, validated against the point's options and refused in words when malformed; a model
  answering through it runs in shadow only until the owner releases the point. Decided by the coordinator.

- Retry a failed step: the run resumes from its journal (`runs.resume_run`) and the engine decides what reruns; an
  ended run (completed or failed) is refused in words, since the harness reruns nothing there. Agreed with lane 22;
  the harness has no per-step retry call.
- Take over a step: the run is asked to pause at its next safe point (`runs.request_stop`, origin `interface`); the
  engineer then works by hand on the working copy and resumes the run when done. Agreed with lane 22; no new call.
- Restore a model revision: refused in words. Putting a saved revision back writes the model file, and the harness
  does it only itself, when it resumes a run whose program stopped. Agreed with lane 22.
- A file for an answer: a data request's path field (`format: path`, a workflow's `PurePath`) is shown as a file
  field; the upload is saved under `runs/<run>/attachments/<request>/` with only its own name, and the answer names
  that saved file. The engineer's original file is never touched.
- "Did the write reach the model?": the harness asks it as a question on the ask card, bound to the question's hash,
  so the separate reconcile button refuses in words and points there.
- Previews: the harness exports no drawing or model view as a result yet, so the list is empty, not "not linked";
  the previews tab shows no previews.
- Skills: the linked app keeps the engineer's skills under the workspace. A folder on this computer is read in
  place; an uploaded SKILL.md is saved as `<workspace>/skills/<name>/SKILL.md`; the list with each skill's enabled
  state, workflows and roles is `<workspace>/skills/skills.json`. A new skill starts disabled. A repository is not
  fetched (no network from the interface): clone it and add the folder. The harness does not load skills into a run
  yet, so the loads list is empty; the eng-ui checks (front matter, size, servers and programs named) apply as in
  the demo, and the harness itself never reads these files yet.
- A new model provider: it takes the language-model role when it names an output token limit, else the decision
  role (a TypeSafe provider is always the decision model). The harness holds one provider per role, so a taken role
  is refused; its key is stored under a `key_ref` named after the provider, only in the credential store.
- Moving a provider between roles: allowed into a free role only. A language model needs an output token limit, so a
  decision provider without one is refused rather than given an invented limit; the limit is dropped on the way back.
- Decided for v1, owner may change — Ready-made providers (lane 18 P1): Settings > Model providers starts with
  presets already set up — Anthropic first, then OpenAI, OpenRouter, DeepSeek, Google Gemini, xAI, Mistral and
  Groq — each prefilled with its base URL, API style, request timeout and how its key authenticates (the facts
  are copied to `docs/provider-apis.md` with their source URLs), plus one Custom entry (مخصص) with today's full
  form. The engineer only pastes the key, which goes only to the Windows credential store; the preset picker is
  at the top of the Add provider page, model ids and raw URLs stay behind Details, and no model id is in code,
  defaults or tests outside fake transports and the demo's marked demo list.
- Decided for v1, owner may change — Model listing (lane 18 P1): after the key, the app fetches the models the
  key can use from the provider's own listing endpoint (the harness catalog's `list_models`, Anthropic paginated
  by `has_more`/`last_id`); the list is cached for a few minutes per provider and Refresh fetches it again. A
  refusal or an unreachable endpoint comes back in words (a fixed code, no remote text), never a crash; a
  provider whose listing endpoint the docs do not give (xAI) is tried at its OpenAI-compatible `/models` and
  refused in words when that fails.
- Decided for v1, owner may change — Reasoning levels (lane 18 P1): Anthropic, OpenRouter and DeepSeek report
  thinking/reasoning levels per model in the listing; OpenAI, Google Gemini, xAI, Mistral and Groq do not, so
  the screen offers each one's documented levels, marked as documented (the provider may refuse some, and the
  refusal comes back in words). The chosen level is saved as `[providers.llm] reasoning_effort` and sent as
  Anthropic adaptive thinking with `output_config.effort`, as `reasoning_effort` for the OpenAI style, or as
  OpenRouter's `reasoning: {effort}` form; unset sends nothing new. No model is preselected unless the endpoint
  itself marks one recommended (Anthropic marks none, so none is preselected there).
- Decided for v1, owner may change — No temperature to Anthropic-style providers (lane 18 P2): the Anthropic-style
  request sends no `temperature` (nor `top_p`/`top_k`), because Anthropic's current docs say its current models
  refuse sampling parameters with a 400 (https://platform.claude.com/docs/en/models/opus-5-5/migration-guide); spec
  0009 section 4.7's temperature 0 remains for the OpenAI style only.
- Decided for v1, owner may change — Every provider refusal on screen says what to do (lane 18 P2): on
  `/providers` a refusal shows its `perr.<code>` words and then a `pfix.<code>` line saying what to do (paste the
  key again and press Test, press Refresh, or type the model id through Custom), on the preset flow's Test and
  Refresh and on a saved provider's card and page alike; no English gateway sentence reaches those notifications.
- Decided for v1, owner may change — A refused reasoning level (lane 18 P2): a provider's refusal of a request
  with a level set (its 400, `http_status`) is reported in the conversation as the provider's refusal with the
  chosen thinking level as the likely cause, pointing to another level or no level in Settings > Model providers;
  the provider's own text is never shown, so the app cannot be sure it was the level.
- The Anthropic-compatible style: refused with the way to reach it. The harness speaks the OpenAI-compatible style
  only; Anthropic also serves that style at https://api.anthropic.com/v1/. A Messages-API client is for after v1.
  (Superseded for the language-model role by lane 22 and, for the preset flow, lane 18 P1 above.)
- The run screen's "Servers" strip (shown only when the run has servers) carries one chip per `[servers.<name>]`
  section the run spans, naming the section and its adapter; the linked gateway keeps the sections whose
  `host_key` the journal names (a tool step or a `model_bound`), or every section when none appears.
- A step's server label is found by the step's journal `host_key`: the section with that `host_key` names it, and
  only tool steps carry one.
- When no section, or several sections, claim a step's `host_key`, the label is the `host_key` itself.
- Readiness before a run: the New run screen lists what the run needs as the gateway reports it (a provider in each
  role, each server of the workflow and its last test in this session, the engineer's name, the workspace), each
  missing item linking to its Settings page. Start is enabled only when `start_refusal` (the harness's own
  `check_start` and the checks before it) returns nothing; its refusal is shown in words. A server test result is
  kept for the session only.
- Server secrets (lane 18 D4): a secret value lives only in the system credential store, under
  `server/<section>/<variable>`; `harness.toml` records the variable's name alone in the section's `secret_env`.
  At launch the harness reads each stored value into the server's environment, and a missing one refuses the
  launch naming the variable, never a value. On the `/connectors` card the names show as stored or missing, the
  value is typed into a password field that clears on store, and is never shown again.
- The fingerprint pin (lane 18 D4): "Pin current tools" on the `/connectors` card starts the server once as a
  test does and writes the fingerprint of the tools it serves as the section's `tool_fingerprint_pin`.
  That pin replaces the packaged allowlist fingerprint in the build check and in doctor's tool-list rows, and
  doctor says the pin is in use. The card's Details expander shows the pin beside the packaged fingerprint and
  whether the two match; a switched-off server is refused in the same words as for testing.
- Lane 15 (any folder is a project; automatic gateway choice): `--gateway` has no fixed default (None = automatic;
  `eng_ui.launch.choose_start`). Explicit `--gateway demo` or `--gateway harness` still wins. Automatic uses
  `ENG_WORKSPACE` when set, else the most recently opened known project whose folder still exists, and the harness
  starts on that folder either way: nothing is needed in it beforehand and the app never requires or creates
  `harness.toml` there. With neither, the plan asks; `--gateway harness` with no folder asks too. No case leads to
  the demo by itself: the demo gateway is reachable only by the explicit developer flag `--gateway demo`, with no
  first-screen button and no Settings entry for it.
- Lane 15 (the app owns one configuration): `<app data folder>/harness.toml` (app_data_folder in `project_folders`;
  `ENG_UI_HOME`, else `LOCALAPPDATA\eng-ui` or the XDG state folder), created with the harness defaults on first
  start (through `eng_harness.settings`, checked with `eng_harness.runs.load_config`). Every LinkedGateway the app
  builds gets `ENG_HARNESS_CONFIG` pointing at that file, so servers, providers, engineer name and modes are read
  from and written to the app's own file from Settings. The owner's own `harness.toml` files are never written.
- Lane 15 (the `.eng` working folder; the main folder is the engineer's): an empty folder is a normal start. The
  project's working folder is `<project>/.eng`, created on first use (only when something is written); everything
  the system writes for a project goes there: the project file (`<project>/.eng/eng-project.json`; an old
  `<project>/eng-project.json` is read, copied to the new place and left untouched), conversations
  (`project_folders.conversations_path(folder)`), run folders and journals — `ENG_WORKSPACE` for the project is
  `<project>/.eng`. The main folder is read only: the only write into it is a file the engineer asks to have there
  (`add_project_file`, named in the confirmation text "<name> will be copied into <folder>" before it happens);
  linked files stay where they are, and dropped files (DXF, EDB, FDB, PDF, images, spreadsheets) are just files.
- Lane 15 (the workspace fallback): when the harness refuses `<project>/.eng` as a workspace (`resolve_workspace`
  raises, e.g. a synced or network folder; a path with Arabic letters is checked the same way), `ENG_WORKSPACE`
  is `<app data folder>/workspaces/<project id>` instead, one plain line on Home and on the project page says the
  project's runs are kept in the app's data folder because the harness does not accept that folder (naming the
  harness's reason), and the project's own files stay in the project folder as before.
- Lane 15 (the one-time import): when a `harness.toml` exists in the chosen project folder or in the previously
  remembered workspace and the app's own file was just created with defaults (or holds no servers and providers),
  Home offers once (Import / Not now; the answer is remembered per source file in the app data folder) to import
  it: Import backs the app's file up as `harness.toml.bak` in the app data folder and copies the source's content
  into it; the source file is never written.
- Lane 15 (the first folder screen): route `/start` is shown first when the plan is "ask" (the demo gateway behind
  it, `ctx.demo` True until the engineer chooses, but nothing demo is offered there). The engineer types or browses
  to any folder (مجلد المشروع) and presses the one primary Open; the folder is remembered in `projects.json` in the
  app's own data folder via `project_folders.open_workspace_folder` and passed to the LinkedGateway as
  `ENG_WORKSPACE` in its environ. With a remembered project the app opens straight to Home on the harness gateway.
- Lane 15 (the launcher): `packages/eng-ui/eng-ui.cmd` (double-clicked on Windows) goes to the repository root, runs
  `uv sync --locked --all-packages --extra native` quietly (stopping with a plain message when uv is missing or the
  sync fails), then `uv run --locked --no-sync --package eng-ui --extra native eng-ui` with no gateway option.
- Lane 15 (no pop-up in its own conversation): while the conversation `/c/<conversation_id>` is open, a request
  from that conversation's run raises no pop-up and no desktop alert; it still counts as unread.
- Lane 15 (no placeholder name): an empty profile name is asked once in the thread with one plain card and saved
  to the profile on submit; it is never shown as a placeholder name.
- Decided for v1, owner may change — Test all (lane 18 D5): "Test all" on `/connectors` tests one after
  another only the enabled servers whose test starts no host program (the same decision the card's test
  note reads); a launch-mode or attaching server and a switched-off server are never started.
- Decided for v1, owner may change — Test all: each server that is tested goes through `test_server`
  itself, so its result is kept for the session as a single test's is; a refusal while testing one server
  becomes that server's error status instead of stopping the others.
- Decided for v1, owner may change — Test all: every server gets one status on its card; the untested
  ones show their one plain reason (which program their test would start, the attach refusal, or that
  they are switched off) with a pointer to that card's own Test button, whose test may still start the
  host program on the engineer's own request.
- Decided for v1, owner may change — Declare a tool (lane 18 D5): only a generic-mcp section takes a
  declaration, written in `harness.toml` as `[servers.<name>.declared_tools.<tool>]` through the
  harness's settings writer; the packaged profile file is never edited, and every other adapter keeps
  the refusal in words (its allowlist is packaged and reviewed).
- Decided for v1, owner may change — Declare a tool: a declared tool merges onto the profile only in the
  safer direction: `read` may become `write`, never the reverse, and `confirm` may only rise
  (`never` < `owned` < `approved` < `host_dialog`); a looser declaration is refused when written and
  ignored with a warning when found in a file, and a tool the profile does not know is served as declared.
- Decided for v1, owner may change — Declare a tool: declared tools join the fingerprint check's tool
  set (the build check, doctor and the probe filter the live list by the merged profile), so a section
  that declares a new tool matches only its `tool_fingerprint_pin` until one is pinned from the live
  list; on `/connectors` only a generic server's card shows the declared tools and the declaration form.
- Lane 15 (the live run page): polling stops when the run ends or is paused, and Resume pressed on the run page
  starts it again; a run that is running or waiting on the engineer keeps polling, so a new request appears
  without a reload.
- Lane 15 (the current step): the elapsed time counts up from the step's journaled start only (its
  `step_started` time, copied from the journal); when that time is not known, no elapsed time is shown.
- Lane 15 (the Activity tab): one timeline merges the run's tool calls, program messages and audit entries,
  newest first, each in words; the raw arguments, result JSON and ids stay behind a Details expander per entry.

## Trying the linked app

On your Windows machine, from a clone of this repository with the branch checked out
(`git fetch origin lane/23-desktop-interface` then `git switch lane/23-desktop-interface`), the short way is to
double-click `packages\eng-ui\eng-ui.cmd`. It syncs the locked environment and starts the app in a native window
with no gateway option and no environment variables. The first time, pick any project folder once (مجلد المشروع)
on the first screen — an empty folder is fine; nothing is needed in it beforehand. It is remembered (in
`projects.json` in the app's own data folder), so later starts open there on their own. The app's own settings
live in its data folder: one `harness.toml` there, created with the harness defaults on first start and named to
every gateway by `ENG_HARNESS_CONFIG`, so Settings reads and writes that file and never a `harness.toml` in a
project folder. What the system writes for a project goes in its `.eng` working folder inside the project folder
(runs, journals, the project file); the folder itself is read only apart from files you drop in. If the folder you
picked already holds a `harness.toml`, Home offers once to import it into the app's settings (Import backs the
app's file up as `harness.toml.bak`; your file is never written). Demo data is reachable only by the developer
flag `--gateway demo`; no screen offers it.

The long way, by hand, in PowerShell:

```powershell
uv sync --all-packages
$env:ENG_WORKSPACE = "D:\path\to\your\project"   # any project folder; it need not hold harness.toml
uv run --package eng-ui eng-ui --gateway harness --browser
```

Leave out `--browser` for the native window. To go back to demo data, add `--gateway demo` explicitly:
`uv run --package eng-ui eng-ui --gateway demo --browser` (the demo needs no workspace and touches nothing).
Leaving the gateway option out chooses automatically: the project folder above, else the remembered one, else the
first screen asks for a folder.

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

Also linked: retry of a failed step (the run resumes), take-over (the run pauses at a safe point), a file for a path
answer (saved in the run folder), and previews (none yet, since the harness exports none).

What says "not linked" (or is refused in words): team presets beyond single, quantities,
restoring a revision, cancel (the harness only pauses), dry run (every
permission mode of the harness writes). The table below lists every method.

Before your first run, mind this:
- A run started here is a real harness run in your own session: it drives your real servers and, through them, your
  host programs. Make the first try a trial run (it writes to a working copy) on a copy of a model.
- "Test" on a server starts that server once to list its tools. For etabs-mcp in `--host-mode launch` (and revit-mcp
  in launch mode) that starts the host program itself, a hidden ETABS for each test. A server that attaches to a
  running program cannot be tested from here at all, so a run cannot bind the same instance.
- The interface writes only `work_on_copy` or `approve_each_write` as the default mode. An `autonomous_logged`
  default already in your file is shown by name and left as it is until you choose another.

## The linked gateway, method by method

97 served, 3 refused in words, 0 not linked (of 100); the item is docs/linking.md's.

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
| `previews` | 12 | served | the empty list: the harness exports no drawing or model view yet |
| `preview` | 12 | served | none, as `previews` |
| `start_run` | 1 | served |  |
| `run_modes` | 1 | served | dry run hidden (ADR-0007) |
| `stop_modes` | 1 | served |  |
| `request_stop` | 1 | served | pause only; cancel refused in words |
| `resume` | 1 | served |  |
| `retry_step` | 14 | served | resumes the run (`runs.resume_run`); an ended run is refused, nothing reruns |
| `take_over` | 14 | served | pauses the run at its next safe point (`runs.request_stop`) |
| `answer_approval` | 2 | served | bound to the hash shown |
| `answer_input` | 2, 9 | served | bound to the hash shown |
| `attach_file` | 9 | served | a path field's file, saved in the run folder; the answer names it |
| `answer_reconcile` | 9 | refused in words | asked by the harness on the question card, bound to its hash |
| `sign_off` | 2 | served | bound to the hash shown; exceptions refused in words |
| `set_default_mode` | 4 | served | work_on_copy or approve_each_write only (ADR-0007) |
| `open_workspace` | 20 | served | an existing folder becomes `ENG_WORKSPACE` and a known project |
| `profile` | 4 | served |  |
| `save_profile` | 4 | served | the name only; a role is refused in words |
| `setup_state` | 4 | served |  |
| `finish_setup` | 4 | served | stores nothing; setup is already done when linked |
| `doctor` | 24 | served | eng_harness.doctor with no_servers |
| `servers` | 21 | served | variable names only, no argument value |
| `server` | 21 | served | variable names only, no argument value |
| `save_server` | 4 | served | edits an existing stdio section, or adds a new one (adapter and defaults filled, build pin read from its checkout); remote and headers refused in words |
| `remove_server` | 4 | served |  |
| `reveal_server_args` | 4 | served | on Show arguments only |
| `set_server_enabled` | 4 | served | the `enabled` switch; off writes `enabled = false`, on removes the key |
| `set_server_secret` | 5 | served | value in the credential store (`server/<section>/<variable>`), name only in `secret_env`; a name already in `env` is refused |
| `delete_server_secret` | 5 | served | deletes the stored value and removes the name from `secret_env` |
| `test_server` | 4 | served | on the button only; attach-mode servers refused before any process |
| `declare_tool` | 4, 21 | served | generic-mcp sections only, written in `harness.toml` (`declared_tools`); other adapters refused in words |
| `set_server_toolsets` | 21 | served | written the way the adapter keeps them; `core` stays on; a server with no toolsets setting is refused in words |
| `pin_fingerprint` | 4 | served | starts the server once as `test_server` does, writes its live tool-list fingerprint as `tool_fingerprint_pin`; a switched-off server is refused as for testing |
| `check_servers` | 8, 21 | served | tests only servers whose test starts no host program; the others carry their reason |
| `programs` | 4 | served | eng_ui.hosts, this computer only |
| `scan_programs` | 4 | served | eng_ui.hosts, this computer only |
| `notices` | 8 | served | open requests of readable runs |
| `mark_read` | 8 | served |  |
| `notify_prefs` | 8 | served |  |
| `set_notify_prefs` | 8 | served |  |
| `providers` | 4 | served | whether a key is set (key_status), never the key |
| `save_provider` | 4, 5 | served | edits a provider, or adds one to a free role; an Anthropic-compatible provider writes `style = "anthropic"`, an OpenAI-compatible one writes `style` only when the table already has one; a language-model draft's `reasoning_effort` writes `[providers.llm] reasoning_effort` |
| `remove_provider` | 4 | served |  |
| `set_key` | 4 | served |  |
| `delete_key` | 4 | served |  |
| `test_provider` | 4 | served | the linked check (`check_providers`) for every kind, Anthropic-compatible included; a preset not yet saved is tested by listing its models with the stored key |
| `provider_presets` | 4 | served | the harness catalog's ready-made providers, Anthropic first; the demo mirrors the same table |
| `list_provider_models` | 4 | served | the provider's own listing endpoint with the stored key, cached a few minutes per provider; Refresh bypasses the cache; a refusal comes back in words |
| `decisions` | 4 | served | shows `decisions.wire_not_built` when linked (`decision_wire_built` is False) |
| `assign_role` | 4 | served | moves a provider to a free role; a taken role, or a language model without a token limit, refused in words |
| `set_local_only` | 4 | served |  |
| `set_point_policy` | 4 | served | a stricter-only override in `[decisions.point_policies]` over the workflow's policy; a looser one is refused in words |
| `release_point` | 4 | served | basis `owner` with the engineer's written record at the point's current version; verified again at each run |
| `return_to_shadow` | 4 | served | removes the point's release entry |
| `run_engineering` | 13 | served | kinds with a payload model, copied; absent kinds absent; statuses as given |
| `restore_revision` | 14 | refused in words | writes the model file; no public harness call |
| `usage` | 15 | served | always empty; the harness records no model tokens, and the screens say "not recorded" |
| `prices` | 15 | served | the interface's costs file (see the decided-for-v1 notes below) |
| `set_price` | 15 | served | the demo's validation and refusals; stored in the costs file |
| `clear_price` | 15 | served | stored in the costs file |
| `budget` | 15 | served | the demo's default until set; stored in the costs file |
| `set_budget` | 15 | served | the demo's validation and refusals; stored in the costs file |
| `period_start` | 15 | served | now minus the demo's `PERIOD_DAYS`, by the gateway's clock |
| `team` | 16 | served |  |
| `set_team` | 16 | refused in words | single with no executors is a no-op; phase 1 runs one model |
| `skills` | 19 | served | the workspace's skills (`<workspace>/skills/`), never the demo's |
| `skill` | 19 | served |  |
| `skill_file` | 19 | served |  |
| `add_skill` | 19 | served | a folder read in place, or an uploaded SKILL.md saved under the workspace; a repository is refused in words |
| `set_skill_enabled` | 19 | served |  |
| `set_skill_links` | 19 | served |  |
| `remove_skill` | 19 | served |  |
| `validate_skill` | 19 | served |  |
| `validate_skills` | 19 | served |  |
| `skill_loads` | 19 | served | empty: the harness does not load skills into a run yet |
| `projects` | 20 | served | the workspace is the one project |
| `project` | 20 | served |  |
| `active_project` | 20 | served |  |
| `create_project` | 20 | served | folder created, `eng-project.json` written, opened as the workspace |
| `open_project` | 20 | served | its folder becomes `ENG_WORKSPACE`; `opened_at` updated |
| `link_project_file` | 20 | served | absolute path, in `eng-project.json` with `copied` false |
| `add_project_file` | 20 | served | copied into the folder, `copied` true |
| `unlink_project_file` | 20 | served | off the list only; the file stays on disk |
| `forget_project` | 20 | served | off `projects.json` only; the open project is refused |
| `connection` | 22 | served |  |
| `reconnect` | 22 | served |  |
| `set_offline` | 22 | served | in memory on the gateway; `connection` and `reconnect` report it |
| `export_settings` | 23 | served | `settings_file.export(self)`; never a secret or a key |
| `import_settings` | 23 | served | `settings_file.apply(self, data)`; refusals surface in its words |
| `about` | 24 | served |  |

Quantities, alternatives, Revit warnings, SAFE settlement and the tool-call oplog have no public payload model in the harness yet, so `run_engineering` shows them as absent.

## decided for v1, owner may change

Lane 24, the reply in the thread (`screens/thread_cards.py`):

- Keyboard and contrast (measured, 2026-12-18): Quasar's layered `.no-outline` removed every button's focus outline, so
  a button's focus is a 2px blue box-shadow ring. Every text tone reaches WCAG AA (4.5:1) on the page and all card
  fills in both themes: text-subtle #6F6A62 (light) and #9B9891 (dark); the light theme has its own blue #0572A3; each
  accent used as text is its per-theme ink (`color.<mode>.ink` in tokens.json), the accents stay the fills; text on an
  accent fill is the dark on-accent tone, and the unread count is a coral pill. Overrides of Quasar's !important color
  classes sit in `@layer theme` (the first layer wins for !important). Hues kept, only lightness changed. An automatic
  pass over 32 routes in Arabic and English, light and dark, finds no text under 4.5:1 (3:1 for large text).
- A name changed through "change" on a card signs that answer and is saved to the profile (`save_profile`, keeping
  the profile's role), so the side bar and the next card show the same name. A gateway without a profile keeps it
  for the session only; a refused save is logged, and the answer already given stands.
- A long conversation says so: each turn carries `compacted`, the number of earlier turns the project memory holds as
  one line each (the harness's own count, `AgentTurn.compacted`), and the reply shows one quiet line saying the
  stated facts and decisions are kept exactly. No line while nothing is shortened.
- A run's reply redraws only when the run's state, steps or open requests change (a two-second check of `run()`);
  `run_summary` is asked only on a redraw. A refusal of `run_summary` other than "not linked" shows as one muted line
  beside the fixed sentences; "not linked" shows nothing extra.

Lane 22, the conversation's context layer (`eng_harness.agent`):

- Project folders: an empty folder is a normal start. Everything the system writes goes under `<project>/.eng`:
  memory, conversations, summaries, drafts, and the harness workspace (run folders, journals, results and working
  copies, with `ENG_WORKSPACE` pointing to `<project>/.eng/workspace`). The engineer's folder is read, never written,
  except by `agent.deliver`, which copies a draft there when the engineer presses "put in the project folder". It
  refuses to replace a file unless that is confirmed, and refuses any target outside the folder or inside `.eng`.
- The model makes files only with `write_draft` (into `.eng/drafts`, never over an earlier draft). When a request
  needs a capability that does not exist, it says so in one sentence and offers the nearest thing that does.

- Context: each model call holds fixed instructions (`INSTRUCTIONS_VERSION`), the project memory, the file index
  (nothing opened), the last 12 turns whole and older turns compacted to one line each, and the message. File content
  comes only through the read tools, under a per-turn budget of 60,000 characters that the model is told about.
- Reading in levels: index, then summary (made by code, cached in `.eng/summaries` by file hash), then a part, then
  the whole file. There are readers for text, Markdown, CSV, JSON and DXF, and PDF gives a page count only. Model
  files, images, spreadsheets (no safe XML parser in this build: save as CSV) and unknown types are listed, not read.
- Replies: the harness refuses a number with a unit whose value is not found in the source the model names, and a
  run id the journal does not hold. The engineer's facts and decisions are kept only as exact quotes.
- Memory lives in `<project>/.eng/memory.json`, and every turn goes to `.eng/conversations/<id>.jsonl` with its
  context, tool calls and the model's raw reply.

Lane 22 choices: the decision model's wire format and readable step titles.

- Decision model wire format (harness, gap J-G1): the `openrouter` backend speaks OpenAI-compatible chat completions,
  one request per decision point, and the model answers one JSON object with the choice (or yes or no), a confidence
  and a reason. An answer that is not JSON, names no option of the point or has no reason is refused, and its text is
  never repeated. Scores and batches are not offered, `typesafe` still waits for S-07, and every answer stays shadow
  until the owner releases a point.
- Step titles: each step's English and Arabic title is declared in `eng_harness/_step_titles.py`, keyed by step kind
  and name, and copied to the run page. A step that has no title shows its identifier.
- Decision model's reason: the reason a decision model gives is kept on its shadow suggestion in the decision record
  (an optional `reason`, absent from older records and left out when there is none), cut to 500 characters, and shown
  in the ask card's shadow box. It is evidence only and never answers for the engineer.

Lane 18 (D3) choices (the decision points on `/decisions`); three lines each, the owner may reverse any of them.

- Release basis: `release_point` writes `[decisions.shadow_released.<point>]` with basis `owner` and the point's
  current version, through `eng_harness.settings.save_shadow_release`, and `return_to_shadow` removes the entry.
- Written record: the engineer's reason is kept with the release, and a blank record is refused in words, in the
  linked gateway, in the demo gateway and in the settings writer alike.
- Verification still applies: the existing release verification runs at each run assembly, so a release that no
  longer matches (a moved point version, a blanked record) is dropped and the point stays in shadow.
- Stricter-only override: `[decisions.point_policies.<point>]` merges onto the workflow's policy in the stricter
  direction only: `require_engineer` false to true, a tier (`model`, `llm`) off, `min_confidence` only up.
- Looser is refused or ignored: the writer refuses a looser override in words when it is written; one found in a
  hand-edited file is ignored with a warning when the engine asks the point, and the workflow's policy stands.
- Bounds stay: `min_confidence` keeps its [0.85, 1.0] bounds and the timeouts may change only within theirs (1 ms
  or more); the `/decisions` controls offer only the stricter choices, and the demo gateway refuses the same way.

Lane 7 choices (the simplest way that works); three lines each, the owner may reverse any of them.

- Usage: `usage` always returns empty, because the harness records no model token counts (checked in its
  providers and journal: only a configured output limit). The signal is `Capabilities.usage_recorded` (False when
  linked) and the screens then show `usage.not_recorded` in both languages, never a counted zero.
- Prices and budget: stored in `<workspace>/.eng-ui/costs.json`, in the data folder `about()` already names
  (the workspace root) beside `harness.toml`. The file is written atomically (a `.tmp` file, then `os.replace`),
  with the demo's validation copy in `LinkedGateway.set_price` and `set_budget`.
- Period: `period_start` is now minus the demo's `PERIOD_DAYS` (day 1, week 7, month 30), by the gateway's own
  clock (`datetime.now(UTC)`; the linked gateway has no injected clock of its own in v1).
- Team: `set_team` accepts `TeamPreset.SINGLE` with no executors as a no-op, because `team()` is phase 1's one
  model. Any other preset or any executor is refused: "phase 1 runs one model: executors are not available yet".
- Offline: `set_offline` only stores the flag in memory on the gateway; `connection()` and `reconnect()` report it.
  The one linked method that reaches a network provider, `test_provider`, refuses a non-local provider while
  offline in the demo's words; linked servers are local stdio processes, so nothing else is guarded in v1.
- A new server's adapter map: ETABS to `etabs-mcp`, SAFE to `safe-mcp`, SAP2000 to `sap2000-mcp`, Revit to
  `revit-mcp`, IDEA StatiCa to `idea-statica-mcp`, and AutoCAD (a drawing server) to `generic-mcp` with the
  `dxf_mcp` profile; SAFE and SAP2000 use their own mcp adapters, not `sasaah-csi-mcp`. The add page's adapter
  select is prefilled from the picked program and may be changed; the linked gateway derives it from `program` too.
- A new server's defaults: copied from the known-good sections in eng-harness's `tests/unit/servers/test_config.py`
  (`_etabs`, `_safe`, `_sap2000`, `_revit_mcp`, `_idea_statica`, `_generic`): `client_grace_s` 5, `audit_log` false
  for the standalone adapters, one `main` role (session/call/long; `call_timeout_s` 10, revit-mcp 1200), revit-mcp's
  toolsets (`core, read, structure_read`) and `checkout`, idea-statica-mcp's `legacy21` route and toolsets, and
  generic-mcp's `dxf_mcp` profile with no product. The page's toolsets field is not used for a new section.
- A new server's build pin: computed, never invented, from the checkout the command runs (`uv run --project` or
  `--directory`, or its entry point in the checkout's `.venv`), read as the harness's build check reads it
  (`observe_checkout`: git HEAD and the `uv.lock` SHA-256; `version` from the checkout's `pyproject.toml`
  `[project] version`, else an existing section's pin at the same commit). A missing checkout, HEAD, `uv.lock`
  or version refuses the save in words and writes nothing.
- Settings file: `export_settings` is `settings_file.export(self)` and `import_settings` is
  `settings_file.apply(self, data)`, exactly as the demo. One guard was needed: `settings_file` treats a gateway
  whose `skills()` refuses as holding no skills, so an export round-trips instead of stopping at the unlinked
  skills methods; every other refusal still surfaces where the import stops.

Lane 15 choices (projects and setup):

- Provider style: `[providers.*]` carries a `style` field (`openai` or `anthropic`), defaulting to `openai`
  when absent, so every existing `harness.toml` reads as before.
- Anthropic style, language-model role: an Anthropic-compatible provider is served end to end for the
  language-model role (the harness's Anthropic model over the Messages API); `save_provider` writes it and
  `test_provider` checks it like any other kind.
- Anthropic style, decision role (lane 22): built, with the same contract as the OpenAI-compatible one: one
  Messages request per point (`POST messages`, `x-api-key` and `anthropic-version: 2023-06-01`, low effort, no
  sampling field), one JSON answer with choice, confidence and reason checked against the point's options; a
  refusal or malformed answer is refused in words; shadow only. The `/decisions` line counts it as built.
- Lane 22, a run that dies: the reply and the run page say in his language that it stopped and at which step;
  the engine's own text and traceback sit only behind Details. A task group's failure is unwrapped to its first
  real sub-exception, in the engine's escalation detail and in the worker's recorded error alike.
- Lane 22, PDFs in the app: eng-ui depends on `eng-harness[files]`, so pypdf is installed with the app and the
  conversation reads a PDF's headings (summary) and page ranges (part) under the turn's budget; a page without text
  is said, not guessed. The morning note's file-reading and decision-model lines are corrected to match.
- Lane 22, usage recorded: every conversation-layer model call (turn, run reply, setup proposal) appends the
  provider's own figures (input, output, cache read, cache write) to `<project>/.eng/usage.jsonl` and the turn's
  journal; decision points keep theirs in the run journal. The Usage page and a run's tab show both, with a cached
  column; cost stays tokens times the engineer's own prices (cached reads are counted within input, an upper bound).
- Lane 22, Anthropic prompt caching: an Anthropic-style call caches the instructions and tool definitions, and a
  turn puts a cache point after its fixed prefix (the shipped-workflow list). The project memory changes every turn,
  so it sits after the cache point rather than paying a cache write it would never read back.
- Lane 22, project memory you can see and correct: the open project's page has 'ما يتذكّره المشروع' (and the
  greeting links to it): his stated facts with their source and time, his decisions, the files and what each is, and
  what was done with its run. Correcting a fact records his new words as a new statement ('engineer, correction N')
  and keeps the old one marked corrected; forgetting marks it. Nothing is deleted; the agent uses current facts only.
- Lane 22, images through the model's vision: `[providers.llm] images` says whether the model takes images; unset,
  the Anthropic style does (as Anthropic documents for current Claude models) and the OpenAI-compatible style does
  not. The conversation shows an image only when asked about it; without vision the image stays listed with the reason.
- Lane 22, an image's numbers: a value the model read in an image is never a checked source: the reply labels it
  'the model's reading, to confirm' and asks him to confirm it; only his statement (a fact in memory) can be quoted.
- Lane 22, report and calc note in Arabic: `report.html` stays the run's English record; the app shows and downloads
  it through `eng_harness.report.localized(html, "ar")` when the screen is Arabic: the report's own words in Arabic,
  right to left on screen and in print. The calc library's engineering text (check titles, assumptions, clause
  citations, sources) is quoted as written, marked `lang="en"`: rewriting engineering statements is the owner's call.
- Projects are folders opened as `ENG_WORKSPACE`, with their name and file list in `eng-project.json` in the folder.
- The list of known projects is `projects.json` in the app's own data folder (`ENG_UI_HOME`, else `LOCALAPPDATA\eng-ui` or the XDG state folder), never `harness.toml`.
- `finish_setup` stores nothing in the linked app.
- Server on/off switch: `enabled = false` in a `[servers.*]` section leaves that server out of runs, the doctor
  and server tests as if absent (the doctor shows one skip row saying it is switched off); switching it on
  removes the key, because on is the default, so no `enabled = true` is ever written.
- Server toolsets are a harness setting, written the way the adapter keeps them (`--toolsets` in `args` for
  etabs-mcp, safe-mcp and sap2000-mcp; the `toolsets` key for revit-mcp and idea-statica-mcp); `core` always
  stays on, the configuration's own refusals still refuse (for example no `plans` on etabs-mcp), and a server
  with no toolsets setting keeps its refusal in words.
- Lane 22, conversation model read: the agent's `read_model` tool reads a model (.edb, .fdb) only through the
  `read_model_state` workflow, a trial run in "work on a copy" mode through the engine (host lock, working copy,
  journal), with the first configured server among etabs-mcp/sasaah-csi-mcp (.edb) or safe-mcp (.fdb). It opens a
  model only when it is in `converse(..., open_models=...)`; otherwise the reply lists it in `to_open` and says it is
  listed but not opened. The thread shows one "Open" click per `to_open` entry and resends the turn with it confirmed.
- Lane 22, the run's reply: `agent.run_reply(services, config, workspace, project_folder, run_id)` gives an
  `AgentTurn` (turn id `run:<id>`) from the run's journal and stored results only: status, steps done and failed, the
  harness's item counts of each stored result, each open request by title (Approve / Give data), the escalation.
  With a model the model words it and the harness checks it as in `converse`; refused or no model gives fixed
  sentences, with the reason in `note`. The language follows the engineer's last message (or `arabic=`). A worded
  reply is kept per run state in `.eng/run_replies/<id>.json`, so a redraw does not call the model again.
- Lane 22, conversation as a partner (night item 3): the model is given the shipped workflows (name, title,
  purpose) each turn and told to answer a request none covers in one plain sentence naming the nearest one; a
  proposal naming a workflow that is not shipped is dropped, so the plain answer stands. Earlier facts come from the project
  memory and count as 'engineer, turn N' sources after compaction too. Instructions version agent-3.
- Lane 22, checklist C3 (cancel): a cancel is the harness's one stop, at the run's next safe point: the running step
  finishes, nothing is undone, and the run can be resumed or left. `request_stop(CANCEL)` no longer refuses; the run
  screen keeps one button worded as that stop, not a second one doing the same. A terminal cancel is not built.
- Lane 22, checklist C2 (dry run): stays refused, in both languages, pointing to Trial on a copy. Building it needs a
  permission mode that writes nothing, which the night's rule leaves out.
- Lane 22, internal workflows: `read_model_state` is the conversation's model-read tool, marked `internal=True` on
  the workflow; `runs.list_workflows` (the run setup, propose_run, the model's list of shipped workflows) leaves it
  out, while the agent still starts it by name. Any future harness-only workflow takes the same flag.
- Lane 22, run reply counts: each count of a stored result is worded by its kind in the engineer's language
  (`agent/_count_words.py`, for example 'الأحكام: 13'); references and ids are not shown, and a key with no word
  is left to the model's facts rather than shown raw.
- Lane 22, answer right after resume: a request shown again with the same hash keeps an answer already given to it
  (the engine still checks the hash), so an answer in the moment between Resume and the engine showing the card
  again is taken instead of waiting forever. The run tests wait up to 120 s.
- Lane 22, Arabic-only pass: `test_every_arabic_screen_shows_no_latin_word_but_names` crawls every route, the
  thread with the agent's reply and a run's reply, in Arabic over the kit; it allows names only (programs, providers,
  formats, files, paths, ids, acronyms, package names, monospace identifiers) and fails on 'بيانات تجريبية'.
- Lane 22, Arabic words added: decision-point titles (`eng_harness._point_titles`, via `runs.point_title`), journal
  event kinds and its source, counts in the four Arabic forms (`i18n.counted`), the usage note without 'demo'. In
  Arabic the activity shows a tool's own name, since the server catalogs describe tools in English only.
- Lane 22, demo data stays English: it is behind the developer flag and never on a linked owner's screen; the crawl
  covers the linked app only.
- Lane 22, request cards in Arabic: `eng_ui/i18n_requests.py` holds Arabic for the exact English the shipped
  workflows and the engine send (ask and approval titles, questions, field, option and decision-state names), read
  from their source; only what is shown changes, never an answer value. `test_every_shipped_request_text_has_its_arabic`
  fails when a workflow adds an untranslated title, option or state name.
- Lane 22, spreadsheets without an extra: XLSX and XLSM are read by `agent/_xlsx.py` on the standard library
  (summary: sheets, used range, row and column counts, header; parts: a sheet, a range or rows; a formula shows its
  cached value with the formula beside). A part declaring a DOCTYPE or entity is refused; each part is capped at
  30 MB uncompressed and a read at 20,000 cells. `openpyxl` is dropped (ADR-0011 amended); `files` holds `pypdf`.
- Lane 22, Arabic over real runs: `test_a_shipped_workflow_run_reads_in_arabic` runs model_edit_cycle and
  column_design over lane 7's server-process fakes and crawls the run page, the request card and the thread. Fixed
  for it: basis labels and paths (summary, setup, calc note), request kinds, notice subjects, run-summary titles,
  timeline step titles (`runs.step_title`), and audit text words. Server section names and the engineer's own name
  are his data and stay as written; check ids stay identifiers. isolated_footing joins when its fake has a workspace.

Lane 15, Arabic terms (one Arabic term per concept across every screen; the owner may change any of them):

| Concept | Arabic | Not |
|---|---|---|
| run | تشغيل (تشغيلات) | عملية، جولة |
| step | خطوة | مرحلة |
| approval | موافقة | اعتماد |
| sign-off | توقيع | اعتماد |
| design check (a verdict on a member) | تحقق (تحققات) | فحص |
| system, server or skill check | فحص | تحقق |
| verdict pass / fail | يحقق / لا يحقق | ناجح / راسب |
| design basis | أساس التصميم | الأساس وحده |
| model file | ملف النموذج | الملف وحده |
| structural model | النموذج | مودل |
| language model | النموذج اللغوي | LLM |
| server | خادم (خوادم) | سيرفر |
| provider | مزوّد (مزوّدون) | مزود بلا شدة، موفّر |
| API style | نمط | أسلوب |
| input (data) request | طلب بيانات | طلب مدخل، طلب قيمة |
| dry run | تشغيل دون كتابة | تجربة جافة |
| the harness | المحرك | |

Product names, file names, units and technical keys (ETABS, SAFE, Revit, MCP, stdio, HTTP, JSON, SKILL.md,
harness.toml) stay in Latin letters inside Arabic labels.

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
