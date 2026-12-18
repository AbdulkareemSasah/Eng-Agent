"""SAFE analysis run on the long class with save-first and the locked model (plan 0017 T8; spec 0017 AC19, 4.6).

The run goes through the real engine path (the real `ServerManager` against the fake server
process) as a write on the single role: a model with no saved path is refused with
`PRECONDITION_FAILED` (`model_saved`) before the analysis runs, the saved run reports its
`saved_to` with the model `locked` afterwards, and an edit while locked is refused with
`HOST_LOCKED` (the interim mapping of the server's `model_unlocked` precondition, spec 0017
section 4.7). The adapter import is at the top so a missing module fails the test.
"""

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.model import LoadPattern, PatternType

from eng_harness.adapters.safe_mcp._analysis import (
    SafeAnalysisRunner,
    map_analysis_case,
    map_analysis_message,
)
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _calls(manager: ServerManager) -> HostCall:
    """One role call returning the raw tool result (the manager returns error replies, never raises)."""

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


def test_long_class_save_first_and_locked(tmp_path: Path, control: Path) -> None:
    """AC19: the analysis runs after the engine's save on the long class and locks the model."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"analysis-run", clock)

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = _calls(manager)
            runner = SafeAnalysisRunner(call=call, ids=ids)

            # A blank model has no saved path: the run is refused before the analysis starts.
            await call("safe_create_model", {"op_id": ids.new_ulid()}, CallEffect.WRITE)
            with pytest.raises(ContractError) as unsaved:
                await runner.run()
            assert unsaved.value.detail.code is ErrorCode.PRECONDITION_FAILED
            assert unsaved.value.detail.precondition is Precondition.model_saved

            # After the engine's save the run goes through with `wait` and the ledger `op_id`.
            target = tmp_path / "run.FDB"
            await call(
                "safe_save_model_as",
                {"op_id": ids.new_ulid(), "path": str(target)},
                CallEffect.WRITE,
            )
            done = await runner.run()
            assert done.started is True
            assert done.completed is True
            assert done.locked is True
            assert done.saved_to == str(target)
            assert {item.case for item in done.cases} == {"CASE1", "COMB1"}
            assert all(item.status_code == 4 for item in done.cases)
            sent = [entry for entry in case.safe_calls(control) if entry["tool"] == "safe_run_analysis"]
            assert len(sent) == 2
            assert all(entry.get("op_id") for entry in sent)

            # The model reads locked with current results; an edit while locked is refused.
            status = await runner.status()
            assert status.locked is True
            assert status.analysis_current is True
            assert status.all_finished is True
            with pytest.raises(ContractError) as locked_edit:
                await SafeEditWriter(call=call, ids=ids).define_patterns(
                    [LoadPattern(name="Dead", type=PatternType.DEAD, self_weight_ratio=0.0)]
                )
            assert locked_edit.value.detail.code is ErrorCode.HOST_LOCKED

    anyio.run(body)


def _unexpected(label: str, fn: Any) -> None:
    """A reply value outside the documented shape is `UNEXPECTED_REPLY` naming the tool."""
    with pytest.raises(ContractError) as refused:
        fn()
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY", label


def test_analysis_mappers_reject_unexpected_shapes() -> None:
    """AC13: a status case or message outside the documented shape is unexpected, never decoded."""
    good_case = {"case": "CASE1", "status_code": 4, "status_label": "Finished"}
    assert map_analysis_case(dict(good_case)).status_code == 4
    bad: Any
    for bad in (
        [],
        {**good_case, "status_code": 9},
        {**good_case, "status_code": True},
        {**good_case, "status_code": "4"},
        {**good_case, "case": ""},
        {**good_case, "status_label": ""},
        {"case": "CASE1", "status_code": 4},
    ):
        _unexpected(f"case {bad!r}", lambda bad=bad: map_analysis_case(bad))
    good_message = {"severity": "info", "message": "analysis complete", "source": "SAFE"}
    assert map_analysis_message(dict(good_message)).source == "SAFE"
    for bad_message in (
        "half a row",
        {"severity": "info", "message": "half a row"},
        {"severity": "", "message": "m", "source": "s"},
        {"severity": "info", "message": "", "source": "s"},
    ):
        _unexpected(f"message {bad_message!r}", lambda bad_message=bad_message: map_analysis_message(bad_message))
