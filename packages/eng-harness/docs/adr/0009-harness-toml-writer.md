# ADR-0009: writing harness.toml with an in-house TOML writer

Status: Accepted · Date: 2026-12-16, accepted 2026-12-17 · Deciders: decided by the coordinator under the owner's
delegation of 2026-12-17, the owner may reverse it (first taken for the night by the coordinator of lane 22: no new
dependency, reversible)

## Context
The desktop interface's setup pages change `harness.toml`: `[servers.<name>]`, `[providers.decision]`,
`[providers.llm]`, `[decisions] local_only`, `[engine] engineer` and `default_mode`, and lane 18's `[model_servers]`
(eng-ui `docs/linking.md` item 4). Writing `default_mode` grants nothing by itself: the command line takes it only
when `--mode` is not given, the engine enforces the run's mode, and interface runs take their mode from ADR-0007. The
harness reads the file with `tomllib`, which cannot write. Nothing in `uv.lock` writes TOML, and a runtime dependency
needs an ADR and the owner (AGENTS.md A10).

## Decision
`eng_harness.settings` writes the file through a small in-house writer, `eng_harness/_toml.py`. It writes tables,
strings, integers, finite floats, booleans and arrays of one scalar type, and refuses every other value instead of
guessing. Each change:
1. is validated by the harness's own models (`HarnessConfig`, which refuses unknown sections; the servers model with
   `[model_servers]`; the providers model of spec 0009);
2. is re-parsed with `tomllib` and compared with the intended data and, apart from the one section changed, with the
   file as it was read, so an unrelated section can never be altered or dropped;
3. is refused when the file changed on disk since it was read;
4. keeps the previous file as `harness.toml.bak`. Because the writer does not keep comments, every file it replaces
   that it did not write (no writer marker) is kept whole: `harness.toml.orig` the first time, then
   `harness.toml.orig.2`, `.orig.3` and so on. No copy is ever overwritten, so a comment is never lost silently;
5. flushes each file to disk (`fsync`) and replaces it atomically (`os.replace` of a temporary file in the same
   folder, on Windows and POSIX).

`tests/unit/test_settings_writer.py` pins each point, with a commented file, an unknown section and non-ASCII paths.

## Alternatives
- `tomlkit` as a runtime dependency. It keeps the engineer's comments and layout in place, so `.orig` would not be
  needed. Not chosen tonight because it adds a dependency; the owner may prefer it. The writers' interface
  (`read_settings`, `save_*`, `remove_*`) would not change.
- `tomli-w`: writes TOML but keeps no comments either, so it gains nothing over the in-house writer except a
  dependency.

## Gaps recorded for the owner (not built)
- **Server secrets.** The harness launches servers with `env` from `harness.toml` only and reads no server value from
  the credential store, so a server variable marked secret is refused ("server secrets are not supported yet"), never
  written and never logged. Proposal: a `secret_env` list of variable names in `[servers.<name>]`, resolved from the
  credential store under a key such as `server:<name>:<variable>` by the launcher at start and passed only to the
  child process, never to the journal or a log. That needs an amendment of spec 0002 or ADR-0038 and a launcher
  change.
- **Releasing a decision point from shadow mode.** Spec 0005 lists creating a `ShadowRelease` among its non-goals and
  says no release exists in phase 1. So `[decisions] shadow_released` is not written by `eng_harness.settings`, and
  the interface's release action stays refused until a spec amendment defines who may write a release record and how.

## Consequences
- A change made through the interface drops the engineer's comments from `harness.toml`. They stay in the
  `harness.toml.orig*` copy of that hand-written file.
- Reversible: switching to `tomlkit` replaces `_toml.py` only.
