"""IDEA StatiCa crash matrix at the write steps (plan 0020 T10a; spec 0020 AC17, section 4.10).

A `crash_during_call` fault kills the fake server process during each write step. Resume restores
the journaled file binding (`load_bindings`) and hashes on a fresh port, reconciles the lost
`op_id` without sending the write again, and an explicit rerun then finishes exactly once.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import anyio
import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from fakes.idea_statica.launch import manager as _fake_manager
from fakes.idea_statica.launch import set_faults as _set_faults
from pydantic import JsonValue
from workflow.adapters.test_idea_statica_toolport import _plan_args, _Rig, _row_ref

from eng_harness.adapters._ledger import WriteLedger

LOAD_TOOL = "idea_set_load_effects"
SAVE_AS_TOOL = "idea_save_project_as"


@pytest.mark.parametrize("cut", [LOAD_TOOL, SAVE_AS_TOOL])
def test_crash_matrix(tmp_path: Path, cut: str) -> None:
    """Crash at each write step: resume restores the binding, reconciles, reruns once (AC17)."""
    rig = _Rig(tmp_path, "rest")
    rid = _row_ref(rig.store)

    async def body() -> None:
        manager, _host, port, copy_key = await rig.opened()
        args: dict[str, JsonValue] = (
            _plan_args(rid, copy_key) if cut == LOAD_TOOL else cast(dict[str, JsonValue], {"model": copy_key})
        )
        op_id = f"op-crash-{cut}"
        _set_faults(rig.control, [{"fault": "crash_during_call", "tool": cut}])
        answer = await port.call(cut, args, op_id=op_id, model=copy_key)
        assert isinstance(answer, FailureEnvelope), answer
        assert WriteLedger(rig.run_dir).find(op_id) is not None  # the write intent was durable pre-send
        await manager.__aexit__(None, None, None)

        manager2 = _fake_manager(rig.config, rig.tmp_path)
        await manager2.__aenter__()
        try:
            host2 = rig.host(manager2)
            host2.load_bindings()
            assert host2.model_files(copy_key)[0].is_file()  # the journaled binding is restored
            port2 = rig.tool_port(host2, manager2)
            await host2.open(copy_key)
            outcome = await port2.reconcile(cut, args, op_id)
            assert outcome.outcome in ("not_applied", "unknown"), outcome  # never a duplicate send
            done = await port2.call(cut, args, op_id=f"op-rerun-{cut}", model=copy_key)
            assert isinstance(done, SuccessEnvelope), done
            if cut == LOAD_TOOL:
                assert (await host2.status()).model_revision == 1
            else:
                assert host2.model_files(copy_key)[0].name.startswith("joint.out")
        finally:
            await manager2.__aexit__(None, None, None)

    anyio.run(body)
