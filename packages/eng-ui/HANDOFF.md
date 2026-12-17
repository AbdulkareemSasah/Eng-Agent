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
- The Anthropic-compatible style: refused with the way to reach it. The harness speaks the OpenAI-compatible style
  only; Anthropic also serves that style at https://api.anthropic.com/v1/. A Messages-API client is for after v1.

## Trying the linked app

On your Windows machine, from a clone of this repository with the branch checked out
(`git fetch origin lane/23-desktop-interface` then `git switch lane/23-desktop-interface`), in PowerShell:

```powershell
uv sync --all-packages
$env:ENG_WORKSPACE = "D:\path\to\your\workspace"   # the folder that holds your harness.toml
uv run --package eng-ui eng-ui --gateway harness --browser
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

Also linked: retry of a failed step (the run resumes), take-over (the run pauses at a safe point), a file for a path
answer (saved in the run folder), and previews (none yet, since the harness exports none).

What says "not linked" (or is refused in words): team presets beyond single, quantities,
restoring a revision, cancel (the harness only pauses), dry run (every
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

87 served, 8 refused in words, 3 not linked (of 98); the item is docs/linking.md's.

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
| `save_server` | 4 | served | edits an existing stdio section; new, remote and headers refused in words |
| `remove_server` | 4 | served |  |
| `reveal_server_args` | 4 | served | on Show arguments only |
| `set_server_enabled` | 4 | served | the `enabled` switch; off writes `enabled = false`, on removes the key |
| `set_server_secret` | 5 | refused in words |  |
| `delete_server_secret` | 5 | not linked |  |
| `test_server` | 4 | served | on the button only; attach-mode servers refused before any process |
| `declare_tool` | 4, 21 | refused in words |  |
| `set_server_toolsets` | 21 | served | written the way the adapter keeps them; `core` stays on; a server with no toolsets setting is refused in words |
| `pin_fingerprint` | 4 | refused in words |  |
| `check_servers` | 8, 21 | refused in words | each server is tested from its own page |
| `programs` | 4 | served | eng_ui.hosts, this computer only |
| `scan_programs` | 4 | served | eng_ui.hosts, this computer only |
| `notices` | 8 | served | open requests of readable runs |
| `mark_read` | 8 | served |  |
| `notify_prefs` | 8 | served |  |
| `set_notify_prefs` | 8 | served |  |
| `providers` | 4 | served | whether a key is set (key_status), never the key |
| `save_provider` | 4, 5 | served | edits a provider, or adds one to a free role; the Anthropic style is refused with the way to reach it |
| `remove_provider` | 4 | served |  |
| `set_key` | 4 | served |  |
| `delete_key` | 4 | served |  |
| `test_provider` | 4 | served |  |
| `decisions` | 4 | served |  |
| `assign_role` | 4 | served | moves a provider to a free role; a taken role, or a language model without a token limit, refused in words |
| `set_local_only` | 4 | served |  |
| `set_point_policy` | 4 | not linked | no field in harness.toml: policies live in the workflows |
| `release_point` | 4 | refused in words |  |
| `return_to_shadow` | 4 | not linked |  |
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
- Settings file: `export_settings` is `settings_file.export(self)` and `import_settings` is
  `settings_file.apply(self, data)`, exactly as the demo. One guard was needed: `settings_file` treats a gateway
  whose `skills()` refuses as holding no skills, so an export round-trips instead of stopping at the unlinked
  skills methods; every other refusal still surfaces where the import stops.

Lane 15 choices (projects and setup):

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
- The Anthropic-compatible style: refused with the way to reach it. The harness speaks the OpenAI-compatible style
  only; Anthropic also serves that style at https://api.anthropic.com/v1/. A Messages-API client is for after v1.
- The run screen's "Servers" strip (shown only when the run has servers) carries one chip per `[servers.<name>]`
  section the run spans, naming the section and its adapter; the linked gateway keeps the sections whose
  `host_key` the journal names (a tool step or a `model_bound`), or every section when none appears.
- A step's server label is found by the step's journal `host_key`: the section with that `host_key` names it, and
  only tool steps carry one.
- When no section, or several sections, claim a step's `host_key`, the label is the `host_key` itself.

## Trying the linked app

On your Windows machine, from a clone of this repository with the branch checked out
(`git fetch origin lane/23-desktop-interface` then `git switch lane/23-desktop-interface`), in PowerShell:

```powershell
uv sync --all-packages
$env:ENG_WORKSPACE = "D:\path\to\your\workspace"   # the folder that holds your harness.toml
uv run --package eng-ui eng-ui --gateway harness --browser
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

Also linked: retry of a failed step (the run resumes), take-over (the run pauses at a safe point), a file for a path
answer (saved in the run folder), and previews (none yet, since the harness exports none).

What says "not linked" (or is refused in words): team presets beyond single, quantities,
creating or opening other projects, restoring a revision, cancel (the harness only pauses), dry run (every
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

77 served, 10 refused in words, 11 not linked (of 98); the item is docs/linking.md's.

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
| `set_server_enabled` | 4 | served | the `enabled` switch; off writes `enabled = false`, on removes the key |
| `set_server_secret` | 5 | refused in words |  |
| `delete_server_secret` | 5 | not linked |  |
| `test_server` | 4 | served | on the button only; attach-mode servers refused before any process |
| `declare_tool` | 4, 21 | refused in words |  |
| `set_server_toolsets` | 21 | served | written the way the adapter keeps them; `core` stays on; a server with no toolsets setting is refused in words |
| `pin_fingerprint` | 4 | refused in words |  |
| `check_servers` | 8, 21 | refused in words | each server is tested from its own page |
| `programs` | 4 | served | eng_ui.hosts, this computer only |
| `scan_programs` | 4 | served | eng_ui.hosts, this computer only |
| `notices` | 8 | served | open requests of readable runs |
| `mark_read` | 8 | served |  |
| `notify_prefs` | 8 | served |  |
| `set_notify_prefs` | 8 | served |  |
| `providers` | 4 | served | whether a key is set (key_status), never the key |
| `save_provider` | 4, 5 | served | edits a provider, or adds one to a free role; the Anthropic style is refused with the way to reach it |
| `remove_provider` | 4 | served |  |
| `set_key` | 4 | served |  |
| `delete_key` | 4 | served |  |
| `test_provider` | 4 | served |  |
| `decisions` | 4 | served |  |
| `assign_role` | 4 | served | moves a provider to a free role; a taken role, or a language model without a token limit, refused in words |
| `set_local_only` | 4 | served |  |
| `set_point_policy` | 4 | not linked | no field in harness.toml: policies live in the workflows |
| `release_point` | 4 | refused in words |  |
| `return_to_shadow` | 4 | not linked |  |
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
| `create_project` | 20 | not linked |  |
| `open_project` | 20 | not linked |  |
| `link_project_file` | 20 | not linked |  |
| `add_project_file` | 20 | not linked |  |
| `unlink_project_file` | 20 | not linked |  |
| `forget_project` | 20 | not linked |  |
| `connection` | 22 | served |  |
| `reconnect` | 22 | served |  |
| `set_offline` | 22 | served | in memory on the gateway; `connection` and `reconnect` report it |
| `export_settings` | 23 | served | `settings_file.export(self)`; never a secret or a key |
| `import_settings` | 23 | served | `settings_file.apply(self, data)`; refusals surface in its words |
| `about` | 24 | served |  |

Quantities, alternatives, Revit warnings, SAFE settlement and the tool-call oplog have no public payload model in the harness yet, so `run_engineering` shows them as absent.

## decided for v1, owner may change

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
- Settings file: `export_settings` is `settings_file.export(self)` and `import_settings` is
  `settings_file.apply(self, data)`, exactly as the demo. One guard was needed: `settings_file` treats a gateway
  whose `skills()` refuses as holding no skills, so an export round-trips instead of stopping at the unlinked
  skills methods; every other refusal still surfaces where the import stops.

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
