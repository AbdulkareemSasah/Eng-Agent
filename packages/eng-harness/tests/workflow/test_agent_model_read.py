"""The conversation's `read_model` tool (lane 22, decided for v1): a model is read through its program, never as a file.

The language model is the scripted fake transport of `test_agent_context`; the host is the engine rig's fake host under
the real `Engine` (`helpers.cli_deps.Rig(real_engine=True)`). Pinned here: a model the engineer has not confirmed
opening is listed, not opened, and no run starts; once confirmed (one click in the thread), the read is a
`read_model_state` run through the engine's own path (host lock, working copy, journal), and the reply's source is
that read.
"""

import json
from pathlib import Path
from typing import Any, cast

from eng_contract.ids import SeededIdSource
from eng_contract.store import ResultStore, Workspace
from helpers.cli_deps import FakePorts, Rig
from workflows.rig import TOOLS, Host

from eng_harness import agent, runs
from eng_harness.block import Registry
from eng_harness.cli._config import HarnessConfig
from eng_harness.ports import HostInstance, ToolInfo
from eng_harness.workflows import SHIPPED
from workflow.test_agent_context import _final, _scripted

MODEL = "tower.EDB"
READ = ToolInfo(name="etabs_read_model_state", effect="read", action="plain", host_key="csi")
CONFIG = HarnessConfig(servers={"etabs": {"adapter": "etabs-mcp"}})


class _ModelRig(Rig):
    """The rig whose fake host also serves the ETABS state read and has `tower.EDB` open."""

    hosts: list[Host]

    def _port_builder(
        self, config: Any, workspace: Workspace, store: ResultStore, run_folder: Any, clock: Any, ids: Any,
        **options: Any,
    ) -> FakePorts:  # fmt: skip
        super()._port_builder(config, workspace, store, run_folder, clock, ids, **options)
        host = Host(cast(SeededIdSource, ids), clock, workspace.root / "runs")
        host._tools = {t.name: t for t in (*TOOLS, READ)}
        host.add_model(MODEL, HostInstance(instance_id="rig-2", pid=2, process_started_at=clock.now(), program="csi"))
        self.hosts.append(host)
        return FakePorts(self.log, host)


def _setup(tmp_path: Path) -> tuple[_ModelRig, runs.RunServices, Workspace, Path]:
    rig = _ModelRig(tmp_path, real_engine=True)
    rig.hosts = []
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / MODEL).write_bytes(b"synthetic model")
    services: runs.RunServices = rig.deps(workflow_registry=Registry(list(SHIPPED)))
    workspace = runs.open_workspace({"ENG_WORKSPACE": str(rig.workspace)})
    return rig, services, workspace, folder


def test_a_model_not_confirmed_is_listed_not_opened_and_no_run_starts(tmp_path: Path) -> None:
    rig, services, workspace, folder = _setup(tmp_path)
    model = _scripted([("read_model", {"path": MODEL}), _final("Open the model to read its stories.")])
    turn = agent.converse(services, CONFIG, workspace, folder, "c1", "How many stories in tower.EDB?", model=model)
    assert turn.to_open == (MODEL,)
    assert turn.unread == (f"{MODEL} (model): listed, not opened; the engineer has not confirmed opening it",)
    assert turn.read == ()
    assert (rig.run_ids(), rig.hosts) == ([], [])  # no run, no host program started


def test_a_confirmed_model_is_read_through_an_engine_run_on_a_working_copy(tmp_path: Path) -> None:
    rig, services, workspace, folder = _setup(tmp_path)
    seen: list[dict[str, Any]] = []
    model = _scripted([("read_model", {"path": MODEL}), _final("The model was read.")], seen)
    turn = agent.converse(services, CONFIG, workspace, folder, "c1", "Read tower.EDB", model=model, open_models={MODEL})
    assert (turn.to_open, turn.unread, turn.read) == ((), (), (f"{MODEL}: model state",))
    [run_id] = rig.run_ids()
    [host] = rig.hosts
    assert [entry.tool for entry in host.ledger] == ["etabs_read_model_state"]  # one read, no write
    assert host.locked == [True]  # the read reached the host under the run's lock
    [record] = agent.turns(folder, "c1")
    [call] = record.tool_calls
    assert (call["tool"], call["source"]) == ("read_model", f"model {MODEL} state")
    shown = json.dumps(seen[1]["messages"][-1])  # the tool's answer the model read
    assert f"[source: model {MODEL} state]" in shown
    assert f"run {run_id} read {MODEL} through etabs-mcp on a working copy" in shown


def test_the_model_read_is_internal_and_never_offered_to_the_engineer(tmp_path: Path) -> None:
    _, services, _, _ = _setup(tmp_path)
    listed = {f.name for f in runs.list_workflows(services)}
    assert "read_model_state" not in listed
    assert "column_design" in listed  # the shipped workflows stay listed
