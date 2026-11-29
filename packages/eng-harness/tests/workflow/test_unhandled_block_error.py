"""A block exception other than StepError escalates with unhandled_error (plan 0001 T26; spec 0001 4.4.2, AC74, B-665).

A block that raises `KeyError` (or any other `Exception` that leaves the root block) is journaled `run_escalated` with
reason `unhandled_error` and a detail naming its type, on `run` and on `resume`; nothing escapes the engine. A
`ContractError` from a port still propagates, as the documented raises of `resume` do (spec 4.4.2).
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from fakes.ports import Raise
from workflows.ctx_flows import flow
from workflows.rig import make_rig, request

from eng_harness.engine import RunStatus
from eng_harness.journal import EventType

T = EventType


def test_block_exception_escalates(tmp_path: Path) -> None:
    """A `KeyError` in block code escalates on run; a resume of the same run escalates again, and nothing escapes."""
    rig = make_rig(tmp_path)

    async def body(ctx: Any) -> list[str]:
        await ctx.tool("read_a", {"n": 0})
        raise KeyError("no_such_key")

    workflow = flow(body)
    engine = rig.engine(workflow)
    first = asyncio.run(engine.start(request()))
    assert first.status is RunStatus.NEEDS_ENGINEER
    assert first.escalation is not None
    assert first.escalation.reason == "unhandled_error"
    assert "KeyError" in first.escalation.detail
    assert rig.types(first.run_id)[-1] is T.RUN_ESCALATED

    second = asyncio.run(rig.engine(workflow).resume(first.run_id))
    assert second.status is RunStatus.NEEDS_ENGINEER
    assert second.escalation is not None
    assert second.escalation.reason == "unhandled_error"
    assert "KeyError" in second.escalation.detail
    assert rig.types(first.run_id)[-2:] == [T.RUN_RESUMED, T.RUN_ESCALATED]


def test_port_contract_error_still_propagates(tmp_path: Path) -> None:
    """A `ContractError` raised by a port is not block code's error: it propagates out of `run` (spec 4.4.2)."""
    rig = make_rig(tmp_path)
    rig.host.script("read_a", Raise(ContractError(ErrorCode.NOT_FOUND, "the port is down")))

    async def body(ctx: Any) -> list[str]:
        return [(await ctx.tool("read_a", {"n": 0})).ref.ref]

    with pytest.raises(ContractError, match="the port is down"):
        asyncio.run(rig.engine(flow(body)).start(request()))
