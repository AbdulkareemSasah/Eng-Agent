"""SAP2000 reconciliation through the server's report (plan 0018 T5; spec 0018 AC14, AC15, §4.6).

The adapter calls `sap_reconcile_operation` with the journaled `op_id` and stores its report
(`applied`, `partial` with the missing items, or `not_applied`, with the evidence) as the
reconciliation evidence; the harness's own read-back stays the verifier (it runs at the next
`check_model` through the state reader). Analysis and design keep the v1 `unknown` rule (0002 H-G7
carries over): with no proof of end of an abandoned call the answer is `unknown` whatever the host
answers, so the report is not even consulted. A reconcile of an `op_id` the server never journaled
is `not_applied` (an error-envelope `NOT_FOUND` names nothing ever applied under it). Units: none.
Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`) for a report without its rows; any other
host failure propagates, and a timed-out reconcile read is `unknown` (decided by the caller).
"""

from typing import Literal

from eng_contract.errors import ContractError, ErrorCode
from pydantic import JsonValue

from eng_harness.adapters._toolport import Decision, HostRead, LostWrite
from eng_harness.servers import CallEffect

__all__ = ["SapReconciler"]

LONG = frozenset({"sap_run_analysis", "sap_run_design"})  # no proof of end of an abandoned call (H-G7)
_OUTCOME = Literal["applied", "not_applied", "partial", "unknown"]
_REPORTED: dict[str, _OUTCOME] = {"applied": "applied", "partial": "partial", "not_applied": "not_applied"}
_MISSING = "missing_items"  # the report names the items still missing after a `partial`


def _unexpected(field: str, received: object) -> ContractError:
    return ContractError(
        ErrorCode.HOST_ERROR,
        f"the reconcile report field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _report(data: object) -> tuple[_OUTCOME, tuple[str, ...], dict[str, JsonValue]]:
    """The outcome, missing items and evidence of a reconcile report body; `UNEXPECTED_REPLY` without them."""
    if not isinstance(data, dict):
        raise _unexpected("report", data)
    try:
        outcome = _REPORTED[str(data["status"])]
        missing = tuple(str(item["name"]) for item in data[_MISSING])
        evidence: dict[str, JsonValue] = dict(data)
    except (KeyError, TypeError, ValueError) as error:
        raise _unexpected("report", data) from error
    return outcome, missing, evidence


class SapReconciler:
    """The `Reconciler` of the SAP2000 tool port: the server's report decides, except for long tools."""

    async def decide(self, lost: LostWrite, read: HostRead, op_id: str = "") -> Decision:
        """The outcome of `lost`: the report of `sap_reconcile_operation` for `op_id`.

        `unknown` for analysis and design whatever the host answers (H-G7); `not_applied` when the
        server holds no journal entry for `op_id` (nothing was ever applied under it).
        """
        if lost.descriptor.name in LONG:
            return await self._long(read)
        try:
            report = await read("sap_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
        except ContractError as error:
            if error.detail.code is ErrorCode.NOT_FOUND:
                return Decision(
                    outcome="not_applied",
                    evidence={
                        "reason": f"no journal entry for op_id {op_id!r}",
                        "op_id": op_id,
                        "status": "not_applied",
                        "missing_items": [],
                    },
                )
            raise
        outcome, missing, evidence = _report(report.get("data"))
        return Decision(outcome=outcome, evidence=evidence, missing=missing)

    async def observe(self, lost: LostWrite, read: HostRead) -> dict[str, JsonValue] | None:
        """`None`: the harness read-back runs at the next `check_model` through the state reader (§4.6)."""
        del lost, read  # the server's change-set read-back is already inside the stored evidence
        return None

    async def _long(self, read: HostRead) -> Decision:
        """Analysis and design: `unknown` with the locked flag as evidence and no proof of end."""
        status = await read("sap_get_model_status", {}, CallEffect.READ)
        data = status.get("data") if isinstance(status, dict) else None
        locked = data.get("locked") if isinstance(data, dict) else None
        if not isinstance(locked, bool):
            raise _unexpected("locked", status)
        return Decision(outcome="unknown", evidence={"locked": locked, "proof_of_end": False})
