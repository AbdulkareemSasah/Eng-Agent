# Recordings of the Sasaah servers

Recordings of real sessions with a Sasaah MCP server, made by the owner with record mode (spec 0002 section 4.8.1), one
folder per `<adapter>-<commit>+<exe>/`. They are test data, never packaged: `tests/fakes/recorded/` serves them and
`tests/contract/test_csi_recordings.py` / `tests/contract/test_revit_recordings.py` run them through the adapter and
compare the synthetic fake with them.

## Making one (owner only, on a copy that holds nothing you cannot publish)

CSI (ETABS / SAFE / SAP2000):

`uv run python acceptance/scripts/record_csi.py --config harness.toml --model <copy> --analysis --cases <names> --combos <names>`
(without `--analysis` it records launch, open and the model-state read only). Use `--product SAFE` for a SAFE model.

Revit:

`uv run python acceptance/scripts/record_revit.py --config harness.toml --model <copy.rvt>`

(records connection status, open and the model-state read; the copy stays open in Revit — there is no close tool). The
name mapping stays in the run folder the script prints, never here.

Revit-MCP (`revit-mcp` adapter, plan 0019 T12):

`uv run python acceptance/scripts/record_revit_mcp.py --config harness.toml`

Open the model copy you want recorded in your running Revit first. The script starts the configured
server in attach mode (`--host-mode attach`, plus `--host-instance` when the section sets one): it
never starts, exits or closes Revit, and it never opens, saves or writes a document. It records the
tool list, server info and model status, the levels, grids, structural and family reads, worksets
and warnings, `revit_check_model`, the change records, one read-only reconcile of a never-journaled
`op_id`, and one refused read as error-path evidence. Recordings land in `revit-mcp-<build>/` here.

One folder under `tests/fakes/recorded/` (`revit-mcp-<build>/`) is **synthetic, not live**: record
mode made it from the synthetic fake under `tests/fakes/revit_mcp/`, so CI can run the adapter over
recorded-shaped replies (`tests/contract/test_revit_mcp_recordings.py`). It proves nothing about a
live Revit; the live checks (spec 0019 section 12, L15) own that. Its folder README says the same.

## What record mode did, and what it cannot

Each `tools/list` and `tools/call` request and reply, and the `initialize` result, is a file `<seq>-<tool>.json`.
Replaced: model and file base names (`<model-1>.EDB`, `<file-2>.dxf`, by first appearance, extension kept), paths in the
run folder (`<run>/...`), other absolute paths (`<path>/<name>`), the user name, the home folder, and JSON string values
under the key `title` (`<title-N>`, or the matching model placeholder when the title equals a model stem). The
revit-mcp scenario also replaces `model_id` values with stable `<model-id-N>` placeholders and `op_id` values with
stable `<op-N>` placeholders (spec 0019 section 4.13), so recorded requests still match on replay. Dropped:
reads of the `Project Information` table. `manifest.json` lists every file with its SHA-256, the adapter, the build, the
tool fingerprint of the recorded `tools/list` (allowlisted tools) and the harness version.

Free text cannot be sanitized mechanically. **Before committing, read every file** for client, project or person names
in messages, table cells, section and load names, and folder names (a path with spaces inside a sentence is only partly
replaced). Delete the exchange or the recording if in doubt.

## After committing

`uv run eng-gate check --package eng-harness` runs the contract tests on the folder. A reply whose fields differ from
what the mappers read fails there: that confirms the fields of local-testing items 5 and 5c (CSI) or L15 (Revit), or
shows what to fix, in the mapper or in the synthetic fake first (spec 0002 section 4.8.3), never in the recording.
Setting `fingerprint_source = "recording"` and the recorded fingerprint in an allowlist is a separate allowlist change.
