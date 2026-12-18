"""SAFE write reconciliation from the server answer plus read-back (plan 0017 T7).

Spec 0017 AC18 and sections 4.5 and 4.7: `SafeReconciler` first asks `safe_reconcile_operation`
for the call's `op_id` and then applies the read-back rules of `_checks.py` row by row from the
ledger rows. An `applied` answer is evidence and needs no re-read; a `not_applied` answer, and an
`op_id` the server never journaled (`NOT_FOUND`: the write never happened), reconcile to
`not_applied`; a `partial` or `undetermined` answer reconciles row by row (applied rows, then
missing rows, never a repeated row before its answer). A row that cannot be compared is `unknown`.
Units: `kN`, `kN.m`, `mm`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource

from eng_harness._kinds import JointLoads
from eng_harness.adapters.safe_mcp._checks import (
    READBACK_UNAVAILABLE,
    compare_row,
    index_assigned,
    merge_punch_dims,
    read_assigned_loads,
    read_punch_dims,
)
from eng_harness.adapters.safe_mcp._errors import SafeErrorMapper, parse_safe_error_reply, success_body
from eng_harness.adapters.safe_mcp._state import HostCall
from eng_harness.servers import CallEffect

__all__ = ["ReconcileOutcome", "SafeReconciler", "reconcile_answer"]

_RECONCILE_TOOL = "safe_reconcile_operation"

_STATUSES = ("applied", "partial", "not_applied", "undetermined")
"""The documented reconcile answers (safe-mcp `ReconcileOperationData.status`, PLAN 6.2)."""


def _bad(message: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reconcile answer outside the documented shape."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{_RECONCILE_TOOL}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=_RECONCILE_TOOL,
    )


def reconcile_answer(body: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """The server status and evidence lines of a reconcile reply; `UNEXPECTED_REPLY` on a bad shape."""
    data = body.get("data")
    if not isinstance(data, dict):
        _bad("the reconcile reply carries no data object")
    status = data.get("status")
    if status not in _STATUSES:
        _bad(f"the reconcile reply carries an unknown status: {status!r}")
    raw = data.get("evidence", [])
    if not isinstance(raw, list) or any(not isinstance(line, str) for line in raw):
        _bad("the reconcile reply carries evidence outside the documented shape")
    return status, tuple(raw)


def _keys(expected: JointLoads) -> tuple[tuple[str, str], ...]:
    """The ledger rows of one write as `(joint, pattern)` keys, in payload order."""
    return tuple((row.joint, row.pattern) for row in expected.loads)


@dataclass(frozen=True)
class ReconcileOutcome:
    """What became of one write: the outcome, the rows still missing, and the evidence."""

    outcome: Literal["applied", "partial", "not_applied", "unknown"]
    missing: tuple[tuple[str, str], ...] = ()
    evidence: tuple[str, ...] = field(default_factory=tuple)


class SafeReconciler:
    """Reconcile one joint-load write from the server answer plus the read-back rules (spec 0017 AC18)."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        """`call` is one role call returning the raw tool result; `ids` mints incident ids."""
        self._call, self._ids = call, ids

    async def reconcile(
        self,
        op_id: str,
        *,
        expected: JointLoads,
        before: Mapping[tuple[str, str], tuple[float | None, float | None]],
        tolerance_ratio: float | None,
    ) -> ReconcileOutcome:
        """The outcome of the write of `expected` under `op_id`.

        `before` holds the punch dimensions read before the write by `(joint, pattern)` (a missing
        key reads as null); `tolerance_ratio` is the frozen basis field
        `checks.readback_relative_tolerance_ratio` (without it a row is `unknown`, never repeated).
        """
        raw = dict(await self._call(_RECONCILE_TOOL, {"op_id": op_id}, CallEffect.READ))
        if (reply := parse_safe_error_reply(raw)) is not None:
            if reply.code == "NOT_FOUND":
                return ReconcileOutcome(
                    "not_applied",
                    _keys(expected),
                    (
                        f"{_RECONCILE_TOOL} reports NOT_FOUND for op_id {op_id!r}:"
                        f" the server never journaled it ({reply.message})",
                    ),
                )
            detail = SafeErrorMapper(self._ids).map(reply, effect=CallEffect.READ, tool=_RECONCILE_TOOL, op_id=op_id)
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
        status, server_evidence = reconcile_answer(success_body(raw, tool=_RECONCILE_TOOL))
        if status == "applied":
            return ReconcileOutcome("applied", (), (*server_evidence, f"op_id {op_id!r} applied on the host"))
        if status == "not_applied":
            return ReconcileOutcome(
                "not_applied", _keys(expected), (*server_evidence, f"op_id {op_id!r} not applied on the host")
            )
        if not expected.loads:
            return ReconcileOutcome(
                "unknown", (), (*server_evidence, f"op_id {op_id!r} has no ledger rows to read back")
            )
        by_key = index_assigned(await read_assigned_loads(self._call, self._ids))
        try:
            dims = await read_punch_dims(self._call, self._ids)
            dims_unavailable = False
        except ContractError:
            dims, dims_unavailable = {}, True
        by_key = merge_punch_dims(by_key, dims)
        missing: list[tuple[str, str]] = []
        for want in expected.loads:
            key = (want.joint, want.pattern)
            issue = compare_row(
                want, by_key.get(key), before.get(key, (None, None)), tolerance_ratio, dims_unavailable=dims_unavailable
            )
            if issue is None:
                continue
            if issue.code == READBACK_UNAVAILABLE:
                return ReconcileOutcome("unknown", (), (*server_evidence, issue.message))
            missing.append(key)
        if not missing:
            return ReconcileOutcome("applied", (), (*server_evidence, f"op_id {op_id!r} reads back on every row"))
        if len(missing) == len(expected.loads):
            return ReconcileOutcome(
                "not_applied", tuple(missing), (*server_evidence, f"op_id {op_id!r} reads back on no row")
            )
        return ReconcileOutcome(
            "partial", tuple(missing), (*server_evidence, f"op_id {op_id!r} reads back except on {len(missing)} row(s)")
        )
