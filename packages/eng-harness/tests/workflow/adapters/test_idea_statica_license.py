"""IDEA StatiCa licensing outcomes on the synthetic fake (plan 0020 T4; spec 0020 AC16, section 4.9).

The synthetic idea-statica-mcp fake runs as a real process started by the harness `ServerManager` (the way
`test_etabs_session.py` starts its fake), with the `license_refused` and `license_hang` control faults. No
tool port is involved: the raw reply is parsed and mapped by the T4 error table. The shared launcher
(`tests/fakes/idea_statica/launch.py`, moved here by plan 0020 T8a concern 1) builds the wrapper section.
"""

import time
from pathlib import Path

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from fakes.idea_statica.launch import config, control, manager, wrapper

from eng_harness.adapters.idea_statica_mcp._errors import (
    IdeaStaticaErrorMapper,
    parse_idea_statica_error_reply,
)
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect

_START = 1_700_000_000_000


@pytest.mark.parametrize("route", ["rest", "legacy21"])
def test_refusal_maps(tmp_path: Path, route: str) -> None:
    """AC16: a license-seat refusal on either route maps to `HOST_NOT_CONNECTED` naming the seat."""
    ctl = control(tmp_path, [{"fault": "license_refused", "tool": "idea_list_connections"}])
    cfg = config(ctl, wrapper(tmp_path), route)
    mapper = IdeaStaticaErrorMapper(SeededIdSource(b"license", FixedClock(_START, 1)))

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            result = await mgr.call("idea", "main", "idea_list_connections", {}, CallEffect.READ)
            assert result.is_error is True
            reply = parse_idea_statica_error_reply(result.model_dump(by_alias=True))
            assert reply is not None
            detail = mapper.map(reply, effect=CallEffect.READ, tool="idea_list_connections", op_id="op-1")
            assert detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert detail.retryable is True  # retryable only after the owner frees a seat
            assert detail.hint is not None
            assert "seat" in detail.hint.lower()

    anyio.run(body)


def test_hang_bounded(tmp_path: Path) -> None:
    """AC16: a hung call stays bounded by the harness backstop and resolves as a write timeout."""
    ctl = control(
        tmp_path,
        [{"fault": "license_hang", "tool": "idea_set_load_effects", "seconds": 30}],
    )
    cfg = config(ctl, wrapper(tmp_path), "rest", call_timeout_s=5, grace_s=2)  # backstop 5 s + 2 s grace

    async def body() -> None:
        async with manager(cfg, tmp_path) as mgr:
            started = time.monotonic()
            with pytest.raises(ToolFailed) as lost:
                await mgr.call(
                    "idea",
                    "main",
                    "idea_set_load_effects",
                    {"items": [], "op_id": "op-hang"},
                    CallEffect.WRITE,
                )
            assert time.monotonic() - started < 20  # bounded by the backstop, not the 30 s hang
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            assert lost.value.detail.retryable is False

    anyio.run(body)
