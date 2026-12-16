"""SAFE joint-load import and pattern/combination edits (plan 0017 T6; spec 0017 AC14 to AC16, 4.5).

`SafeEditWriter` drives the edit tools of section 4.3 through one role call. Import
of a `harness.joint_loads/1` payload goes out in batches of at most 500 rows in
`(joint, pattern)` order through `safe_assign_joint_loads` (the server batch rule),
one adapter `op_id` per call passed through to the server, values converted from
`kN` and `kN.m` by `eng_contract.units` with the punch dimensions carried on the
same call. Every row is validated before the first send: a repeated
`(joint, pattern)` row is `INVALID_ARGUMENT`, a missing joint or pattern is
`NOT_FOUND` naming the row, and an all-zero row clears that joint-pattern load,
announced with `ZERO_LOAD_CLEARED` (the server defines zero as clear). Patterns
and combinations map from the neutral kinds to the documented native types
(`SuperDead`, `range_add`); `roof_live` has no native form in v1 and is refused
with `INVALID_ARGUMENT`. Units: `kN`, `kN.m`, `mm`.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.kinds.model import Combination, CombinationItem, CombinationType, LoadPattern, LoadSet, PatternType
from eng_contract.units import convert

from eng_harness._kinds import JointLoad, JointLoads, ModelPoints
from eng_harness.adapters.safe_mcp._errors import SafeErrorMapper, parse_safe_error_reply, success_body
from eng_harness.adapters.safe_mcp._state import HostCall, SafeStateReader
from eng_harness.servers import CallEffect

__all__ = ["ImportResult", "ImportWarning", "SafeEditWriter", "combo_name", "pattern_name"]

_BATCH = 500  # the server batch rule (safe-mcp PLAN section 6.1 rule 4)

_ASSIGN_TOOL = "safe_assign_joint_loads"
_PATTERNS_TOOL = "safe_define_load_patterns"
_COMBOS_TOOL = "safe_define_load_combinations"

_ZERO_CLEARED = "ZERO_LOAD_CLEARED"  # the warning of an all-zero row (spec 0017 section 4.5)

_PATTERN_NAMES: dict[PatternType, str] = {
    PatternType.DEAD: "Dead",
    PatternType.SUPERIMPOSED_DEAD: "SuperDead",
    PatternType.LIVE: "Live",
    PatternType.SEISMIC: "Quake",
    PatternType.WIND: "Wind",
    PatternType.SNOW: "Snow",
    PatternType.OTHER: "Other",
}
"""Neutral pattern to the documented native type (spec 0017 section 4.3)."""

_COMBO_NAMES: dict[CombinationType, str] = {
    CombinationType.LINEAR_ADD: "linear_add",
    CombinationType.ENVELOPE: "envelope",
    CombinationType.ABSOLUTE_ADD: "abs_add",
    CombinationType.SRSS: "srss",
    CombinationType.RANGE: "range_add",
}
"""Neutral combination to the documented native type (spec 0017 section 4.3)."""


def pattern_name(pattern: PatternType) -> str:
    """The native server type of `pattern`; `INVALID_ARGUMENT` for `roof_live` (AC16)."""
    if pattern is PatternType.ROOF_LIVE:
        raise ContractError(ErrorCode.INVALID_ARGUMENT, "roof_live patterns are not served in v1", field="type")
    return _PATTERN_NAMES[pattern]


def combo_name(combo: CombinationType) -> str:
    """The native server type of `combo` (AC16)."""
    return _COMBO_NAMES[combo]


@dataclass(frozen=True)
class ImportWarning:
    """A non-issue warning of the joint-load import (spec 0017 section 4.5)."""

    code: str
    message: str


@dataclass
class ImportResult:
    """How many rows were written and which warnings the import raised."""

    written: int = 0
    warnings: list[ImportWarning] = field(default_factory=list)


def _zero(row: JointLoad) -> bool:
    """Whether every component of `row` is zero: the server clears on all-zero (AC15)."""
    return all(value == 0.0 for value in (row.fx_kn, row.fy_kn, row.fz_kn, row.mx_knm, row.my_knm, row.mz_knm))


def _validate(
    payload: JointLoads, *, joints: set[str] | None = None, patterns: set[str] | None = None
) -> list[ImportWarning]:
    """Every row before the first send: `INVALID_ARGUMENT`, `NOT_FOUND`, or the clear warning.

    A `None` set skips that existence check (the tool port's caller validated the model
    through the composed read, plan 0017 T14); the duplicate check always runs.
    """
    warnings: list[ImportWarning] = []
    seen: set[tuple[str, str]] = set()
    for index, row in enumerate(payload.loads):
        key = (row.joint, row.pattern)
        label = f"loads[{index}]"
        if key in seen:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                f"joint-load rows must be unique on (joint, pattern): {row.joint!r}, {row.pattern!r}",
                field=label,
            )
        seen.add(key)
        if joints is not None and row.joint not in joints:
            raise ContractError(ErrorCode.NOT_FOUND, f"joint {row.joint!r} is not in the model", field=label)
        if patterns is not None and row.pattern not in patterns:
            raise ContractError(ErrorCode.NOT_FOUND, f"pattern {row.pattern!r} is not in the model", field=label)
        if _zero(row):
            warnings.append(
                ImportWarning(
                    _ZERO_CLEARED,
                    f"zero load on joint {row.joint!r} pattern {row.pattern!r} clears the assignment",
                )
            )
    return warnings


def _item(row: JointLoad) -> dict[str, Any]:
    """One `safe_assign_joint_loads` item: converted forces and moments, dims carried (AC14)."""
    item: dict[str, Any] = {
        "joint": row.joint,
        "pattern": row.pattern,
        "fx_kN": convert(row.fx_kn, "kN", "kN"),
        "fy_kN": convert(row.fy_kn, "kN", "kN"),
        "fz_kN": convert(row.fz_kn, "kN", "kN"),
        "mx_kNm": convert(row.mx_knm, "kN.m", "kN.m"),
        "my_kNm": convert(row.my_knm, "kN.m", "kN.m"),
        "mz_kNm": convert(row.mz_knm, "kN.m", "kN.m"),
        "mode": "replace",
    }
    if row.punch_x_mm is not None:
        item["x_dim_mm"] = convert(row.punch_x_mm, "mm", "mm")
    if row.punch_y_mm is not None:
        item["y_dim_mm"] = convert(row.punch_y_mm, "mm", "mm")
    return item


def _component(item: CombinationItem) -> dict[str, Any]:
    """One server combination component: a nested combination stays one, all else is a case (AC16)."""
    kind = "combo" if item.case.case_type.value == "load_combination" else "case"
    return {"kind": kind, "name": item.case.case, "factor": item.scale_ratio}


@dataclass(frozen=True)
class _PreparedLoads:
    """One validated joint-load payload, ordered and chunked for sending (plan 0017 T14)."""

    batches: tuple[tuple[JointLoad, ...], ...]
    warnings: tuple[ImportWarning, ...]


def _prepare_joint_loads(
    payload: JointLoads, *, joints: set[str] | None = None, patterns: set[str] | None = None
) -> _PreparedLoads:
    """Validate every row, then order by `(joint, pattern)` and chunk to at most 500 (no send).

    Used by `SafeEditWriter` (with the model sets from the state read) and by the tool
    port (without them: its caller validated existence through the composed read).
    """
    warnings = _validate(payload, joints=joints, patterns=patterns)
    ordered = sorted(payload.loads, key=lambda row: (row.joint, row.pattern))
    batches = tuple(tuple(ordered[start : start + _BATCH]) for start in range(0, len(ordered), _BATCH))
    return _PreparedLoads(batches=batches, warnings=tuple(warnings))


def _prepare_patterns(patterns: list[LoadPattern]) -> list[dict[str, Any]]:
    """Every pattern as a wire item before any send; `roof_live` is refused here (AC16)."""
    return [
        {
            "name": pattern.name,
            "pattern_type": pattern_name(pattern.type),
            "self_weight_ratio": pattern.self_weight_ratio,
        }
        for pattern in patterns
    ]


def _prepare_combinations(combos: list[Combination]) -> list[dict[str, Any]]:
    """Every combination as a wire item before any send (AC16)."""
    return [
        {
            "name": combo.name,
            "combo_type": combo_name(combo.type),
            "components": [_component(item) for item in combo.items],
        }
        for combo in combos
    ]


async def _send_batch(
    call: HostCall, ids: IdSource, tool: str, arguments: dict[str, Any], op_id: str
) -> dict[str, Any]:
    """One batch of a write `tool` under the supplied `op_id`; an error reply raises the mapped error."""
    raw = dict(await call(tool, arguments, CallEffect.WRITE))
    if (reply := parse_safe_error_reply(raw)) is not None:
        detail = SafeErrorMapper(ids).map(reply, effect=CallEffect.WRITE, tool=tool, op_id=op_id)
        extra = {
            name: getattr(detail, name)
            for name in (
                "incident_id",
                "host_code",
                "host_method",
                "precondition",
                "hint",
                "field",
                "op_id",
                "expected",
                "received",
            )
            if getattr(detail, name) is not None
        }
        raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
    return success_body(raw, tool=tool)


async def _send_joint_loads(call: HostCall, ids: IdSource, rows: Sequence[JointLoad], *, op_id: str) -> dict[str, Any]:
    """Serialize one prepared neutral batch with `_item` and send precisely that batch (T14)."""
    return await _send_batch(call, ids, _ASSIGN_TOOL, {"op_id": op_id, "items": [_item(row) for row in rows]}, op_id)


async def _send_define(
    call: HostCall, ids: IdSource, tool: str, items: list[dict[str, Any]], *, op_id: str
) -> dict[str, Any]:
    """Send one prepared define batch (`items` already wire-shaped) under `op_id` (T14)."""
    return await _send_batch(call, ids, tool, {"op_id": op_id, "items": items}, op_id)


class SafeEditWriter:
    """Joint-load import and pattern/combination edits on the single role of the safe-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        """`call` is one role call returning the raw tool result; `ids` mints adapter `op_id`s."""
        self._call = call
        self._ids = ids

    async def import_joint_loads(self, payload: JointLoads) -> ImportResult:
        """Import `payload` in `(joint, pattern)` order, one adapter `op_id` per 500-row call (AC14, AC15)."""
        state = await SafeStateReader(call=self._call, ids=self._ids).read()
        points = cast(ModelPoints, state.payloads["harness.model_points/1"])
        load_set = cast(LoadSet, state.payloads["model.load_set/1"])
        prepared = _prepare_joint_loads(
            payload,
            joints={point.name for point in points.points},
            patterns={pattern.name for pattern in load_set.patterns},
        )
        result = ImportResult(warnings=list(prepared.warnings))
        for batch in prepared.batches:
            op_id = self._ids.new_ulid()
            await _send_joint_loads(self._call, self._ids, batch, op_id=op_id)
            result.written += len(batch)
        return result

    async def define_patterns(self, patterns: list[LoadPattern]) -> None:
        """Define `patterns` with the native types; `roof_live` is refused before any send (AC16)."""
        items = _prepare_patterns(patterns)
        for start in range(0, len(items), _BATCH):
            await _send_define(
                self._call, self._ids, _PATTERNS_TOOL, items[start : start + _BATCH], op_id=self._ids.new_ulid()
            )

    async def define_combinations(self, combos: list[Combination]) -> None:
        """Define or replace `combos` with the native types and mapped components (AC16)."""
        items = _prepare_combinations(combos)
        for start in range(0, len(items), _BATCH):
            await _send_define(
                self._call, self._ids, _COMBOS_TOOL, items[start : start + _BATCH], op_id=self._ids.new_ulid()
            )

    async def _send(self, tool: str, arguments: dict[str, Any], op_id: str) -> dict[str, Any]:
        """The success envelope body of a write `tool`; an error reply raises the mapped `ContractError`."""
        return await _send_batch(self._call, self._ids, tool, arguments, op_id)
