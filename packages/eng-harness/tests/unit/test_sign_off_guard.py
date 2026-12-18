"""A sign-off is asked only when no other request of the run is open (engine 4.9 as amended by lane 22, decision 9).

Outside `ctx.parallel` a run asks one thing at a time, so the engine refuses a `SIGN_OFF` approval asked inside a
`ctx.parallel` child, and every shipped workflow asks its sign-off outside one. A sign-off asked alone works as before,
and a recorded run with a sign-off replays unchanged.
"""

import ast
import asyncio
from pathlib import Path
from typing import Any

from eng_contract.refs import Ref
from workflows.ctx_flows import flow, reply, request_id, written
from workflows.rig import asking as request
from workflows.rig import make_rig

import eng_harness.workflows as shipped
from eng_harness import errors
from eng_harness.ctx import ApprovalKind, Preview, PreviewItem
from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev

REFUSAL = "a sign-off is asked only outside ctx.parallel, when no other request of the run is open"


def _shown(rig: Any) -> Preview:
    done_ref = rig.store.put("harness.run_output/1", {"value": 1}, written(rig, "m1", 1).provenance).result_id
    item = PreviewItem(id="out_0", label="Output", refs=(Ref.model_validate({"$ref": done_ref}),))
    return Preview(items=(item,), diff_ref=None, models=())


def _requested(rig: Any, run_id: str) -> list[ev.ApprovalRequested]:
    return [e.payload for e in rig.events(run_id) if isinstance(e.payload, ev.ApprovalRequested)]


def test_a_sign_off_asked_inside_parallel_is_refused_and_never_presented(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    shown = _shown(rig)
    refused: list[str] = []

    async def sign(ctx: Any) -> int:
        try:
            await ctx.approve("Sign off the run", shown, kind=ApprovalKind.SIGN_OFF)
        except errors.BlockRuleViolation as stop:
            refused.append(str(stop))
        return 0

    async def other(ctx: Any) -> int:
        await ctx.approve("Apply the change set", shown)
        return 1

    async def body(ctx: Any) -> list[str]:
        await ctx.parallel(sign(ctx), other(ctx))
        return []

    paused = asyncio.run(rig.engine(flow(body)).start(request()))
    assert paused.status is RunStatus.PAUSED
    assert refused == [REFUSAL]
    assert [r.kind for r in _requested(rig, paused.run_id)] == ["change_set"]  # the sibling is still asked
    assert all(r.kind != "sign_off" for r in rig.approvals.presented)


def test_a_sign_off_asked_alone_is_presented_and_signed(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    shown = _shown(rig)

    async def body(ctx: Any) -> list[str]:
        await ctx.approve("Sign off the run", shown, kind=ApprovalKind.SIGN_OFF)
        return []

    engine = rig.engine(flow(body))
    run_id = asyncio.run(engine.start(request())).run_id
    rig.approvals.script(request_id(run_id, "0"), reply(rig))
    assert asyncio.run(engine.resume(run_id)).status is RunStatus.COMPLETED
    assert [r.kind for r in _requested(rig, run_id)] == ["sign_off"]
    assert len([e for e in rig.events(run_id) if isinstance(e.payload, ev.SignedOff)]) == 1


def test_a_recorded_run_with_a_sign_off_replays_unchanged(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    shown = _shown(rig)

    async def body(ctx: Any) -> list[str]:
        await ctx.approve("Apply the change set", shown)
        await ctx.approve("Sign off the run", shown, kind=ApprovalKind.SIGN_OFF)
        return []

    engine = rig.engine(flow(body))
    run_id = asyncio.run(engine.start(request())).run_id
    rig.approvals.script(request_id(run_id, "0"), reply(rig))
    asyncio.run(engine.resume(run_id))
    rig.approvals.script(request_id(run_id, "1"), reply(rig))
    assert asyncio.run(engine.resume(run_id)).status is RunStatus.COMPLETED
    before = [(e.type, e.path) for e in rig.events(run_id)]
    again = asyncio.run(rig.engine(flow(body)).resume(run_id))  # a fresh engine replays the whole journal
    assert again.status is RunStatus.COMPLETED
    assert [(e.type, e.path) for e in rig.events(run_id)][: len(before)] == before
    assert [r.kind for r in _requested(rig, run_id)] == ["change_set", "sign_off"]  # nothing asked again
    assert len([e for e in rig.events(run_id) if isinstance(e.payload, ev.SignedOff)]) == 1


def _calls(tree: ast.AST, attribute: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attribute
    ]


def test_no_shipped_workflow_asks_anything_but_tool_read_or_calc_steps_inside_parallel() -> None:
    """Every `ctx.parallel` of a shipped workflow runs only `ctx.tool`, `ctx.read` or `ctx.calc` steps, so no
    approval, input, decision or block (and so no sign-off) can be asked inside one."""
    root = Path(shipped.__file__).resolve().parent
    seen = 0
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for call in _calls(tree, "parallel"):
            seen += 1
            for argument in call.args:
                step = argument.value if isinstance(argument, ast.Starred) else argument
                if isinstance(step, ast.ListComp | ast.GeneratorExp):  # `*[ctx.tool(...) for kind in kinds]`
                    step = step.elt
                assert isinstance(step, ast.Call), f"{path.name}:{call.lineno}: a parallel step that is not a call"
                assert isinstance(step.func, ast.Attribute), f"{path.name}:{call.lineno}"
                assert step.func.attr in {"tool", "read", "calc"}, f"{path.name}:{call.lineno}: {step.func.attr}"
    assert seen >= 1  # the edit cycle's step 13 is one
