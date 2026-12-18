# Synthetic revit-mcp recording — not a live recording

This folder was **not** recorded from Revit or from the real `revit-mcp` server. It was made by
record mode (`acceptance/scripts/record_revit_mcp.py`, plan 0019 T12) against the synthetic fake
under `tests/fakes/revit_mcp/` (ADR-0037 item 3), at the pinned allowlist commit
`f07b31ec17d8c10f560000f48020027c79f8e858`. The fake's fixed document (`mdl_fake0001`,
body `tower.rvt`) appears only through the sanitizer's placeholders (`<model-id-1>`,
`<model-1>.rvt`, `<op-1>`). The `pid` in provenance blocks is the fake process's own pid at
generation time.

It exists so `tests/contract/test_revit_mcp_recordings.py` can run the adapter over recorded-shaped
replies in CI. The owner's live recording (local check L15) goes to
`acceptance/recordings/revit-mcp-<build>/` instead and is committed only after review; see
`acceptance/recordings/README.md`.
