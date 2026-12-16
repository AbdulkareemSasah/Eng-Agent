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
4. **Settings.** Read the workspace, configuration, server list, model providers and the decision policy from the harness
   configuration. The settings screen is read-only in v1.
5. **Process records.** A `B-NNN` entry in `BUILD-STATUS.md`, the package's entry in `.gate/agents.yml` (which renders
   its `AGENTS.md`), and the owner's decision on [ADR-0001](adr/0001-nicegui-and-pywebview.md), including the
   docutils license exception.
6. **Windows check.** The owner tries the native window on Windows 11 with a real run on a copy of a model
   (`LOCAL-TESTING.md`).
