"""SAFE pattern and combination edits over the fake (plan 0017 T6; spec 0017 AC16, section 4.5).

The writer runs the real engine path (the real `ServerManager` against the fake
server process) and applies pattern and combination edits through
`safe_define_load_patterns` and `safe_define_load_combinations`: the neutral types
map to the documented native types (`SuperDead`, `range_add`), and `roof_live`
stays refused with `INVALID_ARGUMENT`. The adapter import is at the top so a
missing module fails the test. Error assertions run inside the manager block: an
error raised through the manager exit arrives grouped by the task group.
"""

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.kinds.model import Combination, CombinationItem, CombinationType, LoadPattern, PatternType

from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]

_PATTERNS: list[tuple[str, PatternType, float, str]] = [
    ("DP-Dead", PatternType.DEAD, 1.0, "Dead"),
    ("DP-SuperDead", PatternType.SUPERIMPOSED_DEAD, 0.0, "SuperDead"),
    ("DP-Live", PatternType.LIVE, 0.0, "Live"),
    ("DP-Quake", PatternType.SEISMIC, 0.0, "Quake"),
    ("DP-Wind", PatternType.WIND, 0.0, "Wind"),
    ("DP-Snow", PatternType.SNOW, 0.0, "Snow"),
    ("DP-Other", PatternType.OTHER, 0.5, "Other"),
]
"""Name, neutral type, self-weight ratio and expected native type of each defined pattern."""


async def _open(tmp_path: Path, run: str, ids: SeededIdSource, manager: ServerManager) -> HostCall:
    """Write a `.FDB` copy, open it on the fake, and return the role-call helper."""
    source = tmp_path / f"{run}.FDB"
    source.write_bytes(b"model-v1")
    await manager.call(
        "safe",
        "main",
        "safe_open_model",
        {"op_id": ids.new_ulid(), "path": str(source)},
        CallEffect.WRITE,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


async def _listed(call: HostCall, tool: str) -> list[dict[str, Any]]:
    """Every item of one list read (a single page at the test sizes)."""
    raw = await call(tool, {"offset": 0, "limit": 5000}, CallEffect.READ)
    return list(success_body(raw, tool=tool)["data"]["items"])


def _item(name: str, case_type: str, factor: float) -> CombinationItem:
    """One combination component naming `name` with `factor` (`case_type` is the wire value)."""
    return CombinationItem.model_validate({"case": {"case": name, "case_type": case_type}, "scale_ratio": factor})


def test_patterns_and_combos(tmp_path: Path, control: Path) -> None:
    """AC16: neutral pattern and combination types map to the native ones; `roof_live` is refused."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"edits-patterns", clock)

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            writer = SafeEditWriter(call=call, ids=ids)
            await writer.define_patterns(
                [LoadPattern(name=name, type=kind, self_weight_ratio=ratio) for name, kind, ratio, _ in _PATTERNS]
            )
            pattern_rows = await _listed(call, "safe_list_load_patterns")
            assert [(row["name"], row["pattern_type"], row["self_weight_ratio"]) for row in pattern_rows] == [
                ("Dead", "Dead", 0.0),
                ("Live", "Live", 0.0),
                *[(name, native, ratio) for name, _, ratio, native in _PATTERNS],
            ]
            await writer.define_combinations(
                [
                    Combination(
                        name="CB-ENV",
                        type=CombinationType.ENVELOPE,
                        items=[_item("CASE1", "load_case", 1.4), _item("DP-Dead", "load_pattern", 1.0)],
                    ),
                    Combination(
                        name="CB-LIN",
                        type=CombinationType.LINEAR_ADD,
                        items=[_item("CASE1", "load_case", -1.0)],
                    ),
                    Combination(
                        name="CB-ABS",
                        type=CombinationType.ABSOLUTE_ADD,
                        items=[_item("CASE1", "load_case", 2.0)],
                    ),
                    Combination(
                        name="CB-SRSS",
                        type=CombinationType.SRSS,
                        items=[_item("CASE1", "load_case", 0.7)],
                    ),
                    Combination(
                        name="CB-RANGE",
                        type=CombinationType.RANGE,
                        items=[_item("CB-ENV", "load_combination", 1.0)],
                    ),
                ]
            )
            combo_rows = await _listed(call, "safe_list_load_combinations")
            by_name = {row["name"]: row for row in combo_rows}
            assert set(by_name) == {"COMB1", "CB-ENV", "CB-LIN", "CB-ABS", "CB-SRSS", "CB-RANGE"}
            assert by_name["CB-ENV"]["combo_type"] == 1
            assert by_name["CB-ENV"]["components"] == [
                {"kind": "case", "name": "CASE1", "factor": 1.4},
                {"kind": "case", "name": "DP-Dead", "factor": 1.0},
            ]
            assert by_name["CB-LIN"]["combo_type"] == 0
            assert by_name["CB-ABS"]["combo_type"] == 2
            assert by_name["CB-SRSS"]["combo_type"] == 3
            assert by_name["CB-RANGE"]["combo_type"] == 4
            assert by_name["CB-RANGE"]["components"] == [{"kind": "combo", "name": "CB-ENV", "factor": 1.0}]
            with pytest.raises(ContractError) as refused:
                await writer.define_patterns(
                    [LoadPattern(name="RF", type=PatternType.ROOF_LIVE, self_weight_ratio=0.0)]
                )
            assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert refused.value.detail.field == "type"
            assert (
                len([entry for entry in case.safe_calls(control) if entry["tool"] == "safe_define_load_patterns"]) == 1
            )

    anyio.run(body)
