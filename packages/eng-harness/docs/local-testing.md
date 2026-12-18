# Local testing: eng-harness

No host program is involved. These checks need the owner's machine (plan 0001 section 4; completed by T16 and T19):
1. The overhead benchmark and the fsync cost on the owner's workstation disk, with antivirus active, against the 20 ms target.
2. The run lock is released after killing the engine from Task Manager (`uv run pytest tests/unit/test_journal_reader.py tests/windows/test_run_lock_windows.py -m windows`; the second file starts a holder process, kills it, and checks that the engine's lock refuses a second process while a run is under way; the Windows job runs only `tests/windows`, so also run `tests/replay/test_resume.py::test_resume_holds_the_run_lock` there: the same for `Engine.resume`).
3. A resume after a forced power-off of a virtual machine (power loss is not covered by tests).
4. File-copy promotion onto a folder the engineer uses, including a target file open in another program.
5. Plan 0001 T11b (spec 0001 AC31, AC32) against a real host and adapter, once spec 0002's `ToolPort` adapters exist: kill the host program during a write and resume (the adapter's `reconcile` for each outcome `applied`, `not_applied`, `partial` and `unknown`, and a tool without a reconciler), the engineer's answer to the `engine.in_flight` request, the adapter's `read_back` for a write found applied (its result, and a failure while the host is busy), and a read killed in flight. Only the fakes have run these.
6. Plan 0001 T11c (spec 0001 AC34, AC63, AC64) against a real host and adapter, once spec 0002's `HostPort` exists: close the host and reopen the model's last saved file in a new instance (`locate`, units read against the new instance, the comparison with the last save, a model reopened with writes after that save); kill the host program and resume (`model_not_loaded`, `restore` and the instance `HostPort.restore` returns, `host_started`, units read against it before the first live step); `accept` of an engineer's change to the model. Only the fakes have run these.

Plan 0002 (servers and adapters; spec 0002 section 12). Nothing here runs in CI:
1. `csi_launch` on the owner's machine: which process is the ETABS parent, the pid the reply names, and that the instance survives the server job's closure.
2. A second server (`long` role) attaching by pid to a server-launched instance.
3. The live `tools/list` fingerprint against the allowlist's, and that the real `csi_status` reports `read_only` and `script_enabled` false (the build check requires both).
4. The `serverInfo` the Sasaah server reports.
5. Every table key and reply field of spec 0002 sections 4.6.2 and 4.6.4, and the reply fields of every mapped list tool.
5b. Plan 0002 T12b (spec 0002 AC24, OQ-G10), the read-back of `check_model` against real ETABS: the `READBACK` columns in `products/_etabs.py` (`UniqueName` and `Section` of `Area Assignments - Section Properties`, `Name` and `Thickness` of `Wall Property Definitions - Specified`), that the table's thickness is in the present units (the helper converts it to mm with the model's length unit), and the AC24 read-back itself, including a thickness written in the wrong units reading back x1000, a changed section and an engineer's edit behind the harness. Only the synthetic fake has run it.
5c. Plan 0002 T13 (spec 0002 AC28, OQ-G10), the reply fields the analysis, design and results mappers assume, against real ETABS: the `{items, truncated}` envelope of the `csi_results_*` tools; reaction rows `joint`, `case`, `kind`, `step`, `F1` to `M3`; frame-force rows `frame`, `case`, `kind`, `step`, `end`, `station`, `P`, `V2`, `V3`, `T`, `M2`, `M3`, and that `end` is spelled lower case `i` or `j` (any other value is stored as no end, so `I` or `J` would lose the marker); drift rows `story`, `case`, `direction`, `drift`, `label`, `x`, `y`, `z`; the status reply `{cases: [{case, status_code}]}`; the rows of a design result of each kind; and the `Analysis Messages` table key and its columns (`ANALYSIS_MESSAGES` in `products/_etabs.py`). Only the fake has run it.
5d. Plan 0007 T5 (spec 0007 AC31, OQ-G10), against real ETABS: that `csi_list_frame_sections`, `csi_list_area_sections`, `csi_list_materials`, `csi_list_load_patterns` and `csi_list_load_combos` reply `items` with a `name` each (the name lists), the `Analysis Messages` table key and columns, that a saved `.EDB` copied by the adapter is a file ETABS opens with the same hash as the working file, and that `csi_open_model` on a new path replaces the open model without saving it. Only the fake has run these.
6. A server `timeout` during a write and during an analysis, the units afterwards, each reconciliation rule, `locked` after a completed analysis, and a proof-of-end mechanism for an abandoned analysis call; after a `timeout` on a role, re-attachment with `launched: false`, `csi_exit` refused, and what `csi_status` reports.
7. Fingerprint stability and the blind spots of the read set.
8. `close_started` closing a hidden launched instance and leaving a visible one.
9. The host-instance lock across two engine processes.
10. `dxf-prep/prepare` and `etabs-model/build` through the adapter, including the configuration rewrite and the build-artifact hash. With `[cli_tools.*]` entries in `harness.toml` (the real PowerShell scripts and shell, not the stand-ins), a run's step on `dxf-prep/inspect`, `dxf-prep/prepare` or `etabs-model/build` reaches the adapter through `build_ports` and the engine (plan 0002 T19b, AC43); a mode that approves each write shows `etabs-model/build` as one item that names the tool and has no reference.
11. `eng-harness doctor` on the owner's machine, including the integrity level and installed products.
12. Record mode on a copy (plan 0002 T17, spec 0002 AC33, AC34): `uv run python acceptance/scripts/record_csi.py --config harness.toml --model <copy> --analysis --cases <names> --combos <names>` against the real server, the owner's read of every recorded file for client, project and person names before the commit (`acceptance/recordings/README.md`), and then `uv run eng-gate check --package eng-harness`: `tests/contract/test_csi_recordings.py` runs the adapter on the recording and compares the synthetic fake with it, which is where the reply fields of items 5 and 5c are confirmed or the mappers and the fake are corrected. Only the synthetic fake has been recorded. For spec 0002 §12 item 14 (plan 0002 T27) the owner records a copy of a real analysed ETABS model with `--details`: `uv run python acceptance/scripts/record_csi.py --config harness.toml --model <copy> --details --analysis --cases <names> --combos <names>`.
13. `uv run pytest tests/windows` on the owner's machine, with the antivirus and endpoint tools it runs: Job Object nesting under the engineer's terminal or scheduler, and the breakaway case with a real server and host program (none of the tests in `tests/windows` that start real processes has ever run on Windows: the container CI is Linux only and runs only the fake-based ones; the owner runs the whole folder, `uv run pytest tests/windows -m windows`, including the breakaway case (a host program started by a server survives the server's job) and the engine-kill case (every member of a server's job ends when the engine is killed), before relying on the launcher). Also on a shared machine with another user's host program running: `WindowsProcessInspector.snapshot` and `children` leave it out and log its pid, while `identity` on its pid raises (B-389; the rule itself runs against the fake kernel32 in CI).
14. `ProcessTransport` and `ServerManager` over the Windows launcher with the real Sasaah server: the MCP handshake on the launcher's pipes (raw handle-backed files, read and written by worker threads), a complete uncached `tools/list`, a call that outlasts the client backstop, a server killed during a call (read and write codes, restart, re-attach by pid), and a shutdown that ends the server on end-of-file of its standard input without ending a running host program (only the Linux fakes have run it).

Plan 0004 (templates and basis; completed by T9). Nothing here runs in CI:
1. The owner fills a values file and uses the spec 0006 approval page on a real template.
2. The owner writes a template by hand in the user folder on Windows and checks the path, the encoding and the line endings.

Plan 0006 T3b (spec 0006 AC61): the opener on the owner machine.
15. `eng_harness.cli._opener.open_address` opens the launch address in the default browser on Windows (`os.startfile`), macOS and Linux with `BROWSER` set to a capture program (it must not run), and `write_to_terminal` reaches the controlling terminal (`CONOUT$`, `/dev/tty`); with no terminal it returns False and nothing is printed on stdout or stderr.

Plan 0003 T7 (spec 0003 L-1): the model fingerprint on real reads.
16. `harness.model_fingerprint` over the read set of a real ETABS model: the same fingerprint over repeated reads, and after save and reopen; a different fingerprint after each of the S-04 hand edits E1 to E10 (only CI's synthetic read sets have run).
Plan 0003 T9 (spec 0003 L-2, acceptance A1 and A5): the read-back check on real reads.
16b. `harness.readback_check` after real ETABS writes on a copy: the unit scale of a written thickness (a value written in the wrong units must read back `mismatch`), frame load directions (S12-G9), the table reads of S12-G8 (until they exist those sections give `not_read`), and an engineer's hand edit between the before and after reads (`unexpected`); only CI's synthetic read sets have run.
Plan 0003 T10 (spec 0003 L-3): the design summary against the host's design display.
16c. `harness.design_summary` over the `csi_design_results` verdicts of a real ETABS model with failing members: the governing ratio, the failing members and the top N match the ETABS design display (steel frame design), concrete columns without results are listed in `not_designed`, and a second run after an edit lists the member changes; only CI's synthetic verdicts have run.
Plan 0010 T3 (footing subjects; spec 0010 section 12 L2). Needs the real ETABS model; nothing here runs in CI:
17. `harness.footing_subjects` on a copy of a real model: which of a rectangular column section's `b_mm` and `h_mm` lies along local axis 2 at rotation zero (the calc maps `cx = b`, `cy = h` for rotations near 0 and 180 degrees), the `rotation_deg` values the adapter reports for rotated columns, and which joints report reactions.
Plan 0001 T13b (invariant 9 and the first-use binding; spec 0001 AC45, AC64). Needs a real host and adapter; only the fakes have run these:
18. The first step of a run addressed to a model another process opened (`locate`, `model_bound` before the step, the units read right after it), a step addressed to a model no instance holds (`PRECONDITION_FAILED`, `model_open`), an `open` tool (bound after it), and the units read again after the host program was restarted and after a read or a write timed out, with the units changed by hand in between (the run stops as `NEEDS_ENGINEER`, escalated `units_mismatch`).
Plan 0001 T13c (invariant 10 and the resume order; spec 0001 AC46, AC62). Needs a real host and adapter; only the fakes have run these:
19. A run on a host another run drives (`HOST_LOCKED` before the first step), a host program the adapter started (journaled as `host_started` after the step, closed at `run_completed` or `run_failed` only, a process id and start time that no longer match left open), a pause or a crash after the start and a resume in a new process that closes it, and a resume with the host servers too old or the host leased by another driver (the write in flight stays in flight).
Plan 0001 T16 (permission modes; spec 0001 AC48 to AC51). Needs a real host and adapter; only the fakes have run these:
20. A working copy of a real model in the run folder (`HostPort.working_copy` opens it; `origin_sha256` and the original's file names are journaled), a write that goes to the copy only, a resume on a model key that is a file path (the housekeeping paths use its hash form), and the previews of `approve_each_write` and of a delete, a save over an original and an `always_ask` tool on the real host.
Plan 0001 T16b (file-copy promotion; spec 0001 AC52). Needs a real host and adapter; only the fakes and a temporary folder have run these:
21. A promotion by file copy over the original with the host program closed on it: the backup in `runs/<run_id>/backups/`, the hashes of the copies, the replaced files (several files for a model that has them), an engineer's hand edit of the original between the copy and the promotion (`CONFLICT`, nothing copied), a promotion cut off by killing the server and answered at the resume (`engine.in_flight`: `applied` or `not_applied`), and the hash of several files (their bytes in the order of `model_files`) agreeing with the adapter's `file_sha256`. A staged copy that fails its hash check leaves its `*.promoting` files next to the original (no cleanup yet): delete them by hand, and check that a permission error on the replace stops the run with `engine.in_flight` at the next resume.
Plan 0005 T10 (decisions; spec 0005 AC20, AC40). No host program is involved; only the container has run the fakes:
22. The rule-decision latency of `tests/perf/test_rule_latency.py` (also in the Windows job) and the cost of one label write (`LabelStore.append`, one SQLite commit) on the owner's workstation disk with antivirus active: p95 of a rule decision under 1 ms (AC40, no store involved); the label write is the cost of an engineer decision and has no bound in the spec, so note the measured figure.
23. An engineer decision pending across a forced kill of the engine and a resume on the owner's machine (AC20): start a run that reaches a decision no rule answers, kill the process while the page shows the request, resume the run, and check that the same request is shown again once (one `input_requested` in the journal), that the answer is recorded once as `decision_made` with `decided_by` `engineer:<name>`, and that the label store holds one label.
24. With phase 2 (not covered by plan 0005): the provider checks of spike S-07, Jev and PydanticAI.
Plan 0007 T6 (engine amendments; spec 0001 EC1 to EC6). Needs a real host and adapter; only the fakes have run these:
22. A model opened with `csi_open_revision` under a workflow with `copy_on_open` (the copy taken right after the first open in each mode, none for a later open), `csi_save_model` in place and with `as_new_revision` (`model_saved` role `revision` naming the working file, never the snapshot; the snapshot's hash equal to the model's file hash), a run stopped between a save and its record and resumed, a save reconciled `applied` at a resume, and the `approve_each_write` previews (none for a save to a new file, one for an in-place save and for a save over the original).
Plan 0002 T22 (platform launcher; spec 0002 AC49). Needs Windows; only the POSIX pair has run:
25. `eng-harness doctor` on Windows fills the tool-list rows by starting its server roles through the Job Object launcher (no `/proc` read at construction), `tests/windows/test_platform_windows.py` passes in the Windows job, and leaving the ports ends the server processes.

Plan 0002 T19a (CSI port wiring; spec 0002 AC9, AC22, AC36, AC41, AC43 to AC45, AC52). Needs the owner's Windows host:
26. Enter the built ports around both start and resume, open a copy of an ETABS model, edit, check, save, analyze, design and read results. Verify that a mismatched build stops before opening a model, that the run's frozen `checks.readback_relative_tolerance_ratio` governs checks after resume, and that a timeout with changed units stops before reconciliation. Check the stored pre-image against the pre-write object and restore a run snapshot to a new working file. After the step 2 open of the original, confirm that the run checks only the working copy and, after a kill right after that open, that the original is bound and its units read before the copy opens. Repeat the kill/resume cuts on a copy; setters must not repeat when read-back proves them applied, while interrupted opens, saves, analysis and design require the engineer's outcome decision (no proof of end is available for long tools, H-G7). A `[cli_tools.*]` entry is served beside the CSI tools by the command-line tool adapter (T19b, item 10); an entry the adapter has no argument model for is refused as a `ConfigError` on `cli_tools` (exit 2). Only real synthetic-server processes have run in the container; host reply tables and Windows behavior remain owner-side acceptance.

Plan 0006 (CLI, progress, pages and report; listed by T17b, plan §4). Nothing here runs in CI. Invoke every command as `uv run --package eng-harness eng-harness <command>` (spec 0006 §4.1, AC65, Q18):
27. The approval page in the owner's real browser: no Content-Security-Policy violation in the console, Arabic and mixed-direction text from a real drawing and model displays correctly, forms submit, and a second tab opens by cookie (spec 0006 G1; risk table row on browser CSP, bidi and form handling).
28. The report opened and printed from disk: the DRAFT watermark and the layout (spec 0006 G1).
29. A workstation with an Arabic regional setting, the Hijri calendar and a cp1256 console: `run`, `status` and `report` (spec 0006 AC58).
30. Expected times and the heartbeat on a real analysis run, with the host programs (needs spec 0007's workflow and the Sasaah servers; spec 0006 AC15).
31. Opening the launch address through the default browser when the default is not Chromium-based (spec 0006 AC61; beside item 15).
32. The first run with no workspace configured (amendment B-541, spec 0006 AC70): `main` (`cli/__init__.py`, T14b) calls `resolve_workspace` with `default_location_probe()`, which must classify `%LOCALAPPDATA%\eng\workspaces\default` as local on the owner's Windows machine, so that every command finds the `harness.toml` there.

Plan 0008 (SAFE adapter; listed by T8, spec §12). Nothing here runs in CI. On a copy of a footing model, SAFE 22:
33. L1. `csi_launch(product="SAFE", visible=false)`: the pid the reply names, the SAFE parent process, survival after the server job closes (silent breakaway, 0002 §12 item 1), and `csi_exit` of a launched hidden instance.
34. L2. `csi_open_model` and `csi_save_model` on a `.FDB` (both use the same `File` object as `csi_new_model`, C2): the `saved_to` path, the hash change after a save, the files a SAFE model keeps next to it; copy hash equality; what `companion_globs` must list.
35. L3. `csi_new_blank_model` and `csi_new_model` on SAFE (SG-1, C2).
36. L4. The live `tools/list` fingerprint of the SAFE entry set, `csi_status` installed products, `serverInfo`.
37. L5. `csi_db_table_fields` and `csi_db_table_read` of every table in spec 0008 §4.5, with the real columns (for `Soil Pressures`, whether a `StepType` and a `CaseType` column exist and how an envelope combination reports Max and Min), units (also when the present units are millimetres), and `truncated` behavior; the SAFE tables with `unknown` status are recorded for the owner's review.
38. L6. Whether `Soil Pressures` needs an output selection before it has rows, the `StepType` values it reports for an envelope combination and a multi-step case (key uniqueness of AC22), its row count for a model of about 30 footings, and whether groups of one footing each read within 2000 rows (SG-6).
39. L7. Sign convention of soil pressure; moment reference and sign of base reactions (Q6).
40. L8. `csi_set_point_load` on SAFE: replace semantics, rejection of an all-zero row, effect on `XDim` and `YDim`, units tokens, and the read-back table (SG-7, SG-8).
41. L9. Replies of `csi_list_points`, `csi_list_areas`, `csi_list_grids`, `csi_list_frames` on SAFE (names, unique names).
42. L10. `csi_run_analysis` on SAFE: duration for a footing model (sizes the `long` role timeout), the save dialog the sessions met, `locked` afterwards, `csi_unlock_model`, the proof-of-end question (0002 H-G7).
43. L11. `csi_design_run(kind="concrete")` and `csi_design_results` on SAFE: what runs, what the tables hold afterwards, and the design code the model carries (SG-5, C3).
44. L12. `csi_add_load_pattern` with type `SuperDead` and `csi_add_load_combo` on SAFE (Q7).
45. L13. `close_started` on a hidden SAFE instance and on a visible one.
46. L14. Record mode on a SAFE copy (`uv run python acceptance/scripts/record_csi.py --config harness.toml --model <copy.FDB> --product SAFE --analysis --cases <names> --combos <names>`); the owner's review of the recordings before commit.
47. L15. An ETABS server and a SAFE server in one run: epochs, host-instance locks, a timeout on one (Q1).

Plan 0012 (SAP2000 adapter; listed by T7, spec §12). Nothing here runs in CI. On a copy of a frame model, SAP2000 26:
48. L1. `csi_launch(product="SAP2000", visible=false)`, the pid, survival after the server job closes, `csi_exit`, the live `tools/list` fingerprint and `csi_status` (AC3, AC5).
49. L2. `csi_open_model` and `csi_save_model` on `.SDB`: hash change, companion files, copy equality (AC5).
50. L3. The replies of every `serve` list tool: names, `truncated`, frame fields, and that `csi_list_stories`/`csi_list_grids` answer `unsupported_by_version` on COM (AC7, AC8).
51. L4. `csi_db_table_fields` and `csi_db_table_read` of each table the readers need (frame, joint and area loads, restraints, pattern and combination definitions, `Analysis Messages`): the owner records them for review (AC10, SP-4). Table names beyond Analysis Messages remain open (OQ-Q102).
52. L5. `csi_run_analysis`: duration (sizes the `long` timeout), whether the model is locked afterwards, which cases run, the proof-of-end question (AC14, SP-6).
53. L6. Sign, axes and station semantics of `csi_results_frame_forces`, reactions, and base reactions (AC15).
54. L7. `csi_design_run` for steel and concrete and the shape of `csi_design_results` for steel and concrete columns (AC16, SP-3).
55. L8. `csi_frame_details` and `csi_export_joint` on the COM path (the evidence is for bridge targets), `csi_add_frame_by_coord` naming, section requirement and units, `csi_set_point_load` semantics (AC11, SP-5).
56. L9. Record mode on a SAP2000 copy: record-mode scenario, owner review and commit of recordings, and subsequent contract-test verification against the real server (AC19; amendment B-573).

Plan 0017 (safe-mcp adapter; listed by T9, spec 0017 §12). Nothing here runs in CI. On a copy of a footing
model, SAFE 22, with the `safe-mcp` server at the pinned commit; only the synthetic fake has run these:
57. L0. The pin the adapter is tested with: the exact `safe-mcp` commit and `uv.lock` hash, the
`safe-mcp --version` string, and the owner's acceptance of explicit `--include-unverified` operation until
acceptance records exist (Q1, G9).
58. L1. `--host-mode launch` hidden: the pid the reply names, the SAFE parent process, survival after the
server job closes, and session close exiting the launched instance. L2. `safe_open_model` and
`safe_save_model` / `safe_save_model_as` on a `.FDB`: the `saved_to` path, the hash change after a save,
the files a SAFE model keeps next to it, whether results survive a save, `CONFLICT` on a changed file;
copy hash equality; what `companion_globs` must list. L3. `safe_create_model` on a copy folder (the
supported SG-1 sequence).
59. L4. The live `tools/list` fingerprint of the allowlisted set, `safe_get_server_info` (running
instances, capabilities, `HOST_WARNING` state), and the server version string. L5. The reply fields of
every mapped tool in spec 0017 §4.3 and §4.4 (state lists, assigned loads, soil pressures with `ks`,
`u3`, `spring`, reactions with centroid, analysis status codes), recorded.
60. L6. Soil-pressure paging and filters (group, footing area) on a model of about 30 footings; whether
Max/Min rows of envelope and multi-step cases stay key-unique under the (`area`, `joint`, `case`,
`step_type`) rule. L7. Sign of `u3_mm` and pressure; sign and moment reference of base and joint reactions
(the formula is fixed, only the sign reading is confirmed). L8. `safe_assign_joint_loads`: batch replace
semantics, zero-row clearing, `x_dim_mm` / `y_dim_mm` write and read-back, units handling, and the
assigned-loads read-back (SG-7, SG-8).
61. L9. `safe_list_stories`, `safe_list_grids`, `safe_list_frames` on a footing model (empty vs absent).
L10. `safe_run_analysis`: duration for a footing model (sizes the `--timeout-long` `args` value), the save
the tool performs, `locked` afterwards, `safe_delete_analysis_results`, the proof-of-end question (G8).
L11. `model_path_ascii`: an Arabic-path copy refused before any call; the warning on a non-ASCII sibling
path.
62. L12. A server `timeout` during a write and during an analysis, units-guard restore and verify,
`safe_reconcile_operation` for each outcome, and `HOST_WEDGED` until the stuck call returns. L13.
`close_started` on a hidden and on a visible launched instance; the `left_open.json` entry. L14. Record
mode on a SAFE copy (`uv run python acceptance/scripts/record_safe_mcp.py --config harness.toml --model
<copy.FDB> [--analysis --cases <names> --combos <names>]`); the owner's review of the recordings before
commit. L15. Two engines, one instance: the harness lock refuses the second; two server processes, one
instance: the server refuses with `HOST_LOCKED` (AC5).

Plan 0016 (ETABS adapter; listed by T7, spec §12). Nothing here runs in CI. On a copy of a real analysed model, ETABS 22:
The `[servers.etabs_mcp]` section's `args` must carry the three server timeouts and `--include-unverified`
(`"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified"` — the named
server defaults of spec 0016 §4.2 rule 1, stated explicitly so no server default governs the run); a section
without them is refused at load with `args must contain --timeout-fast`.
1. L1. `--host-mode launch` on the owner's machine: the launched pid, survival after the server job closes, and `ApplicationExit` at server close; `--host-mode attach --host-instance <pid>` to a running instance and that it is never closed.
2. L2. `etabs_open_model` and `etabs_save_model` on a `.EDB`: `CONFLICT` on an externally changed file, the results-survival flag after a save, and `etabs_save_model_as` lineage (`derived_from`).
3. L3. The live `tools/list` fingerprint of the enabled entry set and `get_server_info` (version, toolsets, adapter) against the allowlist's; the pinned commit and lock hash.
4. L4. Reply fields of `etabs_get_frame_details` on a real analysed model (end point names against the joint names of `etabs_get_joint_reactions` rows, shape names, `dims` keys, local-angle sign and unit, design-orientation spellings), recorded; the material rows behind `etabs_list_materials`; area `thickness_mm` and material.
5. L5. A server `timeout` during a write and during an analysis, the units afterwards, each reconciliation outcome of `etabs_reconcile_operation`, `locked` after a completed analysis, and `etabs_delete_analysis_results` under approval.
6. L6. Fingerprint stability and the blind spots of the read set (the 0002 S-04 pattern on the new reads).
7. L7. `etabs_run_design` (steel, concrete) and the design result readers: what runs, and whether `etabs_list_design_combinations` works on concrete (EG-1, V-18).
8. L8. Non-ASCII model path at analysis (EG-4, V-25); backslash against forward-slash paths (V-19).
9. L9. `close_started` on a launched hidden instance and on a visible one (Q3); the host-instance lock across two engine processes.
10. L10. Record mode on a copy, and the owner's review of the recordings before commit.
11. L11. `eng-harness doctor` on the owner's machine, including the entry-point pin and the single-topology warning.
12. L12. `ENG_HOST_ADAPTER=fake` over MCP on the owner's machine (Windows only): the fake serves the adapter's workflow tests end to end without ETABS.

Plan 0018 (sap2000-mcp adapter; spec §12). Nothing here runs in CI. On a copy of a frame model, SAP2000 26:
60. L0. `sap2000-mcp --list-tools --include-unverified` (and `--json`): the served set and every served tool's harness class against spec 0018 §4.3; the fingerprint against the allowlist header.
61. L1. Server start with the spec 0018 §4.1 flags, hidden launch, the pid from `sap_get_server_info`, survival after unrelated calls, stop-on-server-exit, and the exit of the launched instance (AC6, AC8).
62. L2. `sap_open_model` and `sap_save_model` on `.SDB`: hash change, backup behavior, copy equality (AC6).
63. L3. Replies of every `serve` list tool: `name` with `label`, paging, suffix set, and that no story tool is listed (AC9, AC10).
64. L4. Save-as lineage and `model_id`/`model_revision` across rename and save-as cycles: whether the harness-side identity store can retire (ADR-0032).
65. L5. `sap_create_model` blank: no default sections, then `define_*` and use (Q4, SP-1).
66. L6. `dry_run`, `op_id` replay (same inputs return the first result) and `CONFLICT` (same `op_id`, different inputs); `sap_reconcile_operation` outcomes after a killed call (AC13 to AC15).
67. L7. `sap_run_analysis` with `wait` true and false: duration (sizes the `long` timeout), lock state after, and the `sap_set_run_cases` selection semantics (AC17, SP-6).
68. L8. Sign, axes and station semantics of reactions and frame forces; case/combo selection and its restoration (AC18).
69. L9. `sap_run_design` for steel and concrete and the shape of `sap_get_design_results` per member type (AC19, SP-3, Q6).
70. L10. `sap_list_tables`, `sap_get_table_fields`, `sap_read_table` keys for the readers (loads, restraints, definitions); the owner commits the recorded keys (AC20, SP-4).
71. L11. `sap_check_model` findings on a known-good and a known-broken copy (AC21).
72. L12. `sap_assign_frame_local_axes` and `sap_get_frame_details`: what orientation information truly exists (SP-5).
73. L13. Record mode on a SAP2000 copy (`uv run python acceptance/scripts/record_sap2000_mcp.py --config harness.toml --model <copy.SDB>`): scenario, owner review and commit of recordings, and contract-test verification against the real server (AC23).

## Revit (plan 0011 T15, spec 0011 §12, spike S-05)

Plan 0011 (Revit adapter, T15, spec §12). The owner runs spike S-05 in an attended session on a copy of a structural model with columns, framing, levels and grids. CI uses synthetic Revit processes.

1. **L1** Compare live `tools/list` for both roles with the pinned fingerprints. Check `catalog_version`, enabled toolsets, the Revit version, and whether the loaded add-in matches the hashed files.
2. **L2** Check the field names, ID types and `_warning` in replies from every allowlisted read.
3. **L3** Record when the destructive dialog appears, its text and 500-character summary, and what Yes, No and no answer do. Check which reads reply while it is open, what happens to queued calls, and the actual call deadline.
4. **L4** Exercise a write Revit rejects. Check transaction status, undo entries, whether a batch rolls back in full, and any warning dialogs on commit.
5. **L5** Break the pipe during a write. Compare the resulting state with §4.10 and the timeout text with §4.7. After an applied first attempt, check whether the resend reports a consumed token or only “NOT executed.”
6. **L6** Check vertical and sloped column locations, base and top from the bounding box, the rotation parameter, and the level reported for a column spanning stories.
7. **L7** Confirm the specification identifiers and raw values for the mapped parameter roles. Observe which double values each write tool converts.
8. **L8** Change a structural column's type. Check whether `ElementId` and `UniqueId` survive and what happens to joined framing.
9. **L9** Test active-document checks with two documents and a switch between calls. Test opening a copy, the refusal with unsaved changes, and the workshared-file case.
10. **L10** Check hashing a file open in Revit, ID equality between the original and the copy, and what the harness records after an engineer saves.
11. **L11** Make an engineer edit between two reads and check whether the fingerprint detects it.
12. **L12** Verify the owner's column family parameter names, the shared GUID for `Sasaah_EtabsElementId`, and the material parameters.
13. **L13** Verify pipe names and targeting with two Revit instances running.
14. **L14** Run the mapping calc on a real ETABS and Revit pair. Check the confirmed offset, tolerance, and ambiguous pairs.
15. **L15** Run record mode on a copy and have the owner review all recordings before committing them.

## Revit-MCP (plan 0019 T14, spec 0019 §12)

Plan 0019 (revit-mcp adapter; listed by T14, spec §12). Nothing here runs in CI, and nothing here starts
Revit: the server attaches to the one Revit instance you already have open (with the revit-mcp add-in
loaded and a model open), and the adapter never starts, exits or closes Revit or a document. Every step
below runs on a copy of a structural model with columns, framing, levels and grids; only the synthetic
fake under `tests/fakes/revit_mcp/` has run these checks so far, and no result is claimed until you run
them.

Install and configure first. The `revit-mcp` checkout sits at the pinned commit
(`f07b31ec17d8c10f560000f48020027c79f8e858`, server version `1.0.0rc1`) with its `.git` present, `uv` is
on PATH, and the add-in is installed in Revit. In `harness.toml`:

```toml
[servers.revit]
adapter = "revit-mcp"
command = "<absolute path to uv>"
args = ["run", "--project", "<absolute path to the revit-mcp checkout>", "revit-mcp", "serve",
  "--timeout-fast", "<s>", "--timeout-normal", "<s>", "--timeout-long", "<s>",
  "--allow-dir", "<folder the server may open and save in>"]   # repeat --allow-dir per folder
checkout = "<absolute path to the revit-mcp checkout>"
host_instance = "<optional Revit pid>"        # omit to bind the instance the server reports
toolsets = ["core", "read", "structure_read", "families", "file", "edit"]   # required, six only
workspace = "<run workspace>"                 # optional
client_grace_s = <required>
max_restarts_per_run = 1
shutdown_grace_s = 10
build = { server_commit = "<40 hex>", uv_lock_sha256 = "<64 hex of revit-mcp uv.lock>", version = "1.0.0rc1" }
host_key = "revit"
audit_log = false

[servers.revit.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = <required, greater than the --timeout-long value in args>
```

The three `--timeout-*` flags and every `--allow-dir` live in `args`, never as section keys, and no
timeout has a default. Never put `--host-mode`, `--host-instance`, `--toolsets`, `--workspace`,
`--plans-dir` or `--include-unverified` in `args` (the adapter builds them from the section, and a live
run never lists unverified tools), never `--call-timeout-sec` or `--audit-log` (the server has neither),
and set no `ENG_*` or `REVIT_MCP_*` variable outside the section. `toolsets` is required and always
passed, because the server default enables the `plans` toolset, which the harness never serves.

Run the doctor first, with Revit open on the copy, from `packages/eng-harness`:
`uv run --package eng-harness eng-harness doctor`. Expected: every revit-mcp row `ok` — the checkout
present with `.git`, the pinned build (checkout HEAD, the `uv.lock` hash and the allowlist commit
against the pin), `revit_get_server_info` at the pinned version, the tool-list fingerprint, the bound
instance pid with a `src/revit_mcp/versions/<year>.toml` in the checkout for its Revit year, the
approval-mode row reading "not reported by the server; it lives in the add-in settings in Revit", the
allowed dirs from your `--allow-dir` flags, the open document's base name, and no warn on the timeout
row (`call_timeout_s` greater than `--timeout-long`). A `fail` row gives exit 1: fix the pin, the
instance or the timeouts before any step below. With no Revit instance bound, the instance and document
rows fail by design.

1. **L1** The live `tools/list` of the `main` role against the allowlist fingerprint (the doctor's
fingerprint row), plus the real binary in fake mode against the synthetic fake's schemas: run
`revit-mcp serve --host-mode fake --toolsets core,read,structure_read,families,file,edit` from the
pinned checkout (through `uv run --project <checkout> revit-mcp serve ...`) and request `tools/list`.
Expected: the 31 allowlisted tools, each `inputSchema` equal to its entry in
`tests/fakes/revit_mcp/schemas.json`, and no `plans`, export, delete or move tool served. Record also
the server and add-in versions, the Revit year, the toolsets on, the approval mode as set in the
add-in settings, and the allowed dirs.
2. **L2** Every allowlisted read on the copy (`revit_get_server_info`, `revit_get_model_status`,
`revit_list_levels`, `revit_list_grids`, `revit_list_structural_columns`,
`revit_list_structural_framing`, `revit_get_elements`, `revit_get_element_parameters`,
`revit_get_type_parameters`, `revit_list_family_types`, `revit_list_structural_section_types`,
`revit_list_worksets`, `revit_get_model_warnings`). Expected: every element carries `unique_id` and a
64-bit `element_id`; lengths and angles carry `_mm` and `_deg` suffixes; `model_id` is the stamped
`mdl_...` id; `model_revision` is an integer in the status data and in provenance, whose host block
names the program, version, pid and add-in version. Record any field the adapter does not yet map.
3. **L3** `dry_run: true` on a setter (for example `revit_set_element_parameters` on one column).
Expected: the reply returns the change set it would apply, a re-read shows every value unchanged
(rollback), and the `dirty` flag is as it was before the call; record both readings.
4. **L4** The approval, on a destructive checkpoint apply (`revit_apply_document_checkpoint` with
`confirm: true`) with the add-in approval mode set to `destructive`: answer Yes (the checkpoint is
applied), then No on a second apply (expected `CONFIRMATION_REQUIRED`, "declined in Revit", nothing
applied), then give no answer (record when the server timeout fires and what a queued call does
meanwhile).
5. **L5** A killed call mid-write: start a setter write and kill the call (close the client, or stop
the server) after the request is sent. Expected: `TIMEOUT_UNKNOWN_OUTCOME`, then
`revit_reconcile_operation` with that write's `op_id` settles it as `applied` or `not_applied`, and a
re-read agrees with the settlement; resending the same `op_id` with the same inputs replays the first
result instead of applying twice.
6. **L6** Rotation, section dimensions, base and top, and the level of a column spanning stories, on
columns of known size and rotation. Expected: `rotation_deg` readable (or recorded `null` where it is
not), `b_mm` and `h_mm` (or `d_mm`) from `revit_list_structural_section_types` matching the family
types, base and top from the column record, and the reported level the column's base level.
7. **L7** The framing `usage` values from `revit_list_structural_framing` across the model's beams and
braces. Expected: a short distinct-value list to record; the adapter maps framing to `beam` or `brace`
only from values this step confirms, and otherwise keeps `other`.
8. **L8** Type assignment (`revit_set_element_type` on one column, on the copy). Expected: the column
keeps its `unique_id` and `element_id` with the new `type_id`, and joined framing is unchanged.
9. **L9** Active-document behavior: open a second document in the same Revit, then (a) switch the
active document between calls (expected: the next write read refuses with `CONFLICT`, `model_open`,
and nothing is sent), (b) open a copy through the adapter with the second document still open,
(c) try the open with unsaved changes pending (record the refusal), and (d) point the adapter at a
workshared file (expected: `PRECONDITION_FAILED`, `model_open`, before any write).
10. **L10** Save lineage: `revit_save_document` (expected: the stamped `model_id` and the harness
identity are kept and `model_revision` moves up by one — the adapter's own save, never
`MODEL_CHANGED_OUTSIDE`), then `revit_save_document_as` to a new path (expected: the same stamp, the
new file registered `derived_from` the saved-from identity), then an engineer save by hand in Revit
(expected: the same stamp and identity kept, only the revision moved).
11. **L11** An engineer edit between two reads: read the state, change one column by hand in Revit,
read again. Expected: `model_revision` has jumped and the second read reports
`MODEL_CHANGED_OUTSIDE`; the fingerprint also changes when the edit is inside the read set.
12. **L12** Your column families: the family and type names, the GUIDs the role map resolves by
(`guid` and `builtin` references), and the material parameters. Expected: each mapped role resolves on
every column family in the model, by GUID where you configure one; a `name` reference matches exactly
one parameter per target or is refused before any call.
13. **L13** Two Revit instances and `--host-instance`: with two instances open, set `host_instance` to
one pid. Expected: the bound instance reported by `revit_get_server_info` is that pid (the doctor's
bound-instance row agrees), a second engine on the same instance gets `HOST_LOCKED`, and no tool on
the allowlist switches the bound instance.
14. **L14** The mapping calc on a real ETABS and Revit pair (a copy of each): the confirmed offset and
tolerance from the design basis, the ambiguous pairs reported as ambiguous (never silently paired),
and your approval of the map before any write.
15. **L15** Record mode on a copy, with the record script added later in this lane
(`acceptance/scripts/record_revit_mcp.py`, following the `--config` and `--model` pattern of
`record_revit.py`): `uv run python acceptance/scripts/record_revit_mcp.py --config harness.toml --model
<copy>` from `packages/eng-harness`. Expected: the scenario records against the real server into
`acceptance/recordings/`; read every recorded file yourself for model titles, paths and user names
before committing it (`acceptance/recordings/README.md`), then run the recordings contract tests so
the adapter is checked against the live replies.

Retirement note: the `sasaah-revit-mcp` adapter (plan 0011) stays fully working beside this one until
the live checks above pass on your machine. A later work item then retires its allowlist, config wiring
and docs; plan 0019 itself adds without deleting.

## IDEA StatiCa (plan 0014 T9, spec 0014 §12, spike S-08)

Run these checks in an attended owner session on an anonymized `.ideaCon` copy. Use a separate
`[servers.idea]` configuration for each route. For REST, start the IDEA Connection service before testing.
Run `uv run --package eng-harness eng-harness doctor` and keep its output with the session evidence.

- **L1.** Compare the live `tools/list` fingerprint to the pinned allowlist. Record `idea_status` for each installed version, including `has_rest_api`, hidden calculator availability, `service_version`, `read_only`, `script_enabled`, and the routes available.
- **L2.** Write an owner-supplied reference load with `idea_native_set_loads` to a new output file. Read it back and compare the same effect in IDEA's interface. Compare with an attended `idea_set_loads` session and IOM export to establish the in-memory tool's units (IG-1).
- **L3.** Capture native load and calculation replies, including checks, errors, warnings, digest, effect and segment fields, and `forcesPercentageOnSegments`. Verify what `position` and `beamSegmentId` identify.
- **L4.** Change a load in memory and calculate on each applicable route. Compare with the result from the native file-write route to see whether the in-memory edit reached the calculation (IG-3).
- **L5.** Use a calculation known to exceed the configured `call_timeout_s`. Observe whether REST work continues, what the next call sees, and whether the native calculator process is cleaned up. For a timed-out native load write, check whether the destination exists and read it back if present.
- **L6.** Compare `check_value` with `check_status` and `skipped`. Capture zero or absent values with a true status, results across cases, and limits other than 100 percent (Q12).
- **L7.** For the REST service and hidden calculator, observe what happens with no license seat. Record exact error text, elapsed time, and whether the call hangs.
- **L8.** Stop the service and separately exercise failed live project creation. Capture the exact offline-stub markers.
- **L9.** Use the owner's reference joint and hand-verifiable load to confirm each mapped component, sign, and member end. Commit the confirmed map and its reference case through review (Q11).
- **L10.** Check whether REST keeps the uploaded file open and whether it must be closed in IDEA before file-copy promotion.
- **L11.** Repeatedly open and close the same copy in one server process. Record any changed behavior or stale project state.

From `packages/eng-harness`, record each route with
`uv run python acceptance/scripts/record_idea.py --config <route-config> --model <copy.ideaCon> --connection <name-or-id>`.
Use the connection name for native or the numeric connection ID for REST. Add `--calculate` for check results
and, on native only, `--apply-loads <owner-prepared-loads.json>` for a load write and read-back.
The recorder stages its own copy and writes the name mapping in its private run directory. Review each exchange
for client, project, and person identifiers before committing the recordings. Then run
`uv run pytest tests/contract/test_idea_recordings.py -m recorded`.

## IDEA StatiCa with idea-statica-mcp (plan 0020 T10b, spec 0020 §12)

Run these checks in an attended owner session with a licensed IDEA StatiCa install, on an anonymized `.ideaCon`
copy per step (never the original). Keep one log per session day at
`packages/eng-harness/acceptance/logs/idea-statica-2026-12-<day>.md`: paste the doctor output and the command
each step ran, what you looked at, the values or error texts you compared, and the outcome per item. Recordings
the steps produce go under `acceptance/recordings/idea-statica-mcp-<build>/` after your review
(`acceptance/recordings/README.md`); the log names the committed folder.

One `[servers.idea]` section per route (`legacy21` and `rest` are different configurations, never `auto`):
`adapter = "idea-statica-mcp"`, `command` = the absolute path of the installed `idea-statica-mcp` entry point,
`args = ["--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]` (the named server defaults,
stated explicitly; size `--timeout-long` and the role's `call_timeout_s` from the calculation time L6 measures),
`toolsets` = `core, file, read, edit, link, analysis, results` on `legacy21` and those plus `define` on `rest`,
`host_instance` = the IDEA 21.x install directory or version on `legacy21`, `service_url` = a loopback URL on
`rest` only when no service is installed, `audit_log = false`, `host_key = "idea"`, one `main` role with classes
`["session", "call", "long"]`, and `[host_programs.idea]`. At the start of each route's session run
`uv run --package eng-harness eng-harness --config <route-config> doctor` from `packages/eng-harness` and paste
the output into the log: every row must be `ok` (the timeout rows warn) before you drive IDEA.

- **L1 (the pin).** In the idea-statica-mcp checkout run `git status`, `git rev-parse HEAD` and
  `Get-FileHash .\uv.lock -Algorithm SHA256`. The candidate pin to re-check is server commit
  `5c154b5ae0a8c4c2052a2f7662b98c3c0a6c2ce1` on a dirty tree (four modified files) with `uv.lock` SHA-256
  `ea32fd9a434b67fa3870c6c32437b620de4ed8f9b13bae662662082a176132f9`: a dirty tree or a different hash means the
  pin is not yet clean, and recording against it proves nothing until the owner names the clean commit and the
  allowlist and both configurations are re-pinned to it (a lead task, not a session edit). Then run the entry
  point with `--version`, `--list-tools` and `--list-tools --include-unverified` once per installed IDEA version
  (21.x, 24.x, 26.x as available), and again as `uv run --project <checkout> idea-statica-mcp` with the same
  flags: both launch forms must answer. Record in the log: the clean commit, the lock hash, the version string,
  the listed-tool count with and without `--include-unverified` per version (28 served on `legacy21`, 44 on
  `rest`, the `view` toolset never served), and which launch forms answered.
- **L2 (open, save, close).** On a copy, run
  `uv run python acceptance/scripts/record_idea_statica.py --config <route-config> --model <copy.ideaCon>` and
  keep its run folder. Look at the recorded exchanges (`idea_open_project`, the second open refused with
  `CONFLICT`, the save without `confirm` refused, the confirmed save, the close) and, next to the copy, the
  backup file the confirmed save wrote: open the copy and the backup in IDEA StatiCa and confirm they are the
  same model. Repeat the script once in the same server process shape (run it again against a second copy) to
  see repeated open/close behave. Record the model and backup file names and SHA-256 hashes before and after
  (`Get-FileHash`), the backup contents verdict, and the two refusal codes.
- **L3 (status lifecycle).** From the L2 recording and one hand session in the IDEA UI: note `model_revision`,
  `dirty` and `analysis_current` on open; make one edit in the UI and save the copy by hand, then read the status
  again (a second record run on the same copy); run the calculation (L6) and read the status once more. Confirm
  `model_id` is stable, the revision bumps once per applied write, `dirty` clears only at `idea_check_model`,
  `analysis_current` clears on every write, and the outside-change warning appears after your hand save. Record
  the status reply at each point.
- **L4 (loads by reference).** The record script writes no loads: put the reference load into the copy in the
  IDEA UI (or by IOM import), then run the record script and read its `idea_list_load_effects` exchange against
  the UI and against an IOM export of the same copy: units (kN, kN·m), member mapping, the sign rule (IG-2),
  zero-effect handling, and what `forcesPercentageOnSegments`, `position` and `beamSegmentId` identify (IG-8,
  IG-9). When the adapter's load write is wired (plan 0020 T7/T9), repeat the step with `idea_set_load_effects`
  by reference instead of the UI and compare the read-back. Record the UI value, the IOM value and the reply
  value side by side per load effect; any disagreement stops the session here.
- **L5 (joint link).** On a copy with a joint bundle: store the joint link (UI or `idea_set_joint_link`), read
  it back with `idea_get_joint_link`, and apply the matching bundle with `idea_apply_joint_loads`; then change
  one bundle byte and apply again (the harness refuses with `CONFLICT` before sending, or the server reports
  the stale fingerprint only in `idea_check_model` — whichever the live server does, record it), and try a
  single-joint update against a typical connection (refused). Record the sidecar file the server wrote, the
  bundle fingerprint in it, and each reply.
- **L6 (calculation and verdicts).** Run the record script with `--calculate` on a copy with at least two
  connections, once per route. Compare `idea_get_check_results` with the IDEA UI: the governing check and its
  ratio, a zero or absent value beside a true status, the kernel messages verbatim, and the stale-results
  refusal recorded before the calculation ran. Record the UI governing value and the reply's governing item per
  connection, the elapsed calculation time (it sizes `--timeout-long` and `call_timeout_s` in both
  configurations), and commit the reviewed recording, then run
  `uv run pytest tests/contract/test_idea_statica_recordings.py::test_adapter_on_recordings` from
  `packages/eng-harness`.
- **L7 (timeouts and reconcile).** On a throwaway copy config only, set `--timeout-normal` (and for the
  calculation `--timeout-long`) below the time the step in L6 took, then run the record script with
  `--calculate`: record the error code and `op_id` (a write timeout is `TIMEOUT_UNKNOWN_OUTCOME`, a calculation
  timeout `TIMEOUT_NO_EFFECT`), then decide the outcome with `idea_reconcile_operation` or a status read and
  confirm nothing was written twice. In Task Manager, confirm the server's bridge or service child processes
  are gone after the script ends. Restore the timeouts afterwards. Record the elapsed time, the codes, the
  reconcile verdict and the process check.
- **L8 (unsupported refusals).** Call one tool the pinned coverage marks unsupported on the connected version
  (for example `idea_export_report` on `legacy21`) and one tool of a toolset that is not enabled (for example a
  `view` tool): record the exact error code and message for each (`NOT_SUPPORTED_BY_VERSION` naming the reason,
  `NOT_FOUND` for the hidden tool). Repeat on the other route if it is installed.
- **L9 (licensing).** With no license seat free (sign out of the license, or use the machine that has none),
  open the copy and run a calculation: record the exact error text, the elapsed time, and that the call ended
  within the configured `call_timeout_s` instead of hanging. Free a seat again and confirm the same steps then
  succeed.
- **L10 (REST route).** Run the L2/L6 steps twice on `rest` copies: once with no `service_url` key (the server
  auto-starts the installed Connection service) and once with `service_url` pointing at a service you started
  yourself. After each script ends, check Task Manager: the auto-started service is stopped, your own service
  is still running. Then export IOM from one copy and import it into a new copy (`idea_export_iom`,
  `idea_import_iom`) and confirm the new copy opens with the same connections. Record which form each run used
  and the process check after each.
- **L11 (report, stiffness, templates on 24/26).** On a 24.x or 26.x copy: export a report
  (`idea_export_report`) and open the produced file, read `idea_get_connection_stiffness`, export a connection
  template (`idea_export_connection_template`) and list the templates (`idea_list_templates`). Record the
  output file names and sizes and the stiffness reply.
- **L12 (IOM create on 21.x).** On IDEA 21.1: create a project from IOM (`idea_create_project` /
  `idea_import_iom`, the server's `CreateConProjFromIOM` path) into an empty folder and open the produced file
  in the 21.1 UI; then try creating a project with no IOM input and record the refusal
  (`NOT_SUPPORTED_BY_VERSION`). Record the produced file name and that the UI opened it.

Plan 0009 T10b (providers; spec 0009 AC31 to AC35, AC45, AC48). Needs the owner's keyring and a local model endpoint; only the fakes have run these:
26. `uv run python -m eng_harness.providers check` with the owner's keys in the keyring: one line per configured provider (`ok` with its latency, or the error code), no key or endpoint printed, and a non-zero exit when one fails.
27. A shadow run whose released point has an evaluation record that no longer matches the provider's model version: the release is dropped (`provider_changed`), the point stays in shadow, and the run header lists the drop under `dropped_releases`.

Plan 0007 T11 (spec 0007 section 12 and AC35; acceptance A1 to A7 on benchmark B-1). Needs the owner's ETABS; nothing here runs in CI:
L1. A full cycle on a copy of a real model: the reply fields of `csi_design_results` (steel and concrete), the columns of `Analysis Messages` (EC-G3), the rows `csi_results_story_drifts` returns for named combinations and no case, and whether `check_model` reports `READBACK_UNAVAILABLE` after a first write.
L2. `csi_save_model` as a new revision and `csi_open_revision` on a server-launched instance.
L3. The engineer editing by hand in the visible launched instance, saving, and pressing "I edited by hand".
L4. Acceptance A1 to A7 on benchmark B-1 (all of A4), with `cycle-timings.json` filled into the owner's sheet. A3 and A7 on each run folder: `uv run --package eng-harness python -m eng_harness.report audit-sources <workspace>/runs/<run_id>` (exit 0: no literal at an engineering parameter; 1: findings, one line each with step path, tool and argument) and `... count-prompts <run folder>` (one line per cycle with its count and the counted requests; exit 0 always, the A7 bound depends on the path, spec 0007 4.9; report the D-3 prompts separately until EC-G3 is resolved, spec Q10). Both read the folder only and accept a run still under way ("run in progress as of seq N"); `--json` prints one object.
L5. An ETABS kill and a process kill at analysis, apply and promotion (A6).
L6. Promotion when the original is open in the engineer's ETABS (file lock).
L7. Whether `csi_model_info` reports `locked` true after an analysis, whether the step 7 save as a new revision clears it, and that a cycle on a locked model takes the v1 exit of spec 0007 4.5 (the engineer unlocks in ETABS by hand before `more_edits` or `hand_edit`).
L8. `csi_launch` with `visible: true` shows the instance; the step 2 open of the original and the working copy happen in it, and the engineer can edit and save there.

Plan 0010 T12 (isolated footing report; spec 0010 section 12 L1 to L6). Needs the owner's machine with ETABS (and SAFE 22 for L4); nothing here runs in CI:
L1. Sign and axes of ETABS joint reactions for the footing statics (ACI plan section 4 "Reaction convention"); which joints report reactions.
L2. Column section axes and `rotation_deg` values on a copy of a real model (spec 0010 4.4.1 S5): which of a rectangular column section's `b_mm` and `h_mm` lies along local axis 2 at rotation zero.
L3. A full run on a copy of a real analysed model: the schedule against the engineer's own design of the same footings (F1, F6), the read-only check with the file hashes before and after (F3), and the journal timings against the benchmark (F7).
L4. The SAFE stage on a prepared copy: load import with its replace semantics, analysis, the soil-pressure columns (SAFE L5, L6) and the punching dimensions (SAFE L8), the base-reaction sign (SAFE L7), and the equilibrium check.
L5. The program comparisons PC-1 of the ACI plan section 4 against SAFE.
L6. Decision-model suggestions with a real provider after spike S-07 (spec 0009 Q1).

Plan 0013 (column workflow; listed by T14, spec 0013 section 12 items 1 to 8). Nothing here runs in CI. On copies of an owner project, ETABS through etabs-mcp and Revit in an attended session:
1. A full `column_design` run on ETABS with steel and concrete columns, including the replies of `etabs_get_frame_forces` for the selected combinations and of `etabs_get_design_results` for columns (CW-G1).
2. A proposal that matches an existing section, applied and read back.
3. The sign of `P` and the local axes of `M2`, `M3` against `b_mm`, `h_mm` on a non-square column (CW-G9, CW-G10).
4. A hand edit between cycles.
5. A `column_revit_update` run in an attended Revit session with the owner's column families (role map, dialogs, new types, assignments, read-back), RV section 12 L3, L6, L8, L12, L14.
6. Orientation of non-square columns in both models (CW-G7).
7. A process kill during the Revit writes.
8. The column-review benchmark (Q11, CA8).
Plan 0015 T14 (task log; spec 0015 sections 4.5 to 4.7 and 4.10). Nothing here runs in CI. The owner runs
every command himself in PowerShell from the repository root, with a `harness.toml` holding the `[tasklog]`
section (spec 0015 4.6). In every item, `$tl` means `uv run --package eng-harness python -m eng_harness.tasklog`:
1. PowerShell said-files (spec 0015 4.5.2, AC3): write the owner's words to a file with the file tool he
   trusts, or in PowerShell `Set-Content -Encoding utf8 -Path .eng\tasklog\in\said.txt -Value "<owner words>"`,
   then run `$tl open --said-file .eng\tasklog\in\said.txt --lang ar --title "<title>"`. He should see the task
   id and the stored text echoed byte-exact (Arabic intact, no `?` runs) with its `text_sha256`. A file holding
   invalid UTF-8 bytes (for example written by `[IO.File]::WriteAllBytes` with bytes `0xFF 0xFE`) is refused
   with exit 3 and nothing is written.
2. The sparse worktree on its local branch (spec 0015 AC13, 4.7): run
   `git worktree add -b eng-tasklog .eng\tasklog\worktree` from the integration branch, then
   `git -C .eng\tasklog\worktree sparse-checkout set --no-cone /tasklog/ /.gate/`, and point
   `[tasklog] worktree` in `harness.toml` at `.eng\tasklog\worktree`. He should see
   `git -C .eng\tasklog\worktree symbolic-ref HEAD` print `refs/heads/eng-tasklog` with no upstream
   (`git -C .eng\tasklog\worktree rev-parse --abbrev-ref eng-tasklog@{upstream}` fails), only `tasklog` and
   `.gate` in that folder, and `$tl status` accepted; the main checkout on its own branch, index and files
   untouched by every command.
3. The user-level push file (spec 0015 4.6, AC26): the owner writes
   `%APPDATA%\eng-harness\tasklog-push.toml` himself holding `push = true`, `integration_branch = "build/v1"`
   and `remote = "<the origin URL>"`, then runs `$tl status`. He should see `push=True` and his branch in the
   status line. A copy of that file placed inside the repository and named through `APPDATA` is refused by
   `$tl push` with exit 3 naming the inside-a-working-tree rule, and nothing is pushed.
4. `install-hook` by the owner, and the shipped hook's SHA-256 (spec 0015 4.7, AC35): the owner himself runs
   `$tl install-hook` (never the agent). He should see the hook path and a `sha256=` value; then
   `(Get-FileHash <hook path> -Algorithm SHA256).Hash` lowercased equals that value and the `hook_sha256`
   that `$tl status` prints, and `hook_in_place=True`. Running it again over the identical hook succeeds; a
   different existing `pre-push` hook is refused and left unchanged.
5. The hook interpreter on Windows (spec 0015 4.7): git runs the shipped `#!/usr/bin/env python3` hook through
   the `sh` of Git for Windows. The owner runs `sh -c "python3 --version"` (in Git Bash, or the `sh.exe` under
   his Git install) and should see a real `Python 3.x.y` line, not a shim or store-stub error. Then he makes
   one log-only commit with `$tl commit --task <id>` and runs `$tl push`: the push succeeds. A mixed commit
   (one source file changed in the log worktree) pushed by hand with `git push origin HEAD:refs/heads/build/v1`
   is refused by the hook with `pre-push refused` naming the commit. If the hook cannot start, git fails the
   push before anything is sent: put a working `python3` first on `PATH` and repeat this item.
6. The interim push form (spec 0015 4.7, "Before the hook is installed", Q3): while item 4 is not done,
   `$tl push` refuses for the missing hook and prints no push command. Instead the agent runs the checks
   (including `$tl check --unpushed`) and prints the one push command for the owner; the owner runs that
   command himself, in the log worktree, and should see a fast-forward update of `build/v1`. The agent never
   runs it with the owner's login.
7. Offline work (spec 0015 4.7, AC26): with the network off (or the remote unreachable), `$tl push` exits 3
   naming the commits left local, and `$tl status` lists them under `unpushed:`. Logging, `commit` and
   `check` need no network and keep working. Back online, `$tl push` pushes exactly those commits.
8. Rotation and `withhold` (spec 0015 4.4, AC27): if a credential is found in a pushed line, the owner rotates
   that credential at its provider first. Only then, with his consent in the live session, the agent runs
   `$tl withhold --task <id> --seq <n> --field <f> --rule <r> --reason "<why>"`; the owner should see the one
   `docs(tasklog): withhold <id>` commit, the `<withheld:<rule>:<12 hex>>` marker in place of the span in
   `records.jsonl` and STORY.md (the original stays in the private history; never a force push), and
   `$tl check --task <id>` passing clean. The owner then runs `$tl push` himself through the helper.

Plan 0022 (generic-mcp adapter, dxf-mcp profile; listed by T10, spec 0022 section 12). Nothing here runs in CI, and
only the synthetic fake has run these. Every item is on COPIES of real drawings (never an original), driven through
dxf-mcp by the generic adapter over one `[servers.dxf_mcp]` section in `harness.toml`: `adapter = "generic-mcp"`,
`profile = "dxf_mcp"`, `command` your installed dxf-mcp entry point, `args` with `serve`, the `--toolsets` you enable
and `--dwg-backend auto`, `client_grace_s` and `shutdown_grace_s` set, the `build` pin copied from the `[build]` table
of `adapters/generic_mcp/profiles/dxf_mcp.toml` (server commit, `uv_lock_sha256`, version), `host_key = "dxf"`, and
the single role `[servers.dxf_mcp.roles.main]` with `classes = ["session", "call", "long"]` and its `call_timeout_s`.
Run `uv run --package eng-harness eng-harness doctor` first (L10) and keep its output with the session evidence.
Nothing here starts AutoCAD or any other host program for you; where a check says to eyeball a drawing in AutoCAD,
that is your own session on the copy.
L1. Server start: start the section as configured, for each enabled toolset selection in turn. Look at the live
`tools/list` fingerprint per toolset against the profile's, the `--dwg-backend auto` detection result (which
converter, if any, it found), and the pinned commit and lock hash the build check compares. Record: the fingerprint
per toolset, the detected converter or its absence, and any tool the live list serves that the profile does not
declare (or the reverse).
L2. `dxf_open_drawing` on a copy of a real `.dxf`: open it with the engineer-confirmed `drawing_units`, open the
same path again, then `dxf_get_model_status`. Look at the `drawing_id` (the second open reuses it), the status
row's `sha256` and `revision`, and `confirmed_units`. Then edit the copy by hand in your own editor and read the
status and a list again: look for the `MODEL_CHANGED_OUTSIDE` warning once. Record: both `drawing_id` values, the
status fields, and whether the outside-edit warning appears exactly once.
L3. `dxf_check_model` on the same copy: run it with no tolerance, with a `tolerance_mm` of your choosing, and again
after one edit. Look at the issue codes against the mapping and the `only_new` delta after the edit. Record: the
codes before and after, and what the tolerance changed.
L4. Reply fields on the real drawing, eyeballed against the drawing in AutoCAD: one layers read, one entities read
(the `_*_mm` and `_deg` fields), texts with decode on and off, one table read, and the candidate tools the profile
does not yet serve (`dxf_find_beam_centrelines`, `dxf_read_grids`, `dxf_find_slab_panels`). Look for uninterpreted
entities left out with `info` issues. Record: every field name or spelling that differs from the documented reply
shape, and the candidate tools' reply shapes.
L5. Save lineage and the working copy: `dxf_save_drawing_as` to the opened source path (expect the refusal), then
to a fresh revision path; a harness `working_copy` of the copy and a `restore` of the saved file through the
generic host port. Look at the source-path refusal, the revision the save reports, the working copy's SHA-256
against the original's, and the restored copy opening with a hash check. Record: the refusal, the revision path
and its hash, and whether the hashes match.
L6. A timeout during an edit and during a save: cut the call (let the role time out, or stop the server mid-call),
then `dxf_reconcile_operation` for that `op_id`, and read the next `dxf_check_model`. Look at each reconciliation
outcome (`applied`, `not_applied`, `partial`, `unknown`) and whether the check agrees with it. Record: the outcome
per cut and the check result after it.
L7. `.dwg` import through the detected converter (AutoCAD or ODA, from L1): `dxf_import_dwg` on a copy of a real
`.dwg`, in each verify mode the tool offers, then eyeball the converted `.dxf` against the source in AutoCAD
(your own session), and `dxf_export_dwg` back with verification on. Look at the verification result and any
geometry or text loss. Record: the converter used, the verify outcomes, and every visible difference. With no
converter detected, record that the import answers `NOT_SUPPORTED_BY_VERSION` instead.
L8. `dxf_export_pdf` and `dxf_export_image` on the copy: look at each output against the drawing as shown in
AutoCAD (layout, extents, text). Record: any clipping, scaling or text difference, per output.
L9. Record mode on a copy, and your review before any pin: run the L2 to L8 session once more with record mode on
over this section (the harness recording proxy wraps the section's transport; the run prints the recording
folder under `acceptance/recordings/generic-mcp-<version>/` and keeps the name mapping in its private run
folder). Then read every recorded file yourself, tool by tool, against the profile entries and the replies you
recorded in L1 to L8: field spellings, the sanitizer's placeholders, and any client, project or person name left
in free text (read `acceptance/recordings/README.md` first; delete the exchange or the recording if in doubt).
Only after that review may `fingerprint_source` in `adapters/generic_mcp/profiles/dxf_mcp.toml` become
`recording` with the recorded fingerprint: that is plan 0022 T7, a separate change, not part of this check.
Record: the exchanges you corrected or deleted, and your go or no-go per tool.
L10. `uv run --package eng-harness eng-harness doctor` on your machine, with the `[servers.dxf_mcp]` section above:
look at the entry-point path and `--version` against the pin, the live tool-list fingerprint row, the converter
probe row, the integrity level, the workspace class, and the single-topology warning for the one role. Record:
the full doctor output, and any row that disagrees with L1.

## Checks reported by the lanes of 2026-12-15/16 (not listed above)

Nothing here runs in CI, and only the fakes have run these. Each item names the pull request that needs it; the
resume file `docs/build/resume/PAUSE-2026-12-16.md` has the context.

N1. Steel host verdicts, version 2 (#749; spec 0007 4.4.3). On a copy of an analysed ETABS model with steel members, run
the steel design and read `etabs_get_design_results` through the edit cycle. Look at: every steel row carries
`error_summary` and `warning_summary` strings; a member ETABS flags with an error or a warning but with a ratio within
`limits.ratio_limit_ratio` is `NEEDS_ENGINEER` with the host's text, never `PASS`; a clean member within the limit is
`PASS`; a member above the limit is `FAIL`. Record: the reply of one flagged member and its verdict.
N2. SAP2000 launch binding (#736, #740; spec 0018 4.2). With one SAP2000 window of your own open on another model, start
a run on a copy through sap2000-mcp. Look at: the server's lock record
`<server workspace>\.eng\state\locks\instance-<pid>.lock.json` names the server process as `server_pid`; the session
binds that pid; at run end only the launched instance closes and your own window stays open with its model unchanged.
Record: both pids and the lock record.
N3. First live checks of the real-server fixes (#736, #737). For etabs-mcp and sap2000-mcp: the server starts with the
section's argv (no `--call-timeout-sec`), `tools/list` holds the full allowlisted set with `--include-unverified`, and
the doctor fingerprint row matches. For etabs-mcp: `etabs_read_table` with the `load_case`, `load_combo`, `story` and
`object_label` filters, and the retry after a launch failure. All tools are `unverified` on every server: the first
live run is their first verification, so compare each read's reply fields with the fake.
N4. safe-mcp after the lane 12 fixes (lane 9 `safe-review.md`): the section starts with `--include-unverified`; punch
dimensions `x_dim_mm`/`y_dim_mm` written and read back (server defect D1); reconcile after a killed `safe_save_model`
and `safe_save_model_as` (server defect D5). Record: each reply and the reconcile outcome.
N5. Task-log hook interpreter (#723; spec 0015 4.7). After `install-hook`, the hook's first line is `#!/bin/sh` and the
next lines name the absolute Python that ran `install-hook`; a `push` of a log-only commit succeeds with no `python3` on
PATH; after that interpreter is removed or moved, a push is refused with "the pre-push hook's interpreter ... is gone;
run install-hook again". Record: the hook's first five lines and both outcomes.
N6. Runs over two server sections are not wired yet (draft #747). `column_revit_update` (plan 0013 items 5 to 7) and the
footing SAFE stage (plan 0010 L4) cannot be assembled from one `harness.toml` until the owner's choice on #747 is
built; run those items after that merge.
N7. Workspace probe and doctor token read (#726). On your machine, `eng-harness doctor --no-servers` reports `workspace
| local` for a folder on C: and a real integrity level (`medium` in a normal terminal). Record: the two rows.
