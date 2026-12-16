"""`SafeToolPort` serving writes, save, analysis and result reads (plan 0017 T14; spec 0017 AC27).

The port runs against the fake as a real process (the session-style config of `_safe_mcp_case`).
One `ctx.tool` write call is exactly one server batch carrying the engine-journaled `op_id`
unchanged: the port never mints an adapter id, never accepts an `op_id` from the caller's
arguments and never splits one call into several batches (a call over 500 rows is refused
before anything is sent). The ledger entry (with the durable pre-image for joint loads) is
appended before the send, so an append failure sends nothing and an uncertain batch
reconciles from the recorded pre-image, never a fresh post-write snapshot. Imports of the
adapter are inside the tests so a missing piece fails the test, not the collection.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._toolport import Binding
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_TOL = 1e-6  # the basis `checks.readback_relative_tolerance_ratio` stand-in of these tests
_PID = 4242  # the fake's bound instance (no target is ever sent, spec 0017 section 4.2)
CHECK = ServerCheck(
    server="safe-mcp", build="test-build", min_build="", fingerprint="d" * 64,
    expected_fingerprint="d" * 64, ok=True, reason=None,
)  # fmt: skip


def _as_obj(value: Any) -> dict[str, Any]:
    """A stored/envelope JSON value narrowed to the object it must be at this point."""
    assert isinstance(value, dict)
    return value


def _as_list(value: Any) -> list[Any]:
    """A stored/envelope JSON value narrowed to the list it must be at this point."""
    assert isinstance(value, list)
    return value


class _Binder:
    """The bound instance of the only model; safe-mcp binds its instance at startup (no target)."""

    async def binding(self, host_key: str, model: str | None, descriptor: ToolDescriptor) -> Binding:
        from eng_contract.envelope import HostInfo

        host = HostInfo(program="SAFE", version="22.0.0", model_id="mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV", model_revision=0)
        return Binding(target=HostTarget(product="SAFE", pid=_PID), host=host, owned=True)

    def revision(self, model_id: str) -> int | None:
        return None


class _Recorder:
    """The session side: the manager, noting the role, tool and arguments of each call."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.assign_override: Callable[[dict[str, Any]], None] | None = None

    async def call(self, server: str, role: str, tool: str, arguments: Any, effect: CallEffect) -> Any:
        self.sent.append((role, tool, dict(arguments)))
        if tool == "safe_assign_joint_loads" and self.assign_override is not None:
            self.assign_override(arguments)
        return await self.manager.call(server, role, tool, arguments, effect)

    def tool_calls(self, tool: str) -> list[dict[str, Any]]:
        """The recorded calls of one tool, in order."""
        return [arguments for _, name, arguments in self.sent if name == tool]


class _BrokenLedger:
    """A write ledger whose append always fails: nothing may be sent (plan 0017 T14)."""

    def append(self, entry: Any) -> None:
        del entry
        raise OSError("ledger disk full")

    def find(self, op_id: str) -> Any:
        del op_id
        return None


def _port(
    recorder: _Recorder,
    config: Any,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    *,
    ledger: Any = None,
    model_file: Callable[[str], Path | None] | None = None,
) -> Any:
    """The `SafeToolPort` over the fake (imported late so a missing module fails the test)."""
    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.safe_mcp._tools import SafeToolPort

    return SafeToolPort(
        binder=_Binder(),
        config=config,
        server="safe",
        caller=recorder,
        store=store,
        ledger=ledger if ledger is not None else WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
        tolerance=lambda: _TOL,
        model_file=model_file,
    )


def _run(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
    body: Callable[[Any, _Recorder], Awaitable[None]],
    *,
    ledger: Any = None,
    model_file: Callable[[str], Path | None] | None = None,
) -> None:
    """Run `body` with the port over the fake; the model is open before the first tool step."""

    async def scenario() -> None:
        from eng_harness.servers._platform import platform_inspector, platform_launcher

        config = case.make_safe_config(tmp_path, control)
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, tmp_path / "run", launcher=launcher) as manager:
            source = tmp_path / "run.FDB"
            source.write_bytes(b"model-v1")
            await manager.call(
                "safe",
                "main",
                "safe_open_model",
                {"op_id": ids.new_ulid(), "path": str(source)},
                CallEffect.WRITE,
            )
            recorder = _Recorder(manager)
            await body(
                _port(recorder, config, store, run_dir, clock, ids, ledger=ledger, model_file=model_file), recorder
            )

    anyio.run(scenario)


def _row(joint: str, pattern: str, fx: float = 0.0, fz: float = 0.0, **extra: Any) -> dict[str, Any]:
    """One `safe_assign_joint_loads` call row in the wire names of `harness.joint_loads/1`."""
    row: dict[str, Any] = {
        "joint": joint,
        "pattern": pattern,
        "FX_kN": fx,
        "FY_kN": 0.0,
        "FZ_kN": fz,
        "MX_kNm": 0.0,
        "MY_kNm": 0.0,
        "MZ_kNm": 0.0,
    }
    row.update(extra)
    return row


def _loads_args(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The `safe_assign_joint_loads` arguments of one engine step."""
    return {"model": "m", "loads": rows}


def _seeded(tmp_path: Path, name: str, seed: dict[str, Any]) -> Path:
    """A control file whose fake serves `seed` as its session and model (faults empty)."""
    path = tmp_path / name
    path.write_text(json.dumps({"faults": [], "seed": seed}))
    return path


def _ledger_op_ids(run_dir: Path) -> list[str]:
    """The `op_id`s of the durable write-ledger entries, in append order."""
    path = run_dir / "adapter" / "ops.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["op_id"] for line in path.read_text().splitlines() if line.strip()]


def test_write_tools_served(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: joint-load and combination writes go out as one batch each under the call's `op_id`."""

    async def body(port: Any, recorder: _Recorder) -> None:
        info = await port.describe("safe_assign_joint_loads")
        assert (info.effect, info.action) == ("write", "plain")
        assert port.supports_reconcile("safe_assign_joint_loads") is True
        assert port.supports_reconcile("safe_define_load_combinations") is True

        answer = await port.call(
            "safe_assign_joint_loads",
            _loads_args(
                [_row("P2", "Live", 1.0, -3.0), _row("P1", "Dead", 10.0, -150.0, punch_x_mm=400.0, punch_y_mm=600.0)]
            ),
            op_id="op-write-1",
            model="m",
        )
        assert isinstance(answer, SuccessEnvelope), answer
        sent = recorder.tool_calls("safe_assign_joint_loads")
        assert len(sent) == 1  # one engine step is exactly one server batch
        assert sent[0]["op_id"] == "op-write-1"  # the journaled id, unchanged
        assert [item["joint"] for item in sent[0]["items"]] == ["P1", "P2"]  # (joint, pattern) order
        assert (sent[0]["items"][0]["x_dim_mm"], sent[0]["items"][0]["y_dim_mm"]) == (400.0, 600.0)
        for arguments in recorder.sent:
            assert "target" not in arguments[2]
            assert "model" not in arguments[2]

        combos = await port.call(
            "safe_define_load_combinations",
            {
                "model": "m",
                "combos": [
                    {
                        "name": "CB1",
                        "type": "envelope",
                        "items": [{"case": {"case": "CASE1", "case_type": "load_case"}, "scale_ratio": 1.4}],
                    }
                ],
            },
            op_id="op-write-2",
            model="m",
        )
        assert isinstance(combos, SuccessEnvelope), combos
        combo_sent = recorder.tool_calls("safe_define_load_combinations")
        assert len(combo_sent) == 1
        assert combo_sent[0]["op_id"] == "op-write-2"
        assert combo_sent[0]["items"][0]["combo_type"] == "envelope"

        # A caller-supplied op_id is never accepted, and an unserved tool sends nothing.
        smuggled = await port.call(
            "safe_assign_joint_loads",
            {**_loads_args([_row("P1", "Dead", 1.0)]), "op_id": "caller-chosen"},
            op_id="op-write-3",
            model="m",
        )
        assert isinstance(smuggled, FailureEnvelope), smuggled
        assert smuggled.error.code is ErrorCode.INVALID_ARGUMENT
        refused = await port.call("safe_run_plan", {"model": "m"}, op_id="op-write-4", model="m")
        assert isinstance(refused, FailureEnvelope), refused
        assert refused.error.code is ErrorCode.INVALID_ARGUMENT
        assert refused.error.field == "tool"
        assert len(recorder.tool_calls("safe_assign_joint_loads")) == 1
        assert recorder.tool_calls("safe_run_plan") == []

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_successful_load_write_stores_readback_mismatch(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC17: a post-write mismatch is visible as a stored read-back issue."""

    async def body(port: Any, recorder: _Recorder) -> None:
        def change_sent_value(arguments: dict[str, Any]) -> None:
            arguments["items"][0]["fx_kN"] = 99.0

        recorder.assign_override = change_sent_value
        answer = await port.call(
            "safe_assign_joint_loads",
            _loads_args([_row("P1", "Dead", 1.0)]),
            op_id="op-readback-mismatch",
            model="m",
        )
        assert isinstance(answer, SuccessEnvelope), answer
        stored = store.get(answer.result_id)
        issues = _as_list(_as_obj(_as_obj(_as_obj(stored.payload)["value"])["readback"])["issues"])
        assert any(_as_obj(issue)["code"] == "READBACK_MISMATCH" for issue in issues)

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_session_analysis_results_served(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: save, the long-class analysis run and status, soil pressures and base reactions."""
    seed = {
        "model": {
            "soil_pressures": [
                {
                    "area": "A1",
                    "joint": "P1",
                    "spring": "SOIL",
                    "load_case": "CASE1",
                    "step_type": "",
                    "step_num": 0.0,
                    "ks_kN_m3": 20000.0,
                    "u3_mm": -3.0,
                    "nonlinearity": "compression_only",
                }
            ],
            "base_reactions": {
                "centroid_x_mm": 3000.0,
                "centroid_y_mm": 3000.0,
                "centroid_z_mm": 0.0,
                "items": [
                    {
                        "load_case": "CASE1",
                        "step_type": "",
                        "step_num": 0.0,
                        "fx_kN": 1.0,
                        "fy_kN": 0.0,
                        "fz_kN": 300.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                    }
                ],
            },
        }
    }
    control = _seeded(tmp_path, "toolport-results-control.json", seed)

    async def body(port: Any, recorder: _Recorder) -> None:
        saved = await port.call("safe_save_model", {"model": "m"}, op_id="op-save-1", model="m")
        assert isinstance(saved, SuccessEnvelope), saved
        save_sent = recorder.tool_calls("safe_save_model")
        assert len(save_sent) == 1
        assert save_sent[0]["op_id"] == "op-save-1"
        assert save_sent[0]["confirm"] is True

        ran = await port.call("safe_run_analysis", {"model": "m"}, op_id="op-run-1", model="m")
        assert isinstance(ran, SuccessEnvelope), ran
        run_sent = recorder.tool_calls("safe_run_analysis")
        assert len(run_sent) == 1
        assert run_sent[0]["op_id"] == "op-run-1"
        assert run_sent[0]["wait"] is True
        run_record = store.get(ran.result_id)
        assert _as_obj(_as_obj(_as_obj(run_record.payload)["value"])["data"])["locked"] is True

        status = await port.call("safe_get_analysis_status", {"model": "m"}, op_id="op-status-1", model="m")
        assert isinstance(status, SuccessEnvelope), status
        assert status.kind == "harness.safe_analysis_status/1"
        status_data = _as_obj(status.data)
        assert status_data["locked"] is True
        assert {_as_obj(row)["case"] for row in _as_list(status_data["cases"])} == {"CASE1", "COMB1"}

        soil = await port.call(
            "safe_get_soil_pressures",
            {"model": "m", "load_cases": ["CASE1"]},
            op_id="op-soil-1",
            model="m",
        )
        assert isinstance(soil, SuccessEnvelope), soil
        assert soil.kind == "harness.safe_soil_pressures/1"
        soil_rows = _as_list(_as_obj(soil.data)["rows"])
        assert _as_obj(soil_rows[0])["pressure_kPa"] == pytest.approx(60.0)

        base = await port.call(
            "safe_get_base_reactions",
            {"model": "m", "load_cases": ["CASE1"]},
            op_id="op-base-1",
            model="m",
        )
        assert isinstance(base, SuccessEnvelope), base
        assert base.kind == "harness.base_reactions/1"
        base_data = _as_obj(base.data)
        base_rows = _as_list(base_data["rows"])
        assert _as_obj(base_rows[0])["FZ_kN"] == pytest.approx(300.0)
        assert base_data["centroid_x_mm"] == pytest.approx(3000.0)

        # No explicit case list: refused before any soil-pressure call is sent.
        soil_calls = len(recorder.tool_calls("safe_get_soil_pressures"))
        unlisted = await port.call("safe_get_soil_pressures", {"model": "m"}, op_id="op-soil-2", model="m")
        assert isinstance(unlisted, FailureEnvelope), unlisted
        assert unlisted.error.code is ErrorCode.INVALID_ARGUMENT
        assert unlisted.error.field == "load_cases"
        assert len(recorder.tool_calls("safe_get_soil_pressures")) == soil_calls

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_full_payload_invalid_late_row_sends_no_batch(tmp_path: Path, control: Path) -> None:
    """T14 preparation: a bad row late in a >500-row payload raises before any batch is sent."""
    from eng_harness._kinds import JointLoad, JointLoads
    from eng_harness.adapters.safe_mcp._edits import SafeEditWriter, _prepare_joint_loads

    def row(joint: str) -> JointLoad:
        return JointLoad(
            joint=joint, pattern="Dead", fx_kn=1.0, fy_kn=0.0, fz_kn=-1.0, mx_knm=0.0, my_knm=0.0, mz_knm=0.0
        )

    joints = {f"B{index:03d}" for index in range(501)}
    # 501 valid rows in (joint, pattern) order, then a late duplicate of the first row.
    payload = JointLoads(loads=[row(f"B{index:03d}") for index in range(501)] + [row("B000")])
    with pytest.raises(ContractError) as refused:
        _prepare_joint_loads(payload, joints=joints, patterns={"Dead"})
    assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert refused.value.detail.field == "loads[501]"

    # The same payload through the T6 writer entrypoint sends no batch to the fake.
    seeded = _seeded(
        tmp_path,
        "prepare-control.json",
        {"model": {"joints": [{"name": name, "x_mm": 0.0, "y_mm": 0.0, "z_mm": 0.0} for name in sorted(joints)]}},
    )
    clock = FixedClock(1_700_000_000_000)
    ids = SeededIdSource(b"prepare-late-row", clock)

    async def body() -> None:
        config = case.make_safe_config(tmp_path, seeded)
        manager = ServerManager(config, tmp_path / "run-prepare")
        async with manager:
            source = tmp_path / "run-prepare.FDB"
            source.write_bytes(b"model-v1")
            await manager.call(
                "safe",
                "main",
                "safe_open_model",
                {"op_id": ids.new_ulid(), "path": str(source)},
                CallEffect.WRITE,
            )

            async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Any:
                result = await manager.call("safe", "main", tool, arguments, effect)
                return result.model_dump(by_alias=True, mode="json")

            with pytest.raises(ContractError) as late:
                await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)
            assert late.value.detail.code is ErrorCode.INVALID_ARGUMENT
            sent = [entry for entry in case.safe_calls(seeded) if entry["tool"] == "safe_assign_joint_loads"]
            assert sent == []  # validation of every row precedes the first send

    anyio.run(body)


def test_engine_step_per_batch_uses_journaled_ids(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: each engine step's journaled `op_id` is the one batch's id; >500 rows is refused unsent."""

    async def body(port: Any, recorder: _Recorder) -> None:
        first = await port.call(
            "safe_assign_joint_loads", _loads_args([_row("P1", "Dead", 1.0)]), op_id="op-step-1", model="m"
        )
        assert isinstance(first, SuccessEnvelope), first
        second = await port.call(
            "safe_assign_joint_loads", _loads_args([_row("P2", "Dead", 2.0)]), op_id="op-step-2", model="m"
        )
        assert isinstance(second, SuccessEnvelope), second
        sent_ids = [call["op_id"] for call in recorder.tool_calls("safe_assign_joint_loads")]
        assert sent_ids == ["op-step-1", "op-step-2"]  # never an adapter-minted id
        assert _ledger_op_ids(run_dir)[-2:] == ["op-step-1", "op-step-2"]

        # One call over the 500-row batch rule is refused before anything is sent or ledgered;
        # every (joint, pattern) key is unique so only the batch rule can refuse it.
        big = [_row(f"J{index:03d}", "Dead", 1.0) for index in range(501)]
        assert len({(item["joint"], item["pattern"]) for item in big}) == 501
        refused = await port.call("safe_assign_joint_loads", _loads_args(big), op_id="op-step-big", model="m")
        assert isinstance(refused, FailureEnvelope), refused
        assert refused.error.code is ErrorCode.INVALID_ARGUMENT
        assert [call["op_id"] for call in recorder.tool_calls("safe_assign_joint_loads")] == sent_ids
        assert "op-step-big" not in _ledger_op_ids(run_dir)

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_batch_op_id_reaches_transport_and_reconcile(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: the batch `op_id` reaches the server request and the same id reconciles it."""

    async def body(port: Any, recorder: _Recorder) -> None:
        args = _loads_args([_row("P1", "Dead", 10.0, -150.0)])
        answer = await port.call("safe_assign_joint_loads", args, op_id="op-transport-1", model="m")
        assert isinstance(answer, SuccessEnvelope), answer
        assert recorder.tool_calls("safe_assign_joint_loads")[0]["op_id"] == "op-transport-1"

        outcome = await port.reconcile("safe_assign_joint_loads", args, "op-transport-1")
        assert outcome.outcome == "applied"
        reconcile_sent = recorder.tool_calls("safe_reconcile_operation")
        assert [call["op_id"] for call in reconcile_sent] == ["op-transport-1"]

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_ledger_append_failure_sends_nothing(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: the ledger entry is appended before the send; an append failure sends no write."""

    async def body(port: Any, recorder: _Recorder) -> None:
        answer = await port.call(
            "safe_assign_joint_loads", _loads_args([_row("P1", "Dead", 1.0)]), op_id="op-ledger-1", model="m"
        )
        assert isinstance(answer, FailureEnvelope), answer
        assert answer.error.code is ErrorCode.INTERNAL
        assert recorder.tool_calls("safe_assign_joint_loads") == []

    _run(tmp_path, control, store, run_dir, clock, ids, body, ledger=_BrokenLedger())


def test_uncertain_batch_reconcile_uses_durable_pre_image(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC27: an uncertain batch reconciles from the durable pre-image, never a fresh snapshot."""
    assigned = {
        "object_type": "point",
        "object_name": "P1",
        "load_pattern": "Dead",
        "load_type": "Force",
        "direction": 10,
        "direction_name": "Gravity",
        "csys": "Global",
        "fx_kN": 1.0,
        "fy_kN": 0.0,
        "fz_kN": -5.0,
        "mx_kNm": 0.0,
        "my_kNm": 0.0,
        "mz_kNm": 0.0,
        "x_dim_mm": 400.0,
        "y_dim_mm": 600.0,
    }
    control = _seeded(tmp_path, "toolport-uncertain-control.json", {"model": {"assigned": [assigned]}})

    async def body(port: Any, recorder: _Recorder) -> None:
        from eng_harness.adapters._ledger import WriteLedger

        # The write times out after the host applied it: the outcome is uncertain.
        case.arm_fault(control, "timeout_after_apply", "safe_assign_joint_loads")
        args = _loads_args([_row("P1", "Dead", 5.0, -25.0)])
        answer = await port.call("safe_assign_joint_loads", args, op_id="op-uncertain-1", model="m")
        assert isinstance(answer, FailureEnvelope), answer
        assert answer.error.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        sent = recorder.tool_calls("safe_assign_joint_loads")
        assert [call["op_id"] for call in sent] == ["op-uncertain-1"]

        # The ledger holds the durable pre-image taken before the send (400 x 600).
        entry = WriteLedger(run_dir).find("op-uncertain-1")
        assert entry is not None
        assert entry.pre_image_ref is not None

        # The host rows change outside the write; a fresh snapshot would read 999 now.
        await recorder.manager.call(
            "safe",
            "main",
            "safe_assign_joint_loads",
            {
                "op_id": ids.new_ulid(),
                "items": [
                    {
                        "joint": "P1",
                        "pattern": "Dead",
                        "fx_kN": 5.0,
                        "fy_kN": 0.0,
                        "fz_kN": -25.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                        "x_dim_mm": 999.0,
                        "y_dim_mm": 600.0,
                        "mode": "replace",
                    }
                ],
            },
            CallEffect.WRITE,
        )

        # The server answers partial, so the rows reconcile against the recorded pre-image:
        # 999 is not the durable 400, so the row is missing and the batch is not_applied.
        case.arm_fault(control, "reconcile_partial", "safe_reconcile_operation")
        outcome = await port.reconcile("safe_assign_joint_loads", args, "op-uncertain-1")
        assert outcome.outcome == "not_applied"
        assert outcome.missing == ("P1/Dead",)

    _run(tmp_path, control, store, run_dir, clock, ids, body)


def test_lost_save_reconciles_by_the_file(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """Lane 12 (review 7.1): a lost save whose server answer is not `applied` (the real server
    reconciles a completed save as `undetermined`) is decided by the model file itself against
    the recorded pre-image: touched by the save is `applied`, untouched is `not_applied`."""
    model_path = tmp_path / "run.FDB"  # the file `_run` opens

    async def body(port: Any, recorder: _Recorder) -> None:
        # The save applies on the fake (which rewrites the file) but the reply is lost; the armed
        # reconcile_partial fault then makes the server answer `partial`, as the real server's
        # defect answers `undetermined`/`not_applied` for a completed save.
        case.arm_fault(control, "timeout_after_apply", "safe_save_model")
        lost = await port.call("safe_save_model", {"model": "m"}, op_id="op-save-1", model="m")
        assert isinstance(lost, FailureEnvelope), lost
        assert lost.error.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        case.arm_fault(control, "reconcile_partial", "safe_reconcile_operation")
        outcome = await port.reconcile("safe_save_model", {"model": "m"}, "op-save-1")
        assert outcome.outcome == "applied", outcome.evidence

        # A save lost before it applied leaves the file untouched: not_applied, safe to repeat.
        case.arm_fault(control, "timeout_before_apply", "safe_save_model")
        lost_again = await port.call("safe_save_model", {"model": "m"}, op_id="op-save-2", model="m")
        assert isinstance(lost_again, FailureEnvelope), lost_again
        outcome_again = await port.reconcile("safe_save_model", {"model": "m"}, "op-save-2")
        assert outcome_again.outcome == "not_applied", outcome_again.evidence

    _run(tmp_path, control, store, run_dir, clock, ids, body, model_file=lambda _key: model_path)
