"""SAFE write idempotency on the fake (plan 0017 T3; spec 0017 AC8).

Every write carries the ledger `op_id` through to the server: a repeated `op_id` with the same
inputs replays the first result, with different inputs it is `CONFLICT` and nothing is applied
twice. The adapter import is inside the test so a missing module fails the test.
"""

from pathlib import Path
from typing import Any

import anyio
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000


def _error(result: Any) -> dict[str, Any]:
    """The failure envelope of a refused reply."""
    body = case.safe_body(result)
    assert result.is_error
    assert body["ok"] is False
    error: dict[str, Any] = body["error"]
    return error


def test_op_id_conflict(tmp_path: Path, control: Path) -> None:
    """AC8: the same op_id with different inputs is CONFLICT; with the same inputs it replays."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"op-id", clock)

    async def body() -> None:
        import os

        from eng_harness.adapters.safe_mcp._session_ops import SafeMcpSession
        from eng_harness.servers._guard import ProcessGuard
        from eng_harness.servers._hostlock import HostLocks
        from eng_harness.servers._procinfo import ProcessIdentity

        inspector = case.SafeLaunchInspector(control)
        guard = ProcessGuard(inspector, tmp_path / "run", host_exes=[case.SAFE_EXE])
        locks = HostLocks(
            tmp_path / "locks", run_id="b696", engine=ProcessIdentity(os.getpid(), "t0", "python"), clock=clock
        )
        manager = ServerManager(case.make_safe_config(tmp_path, control), tmp_path / "run", helpers=guard)
        session = SafeMcpSession(sessions=manager, guard=guard, inspector=inspector, locks=locks, ids=ids)
        source = tmp_path / "model.FDB"
        source.write_bytes(b"model-v1")
        async with manager:
            working = await session.working_copy(source, tmp_path / "run" / "copies", clock.now())
            saved = await session.save()
            calls = case.safe_calls(control)
            open_op = next(call for call in calls if call["tool"] == "safe_open_model")["op_id"]
            save_op = next(call for call in calls if call["tool"] == "safe_save_model")["op_id"]
            assert open_op  # the ledger op_id went through on every write
            assert save_op
            assert saved["saved_to"] == str(working.path)

            # The same op_id with different inputs is CONFLICT naming the repeated op_id.
            (tmp_path / "other.FDB").write_bytes(b"other-v1")  # existing, so the refusal is the op_id, not the path
            refused = await manager.call(
                "safe",
                "main",
                "safe_open_model",
                {"op_id": open_op, "path": str(tmp_path / "other.FDB")},
                CallEffect.WRITE,
            )
            error = _error(refused)
            assert error["code"] == "CONFLICT"
            assert error["op_id"] == open_op

            # The same op_id with the same inputs replays the first result without a new write.
            replayed = await manager.call(
                "safe", "main", "safe_open_model", {"op_id": open_op, "path": str(working.path)}, CallEffect.WRITE
            )
            assert not replayed.is_error
            again = case.safe_body(replayed)
            assert again["summary"]["opened_path"] == str(working.path)
            assert any(w["code"] == "HOST_WARNING" for w in again["warnings"])  # the replay mark
            replayed_save = await manager.call(
                "safe", "main", "safe_save_model", {"op_id": save_op, "confirm": True}, CallEffect.WRITE
            )
            assert not replayed_save.is_error
            assert case.safe_body(replayed_save)["summary"]["saved_to"] == str(working.path)

    anyio.run(body)
