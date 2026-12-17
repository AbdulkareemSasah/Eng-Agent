Run (from the repo root, with the project environment active so the interpreter written into the config can serve the fakes): `uv run python packages/eng-harness/tests/fakes/footing_walk.py <workspace_dir> <project_dir>`.
It writes `<workspace_dir>/harness.toml` (the `[servers.etabs_mcp]` and `[servers.safe_mcp]` sections for the synthetic fakes, plus the minimum `[calc]` table), the two seeded fake control files beside it, and the synthetic models `tower.EDB` and `footing.FDB` in `<project_dir>`; it prints the two paths.
Point the app at that workspace with `ENG_WORKSPACE=<workspace_dir>` in the environment it is launched with (the variable `runs.open_workspace` and the app's harness link read).
Then type in the conversation: "Design the isolated footings for tower.EDB and cross-check them in footing.FDB in the project folder."
Approve the basis, the SAFE change set and the sign-off as they are asked, and answer S1 as the service case with U1 as the factored case when asked.
In Arabic (the owner's walk): «صمّم القواعد المنفردة لنموذج tower.EDB وتحقّق منها في footing.FDB في مجلد المشروع.»
