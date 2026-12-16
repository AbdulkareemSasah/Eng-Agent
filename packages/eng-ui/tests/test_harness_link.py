"""The real gateway over eng-harness's public surface (ADR-0002). Only this file imports eng_harness; the oracle of each
test is the harness itself, never a copied value."""

from importlib import resources
from pathlib import Path
from typing import get_args

import pytest
from eng_harness import runs
from eng_harness.block import WorkflowDef, discover
from eng_harness.templates import TemplateRepository

from eng_ui.gateway import GatewayError, HarnessGateway, PermissionMode, StopMode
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
    with pytest.raises(GatewayError, match=r"runs: not linked to the harness yet"):
        gw.runs()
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
