# Linking eng-ui to the harness

eng-ui runs on `DemoGateway` until the parallel harness work is merged into `build/v1`. Linking means one new class
that implements `eng_ui.gateway.HarnessGateway` over the harness, then switching `main()` to it. The screens do not
change. Each item below is its own work item.

1. **Run layer.** The start, resume and stop logic of `eng_harness/cli/_run.py` is private to the CLI. Move it into a
   public module that both the CLI and the interface call (`Engine.start` and `Engine.resume` are already public).
2. **Harness gateway.** A `HarnessGateway` implementation in eng-harness (or an `eng-harness[ui]` extra) that reads:
   runs and steps from the journal, results from the result store, stop requests from `stop.json` in the run folder,
   and approvals and input requests from `eng_harness.pages` (`PageApprovalPort`, `PageInputPort`, `ApprovalRequest`,
   `InputRequest`). Approval answers stay bound to `shown_sha256`.
3. **Workflows and templates.** Fill the run-setup list from the shipped templates (today only
   `templates/shipped/blank-0.1.0.template.yaml`) and the workflow registry, not from the demo list.
4. **Settings and setup.** The setup pages write through the gateway, so the harness gateway needs writers the harness
   does not have yet: `harness.toml` sections for `[servers.*]`, `[providers.decision]`, `[providers.llm]` and the
   decision policy, each validated by the harness's own models before it is saved; keys and server secret values in
   the system keyring (spec 0009 section 4.4), never in a file; the provider check of spec 0009 AC47 (one synthetic
   request); the server test, the tool declarations of a generic-mcp profile and the pinned tool-list fingerprint
   (ADR-0038); and the release of a decision point with its record (spec 0005). The program scan is already real.
5. **Harness gaps the screens already show.**
   - *HTTP and SSE servers.* A remote server is saved with its address, plain headers and secret headers (secret
     values go to the keyring, as for stdio variables), and the demo tests it. The harness runs stdio servers only
     (ADR-0038), so it needs the streamable HTTP and SSE client transports of the MCP SDK, the headers sent on every
     request, and the same escape check and fingerprint pinning as stdio.
   - *Providers by API style.* A provider is any address with a key, a model and one of two styles: OpenAI-compatible
     (`POST {base}/chat/completions`) or Anthropic-compatible (`POST {base}/messages`, with a required output limit).
     Spec 0009 names the OpenAI-compatible style only, so the Anthropic-compatible style needs a spec change (the
     request and response shape, the version header, the provider check of AC47 in that style) before the harness can
     call it. The URL rule of AC2 stays as it is for both styles.
6. **Process records.** A `B-NNN` entry in `BUILD-STATUS.md`, the package's entry in `.gate/agents.yml` (which renders
   its `AGENTS.md`), and the owner's decision on [ADR-0001](adr/0001-nicegui-and-pywebview.md), including the
   docutils license exception.
7. **Windows check.** The owner tries the native window on Windows 11 with a real run on a copy of a model
   (`LOCAL-TESTING.md`).
8. **Notifications.** The bell and the notification page read `notices()`. Linked, they come from the journal's events
   (approval and input requests, sign-off, a question after a stop, a failed or finished run) and from the server
   tests, with the read marks kept per workspace. Desktop alerts go through the window's notification API; in the
   native window on Windows this rests on WebView2's notification permission, which the owner tries on Windows 11. If
   it does not show, the fallback is a Windows toast from pywebview's side.
9. **The ask card.** The harness `InputRequest` needs the field kinds the card shows: a choice with a note per option
   and the option the decision point suggests (never preselected), a number with its unit and limits, a long text, and
   a file. A file is copied into the run folder by `attach_file` and referenced in the answer by name; the answer is
   journaled under the engineer's name as today. `asked_by` names the decision point that asked (spec 0005).
10. **The agent's thinking.** Each step's `thoughts` come from the journal: the rule that decided, the tool calls and
    their results (redacted as the audit log is), the decision and its tier, and the model's own reasoning text only
    when the provider returns it and the workflow allows it to be kept. Nothing is invented when a provider returns
    none.
11. **Goal and tasks.** The run's `goal` and its task list come from the workflow plan in the journal: one task per
    planned step or sub-goal, with its state (done, running, next, failed). The demo derives them from the steps.
12. **Previews and the results browser.** Servers export what the viewer shows: a drawing or sheet as SVG, PNG, JPEG
    or PDF (dxf-mcp, revit-mcp, the analysis servers' report exports), and the analysis model as frame lines with the
    members the run changed marked (etabs-mcp, safe-mcp, sap2000-mcp). Each export is a result in the result store
    with its media type, source server and step, and `previews()` lists them. Linked, the byte route keeps the sandbox
    and no-sniff headers and serves only from the run folder. A native DXF view (no conversion) is a later item.
13. **The engineering of a run.** `run_engineering(run_id)` returns `eng_ui.engineering.RunEngineering`, one record
    per harness kind so the linked gateway translates and does not design:
    - *Changes:* `harness.model_diff/1` (per property before, after and unit) and the write tools' `change_set`;
      edits found in the model that the run did not write show as the engineer's (the D-1 diff).
    - *Results:* `harness.analysis_summary/1` (governing drift per direction against the basis `limits.drift_ratio`),
      SAFE soil pressure and settlement, displacements, and host messages (`etabs_get_analysis_messages`,
      `revit_get_model_warnings`).
    - *Checks:* `eng_contract.verdicts.Verdict` per member (check id `<pack>.<clause_token>.<name>`) and
      `eng_contract.trace.Trace` per check (inputs, cited constants, steps with formula and source). Host verdicts
      (ETABS P-M-M) are shown as the program's own, never as a code-pack check. SBC 304 checks stay
      `needs_engineer` with `SBC_CLAUSE_UNCONFIRMED` until the owner confirms the clauses in the pack.
    - *Calculation note:* the page and its HTML download are a draft view built from the traces. The signed note is
      sasaah-calc-note's output; linked, the page shows that document when it exists.
    - *Programs and revisions:* model status per host (revision, fingerprint, dirty), the ETABS to SAFE hand-off
      (`safe_import_etabs_reactions`) and the Revit map (`harness.frame_element_map/1`), and `model_saved` events.
    - *Gates, assumptions, task log:* `approval_requested`, `check_enforced`, `run_escalated`; `basis.design_basis/1`
      fields (value, unit, source, confirmed, citation) and the result lineage; the ADR-0034 task log.
    - *Raw tool calls:* the oplog, redacted as the audit log is.
    - *Quantities, schedules, alternatives:* Revit quantities, `harness.footing_schedule/1`, column types, and the
      options of a decision point (`footing_fix_strategy`) with their measures.
14. **Restoring a revision.** The screen's Restore calls `restore_revision`, refused while the run writes. Linked,
    it is the D-2 restore of a saved revision for ETABS and SAFE, and a Revit checkpoint for Revit, under the
    engineer's name in the journal. Undo of a single write does not exist in the harness and is not offered.
15. **Usage and cost.** `usage()` needs a token count per model call (step, role, provider, model, tokens in and out)
    in the journal. Spec 0009 lists token and cost tracking as a non-goal, so this needs a spec change first. Prices
    are typed in by the engineer per provider (providers are free, so nothing is looked up); a provider without a
    price shows its tokens and "not priced", and totals that include it are a lower bound. The spend limit only
    alerts here; stopping a run at the limit needs the engine.
16. **Leader and executor.** `team()` and `set_team()` keep the leader as the language-model role's provider, so the
    two settings cannot disagree. The harness runs one model per role today: a leader that plans, hands sub-tasks to
    executors and reviews their results needs a harness design (an ADR, the plan and handoff records in the journal,
    and the review rule) before the handoffs and the per-role usage can be real.
17. **Display bands.** The D/C colors (green below 0.85, amber to 1.00, red above) are a display band of the screens
    only (`NEAR_LIMIT`), not a design limit; a check passes or fails by its pack, never by the color.
18. **The phase-1 guardrail.** ADR-0027 keeps phase 1 read-only except approve, reject and sign, with no model view.
    Restore, the team settings, prices and the 3D model view go beyond it: the owner decides whether they ship in
    phase 1 or wait for phase 2.
19. **Skills.** The harness loads no skill today: its language-model prompt is fixed
    (`eng_harness/providers/_prompts.py`), and nothing reads a `SKILL.md`. The screens need, in this order:
    - *A design first (an ADR):* where skills live in a workspace (a `skills/` folder of the workspace or a profile
      section that names folders and repositories at a pinned commit), how the language-model tier is told which
      skills exist (each skill's name and description in the system prompt, the body loaded only when chosen), and how
      a loaded skill's text is marked as instructions from the engineer's library, never as data from a model or a
      host. A skill grants no permission: the tool declarations, write limits and approvals stay where they are.
    - *Loading rules:* a skill linked to the run's workflow is loaded with it; an unlinked enabled skill is loaded when
      the goal or the engineer's words match one of its triggers, or when a loaded skill points to it; the role filter
      (leader, executor) applies after item 16 lands. Disabled skills and skills with errors are never loaded.
    - *Journal:* one `skill_loaded` event per load or skip (run, step, role, skill, version, reason, the matched
      trigger or the pointing skill, outcome). `skill_loads()` reads these events; the demo's are marked demo.
    - *The gateway:* `skills()`, `add_skill()`, `validate_skill()` and the rest over the workspace's skill folders and
      the profile's links. Checks are `eng_ui.skills.check` (front matter, name, description, references, the servers
      and programs the text names). A repository is fetched by the harness at a commit and its commit is the version;
      the demo only re-syncs eng-skills and refuses other repositories.
    - *AGENTS.md A9 and A21:* the interface reads skill folders in place and never writes into `~/.claude/skills`
      or any program's skills folder. eng-skills' `install.ps1` copies skills there for Claude Code; that stays the
      owner's own step and is not part of this app.
    - *The owner decides:* whether skills ship in phase 1 (ADR-0027 keeps phase 1 read-only) and whether a skill's
      text counts as engineering content under the protected paths, so that changing a linked skill needs review.
20. **Projects.** `projects()` and the rest read and write the harness's list of workspaces (today one `harness.toml`
    per folder and `open_workspace`). Linking a file records its path in the workspace; a dropped file is copied into
    the folder by the harness (the demo keeps the bytes' size only). Outputs are the run's report, its calc note and
    previews, and the files found in `calcnote-out` (plan.json, figures, tables, values.json, the .docx and .pdf, the
    Arabic run report). Running `calcnote` from the interface is not in this change: it needs the owner's decision on
    how the harness calls it (a workflow step or a command), and an ADR if it is a new dependency.
21. **Tool catalogs.** `data/tool_catalog.json` is built from each server repository's `docs/tools.md` (revit-mcp from
    its tool definitions) at the commits it names. Linked, the tool list comes from the server's own `tools/list` when
    it is tested, and the catalog only names a tool's toolset when the server does not; `set_server_toolsets` writes
    the server's `toolsets` in `harness.toml`, and the fingerprint follows the listed tools as today.
22. **The link to the harness.** `connection()` and `reconnect()` report whether the interface reaches the harness
    process; linked in-process this is always connected, and the banner matters once the harness runs as its own
    process. `set_offline` maps to the harness refusing non-local providers and remote servers for new runs.
23. **The settings file.** `export_settings` and `import_settings` use `eng_ui.settings_file` (schema
    `eng-ui/settings`, version 1): mode, profile, notifications, servers with secret names only, providers without
    keys, roles, prices, budget and skill links. Linked, the import goes through the harness's own validation of
    `harness.toml`; a key or secret value never travels in the file.
24. **About and logs.** `about()` returns the harness version and the parts it runs with. The interface's own log is
    in memory (`eng_ui.applog`); the harness's journal and logs stay in the workspace. The diagnostics file is saved on
    the engineer's computer and is never sent anywhere.
