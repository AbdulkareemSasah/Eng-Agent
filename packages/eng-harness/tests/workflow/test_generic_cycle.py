"""The drawing edit cycle through the real engine over `build_ports` and the generic fake (plan 0022 T10).

The working copy is taken and opened by the drawing-session host port before the run (as the ETABS cycle
opens the original before its run), then the engine drives the profiled steps in order: open the copy with
engineer-confirmed units, one write under approval (`approve_each_write`), check, save-as, close. The write
goes into the ledger before the send, proven by a spy on the server manager that reads the ledger at send
time. The generic preview binds no model, so the engine asks the approval per write without attaching it
as `under=`; the `confirm` still goes only through the engine gate (the lazy generic wrapper's call).
"""

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
from pydantic import BaseModel, JsonValue
from workflows.chain import ChainOutput

from eng_harness import adapters
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.adapters import build_ports
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry, workflow
from eng_harness.engine import Engine, EnginePorts, EngineSettings, PermissionMode, RunRequest, RunStatus
from eng_harness.journal import EventType, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalAnswer, RunClass
from eng_harness.servers import ServersConfig

FAKE = Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp"
DXF_BYTES = b"0\nSECTION\n2\nHEADER\n9\n-ACADVER\n1\nAC1032\n0\nENDSEC\n0\nEOF\n"


class CycleInput(BaseModel):
    """The copy to open and the fresh revision path the save-as writes."""

    copy_path: str
    revision_path: str


@workflow(name="drawing_cycle", version=1, description="Open a drawing copy, write under approval, check, save, close.")
async def drawing_cycle(ctx: Any, inp: CycleInput) -> ChainOutput:
    """AC20: the five profiled steps in order; the drawing id comes from the open reply."""
    refs: list[str] = []
    opened = await ctx.tool("test_open_drawing", {"path": inp.copy_path, "drawing_units": "mm"})
    refs.append(opened.ref.ref)
    drawing_id = (await ctx.read(opened, "/value/data/drawing_id")).value
    assert isinstance(drawing_id, str)
    written = await ctx.tool(
        "test_add_entities", {"drawing_id": drawing_id, "items": [{"entity_type": "LINE", "x_mm": 1.0}]}
    )
    refs.append(written.ref.ref)
    checked = await ctx.tool("test_check_model", {"drawing_id": drawing_id})
    refs.append(checked.ref.ref)
    saved = await ctx.tool("test_save_drawing_as", {"drawing_id": drawing_id, "path": inp.revision_path})
    refs.append(saved.ref.ref)
    closed = await ctx.tool("test_close_drawing", {"drawing_id": drawing_id})
    refs.append(closed.ref.ref)
    return ChainOutput(refs=refs)


class _AutoApprovalPort(FakeApprovalPort):
    """An approval port that approves every presented request (the synthetic engineer)."""

    async def answer(self, request_id: str, *, wait: bool) -> ApprovalAnswer | None:
        del wait
        request = next(item for item in self.presented if item.request_id == request_id)
        return ApprovalAnswer(request_id=request_id, shown_sha256=request.shown_sha256, decision="approve", by="test")


def _config(control: Path) -> ServersConfig:
    """One generic-mcp section with the single `main` role driving the fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(FAKE / "server.py")],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def test_cycle_steps(tmp_path: Path, control: Path, monkeypatch: Any, ids: SeededIdSource, clock: FixedClock) -> None:
    """AC20: working copy opened, a write under approval, check, save, close, journaled in that order."""
    text = (FAKE / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    # The ports' run folder (ledger, servers); the engine draws its own run id and folder at start,
    # because starting a server for the working copy creates this folder, which a chosen id must not.
    run_dir = workspace.root / "runs" / f"run_{ids.new_ulid()}"
    source = tmp_path / "src" / "plan.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(DXF_BYTES)
    fields: dict[str, JsonValue] = {
        "checks.readback_relative_tolerance_ratio": {
            "value": 0.25,
            "unit": "1",
            "source": f"engineer:test@{clock.now()}",
            "confirmed": True,
            "citation": None,
        }
    }
    provenance = Provenance(
        tool="test/generic_cycle", tool_version="1", inputs={}, started_at=clock.now(), duration_ms=0
    )
    basis_ref = store.put("basis.design_basis/1", {"template": None, "fields": fields}, provenance).result_id

    async def body() -> None:
        ports = build_ports(
            _config(control), workspace, store, run_dir, clock, ids, lock_dir=tmp_path / "locks", files={"m": source}
        )
        async with ports:
            # Working copy first: hash-equal copy opened with no units argument. It sits outside the run
            # folder, which the engine creates (and refuses to reuse) at start, but inside the workspace
            # root the B-990 path gate allows.
            copy_key = await ports.host_port.working_copy("m", workspace.root / "attempt")
            copy_path = ports.host_port.model_files(copy_key)[0]
            assert copy_path.read_bytes() == DXF_BYTES
            assert hashlib.sha256(copy_path.read_bytes()).hexdigest() == hashlib.sha256(DXF_BYTES).hexdigest()

            # Spy: at send time, a write's ledger entry (its op_id) is already on disk.
            sent: list[tuple[str, bool]] = []
            original_call = ports.servers.call

            async def spy(server: str, role: str, tool: str, arguments: Any, effect: Any) -> Any:
                ledger = run_dir / "adapter" / "ops.jsonl"
                journaled = False
                if ledger.is_file():
                    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line]
                    journaled = any(row["tool"] == tool and row["op_id"] == arguments.get("op_id") for row in rows)
                sent.append((tool, journaled))
                return await original_call(server, role, tool, arguments, effect)

            ports.servers.call = spy  # type: ignore[method-assign]
            revision_path = run_dir / "saved" / "plan-saved.dxf"
            engine = Engine(
                workspace,
                Registry([drawing_cycle]),
                EnginePorts(
                    tool=ports.tool_port,
                    host=ports.host_port,
                    calc=FakeCalcPort(RunClass.TRIAL, []),
                    basis=StoreBasisPort(store),
                    approvals=_AutoApprovalPort(),
                    inputs=FakeInputPort(),
                ),
                store,
                EngineSettings(),
                clock,
                ids,
            )
            result = await engine.start(
                RunRequest(
                    workflow="drawing_cycle",
                    input={"copy_path": str(copy_path), "revision_path": str(revision_path)},
                    basis_ref=basis_ref,
                    run_class=RunClass.TRIAL,
                    mode=PermissionMode.APPROVE_EACH_WRITE,
                )
            )
            assert result.status is RunStatus.COMPLETED, result
            assert source.read_bytes() == DXF_BYTES
            assert revision_path.read_bytes() == DXF_BYTES
            assert await ports.host_port.locate(copy_key) is None

            reader = JournalReader(workspace.root / "runs" / result.run_id)
            try:
                journal = reader.events()
            finally:
                reader.close()
            steps = [e.payload for e in journal if isinstance(e.payload, ev.StepStarted) and e.payload.kind == "tool"]
            assert [step.name for step in steps] == [
                "test_open_drawing",
                "test_add_entities",
                "test_check_model",
                "test_save_drawing_as",
                "test_close_drawing",
            ]
            types = [e.type for e in journal]
            assert EventType.APPROVAL_REQUESTED in types
            assert EventType.APPROVAL_RESOLVED in types
            approval_at = types.index(EventType.APPROVAL_REQUESTED)
            write_at = next(
                i
                for i, e in enumerate(journal)
                if isinstance(e.payload, ev.StepStarted) and e.payload.name == "test_add_entities"
            )
            assert approval_at < write_at
            add_step = steps[1]
            assert add_step.op_id is not None
            ledger_rows = [
                json.loads(line)
                for line in (run_dir / "adapter" / "ops.jsonl").read_text(encoding="utf-8").splitlines()
                if line
            ]
            assert any(row["tool"] == "test_add_entities" and row["op_id"] == add_step.op_id for row in ledger_rows)
            assert dict(sent)["test_add_entities"] is True

            calls = json.loads(control.read_text(encoding="utf-8")).get("calls", [])
            names = [call["tool"] for call in calls]
            assert (
                names.index("test_open_drawing")
                < names.index("test_add_entities")
                < names.index("test_check_model")
                < names.index("test_save_drawing_as")
                < names.index("test_close_drawing")
            )
            add_call = next(call for call in calls if call["tool"] == "test_add_entities")
            assert add_call["args"].get("confirm") is True

    anyio.run(body)
