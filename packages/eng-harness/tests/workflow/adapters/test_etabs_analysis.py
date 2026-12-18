"""ETABS analysis through the ToolPort against the synthetic etabs-mcp fake (plan 0016 T6; spec 0016 AC15, §4.7).

The analysis call goes to `etabs_run_analysis` (`confirm_save: true`, synchronous `wait: true`) after the
engine's save; the reply's `saved_to` is journaled and the model reads `locked`. `etabs_set_run_cases` selects
the run flags and `etabs_delete_analysis_results` (`confirm: true`) unlocks by deleting the results.
Workflow tests drive the synthetic fake as a real process (same launcher, same config helper and seed as
`test_etabs_state`); the builder and model tests need no fake. On machines without /proc the fake-driven
tests fail; the lead runs them on Linux. The adapter imports are inside the tests so a missing module fails
the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import SuccessEnvelope
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import Binding
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._config import RoleConfig, ServerConfig
from eng_harness.servers._guard import ProcessGuard

from .test_csi_session_ops import ETABS_EXE, LaunchInspector
from .test_etabs_edits import _Binder, _text_body
from .test_etabs_state import _etabs_config, _seed_kinds

CHECK = ServerCheck(
    server="etabs_mcp", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip
MODEL_PATH = "C:\\models\\state.EDB"  # the `_seed_kinds` model path the analysis save reports


class _Recorder:
    """The session side: the manager, noting the role, tool and arguments of each call."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> types.CallToolResult:
        self.sent.append((role, tool, dict(arguments)))
        return await self.manager.call(server, role, tool, arguments, effect)


class Rig:
    """The etabs tool port over the fake with its binder and an argument-recording caller."""

    def __init__(
        self,
        port: Any,
        recorder: _Recorder,
        manager: ServerManager,
        store: ResultStore,
    ) -> None:
        self.port = port
        self.recorder = recorder
        self.manager = manager
        self.store = store

    async def status(self) -> dict[str, Any]:
        """The host model status read straight over the session (what the model reads after analysis)."""
        result = await self.manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
        assert not result.is_error
        return dict(_text_body(result.model_dump(by_alias=True))["data"])


def _stub_config() -> ServersConfig:
    """A minimal `etabs_mcp` server section with the `call` and `long` roles (no fake process)."""
    section = ServerConfig.model_construct(
        adapter="etabs-mcp",
        host_key="etabs",
        roles={
            "main": RoleConfig.model_validate({"classes": ["call", "long"], "call_timeout_s": 30}),
        },
    )
    return ServersConfig.model_construct(servers={"etabs_mcp": section})


class _StubCaller:
    """A `HostCaller` double that refuses every call: describe sends nothing."""

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        raise AssertionError(f"no host call is sent for {tool}")


def _port(
    binder: _Binder,
    config: Any,
    recorder: Any,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> Any:
    """The `EtabsToolPort` with the T6 result tools merged (imported late so the test fails first)."""
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS, EtabsToolPort

    assert "etabs_run_analysis" in RESULT_TOOLS
    return EtabsToolPort(
        binder=binder,
        config=config,
        server="etabs_mcp",
        caller=recorder,
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
        errors=EtabsErrorMapper(ids),
        reconciler=EtabsReconciler(),
    )


def _run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    seed: dict[str, Any],
    body: Any,
) -> None:
    """Run `body` with the rig over the fake; needs /proc, so this fails on Windows."""

    async def scenario() -> None:
        config = _etabs_config(tmp_path, control, seed)
        guard = ProcessGuard(LaunchInspector(tmp_path / "control.json"), run_dir, host_exes=[ETABS_EXE])
        async with ServerManager(config, run_dir, helpers=guard) as manager:
            recorder = _Recorder(manager)
            port = _port(_Binder(), config, recorder, store, run_dir, clock, ids)
            await body(Rig(port, recorder, manager, store))

    anyio.run(scenario)


def _value(reply: SuccessEnvelope) -> Any:
    """The stored `value` payload of a success envelope (untyped: the tests assert the shape)."""
    assert isinstance(reply.data, dict)
    return reply.data["value"]


def _stored(rig: Rig, result_id: str) -> Any:
    """The stored `value` payload of a referenced result (untyped: the tests assert the shape)."""
    return rig.store.payload(result_id)["value"]


def test_save_first_and_locked(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC15: analysis runs synchronously with `confirm_save`, journals `saved_to`, and locks the model."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS

        assert "etabs_run_analysis" in RESULT_TOOLS
        info = await rig.port.describe("etabs_run_analysis")
        assert (info.effect, info.action, info.model_param) == ("write", "analysis", "model")
        reply = await rig.port.call("etabs_run_analysis", {"model": "m"}, op_id="op-an-1", model="m")
        assert isinstance(reply, SuccessEnvelope), reply
        data: Any = _value(reply)["data"]
        assert data["started"] is True
        assert data["completed"] is True
        assert data["wait"] is True
        assert data["saved_to"] == MODEL_PATH
        assert data["op_id"] == "op-an-1"
        assert data["dry_run"] is False
        dry_id = reply.summary["dry_run"]
        assert isinstance(dry_id, str)
        dry_data: Any = _stored(rig, dry_id)["data"]
        assert dry_data["dry_run"] is True
        assert dry_data["saved_to"] == MODEL_PATH
        assert dry_data["op_id"] == "op-an-1"
        sent = rig.recorder.sent
        assert [tool for _, tool, _ in sent] == ["etabs_run_analysis"] * 2
        assert sent[0][2] == {
            "cases": None,
            "confirm_save": True,
            "wait": True,
            "op_id": "op-an-1",
            "dry_run": True,
        }
        assert sent[1][2] == {"cases": None, "confirm_save": True, "wait": True, "op_id": "op-an-1"}
        status = await rig.status()
        assert status["locked"] is True
        assert status["analysis_current"] is True

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_set_run_cases_and_unlock(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """`etabs_set_run_cases` selects the run flags; deleting the results unlocks the model."""

    async def body(rig: Rig) -> None:
        from eng_harness.adapters.etabs_mcp._tools import RESULT_TOOLS

        assert "etabs_delete_analysis_results" in RESULT_TOOLS
        run = await rig.port.call("etabs_run_analysis", {"model": "m"}, op_id="op-an-1", model="m")
        assert isinstance(run, SuccessEnvelope), run
        assert (await rig.status())["locked"] is True
        flags = await rig.port.call(
            "etabs_set_run_cases",
            {"model": "m", "cases": ["Dead"], "run": True},
            op_id="op-rc-1",
            model="m",
        )
        assert isinstance(flags, SuccessEnvelope), flags
        assert rig.recorder.sent[-2][2] == {
            "cases": ["Dead"],
            "run": True,
            "all_cases": False,
            "op_id": "op-rc-1",
            "dry_run": True,
        }
        assert rig.recorder.sent[-1][2] == {
            "cases": ["Dead"],
            "run": True,
            "all_cases": False,
            "op_id": "op-rc-1",
        }
        delete = await rig.port.call("etabs_delete_analysis_results", {"model": "m"}, op_id="op-del-1", model="m")
        assert isinstance(delete, SuccessEnvelope), delete
        assert rig.recorder.sent[-1][2] == {
            "case": "",
            "all_cases": True,
            "op_id": "op-del-1",
            "confirm": True,
        }
        status = await rig.status()
        assert status["locked"] is False
        assert status["has_results"] is False
        assert status["analysis_current"] is False

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def _binding() -> Binding:
    """A bound instance with no host: the analysis builders send no target."""
    return Binding(target=HostTarget(product="ETABS", pid=4242))


def test_analysis_write_builders() -> None:
    """The analysis builders send the fixed save/wait flags and the journaled `op_id` is added by the port."""
    from eng_harness.adapters.etabs_mcp import _tools as tools
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    allowlist = etabs_mcp_allowlist()
    binding = _binding()
    run = allowlist.descriptor("etabs_run_analysis")
    assert tools.ANALYSIS_BUILDERS["etabs_run_analysis"](tools.RunAnalysisArgs(model="m"), run, binding) == {
        "cases": None,
        "confirm_save": True,
        "wait": True,
    }
    assert tools.ANALYSIS_BUILDERS["etabs_run_analysis"](
        tools.RunAnalysisArgs(model="m", cases=["Dead"]), run, binding
    ) == {"cases": ["Dead"], "confirm_save": True, "wait": True}
    cases = allowlist.descriptor("etabs_set_run_cases")
    assert tools.ANALYSIS_BUILDERS["etabs_set_run_cases"](
        tools.SetRunCasesArgs(model="m", cases=["Dead"], run=False), cases, binding
    ) == {"cases": ["Dead"], "run": False, "all_cases": False}
    assert tools.ANALYSIS_BUILDERS["etabs_set_run_cases"](
        tools.SetRunCasesArgs(model="m", all_cases=True), cases, binding
    ) == {"cases": [], "run": True, "all_cases": True}
    delete = allowlist.descriptor("etabs_delete_analysis_results")
    assert tools.ANALYSIS_BUILDERS["etabs_delete_analysis_results"](
        tools.DeleteAnalysisResultsArgs(model="m"), delete, binding
    ) == {"case": "", "all_cases": True}
    design = allowlist.descriptor("etabs_run_design")
    for kind in ("steel", "concrete", "shear_wall", "composite_beam", "composite_column", "slab"):
        assert tools.ANALYSIS_BUILDERS["etabs_run_design"](
            tools.RunDesignArgs.model_validate({"model": "m", "kind": kind}), design, binding
        ) == {"kind": kind, "wait": True}


def test_analysis_describe(
    tmp_path: Path, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource
) -> None:
    """Analysis and design are writes with the engine's save-first actions; the status read is a read."""

    async def scenario() -> None:
        from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
        from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
        from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

        port = EtabsToolPort(
            binder=_Binder(),
            config=_stub_config(),
            server="etabs_mcp",
            caller=_StubCaller(),
            store=store,
            ledger=WriteLedger(run_dir),
            clock=clock,
            ids=ids,
            check=CHECK,
            errors=EtabsErrorMapper(ids),
            reconciler=EtabsReconciler(),
        )
        assert (await port.describe("etabs_run_analysis")).action == "analysis"
        assert (await port.describe("etabs_run_design")).action == "design"
        assert (await port.describe("etabs_delete_analysis_results")).action == "unlock"
        status = await port.describe("etabs_get_analysis_status")
        assert (status.effect, status.action, status.model_param) == ("read", "plain", "model")
        assert port.supports_reconcile("etabs_run_analysis") is True
        assert port.supports_reconcile("etabs_run_design") is True
        assert port.supports_reconcile("etabs_get_joint_reactions") is False

    anyio.run(scenario)
