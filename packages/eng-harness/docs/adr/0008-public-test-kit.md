# ADR-0008: a public test kit, eng_harness.testing, inside the runtime package

Status: Accepted · Date: 2026-12-16, accepted 2026-12-17 · Deciders: decided by the coordinator under the owner's
delegation of 2026-12-17, the owner may reverse it (first taken for the night by the coordinator of lane 22 as option
(a))

## Context
The desktop interface (`packages/eng-ui`) links to the harness through `eng_harness.runs` and `eng_harness.answers`
(eng-ui `docs/linking.md` items 1 to 3). Its tests must drive a real run up to sign-off with no host program. The
harness's own fakes live in `packages/eng-harness/tests`, which another package may not import, and copying them is
forbidden (AGENTS.md A12). Two options were weighed:

- (a) a small public kit in the runtime package;
- (b) a rig written in eng-ui's tests over the public surface and the real `Engine`, with eng-ui's own fake ports.

## Decision
Option (a): `eng_harness.testing`, kept small, holding only what the interface's end-to-end test needs:
- `kit_services()`: a `RunServices` over the real engine with fakes. The host and tool ports start nothing and refuse
  every host call. The calc port has no calc. The decision assembler builds no provider and reads no credential
  store. The decision port decides nothing.
- One test workflow, `testing_kit`, in a registry the kit builds itself (`kit_registry()`). It asks, in the order its
  input names, a `change_set` approval, a `block` data request and a `sign_off`.
- `write_kit_config(folder)`: one minimal `harness.toml` in a folder the caller passes, with no secret, server or
  provider, never overwriting.
- `kit_choice_request(kind)`: a choice request as the engine builds it, for choice screens. An `engine.in_flight` or
  `engine.host_state` choice arises only around a host write, which the kit has none of.

`eng_harness.testing` is listed in `[tool.eng-gate] public_modules` of `packages/eng-harness/pyproject.toml`, so
another package may import it. That listing is part of this decision: reversing it removes the entry with the
module. Only the names in its `__all__` are its surface. It reaches the engine's private
helpers through private module names (`_inputs`, `_wiring`), and the run-layer names it uses come from
`eng_harness.runs`, so listing it makes nothing private importable.

Conditions, each pinned by `tests/workflow/test_testing_kit.py`:
1. The test workflow is never returned by `eng_harness.block.discover()`, `runs.production_services()` or
   `runs.list_workflows` over the production services.
2. No module of `eng_harness` other than `eng_harness.testing` imports it (an AST test), so no command and no
   production `RunServices` can reach a fake port.
3. A kit run is marked as a test run in its journal: the header's `decision_runtime` is `{"test_kit": true}`. It is
   recorded by the engine as given, with no engine or journal change. Its workflow name is `testing_kit`.
4. A production run class is refused (`RunRefusedError`, `refused`): kit runs are trial runs.
5. The kit's ports start no process, open no socket and read no credential store, and its host refuses every call.
   A runtime guard proves it: a full kit run with process creation, socket connects and the keyring patched to fail.
   The kit module's own imports include none of those libraries, but importing it loads the harness, whose other
   modules do.
6. The configuration writer writes only `harness.toml` in the given folder, without secrets, refuses to overwrite,
   and removes a file the harness refuses.

## Alternatives
- (b), the rig in eng-ui's tests: no fakes ship in the runtime package, but every caller writes and keeps its own fake
  host and tool ports against private engine protocols, and they drift from the harness. Not chosen for now. It stays
  open if the owner prefers it: deleting `eng_harness/testing.py` and its test removes the kit with nothing else
  depending on it (condition 2).
- An `eng-harness[testing]` extra or a separate package. That is a packaging decision for the owner, together with
  where the interface ships (eng-ui `HANDOFF.md` open decision 5). The module can move there unchanged.

## Consequences
- The runtime package ships about 250 lines of test kit. It is inert unless imported, and nothing in the harness
  imports it.
- Under the real engine, a kit run's report is not built, because the workflow has no basis and the report cannot
  read the interim basis reference (spec Q23). Kit callers pass `report=False`. This is existing behaviour, not
  changed here.
- Reversible: removing the module removes the kit.
