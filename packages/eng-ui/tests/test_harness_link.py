"""The real gateway over eng-harness's public surface (ADR-0002). Only this file imports eng_harness; the oracle of each
test is the harness itself, never a copied value."""

import re
from importlib import resources
from pathlib import Path
from typing import get_args

import pytest
from eng_harness import runs
from eng_harness.block import WorkflowDef, discover
from eng_harness.servers import load_servers_config
from eng_harness.templates import TemplateRepository

from eng_ui.gateway import ConnState, GatewayError, HarnessGateway, PermissionMode, RunState, StopMode, Transport
from eng_ui.gateways import select_gateway
from eng_ui.harness_link import LinkedGateway


def _shipped_templates() -> tuple[str, ...]:
    shipped = Path(str(resources.files("eng_harness.templates") / "shipped"))
    repo = TemplateRepository(shipped, shipped.parent / "user")  # shipped templates only (spec Q22 interim)
    return tuple(f"{t.meta.name}@{t.meta.version}" for t in repo.list())


def test_selecting_the_harness_gives_the_linked_gateway() -> None:
    assert isinstance(select_gateway("harness"), LinkedGateway)


def test_workflows_come_from_the_shipped_registry() -> None:
    defs = {b.name: b for b in discover().blocks if isinstance(b, WorkflowDef)}
    options = {o.workflow_id: o for o in LinkedGateway().workflows()}
    assert set(options) == set(defs)
    templates = _shipped_templates()
    assert templates
    for name, option in options.items():
        wf = defs[name]
        assert option.title == name  # the harness names a workflow; it holds no separate title
        assert option.description == wf.description
        assert option.server == ", ".join(sorted(wf.min_server_builds))
        assert option.templates == templates
        assert option.template_id == templates[0]


def test_what_is_not_linked_yet_says_so() -> None:
    gw = LinkedGateway()
    with pytest.raises(GatewayError, match=r"audit: not linked to the harness yet"):
        gw.audit()
    with pytest.raises(GatewayError, match=r"start_run: not linked to the harness yet"):
        gw.start_run("model_edit_cycle", "blank@0.1.0", "model.EDB", PermissionMode.TRIAL, {}, ())


def test_the_linked_gateway_has_every_method_of_the_port() -> None:
    gw: HarnessGateway = LinkedGateway()  # mypy checks the structure; this checks nothing is missing at run time
    wanted = [n for n, v in vars(HarnessGateway).items() if callable(v) and not n.startswith("_")]
    assert len(wanted) > 90
    assert all(callable(getattr(gw, n, None)) for n in wanted)


def test_the_harness_only_pauses() -> None:
    gw = LinkedGateway()
    assert gw.stop_modes() == (StopMode.PAUSE,)
    with pytest.raises(GatewayError, match=r"the harness cannot cancel a run; pause it at a safe point instead"):
        gw.request_stop("run-1", StopMode.CANCEL)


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
        assert (entry.adapter, entry.command, entry.args) == (section.adapter, section.command, section.args)
        assert entry.env == dict(section.env)
        assert entry.toolsets == section.toolsets
        assert entry.program == section.product
        assert entry.state is ConnState.UNCHECKED  # nothing is tested by reading the file
        assert entry.secret_env == ()
        assert gw.server(name) == entry
    assert gw.server("nope") is None


def test_no_harness_toml_means_no_servers(tmp_path: Path) -> None:
    assert LinkedGateway(_workspace(tmp_path)).servers() == []


def test_a_harness_toml_the_harness_refuses_is_a_refusal(tmp_path: Path) -> None:
    gw = LinkedGateway(_workspace(tmp_path, "[servers.csi]\nadapter = 1\n"))
    with pytest.raises(GatewayError):
        gw.servers()


def test_writes_stay_refused_until_the_harness_has_writers(tmp_path: Path) -> None:
    gw = LinkedGateway(_workspace(tmp_path, SERVERS_TOML))
    with pytest.raises(GatewayError, match=r"remove_server: not linked to the harness yet"):
        gw.remove_server("csi")
    with pytest.raises(GatewayError, match=r"set_server_enabled: not linked to the harness yet"):
        gw.set_server_enabled("csi", False)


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
