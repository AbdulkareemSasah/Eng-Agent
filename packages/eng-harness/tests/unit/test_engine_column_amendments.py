"""Engine amendments for spec 0013 AC31 and plan 0013 T10."""

import asyncio
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from eng_harness.block import workflow
from eng_harness.engine import PermissionMode
from eng_harness.errors import RunRefused


def test_allowed_modes_refused(tmp_path: Path) -> None:
    """AC31: a disallowed mode is refused before a run is started."""

    class Input(BaseModel):
        pass

    class Output(BaseModel):
        pass

    decorator: Any = workflow
    guarded_decorator = decorator(
        name="column_mode_guard",
        version=1,
        description="Checks the allowed mode.",
        allowed_modes=(PermissionMode.APPROVE_EACH_WRITE.value,),
    )

    async def guarded_fn(ctx: Any, inp: Input) -> Output:
        return Output()

    guarded = guarded_decorator(guarded_fn)

    rig = import_module("workflows.rig").make_rig(tmp_path)
    request = import_module("workflows.rig").request("column_mode_guard", mode=PermissionMode.WORK_ON_COPY)
    with pytest.raises(RunRefused) as caught:
        asyncio.run(rig.engine(guarded).start(request))

    assert caught.value.code.value == "MODE_NOT_ALLOWED"
    assert rig.run_ids() == []
