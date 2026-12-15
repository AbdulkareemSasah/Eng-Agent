"""IDEA StatiCa timeout mapping and the wedged host (plan 0020 T4; spec 0020 AC11, AC15, section 4.8).

Client-side timeouts are mapped by `timeout_detail`: a read and `idea_run_calculation` (non-mutating in the
server, B-783) give `TIMEOUT_NO_EFFECT`; a write gives `TIMEOUT_UNKNOWN_OUTCOME` with its `op_id`. Server
timeout replies pass through the error table unchanged. After any timeout the host is wedged for that model
until reconcile (a write) or a status read (a calculation) decides it.
"""

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.adapters.idea_statica_mcp._errors import (
    IdeaStaticaErrorMapper,
    apply_timeout,
    clear_wedged_after_status_read,
    timeout_detail,
)
from eng_harness.servers import CallEffect

R, W = CallEffect.READ, CallEffect.WRITE
C = ErrorCode
# (tool, effect, contract code, retryable, op_id carried)
ROWS: list[tuple[str, CallEffect, ErrorCode, bool, str | None]] = [
    ("idea_list_connections", R, C.TIMEOUT_NO_EFFECT, True, None),
    ("idea_get_model_status", R, C.TIMEOUT_NO_EFFECT, True, None),
    ("idea_get_check_results", R, C.TIMEOUT_NO_EFFECT, True, None),
    ("idea_run_calculation", W, C.TIMEOUT_NO_EFFECT, True, None),
    ("idea_run_calculation", R, C.TIMEOUT_NO_EFFECT, True, None),
    ("idea_set_load_effects", W, C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-9"),
    ("idea_apply_joint_loads", W, C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-9"),
    ("idea_delete_load_effects", W, C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-9"),
    ("idea_save_project_as", W, C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-9"),
    ("idea_set_joint_link", W, C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-9"),
]


@pytest.mark.parametrize(("tool", "effect", "want", "retryable", "op_id"), ROWS)
def test_timeout_mapping(tool: str, effect: CallEffect, want: ErrorCode, retryable: bool, op_id: str | None) -> None:
    """AC15: read and calculation timeouts have no effect; write timeouts are unknown with their `op_id`."""
    detail = timeout_detail(tool=tool, effect=effect, op_id="op-9")
    assert detail.code is want
    assert detail.retryable is retryable
    assert detail.op_id == op_id
    assert detail.host_code is None
    assert detail.host_method is None


def test_server_timeout_replies_pass_through() -> None:
    """The server pre-splits its timeouts: its code and `op_id` pass through the table (section 4.8)."""
    mapper = IdeaStaticaErrorMapper(SeededIdSource(b"errors", FixedClock(1_767_225_600_000, 1)))
    calc = mapper.map(
        ErrorReply(
            code="TIMEOUT_NO_EFFECT",
            message="Host operation 'calculate' timed out",
            data={"host_method": "calculate", "retryable": True},
        ),
        effect=W,
        tool="idea_run_calculation",
        op_id="op-c",
    )
    assert (calc.code, calc.retryable, calc.op_id) == (C.TIMEOUT_NO_EFFECT, True, None)
    assert calc.host_method is None  # the contract allows host_method only on HOST_ERROR/HOST_BUSY
    write = mapper.map(
        ErrorReply(
            code="TIMEOUT_UNKNOWN_OUTCOME",
            message="Host operation 'idea_set_load_effects' timed out while executing",
            data={"op_id": "op-srv", "host_method": "idea_set_load_effects"},
        ),
        effect=W,
        tool="idea_set_load_effects",
        op_id="op-caller",
    )
    assert (write.code, write.retryable, write.op_id) == (C.TIMEOUT_UNKNOWN_OUTCOME, False, "op-srv")


def test_write_timeout_wedges_until_reconciled() -> None:
    """AC15: after a write timeout the host is wedged for that model until its op is reconciled."""
    health = HostHealth()
    detail = apply_timeout(health, "idea:model-1", tool="idea_set_load_effects", effect=W, op_id="op-w")
    assert detail.code is C.TIMEOUT_UNKNOWN_OUTCOME
    assert health.wedged("idea:model-1") == "op-w"
    with pytest.raises(ContractError) as wedged:
        health.check("idea:model-1")
    assert wedged.value.detail.code is C.HOST_WEDGED
    health.reconciled("op-w")
    assert health.wedged("idea:model-1") is None
    health.check("idea:model-1")  # free again: no raise


def test_calculation_timeout_wedges_until_status_read() -> None:
    """AC11/AC15: a calculation timeout wedges the host until a status read decides it; reads stay free."""
    health = HostHealth()
    detail = apply_timeout(health, "idea:model-1", tool="idea_run_calculation", effect=W, op_id="op-c")
    assert (detail.code, detail.op_id) == (C.TIMEOUT_NO_EFFECT, None)
    assert health.wedged("idea:model-1") == "op-c"
    assert clear_wedged_after_status_read(health, "idea:model-1") is True
    assert health.wedged("idea:model-1") is None
    assert clear_wedged_after_status_read(health, "idea:model-1") is False


def test_read_timeout_wedges() -> None:
    """Any host timeout wedges the host (section 4.8, B-783), a read timeout included."""
    health = HostHealth()
    apply_timeout(health, "idea:model-1", tool="idea_list_connections", effect=R, op_id="op-r", bump_epoch=True)
    assert health.wedged("idea:model-1") == "op-r"
    assert health.epoch_bumps("idea:model-1") == 1
