"""The real gateway over eng-harness's public surface (ADR-0002). Only this file imports eng_harness; the oracle of each
test is the harness itself, never a copied value."""

import io
import json
import re
from contextlib import closing
from importlib import metadata, resources
from pathlib import Path
from typing import get_args

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_harness import doctor, runs
from eng_harness.block import WorkflowDef, discover
from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.journal import EventType, JournalWriter
from eng_harness.ports import InputRequest
from eng_harness.providers import key_status
from eng_harness.servers import load_servers_config
from eng_harness.templates import TemplateRepository
from pydantic import SecretStr

from eng_ui.gateway import (
    ConnState,
    GatewayError,
    HarnessGateway,
    PermissionMode,
    ProviderKind,
    RunServer,
    RunState,
    StopMode,
    Transport,
)
from eng_ui.gateways import select_gateway
from eng_ui.harness_link import (
    LinkedGateway,
    _default_run_input,
    _input_fields,
    _proposal_view,
    _shadow_suggestions,
    _when,
)
from eng_ui.hosts import Found


def _shipped_templates() -> tuple[str, ...]:
    shipped = Path(str(resources.files("eng_harness.templates") / "shipped"))
    repo = TemplateRepository(shipped, shipped.parent / "user")  # shipped templates only (spec Q22 interim)
    return tuple(f"{t.meta.name}@{t.meta.version}" for t in repo.list())


def test_selecting_the_harness_gives_the_linked_gateway() -> None:
    assert isinstance(select_gateway("harness"), LinkedGateway)


def test_workflows_come_from_the_shipped_registry() -> None:
    defs = {
        b.name: b for b in discover().blocks if isinstance(b, WorkflowDef) and not b.internal
    }  # internal: not offered
    gw = LinkedGateway()
    options = {o.workflow_id: o for o in gw.workflows()}
    listings = {flow.name: flow for flow in runs.list_workflows(gw._services)}
    assert set(options) == set(defs)
    templates = _shipped_templates()
    assert templates
    for name, option in options.items():
        wf, listing = defs[name], listings[name]
        # copied as the harness declares them; a workflow it gives no title is shown by its name and description
        assert option.title == (listing.title_en or name)
        assert option.description == (listing.purpose_en or wf.description)
        assert (option.title_ar, option.description_ar) == (listing.title_ar, listing.purpose_ar)
        assert option.server == ", ".join(sorted(wf.min_server_builds))
        assert option.templates == templates
        assert option.template_id == templates[0]


def test_what_is_not_linked_yet_says_so() -> None:
    gw = LinkedGateway({})  # no workspace on any machine (it passed on Windows through the machine's own)
    assert gw.usage() == ()  # no run made a model call here; the harness records the tokens of each call (lane 22)
    # answer_reconcile is linked (lane 22): with no open question about an interrupted write it is refused in words
    with pytest.raises(GatewayError, match=r"interrupted write"):
        gw.answer_reconcile("run-1", "s1", applied=True, engineer="eng")


def test_the_linked_gateway_has_every_method_of_the_port() -> None:
    gw: HarnessGateway = LinkedGateway()  # mypy checks the structure; this checks nothing is missing at run time
    wanted = [n for n, v in vars(HarnessGateway).items() if callable(v) and not n.startswith("_")]
    assert len(wanted) > 90
    assert all(callable(getattr(gw, n, None)) for n in wanted)


def test_a_cancel_is_the_same_stop_at_the_next_safe_point() -> None:
    gw = LinkedGateway()
    assert gw.stop_modes() == (StopMode.PAUSE,)  # one button, worded as a stop at a safe point
    with pytest.raises(GatewayError) as cancelled:
        gw.request_stop("run-1", StopMode.CANCEL)
    with pytest.raises(GatewayError) as paused:
        gw.request_stop("run-1", StopMode.PAUSE)
    assert str(cancelled.value) == str(paused.value)  # no refusal of its own: the same stop, refused the same way
    assert "cannot cancel" not in str(cancelled.value)


def test_the_workspace_is_the_harness_workspace(tmp_path: Path) -> None:
    environ = {"ENG_WORKSPACE": str(tmp_path)}
    assert LinkedGateway(environ).workspace() == str(runs.open_workspace(environ).root)


def test_pausing_an_unknown_run_is_the_harness_refusal(tmp_path: Path) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(tmp_path)})
    with pytest.raises(GatewayError, match=r"no run"):
        gw.request_stop("run-does-not-exist", StopMode.PAUSE)


def test_the_interface_records_itself_as_the_stop_origin() -> None:
    assert "interface" in get_args(runs.StopOrigin.__value__)
    assert LinkedGateway.STOP_ORIGIN == "interface"


def test_no_workspace_is_a_refusal_not_a_crash() -> None:
    with pytest.raises(GatewayError, match=r"no workspace is configured"):  # the harness's own words
        LinkedGateway({}).workspace()


def test_the_run_modes_are_those_the_harness_maps() -> None:
    def mapped(mode: PermissionMode) -> bool:
        try:
            runs.interface_run_settings(mode.value)
        except runs.RunRefusedError:
            return False
        return True

    assert LinkedGateway().run_modes() == tuple(m for m in PermissionMode if mapped(m))
    assert PermissionMode.DRY_RUN not in LinkedGateway().run_modes()


# ---- read-only views of the workspace (linking items 2 and 21; writes wait for item 4) ------------------------------

COMMIT = "0" * 40  # test data: a build pin the harness only checks for its shape here
SHA = "1" * 64
SERVERS_TOML = f"""
[servers.csi]
adapter = "sasaah-csi-mcp"
command = "/opt/sasaah/sasaah-csi-mcp"
args = ["--disable-script"]
env = {{ EXTRA = "1" }}
toolsets = []
client_grace_s = 15
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}", server_info_version = "1.2" }}
host_key = "csi"
product = "ETABS"

[servers.csi.roles.main]
classes = ["session", "call"]
call_timeout_s = 30
"""


def _workspace(tmp_path: Path, toml: str | None = None) -> dict[str, str]:
    root = tmp_path / "ws"
    root.mkdir()
    if toml is not None:
        (root / "harness.toml").write_text(toml, encoding="utf-8")
    return {"ENG_WORKSPACE": str(root)}


def test_an_empty_workspace_has_no_runs(tmp_path: Path) -> None:
    assert LinkedGateway(_workspace(tmp_path)).runs() == []


def test_a_run_whose_journal_cannot_be_read_is_a_row_with_its_error(tmp_path: Path) -> None:
    environ = _workspace(tmp_path)
    run_id = "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    folder = Path(environ["ENG_WORKSPACE"]) / "runs" / run_id
    folder.mkdir(parents=True)
    (folder / "journal.sqlite").write_bytes(b"not a journal")
    listed = runs.list_runs(runs.open_workspace(environ))
    assert [r.run_id for r in listed] == [run_id]
    assert listed[0].error
    [row] = LinkedGateway(environ).runs()
    assert row.run_id == run_id
    assert row.state is RunState.FAILED
    assert listed[0].error in row.title
    with pytest.raises(GatewayError, match=re.escape(listed[0].error)):
        LinkedGateway(environ).run(run_id)


def test_servers_are_read_from_harness_toml(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, SERVERS_TOML)
    config = load_servers_config(Path(environ["ENG_WORKSPACE"]) / "harness.toml")
    gw = LinkedGateway(environ)
    entries = {e.name: e for e in gw.servers()}
    assert set(entries) == set(config.servers)
    for name, section in config.servers.items():
        entry = entries[name]
        assert entry.transport is Transport.STDIO  # the harness runs stdio servers only (ADR-0038)
        assert (entry.adapter, entry.command) == (section.adapter, section.command)
        assert (entry.args, entry.arg_count) == ((), len(section.args))  # no argument value until revealed
        assert entry.env == {}  # names only: a value in harness.toml may be a credential (review finding 1)
        assert entry.env_set == tuple(section.env)
        assert entry.toolsets == section.toolsets
        assert entry.program == section.product
        assert entry.state is ConnState.UNCHECKED  # nothing is tested by reading the file
        assert entry.secret_env == ()
        assert gw.server(name) == entry
    assert gw.server("nope") is None


def test_no_harness_toml_means_no_servers(tmp_path: Path) -> None:
    assert LinkedGateway(_workspace(tmp_path)).servers() == []


TWO_SERVERS_TOML = f"""
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp"
audit_log = false
client_grace_s = 15
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "1" }}
host_key = "etabs"

[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

[servers.safe]
adapter = "safe-mcp"
command = "/opt/safe-mcp"
audit_log = false
client_grace_s = 15
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "1" }}
host_key = "safe"

[servers.safe.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""


def _journal_with_tool_steps(folder: Path, run_id: str, environ: dict[str, str]) -> None:
    """A real journal: two tool steps on two hosts, one on an unconfigured host, one step served by no server."""
    folder.mkdir(parents=True)
    clock = FixedClock(1_767_225_600_000, 1)
    store = runs.open_store(runs.production_services(), runs.open_workspace(environ))
    writer = JournalWriter(folder, store, clock, SeededIdSource(b"eng-ui-test", clock))
    ref = "res_" + "0" * 26
    sha = "a" * 64
    writer.append(
        EventType.RUN_STARTED,
        {
            "run_id": run_id,
            "workflow": "w",
            "block": {"name": "b", "version": "1", "code_sha256": sha},
            "input_ref": ref,
            "input_sha256": sha,
            "basis_ref": ref,
            "mode": "work_on_copy",
            "run_class": "trial",
            "engine_version": "1",
            "contract_version": "eng-contract/1",
            "settings_sha256": sha,
            "servers": [],
            "always_ask": [],
        },
    )
    steps = [
        ("0", {"kind": "tool", "name": "read", "args": {}, "args_sha256": sha, "effect": "read", "host_key": "etabs"}),
        ("1", {"kind": "tool", "name": "check", "args": {}, "args_sha256": sha, "effect": "read", "host_key": "safe"}),
        (
            "2",
            {"kind": "tool", "name": "other", "args": {}, "args_sha256": sha, "effect": "read", "host_key": "other"},
        ),
        ("3", {"kind": "block", "name": "plan", "args": {}, "args_sha256": sha, "effect": "none"}),
    ]
    for path, started in steps:
        writer.append(EventType.STEP_STARTED, started, path=path, attempt=1)
        writer.append(
            EventType.STEP_COMPLETED,
            {"result": {"ref": ref, "summary": {}, "warnings": [], "complete": True}, "duration_ms": 1},
            path=path,
            attempt=1,
        )
    writer.close()


def test_a_run_names_the_servers_that_served_its_steps(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, TWO_SERVERS_TOML)
    run_id = "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    _journal_with_tool_steps(Path(environ["ENG_WORKSPACE"]) / "runs" / run_id, run_id, environ)

    detail = LinkedGateway(environ).run(run_id)
    assert detail is not None
    assert detail.servers == (
        RunServer("etabs_mcp", "etabs-mcp", "etabs"),
        RunServer("safe", "safe-mcp", "safe"),
    )
    by_id = {s.step_id: s.server for s in detail.steps}
    assert by_id["0"] == "etabs_mcp"  # mapped by the step's host_key
    assert by_id["1"] == "safe"
    assert by_id["2"] == "other"  # no section has this host_key: the host_key itself is shown
    assert by_id["3"] == ""  # not a tool step: no server served it


def test_steps_carry_their_journaled_start(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, TWO_SERVERS_TOML)
    run_id = "run_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    _journal_with_tool_steps(Path(environ["ENG_WORKSPACE"]) / "runs" / run_id, run_id, environ)

    detail = LinkedGateway(environ).run(run_id)
    assert detail is not None
    workspace = runs.open_workspace(environ)
    with closing(runs.open_journal(workspace, run_id)) as journal:
        starts = {
            (e.path, e.attempt): e.at
            for e in journal.events()
            if e.type is EventType.STEP_STARTED and e.path is not None and e.attempt is not None
        }
        journal_steps = [s for s in journal.steps() if not s.inserted]
    by_id = {s.step_id: s for s in detail.steps}
    assert set(by_id) == {f"{s.path}#{s.attempt}" if s.attempt > 1 else s.path for s in journal_steps}
    for step in journal_steps:
        shown = by_id[f"{step.path}#{step.attempt}" if step.attempt > 1 else step.path]
        assert shown.started_at == _when(starts[(step.path, step.attempt)])  # copied from step_started


def test_a_harness_toml_the_harness_refuses_is_a_refusal(tmp_path: Path) -> None:
    gw = LinkedGateway(_workspace(tmp_path, "[servers.csi]\nadapter = 1\n"))
    with pytest.raises(GatewayError):
        gw.servers()


# ---- the design basis before a run (linking item 3) ---------------------------------------------------------------


def test_the_design_basis_is_the_harness_draft() -> None:
    services = runs.production_services()
    for flow in runs.list_workflows(services):
        draft = runs.draft_basis(services, flow.name, template="blank@0.1.0")
        shown = LinkedGateway().design_basis(flow.name, "blank@0.1.0")
        if draft is None:
            assert shown == []
            continue
        assert [s.section_id for s in shown] == [s.name for s in draft.sections]
        for section, drafted in zip(shown, draft.sections, strict=True):
            assert [v.name for v in section.values] == [r.path for r in drafted.rows]
            for value, row in zip(section.values, drafted.rows, strict=True):
                assert value.label == row.label
                assert value.unit == (row.unit or "")
                if row.state == "missing":
                    assert (value.value, value.source) == ("", "asked each run")  # nothing is filled in
                assert value.minimum == (float(row.min.value) if row.min is not None else None)
                assert value.maximum == (float(row.max.value) if row.max is not None else None)


def test_a_template_the_harness_does_not_have_is_a_refusal() -> None:
    with pytest.raises(GatewayError):
        LinkedGateway().design_basis("model_edit_cycle", "nope@9.9.9")


# ---- providers, read only: whether a key is set, never the key (linking item 4 writes them later) -----------------

PROVIDERS_TOML = """
[providers.llm]
name = "model_a"
base_url = "https://llm.example.invalid/v1"
model = "model-a"
model_version = "1"
key_ref = "model_a_key"
request_timeout_ms = 30000
max_output_tokens = 2000

[providers.decision]
name = "jev"
backend = "typesafe"
base_url = "https://decide.example.invalid/v1"
model = "jev"
model_version = "1"
key_ref = "jev_key"
request_timeout_ms = 30000
"""


class FakeStore:
    """A credential store in memory; `down` makes it unavailable, as a locked keyring is."""

    def __init__(self, keys: dict[str, str], *, down: bool = False) -> None:
        self.keys, self.down = keys, down

    def get(self, key_ref: str) -> SecretStr | None:
        if self.down:
            raise ProviderError(ProviderErrorCode.CREDENTIAL_STORE)
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        raise AssertionError("the interface writes no key until item 4")

    def delete(self, key_ref: str) -> bool:
        raise AssertionError("the interface deletes no key until item 4")


def test_providers_are_read_from_harness_toml_with_only_whether_a_key_is_set(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, PROVIDERS_TOML)
    store = FakeStore({"model_a_key": "test-only-value"})
    shown = {p.name: p for p in LinkedGateway(environ, credentials=store).providers()}
    config = runs.load_providers(
        runs.production_services(), runs.load_config(Path(environ["ENG_WORKSPACE"]) / "harness.toml")
    )
    assert config.llm is not None
    assert config.decision is not None
    assert set(shown) == {config.llm.name, config.decision.name}
    llm, decision = shown[config.llm.name], shown[config.decision.name]
    assert (llm.base_url, llm.model, llm.model_version) == (
        config.llm.base_url,
        config.llm.model,
        config.llm.model_version,
    )
    assert llm.kind is ProviderKind.OPENAI_COMPATIBLE
    assert llm.max_output_tokens == config.llm.max_output_tokens
    assert llm.request_timeout_ms == config.llm.request_timeout_ms
    assert decision.kind is ProviderKind.TYPESAFE
    assert (llm.key_stored, decision.key_stored) == (True, False)
    assert key_status(store, "model_a_key") == "key present"  # the harness's own answer is the oracle
    assert "test-only-value" not in repr(list(shown.values()))


def test_an_unavailable_credential_store_is_shown_as_such(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, PROVIDERS_TOML)
    for view in LinkedGateway(environ, credentials=FakeStore({}, down=True)).providers():
        assert view.key_stored is False
        assert view.error == ProviderErrorCode.CREDENTIAL_STORE.value


def test_no_providers_section_means_no_providers(tmp_path: Path) -> None:
    assert LinkedGateway(_workspace(tmp_path), credentials=FakeStore({})).providers() == []


def test_a_basis_workflow_without_a_configured_engineer_is_refused_at_start(tmp_path: Path) -> None:
    gw = LinkedGateway(_workspace(tmp_path, ""))
    with pytest.raises(GatewayError, match=r"set \[engine\] engineer in harness.toml"):
        gw.start_run("model_edit_cycle", "blank@0.1.0", "model.EDB", PermissionMode.TRIAL, {}, ())


# ---- batch A: programs, about, doctor, the server check -------------------------------------------------------------

FOUND = (Found("ETABS", "22.0.0", r"C:\Programs\ETABS 22", "etabs-mcp"),)  # test data, as eng_ui.hosts returns it


def test_programs_come_from_this_computer_never_from_demo_data(tmp_path: Path) -> None:
    gw = LinkedGateway(_workspace(tmp_path), scanner=lambda: FOUND)
    [program] = gw.scan_programs()
    found = FOUND[0]
    assert (program.program, program.version, program.path, program.server) == (
        found.program,
        found.version,
        found.path,
        found.server,
    )
    assert program.source == "this computer"
    assert gw.programs() == (program,)
    other = tmp_path / "other"
    other.mkdir()
    assert LinkedGateway(_workspace(other), scanner=lambda: ()).scan_programs() == ()


def test_the_scanner_reaches_the_linked_gateway_through_select_gateway(tmp_path: Path) -> None:
    # its own workspace: the machine's environment names none on every system (a Linux run has no app data folder)
    gw = select_gateway("harness", scanner=lambda: FOUND, environ=_workspace(tmp_path, SERVERS_TOML))
    assert isinstance(gw, LinkedGateway)
    assert [p.program for p in gw.scan_programs()] == ["ETABS"]


def test_about_names_the_harness_and_where_runs_live(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, SERVERS_TOML)
    shown = LinkedGateway(environ).about()
    root = Path(environ["ENG_WORKSPACE"])
    assert shown.engine_version == metadata.version("eng-harness")
    assert Path(shown.config_path) == (root / "harness.toml").resolve()
    assert Path(shown.data_folder) == root.resolve()
    assert ("eng-harness", metadata.version("eng-harness")) in {(c.name, c.version) for c in shown.components}


def test_doctor_is_the_harness_doctor_without_starting_servers(tmp_path: Path) -> None:
    environ = _workspace(tmp_path, SERVERS_TOML)
    out = io.StringIO()
    path = Path(environ["ENG_WORKSPACE"]) / "harness.toml"
    doctor.run(path, json_output=True, show_paths=False, out=out, env=environ, no_servers=True)
    checks = json.loads(out.getvalue())["checks"]
    rows = LinkedGateway(environ).doctor()
    assert [(r.name, r.detail) for r in rows] == [(c["name"], c["detail"]) for c in checks]
    states = {"ok": "ok", "warn": "warn", "fail": "error"}
    assert [r.state for r in rows] == [states.get(c["status"], "idle") for c in checks]


def test_checking_every_server_at_once_never_starts_an_attaching_server(tmp_path: Path) -> None:
    # The csi section attaches to a running program: the safe check-all leaves it untested, with the reason.
    [status] = LinkedGateway(_workspace(tmp_path, SERVERS_TOML)).check_servers()
    assert status.name == "csi"
    assert status.reachable is None
    assert "attaches to a running program" in status.detail


# ---- lane 22 ----
SHADOW = "accept (accept); confidence 0.82; by openrouter"


def _request() -> InputRequest:
    evidence = {"type": "string", "readOnly": True, "x-eng-evidence": True}
    schema = {
        "type": "object",
        "x-eng-input": "choice",
        "properties": {
            "req": {"type": "string", "title": "Review the footing design", "enum": ["accept", "reject"]},
            "req_0": {**evidence, "title": "Counts", "default": "PASSED 3", "maxLength": 8},
            "req_shadow_0": {**evidence, "title": runs.SHADOW_SUGGESTION_LABEL, "default": SHADOW, "maxLength": 50},
        },
        "required": ["req"],
    }
    return InputRequest.model_validate(
        {
            "request_id": "dec_1", "kind": "engine.decision", "title": "Review", "fields_schema": schema,
        }
    )  # fmt: skip


def test_only_the_shadow_suggestions_are_copied_and_they_are_never_a_field() -> None:
    request = _request()
    assert _shadow_suggestions(request) == (SHADOW,)
    fields = _input_fields(request)
    assert [f.name for f in fields] == ["req"]
    assert fields[0].suggested == ""  # nothing is chosen for the engineer


def _data_request() -> InputRequest:
    """A block data request whose one field is an object (the change-set ask of model_edit_cycle)."""
    schema = {
        "type": "object",
        "x-eng-input": "data",
        "properties": {
            "change_set": {"type": "object", "title": "Change set"},
            "tags": {"type": "array", "title": "Tags"},
            "nested": {"$ref": "#/$defs/ChangeSetDraft"},
        },
        "required": ["change_set"],
    }
    return InputRequest.model_validate(
        {"request_id": "ask_1", "kind": "block", "title": "Change set", "fields_schema": schema}
    )


def test_an_object_answer_is_parsed_from_the_json_text_the_engineer_typed(tmp_path: Path) -> None:
    # Lane 7 walk2: the change-set ask took a raw string, the engine refused it, and the card vanished.
    from eng_harness.ports import InputAnswer

    from eng_ui.harness_link import _converted_values

    request = _data_request()
    converted = _converted_values(
        request, {"change_set": '{"items": [{"id": "a1"}]}', "tags": '["x"]', "nested": '{"items": []}'}
    )
    assert converted == {"change_set": {"items": [{"id": "a1"}]}, "tags": ["x"], "nested": {"items": []}}
    with pytest.raises(GatewayError, match="is refused"):
        _converted_values(request, {"change_set": "not json"})
    with pytest.raises(GatewayError, match="expected a JSON object"):
        _converted_values(request, {"change_set": '["a1"]'})

    environ = _workspace(tmp_path, "")
    gw = LinkedGateway(environ)
    gw._exchange.present_input("run-1", request)
    gw.answer_input(
        request.request_id,
        {"change_set": '{"items": []}'},
        "engineer:test",
        shown_sha256=gw.input_request(request.request_id).shown_sha256,  # type: ignore[union-attr]
    )
    stored = gw._exchange.take_answer(request.request_id)
    assert isinstance(stored, InputAnswer)
    assert stored.values == {"change_set": {"items": []}}


def test_a_taken_answer_keeps_the_request_presented_until_it_is_presented_again(tmp_path: Path) -> None:
    # The engine may refuse a taken answer; the request then stays open and its card must be drawable again.
    import asyncio

    from eng_harness.ports import InputAnswer

    from eng_ui.harness_link import _wait_for_answer

    environ = _workspace(tmp_path, "")
    gw = LinkedGateway(environ)
    request = _data_request()
    gw._exchange.present_input("run-1", request)
    answer = InputAnswer(request_id=request.request_id, shown_sha256="0" * 64, values={}, by="engineer:test")
    gw._exchange.store_answer(request.request_id, answer)
    taken = asyncio.run(_wait_for_answer(gw._exchange, environ, "run-1", request.request_id))
    assert taken is answer
    assert gw._exchange.presented_input(request.request_id) is not None  # still openable if refused
    gw._exchange.store_answer(request.request_id, answer)
    gw._exchange.present_input("run-1", request)  # a fresh showing takes no stale answer
    assert gw._exchange.take_answer(request.request_id) is None


def test_a_completed_draft_run_is_done_not_waiting() -> None:
    # Lane 7 walk2: a signed run with draft calcs showed "Waiting" and "waits on your sign-off" forever.
    from eng_harness.journal._reader import RunView

    from eng_ui.harness_link import _state

    def view(status: str, draft: bool | None, pending: tuple[str, ...]) -> RunView:
        return RunView(
            run_id="run-1", workflow="model_edit_cycle", mode="work_on_copy", status=status,
            started_at="2026-01-01T00:00:00Z", ended_at=None, draft=draft, pending=pending,
            escalation=None, run_class="trial", unreleased_tools={}, decision_runtime={},
        )  # fmt: skip

    assert _state(view("COMPLETED", True, ())) is RunState.DONE
    assert _state(view("COMPLETED", True, ("apr_1",))) is RunState.WAITING
    assert _state(view("PAUSED", None, ("ask_1",))) is RunState.WAITING


def test_the_proposal_view_keeps_the_answers_it_settled() -> None:
    # Answers settled without a click (the model read the message; the trial default) must reach the screen:
    # the conversation records them and Start reads them, or Start can never start such a run.
    from eng_harness.cli._proposal import ProposedQuestion, RunSetupProposal

    proposal = RunSetupProposal(
        understood="",
        workflow="isolated_footing_design",
        template="",
        questions=(
            ProposedQuestion("workflow", "", (), "isolated_footing_design"),
            ProposedQuestion("model_file", "", (), "C:/p/tower.EDB"),
            ProposedQuestion("basis", "", ()),
            ProposedQuestion("mode", "", (), "trial"),
        ),
        by_model=True,
    )
    view = _proposal_view(proposal)
    assert view.settled == {"workflow": "isolated_footing_design", "model_file": "C:/p/tower.EDB", "mode": "trial"}
    assert [q.key for q in view.questions] == ["basis"]  # only what is still unknown is asked


def test_the_default_run_input_names_the_one_sibling_cross_check_model(tmp_path: Path) -> None:
    tower = tmp_path / "tower.EDB"
    tower.write_bytes(b"synthetic test input")
    build = _default_run_input(runs.production_services())
    assert build("isolated_footing_design", str(tower)) == {"model": str(tower)}  # no sibling: no cross-check
    safe = tmp_path / "footing.FDB"
    safe.write_bytes(b"synthetic test input")
    assert build("isolated_footing_design", str(tower)) == {"model": str(tower), "safe_model": str(safe)}
    (tmp_path / "other.FDB").write_bytes(b"synthetic test input")
    assert build("isolated_footing_design", str(tower)) == {"model": str(tower)}  # several: never a guess


def test_shipped_workflows_carry_their_titles_in_both_languages() -> None:
    options = {o.workflow_id: o for o in LinkedGateway().workflows()}
    edit = options["model_edit_cycle"]
    assert edit.title == "Edit a model"
    assert edit.title_ar == "تعديل النموذج"
    assert edit.description_ar.startswith("تعديل نموذج ETABS")


def test_every_shipped_request_text_has_its_arabic() -> None:
    """Lane 22: what the shipped workflows ask is read from their source; each title, decision option and decision
    state name has Arabic in `i18n_requests`, so the owner reads no English on a request card."""
    import enum
    import importlib
    import re
    from pathlib import Path

    from eng_harness._point_titles import POINT_TITLES
    from pydantic import BaseModel

    from eng_ui.i18n_requests import PATTERNS, TEXTS, WORDS, shown

    missing = [t.en for t in POINT_TITLES.values() if t.en not in TEXTS]
    root = Path(importlib.import_module("eng_harness.workflows").__file__ or "").parent
    asked = re.compile(r"ctx\.(?:ask|approve)\(\s*(?:\w+,\s*)?(?:title=)?f?\"([^\"]+)\"", re.S)
    for source in root.rglob("*.py"):
        for title in asked.findall(source.read_text(encoding="utf-8")):
            sample = re.sub(r"\{[^}]+\}", "X", title)
            if shown(sample, "ar") == sample:
                missing.append(title)
    for module in ("column_design._points", "isolated_footing._points", "model_edit_cycle._points"):
        found = vars(importlib.import_module(f"eng_harness.workflows.{module}")).values()
        for value in found:
            if isinstance(value, type) and issubclass(value, enum.Enum) and value.__module__.endswith("_points"):
                missing += [str(o.value) for o in value if str(o.value) not in WORDS]
            if isinstance(value, type) and issubclass(value, BaseModel) and value.__name__.endswith("State"):
                missing += [name for name in value.model_fields if name not in WORDS]
    from eng_harness.workflows import SHIPPED

    missing += [f.label for w in SHIPPED for f in getattr(w, "basis_fields", ()) or () if f.label not in TEXTS]
    assert missing == [], missing
    assert PATTERNS
    assert shown("missing required basis fields: compare.length_mm", "ar").startswith("حقول أساس التصميم")
    assert shown("Dimensions for footing F3", "ar") == "أبعاد القاعدة F3"
    assert shown("counts.0", "ar") == "الأعداد / 0"
    assert shown("Column scope", "en") == "Column scope"  # English screens unchanged


def test_the_app_installs_the_pdf_reader() -> None:
    """Lane 22: eng-ui depends on eng-harness[files], so a PDF in the project reads by pages and headings."""
    import importlib.util

    assert importlib.util.find_spec("pypdf") is not None


def test_the_conversations_model_calls_appear_in_usage_with_their_cached_tokens(tmp_path: Path) -> None:
    """Lane 22: each call the conversation layer recorded (the provider's own figures) is a usage record; a run's
    reply shows on that run's tab; the totals carry the cached input tokens."""
    from eng_harness.agent._usage import record_usage
    from eng_harness.testing import write_kit_config

    from eng_ui.engineering import grand_total

    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)})
    folder = Path(gw.active_project().folder)  # type: ignore[union-attr]
    figures = {"provider": "anthropic", "model": "claude-opus-5-5", "input_tokens": 1200, "output_tokens": 80}
    record_usage(folder, "turn", "c1:1", figures | {"cache_read_tokens": 900})
    record_usage(folder, "run_reply", "run_x", figures)
    records = list(gw.usage())
    assert [(r.step_id, r.run_id, r.role, r.cached_tokens) for r in records] == [
        ("turn", "", "leader", 900),
        ("run_reply", "run_x", "leader", 0),
    ]
    assert [r.step_id for r in gw._conversation_usage(None, "run_x")] == ["run_reply"]  # that run's tab
    assert grand_total(records, {}).cached_tokens == 900
