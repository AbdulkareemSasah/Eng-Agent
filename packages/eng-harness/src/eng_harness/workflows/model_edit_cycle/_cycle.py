"""Child blocks of the edit cycle, steps 3 to 15 (spec 0007 section 4.5; plan 0007 T8, T9a and T9b).

Purpose: `read_state` (steps 3 and 4), `obtain_change_set` (step 5), `apply_change_set` (steps 6 to 10),
`edit_cycle_once` (the return to step 3 after a voided approval or a restore, spec 0007 4.5.1) and
`run_and_summarize` (steps 11 to 15: analysis, design, results, D-3, design summaries, engineer turn). Every value
moves by reference; the blocks read statuses, names and lists of stored results through `ctx.read` and never a
number.
Units: none here; the calcs and the tool port hold them.
Errors: `AttemptsExhausted` (an engine escalation) when `attempts.change_set` or `attempts.approval_void` runs out;
`ToolFailed`, `CalcRefused` and the other step errors of the ctx calls reach the engine unchanged.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, cast

from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus
from pydantic import BaseModel, ConfigDict

from eng_harness.block import block
from eng_harness.ctx import ApprovalKind, Preview, PreviewItem
from eng_harness.errors import ApprovalVoid, ModelIntegrityError
from eng_harness.rules import edit_cycle as edit_rules
from eng_harness.workflows.model_edit_cycle._change_set import ChangeSetDraft
from eng_harness.workflows.model_edit_cycle._points import (
    ANALYSIS_POLICY,
    READBACK_POLICY,
    TURN_POLICY,
    AnalysisAction,
    AnalysisState,
    ReadbackAction,
    ReadbackReason,
    ReadbackState,
    TurnAction,
    TurnState,
)

__all__ = [
    "ApplyInput",
    "ApplyOutput",
    "ChangeSetInput",
    "ChangeSetOutput",
    "ChangeSetRequest",
    "CycleInput",
    "CycleOutput",
    "DesignRun",
    "ReadInput",
    "ReadOutput",
    "Route",
    "StateRefs",
    "SummarizeInput",
    "SummarizeOutput",
    "apply_change_set",
    "edit_cycle_once",
    "obtain_change_set",
    "read_state",
    "run_and_summarize",
]

_SECTIONS = ("stories", "frames", "areas", "loads", "restraints")
"""The read-set fields of the step 3 read that the difference report and the read-back check compare."""
_NO_FINDINGS = (False, False, False, False)
_REVISION = "revision"
"""The id of the step 6 preview item that stands for the step 7 revision save (spec 0007 4.5 step 6)."""
_TOOLS = {
    "frame_section": ("csi_assign_frame_section", "frame", ("section",)),
    "area_section": ("csi_assign_area_section", "area", ("section",)),
    "wall_section": ("csi_define_wall_section", "", ("name", "material", "shell_type")),
    "frame_uniform_load": ("csi_set_frame_load_distributed", "frame", ("pattern", "direction")),
    "area_uniform_load": ("csi_set_area_load_uniform", "area", ("pattern", "direction")),
    "load_pattern_add": ("csi_add_load_pattern", "", ("name", "type")),
    "load_combination_set": ("csi_add_load_combo", "", ("name", "type")),
    "load_combination_delete": ("csi_delete_load_combo", "", ("name",)),
    "joint_restraints": ("csi_set_point_restraint", "joint", ("ux", "uy", "uz", "rx", "ry", "rz")),
}
"""Spec 0007 4.3.1: the tool of each item kind, the argument that names one target (empty: the item names its
object), and the item fields passed as they are. Values are added from the check's resolved references."""

_CSI_ADAPTER = "sasaah-csi-mcp"
"""The server section adapter the cycle ran on before plan 0016 T11 (spec 0002)."""
_ETABS_MCP_ADAPTER = "etabs-mcp"
"""The server section adapter of an ETABS run (spec 0016 §4.2)."""
_TOOL_NAMES = {
    _CSI_ADAPTER: {
        "read_model_state": "csi_read_model_state",
        "save_model": "csi_save_model",
        "open_revision": "csi_open_revision",
        "run_analysis": "csi_run_analysis",
        "design_run": "csi_design_run",
        "read_analysis_messages": "csi_read_analysis_messages",
        "results_story_drifts": "csi_results_story_drifts",
        "design_results": "csi_design_results",
    },
    _ETABS_MCP_ADAPTER: {
        "read_model_state": "etabs_read_model_state",
        "save_model": "etabs_save_model",
        "open_revision": "etabs_open_model",
        "run_analysis": "etabs_run_analysis",
        "design_run": "etabs_run_design",
        "read_analysis_messages": "etabs_read_analysis_messages",
        "results_story_drifts": "etabs_get_story_drifts",
        "design_results": "etabs_get_design_results",
    },
}
"""The host tool of each logical step by server section adapter (spec 0016 Q9, AC25).

Product-neutral data keyed by adapter-name strings, so block code imports no adapter (spec
0001 §4.1.2). The per-item edit tools gain the etabs column in `_ETABS_EDITS` (spec 0016 §4.11).
"""


def _tool_name(adapter: str, step: str) -> str:
    """The host tool of `step` on the run's server section `adapter`; `KeyError` for an unknown one."""
    return _TOOL_NAMES[adapter][step]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChangeSetRequest(_M):
    """The engineer's answer to the change-set request: one field, `change_set` (spec 0007 4.3.1)."""

    change_set: ChangeSetDraft


class Route(StrEnum):
    """How `apply_change_set` ended: the next step of the cycle."""

    DONE = "done"
    REJECTED = "rejected"
    VOID = "void"
    RESTORED = "restored"
    STOPPED = "stopped"


_ROUTES = {
    ReadbackAction.CONTINUE: Route.DONE,
    ReadbackAction.RESTORE_PREVIOUS: Route.RESTORED,
    ReadbackAction.STOP_CYCLE: Route.STOPPED,
}


class StateRefs(_M):
    """The references of one model-state read: the host status and each read-set result (spec 0007 4.10).

    `sections` is set on an etabs-mcp read (the composed read stores `model.sections/1`); the change-set check
    takes its section and material names from it there (plan 0013 T12)."""

    status: Ref
    stories: Ref
    frames: Ref
    areas: Ref
    loads: Ref
    restraints: Ref
    names: Ref
    sections: Ref | None = None


class ReadInput(_M):
    """The model key, the read `R[k-1]` the difference report starts from (none in cycle 1), and the run's
    server section adapter (CSI unless the run addresses a `.EDB` model through `etabs-mcp`)."""

    model: str
    previous: StateRefs | None
    adapter: str = _CSI_ADAPTER


class ReadOutput(_M):
    """The read `S[k]` and its difference report."""

    state: StateRefs
    diff: Ref


class ChangeSetOutput(_M):
    """A checked change set: its answer field, the draft, and the passing check."""

    answered: Ref
    draft: ChangeSetDraft
    check: Ref


class ChangeSetInput(_M):
    """The read, its difference report and a change set kept from an earlier iteration (checked again, not asked)."""

    state: StateRefs
    diff: Ref
    kept: ChangeSetOutput | None


class ApplyInput(_M):
    """The model state, diff, either a checked set or a reference to check before approval, and the run's
    server section adapter (CSI unless the run addresses a `.EDB` model through `etabs-mcp`)."""

    model: str
    state: StateRefs
    diff: Ref
    change_set: ChangeSetOutput | Ref | None
    adapter: str = _CSI_ADAPTER


class ApplyOutput(_M):
    """The route, the read `R[k]` after the writes (none when nothing was read) and the evidence."""

    route: Route
    state: StateRefs | None
    effects: Ref | None
    readback: Ref | None
    snapshot: str | None
    snapshot_sha256: str | None = None


class CycleInput(_M):
    """The model key, the read `R[k-1]`, whether a change set is asked (false after `hand_edit`), and the
    run's server section adapter (CSI unless the run addresses a `.EDB` model through `etabs-mcp`)."""

    model: str
    previous: StateRefs | None
    ask: bool
    adapter: str = _CSI_ADAPTER


class CycleOutput(_M):
    """How the cycle ended, its read `R[k]` and report, and the evidence of its apply step."""

    route: Route
    state: StateRefs
    diff: Ref
    change_set: ChangeSetOutput | None
    effects: Ref | None
    readback: Ref | None
    snapshot_sha256: str | None = None
    fingerprint: str | None = None


class DesignRun(StrEnum):
    """The basis choice `design.run`: which host design kinds step 12 runs (spec 0007 4.8)."""

    STEEL = "steel"
    CONCRETE = "concrete"
    STEEL_AND_CONCRETE = "steel_and_concrete"


class SummarizeInput(_M):
    """What steps 11 to 15 need: the key, `R[k]`, the difference report, the read-back, prior design summaries,
    and the run's server section adapter (CSI unless the run addresses a `.EDB` model through `etabs-mcp`)."""

    model: str
    state: StateRefs
    diff: Ref
    readback: Ref | None
    previous_designs: tuple[tuple[str, Ref], ...] = ()
    engineer_turn: bool = True
    adapter: str = _CSI_ADAPTER


class SummarizeOutput(_M):
    """Analysis and design summaries (steel before concrete), plus the engineer's choice if step 15 ran.

    `sections` and `materials` are the step 13 read's references where that read stores them (etabs-mcp
    runs), so a caller can pass the model state as it stands after the analysis saves onward."""

    analysis: Ref
    designs: tuple[tuple[str, Ref], ...]
    turn: TurnAction | None
    verdicts: tuple[Ref, ...] = ()
    sections: Ref | None = None
    materials: Ref | None = None


def _ref(value: object) -> Ref:
    return Ref.model_validate({"$ref": value})


async def _data(ctx: Any, ref: Ref, pointer: str) -> Any:
    """The decoded value of a stored result at `pointer` (`ReadResult.data`, engine spec 4.3.2)."""
    return (await ctx.read(ref, pointer)).data


def _state(read: Any, adapter: str) -> StateRefs:
    """The state references of one model-state read; on etabs-mcp runs `names` is the loads result.

    The etabs-mcp composed read stores no name-lists kind (spec 0016 §4.10), so the loads result
    carries discovery there (step 13 reads its combinations); the change-set check refuses its kind
    until the edit path lands on etabs-mcp.
    """
    summary = read.summary
    names = summary["loads"] if adapter == _ETABS_MCP_ADAPTER else summary["names"]
    sections = summary.get("sections") if adapter == _ETABS_MCP_ADAPTER else None
    return StateRefs(
        status=read.ref,
        **{key: _ref(summary[key]) for key in _SECTIONS},
        names=_ref(names),
        sections=_ref(sections) if sections is not None else None,
    )


def _sides(prefix: str, refs: StateRefs) -> dict[str, Ref]:
    """The flat `before_<field>` or `after_<field>` inputs of the difference and read-back calcs (spec 0007 4.5)."""
    return {f"{prefix}_{name}": getattr(refs, name) for name in _SECTIONS}


@block(name="read_state", version=8)
async def read_state(ctx: Any, inp: ReadInput) -> ReadOutput:
    """Steps 3 and 4: read the model, then the differences from `R[k-1]` (from itself in cycle 1)."""
    read = await ctx.tool(_tool_name(inp.adapter, "read_model_state"), {"model": inp.model})
    state = _state(read, inp.adapter)
    before = state if inp.previous is None else inp.previous
    diff = await ctx.calc(
        "harness.model_diff",
        {**_sides("before", before), **_sides("after", state), "basis": ctx.basis.record_ref()},
    )
    return ReadOutput(state=state, diff=diff.ref)


@block(name="obtain_change_set", version=8)
async def obtain_change_set(ctx: Any, inp: ChangeSetInput) -> ChangeSetOutput:
    """Step 5: ask for the change set and check it; a check that fails asks again, up to `attempts.change_set`."""
    title = "Change set"
    kept = inp.kept
    async for _ in ctx.attempts(ctx.basis.count("attempts.change_set")):
        if kept is None:
            asked = await ctx.ask(ChangeSetRequest, title=title)
            answered = asked.field_ref("change_set")
            draft = asked.answer.change_set
        else:
            answered, draft, kept = kept.answered, kept.draft, None
        check = await _check_set(ctx, answered, inp.state, inp.diff)
        if await _data(ctx, check, "/status") == "PASS":
            break
        title = f"Change set: the check {check.ref} refused the previous one"
    return ChangeSetOutput(answered=answered, draft=draft, check=check)


async def _check_set(ctx: Any, change_set: Ref, state: StateRefs, diff: Ref) -> Ref:
    """Run the same validation for a change set from either entry point."""
    args: dict[str, Any] = {
        "change_set": change_set,
        "frames": state.frames,
        "areas": state.areas,
        "restraints": state.restraints,
        "names": state.names,
        "diff": diff,
        "basis": ctx.basis.record_ref(),
    }
    if state.sections is not None:  # etabs-mcp reads: the check names sections and materials from this record
        args["sections"] = state.sections
    result = await ctx.calc("harness.change_set_check", args)
    check: Ref = result.ref
    return check


def _item_args(model: str, item: Any, resolved: Mapping[str, Any], target: str) -> dict[str, Any]:
    """The tool arguments of one item and one target; each resolved value goes in as its reference."""
    _, aim, fields = _TOOLS[item.kind]
    dumped = item.model_dump(mode="json")
    args: dict[str, Any] = {"model": model, **{name: dumped[name] for name in fields}}
    if aim:
        args[aim] = target
    if item.kind == "load_combination_set":
        args["items"] = [{"case": term["case"]} for term in dumped["items"]]
    for value in resolved["values"]:
        *parents, last = value["pointer"].removeprefix("/").split("/")
        node: Any = args
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        node[last] = _ref(value["ref"])
    return args


def _found(rows: Any, unexpected: Any) -> tuple[bool, bool, bool, bool]:
    """Which kinds of finding the read-back has: mismatch, missing, unexpected, not read (spec 0007 4.6, D-2)."""
    seen = {row["result"] for row in rows}
    return ("mismatch" in seen, "missing" in seen, bool(unexpected), "not_read" in seen)


_ETABS_EDITS = {
    "frame_section": ("etabs_assign_frame_sections", "name"),
    "area_section": ("etabs_assign_area_sections", "name"),
    "wall_section": ("etabs_define_area_sections", None),
    "frame_uniform_load": ("etabs_assign_frame_loads", "name"),
    "area_uniform_load": ("etabs_assign_area_loads", "name"),
    "load_pattern_add": ("etabs_define_load_patterns", None),
    "load_combination_set": ("etabs_define_load_combinations", None),
    "load_combination_delete": ("etabs_delete_definitions", None),
    "joint_restraints": ("etabs_assign_restraints", "name"),
}
"""Spec 0016 §4.11: the §4.6 `etabs_*` tool of each item kind and the argument naming one target
(`None`: one call naming the item's own object). Plain data keyed by item kind and tool, so block
code imports no adapter (spec 0001 §4.1.2)."""


def _etabs_item_args(model: str, item: Any, resolved: Mapping[str, Any], target: str | None) -> dict[str, Any]:
    """The etabs-shaped canonical arguments of one item: the §4.6 tool's fields from the item's own
    fields (plain data matching the T5 canonical models), with the check's resolved references at
    their pointers (`target` names the addressed object for the per-object tools)."""
    dumped = item.model_dump(mode="json")
    refs = {value["pointer"]: value["ref"] for value in resolved["values"]}
    kind = item.kind
    if kind in ("frame_section", "area_section"):
        return {"model": model, "name": target, "section": dumped["section"]}
    if kind == "wall_section":
        return {
            "model": model,
            "name": dumped["name"],
            "section_kind": "Wall",
            "material": dumped["material"],
            "thickness_mm": _ref(refs["/thickness_mm"]),
            "shell_type": dumped["shell_type"],
        }
    if kind == "frame_uniform_load":
        return {
            "model": model,
            "name": target,
            "load_pattern": dumped["pattern"],
            "kind": "distributed",
            "load_type": "force",
            "direction": dumped["direction"],
            "w1_kn_m": _ref(refs["/w_kN_m"]),
            "replace": True,
        }
    if kind == "area_uniform_load":
        return {
            "model": model,
            "name": target,
            "load_pattern": dumped["pattern"],
            "q_kpa": _ref(refs["/q_kPa"]),
            "direction": dumped["direction"],
            "replace": True,
        }
    if kind == "load_pattern_add":
        return {
            "model": model,
            "name": dumped["name"],
            "pattern_type": dumped["type"],
            "self_weight_ratio": _ref(refs["/self_weight_ratio"]),
        }
    if kind == "load_combination_set":
        return {
            "model": model,
            "name": dumped["name"],
            "combo_type": dumped["type"],
            "replace": True,
            "items": [
                {"case": dict(term["case"]), "scale_ratio": _ref(refs[f"/items/{number}/scale_ratio"])}
                for number, term in enumerate(dumped["items"])
            ],
        }
    if kind == "load_combination_delete":
        return {"model": model, "name": dumped["name"], "kind": "load_combination"}
    if kind == "joint_restraints":
        return {
            "model": model,
            "name": target,
            "values": [dumped[flag] for flag in ("ux", "uy", "uz", "rx", "ry", "rz")],
        }
    raise KeyError(kind)


def _item_calls(model: str, item: Any, row: Mapping[str, Any], adapter: str) -> list[tuple[str, dict[str, Any]]]:
    """The `(tool, args)` of one item on the run's `adapter`: one call per target where the tool
    addresses one object, else one call naming the item's own object; `KeyError` for an unknown one."""
    if adapter == _CSI_ADAPTER:
        tool, aim, _ = _TOOLS[item.kind]
        targets = row["targets"] if aim else [""]
        return [(tool, _item_args(model, item, row, target)) for target in targets]
    if adapter == _ETABS_MCP_ADAPTER:
        tool, key = _ETABS_EDITS[item.kind]
        if key is None:
            return [(tool, _etabs_item_args(model, item, row, None))]
        return [(tool, _etabs_item_args(model, item, row, target)) for target in row["targets"]]
    raise KeyError(adapter)


async def _decide(
    ctx: Any, status: VerdictStatus, found: tuple[bool, bool, bool, bool], reason: ReadbackReason, refs: tuple[Ref, ...]
) -> Route:
    """D-2 (spec 0007 4.6): the read-back status, its findings and the reason, through the cascade; the next step."""
    mismatch, missing, unexpected, not_read = found
    state = ReadbackState(
        status=status,
        has_mismatch=mismatch,
        has_missing=missing,
        has_unexpected=unexpected,
        has_not_read=not_read,
        reason=reason,
        refs=refs,
    )
    decision = await ctx.decide(
        "edit_cycle_readback_result", ReadbackAction, state, [edit_rules.readback_result_pass], READBACK_POLICY
    )
    return _ROUTES[decision.choice]


async def _approve(ctx: Any, inp: ApplyInput, resolved: list[Any], source: str | None) -> tuple[Any, list[str]]:
    """Step 6: the approval of the revision item and one item per change-set item; the accepted item ids."""
    items = [
        PreviewItem(
            id=row["item_id"],
            label=f"{row['kind']}: {', '.join(row['targets'])}",
            refs=tuple(_ref(value["ref"]) for value in row["values"]),
        )
        for row in resolved
    ]
    revision = PreviewItem(id=_REVISION, label="Save a revision of the model before the first change", refs=())
    shown = Preview(items=(revision, *items), diff_ref=inp.diff, models=(inp.model,))
    title = "Change set" if source is None else f"Change set ({source})"
    approval = await ctx.approve(title, shown, kind=ApprovalKind.CHANGE_SET)
    return approval, [row["item_id"] for row in resolved if approval.accepts(row["item_id"])]


async def _write(ctx: Any, inp: ApplyInput, change: ChangeSetOutput, resolved: list[Any], approval: Any) -> None:
    """Step 8: each accepted item on each of its targets, under the approval, in the order of the change set."""
    by_id = {row["item_id"]: row for row in resolved}
    for item in change.draft.items:
        if item.id in by_id and approval.accepts(item.id):
            for tool, args in _item_calls(inp.model, item, by_id[item.id], inp.adapter):
                await ctx.tool(tool, args, under=approval, item=item.id)


async def _save(ctx: Any, model: str, approval: Any, adapter: str) -> Any:
    """Step 7: save the model in place and as a new revision snapshot, the first write under the approval."""
    name = _tool_name(adapter, "save_model")
    args = {"model": model, "as_new_revision": True}
    if approval is None:
        return await ctx.tool(name, args)
    return await ctx.tool(name, args, under=approval, item=_REVISION)


async def _snapshot(ctx: Any, saved: Any, tool: str) -> dict[str, Any]:
    """Step 7's snapshot (`saved_file`, spec 0007 4.5.1). A result without it escalates (AC44): no snapshot is guessed
    or re-taken, since a second save risks `ApprovalVoid` and a second write."""
    file = saved.summary.get("saved_file")
    if not isinstance(file, dict):
        await ctx.escalate(f"the snapshot of step 7 is missing: {tool} returned no saved_file", ())
    return cast("dict[str, Any]", file)  # reached only with a dict: escalate stops the block


async def _after(ctx: Any, model: str, done: ApplyOutput, adapter: str) -> ApplyOutput:
    """Act on the D-2 choice: `continue` saves (step 10), `restore_previous` reopens this cycle's snapshot (spec
    0007 4.5.1), `stop_cycle` leaves the model as it is."""
    if done.route is Route.RESTORED:
        await ctx.tool(_tool_name(adapter, "open_revision"), {"model": model, "revision": done.snapshot})
    if done.route is Route.DONE:
        await ctx.tool(_tool_name(adapter, "save_model"), {"model": model})  # step 10
    return done


async def _record(ctx: Any, inp: ApplyInput) -> ApplyOutput:
    """An empty change set (after `hand_edit`): the engineer's changes are saved as a revision, nothing is written."""
    saved = await _save(ctx, inp.model, None, inp.adapter)
    file = await _snapshot(ctx, saved, _tool_name(inp.adapter, "save_model"))
    snapshot = str(file["name"])
    done = ApplyOutput(
        route=Route.DONE, state=None, effects=None, readback=None, snapshot=snapshot,
        snapshot_sha256=str(file["sha256"]),
    )  # fmt: skip
    return await _after(ctx, inp.model, done, inp.adapter)


@block(name="apply_change_set", version=8)
async def apply_change_set(ctx: Any, inp: ApplyInput) -> ApplyOutput:
    """Steps 6 to 10 of one cycle; an empty change set only records the engineer's changes as a revision."""
    change = inp.change_set
    if change is None:
        return await _record(ctx, inp)
    source = None
    if isinstance(change, Ref):
        check = await _check_set(ctx, change, inp.state, inp.diff)
        if await _data(ctx, check, "/status") != "PASS":
            return ApplyOutput(route=Route.STOPPED, state=None, effects=None, readback=None, snapshot=None)
        stored = await ctx.read(change)
        data = stored.data
        if stored.kind == "harness.generated_change_set/1":
            source = data["source"]
        if not data["items"]:
            return await _record(ctx, inp)
        draft = ChangeSetDraft.model_validate({"items": data["items"]})
        change = ChangeSetOutput(answered=change, draft=draft, check=check)
    resolved = await _data(ctx, change.check, "/resolved")
    # Re-read before step 6 (spec 0007 4.5.1, AC13 second clause): a hand edit while the change set was open
    # must start the next approval-void iteration, not appear as unexpected at step 9.
    read = await ctx.tool(_tool_name(inp.adapter, "read_model_state"), {"model": inp.model})
    fresh = _state(read, inp.adapter)
    reread = await ctx.calc(
        "harness.model_diff",
        {**_sides("before", inp.state), **_sides("after", fresh), "basis": ctx.basis.record_ref()},
    )
    if await _data(ctx, reread.ref, "/changes"):
        return ApplyOutput(route=Route.VOID, state=None, effects=None, readback=None, snapshot=None)
    approval, accepted = await _approve(ctx, inp, resolved, source)
    if not approval.accepts(_REVISION):
        return ApplyOutput(route=Route.REJECTED, state=None, effects=None, readback=None, snapshot=None)
    expected = await ctx.calc(
        "harness.expected_effects",
        {
            "check": change.check,
            "approval_items": accepted,
            "change_set": change.answered,
            "loads": inp.state.loads,
            "restraints": inp.state.restraints,
            "basis": ctx.basis.record_ref(),
        },
    )
    effects: Ref = expected.ref
    try:
        saved = await _save(ctx, inp.model, approval, inp.adapter)
    except ApprovalVoid:  # before the first write: back to step 3 (spec 0007 4.5.1)
        return ApplyOutput(route=Route.VOID, state=None, effects=effects, readback=None, snapshot=None)
    file = await _snapshot(ctx, saved, _tool_name(inp.adapter, "save_model"))
    snapshot = str(file["name"])
    done = ApplyOutput(
        route=Route.DONE, state=None, effects=effects, readback=None, snapshot=snapshot,
        snapshot_sha256=str(file["sha256"]),
    )  # fmt: skip
    try:
        await _write(ctx, inp, change, resolved, approval)
    except ApprovalVoid:  # after a write: the engineer decides (spec 0007 4.5.1)
        route = await _decide(
            ctx, VerdictStatus.NEEDS_ENGINEER, _NO_FINDINGS, ReadbackReason.MODEL_CHANGED_DURING_APPLY, (effects,)
        )
        return await _after(ctx, inp.model, done.model_copy(update={"route": route}), inp.adapter)
    try:
        reread = await ctx.tool(_tool_name(inp.adapter, "read_model_state"), {"model": inp.model})
        after = _state(reread, inp.adapter)
    except ModelIntegrityError:  # the check before the read is not clean: D-2, no escalation (spec 4.6, Q14, B-544)
        route = await _decide(
            ctx, VerdictStatus.NEEDS_ENGINEER, _NO_FINDINGS, ReadbackReason.CHECK_MODEL_FAILED, (effects,)
        )
        return await _after(ctx, inp.model, done.model_copy(update={"route": route}), inp.adapter)
    readback = await ctx.calc(
        "harness.readback_check",
        {"effects": effects, **_sides("before", inp.state), **_sides("after", after), "basis": ctx.basis.record_ref()},
    )
    found = _found(await _data(ctx, readback.ref, "/items"), await _data(ctx, readback.ref, "/unexpected"))
    status = VerdictStatus(await _data(ctx, readback.ref, "/status"))
    route = await _decide(ctx, status, found, ReadbackReason.READBACK, (readback.ref, effects))
    return await _after(
        ctx,
        inp.model,
        done.model_copy(update={"route": route, "state": after, "readback": readback.ref}),
        inp.adapter,
    )


@block(name="edit_cycle_once", version=8)
async def edit_cycle_once(ctx: Any, inp: CycleInput) -> CycleOutput:
    """Steps 3 to 10 of one cycle, again from step 3 after a voided approval or a restore (D-5, spec 0007 4.5.1)."""
    kept: ChangeSetOutput | None = None
    before = inp.previous  # R[k-1]; in cycle 1 the first read, so that a return to step 3 reports the edit (R[0])
    async for _ in ctx.attempts(ctx.basis.count("attempts.approval_void")):
        read = await ctx.block(read_state, ReadInput(model=inp.model, previous=before, adapter=inp.adapter))
        before = read.state if before is None else before
        # v1 exit for a locked model (spec 0007 4.5, AC15, amendment B-543): skip steps 5 to 14.
        if await _data(ctx, read.state.status, "/locked"):
            return CycleOutput(
                route=Route.STOPPED, state=read.state, diff=read.diff, change_set=None, effects=None, readback=None,
                snapshot_sha256=None, fingerprint=None,
            )  # fmt: skip
        if inp.ask:
            kept = await ctx.block(obtain_change_set, ChangeSetInput(state=read.state, diff=read.diff, kept=kept))
        applied = await ctx.block(
            apply_change_set,
            ApplyInput(model=inp.model, state=read.state, diff=read.diff, change_set=kept, adapter=inp.adapter),
        )
        if applied.route not in (Route.VOID, Route.RESTORED):
            break
    state = read.state if applied.state is None else applied.state
    return CycleOutput(
        route=applied.route, state=state, diff=read.diff, change_set=kept, effects=applied.effects,
        readback=applied.readback, snapshot_sha256=applied.snapshot_sha256, fingerprint=None,
    )  # fmt: skip


_WORST = (
    VerdictStatus.FAIL,
    VerdictStatus.ERROR,
    VerdictStatus.NEEDS_ENGINEER,
    VerdictStatus.PASS,
    VerdictStatus.NOT_APPLICABLE,
)
"""Member status order of spec 0003 4.9 S5, worst first; used for the turn's design status."""


def _kinds(choice: DesignRun) -> tuple[str, ...]:
    """The host design kinds of a `design.run` choice, steel before concrete (spec 0007 4.5 step 12 and 14)."""
    if choice is DesignRun.STEEL_AND_CONCRETE:
        return ("steel", "concrete")
    return (str(choice),)


def _worse(left: VerdictStatus, right: VerdictStatus) -> VerdictStatus:
    """The worse of two statuses in the S5 order of spec 0003 4.9."""
    return left if _WORST.index(left) <= _WORST.index(right) else right


@block(name="run_and_summarize", version=8)
async def run_and_summarize(ctx: Any, inp: SummarizeInput) -> SummarizeOutput:
    """Run steps 11 to 14 and optionally step 15 (spec 0007 4.5, 4.6 and spec 0013 Q18)."""
    await ctx.tool(_tool_name(inp.adapter, "run_analysis"), {"model": inp.model})  # step 11
    kinds = _kinds(ctx.basis.choice("design.run", DesignRun))
    for kind in kinds:  # step 12
        await ctx.tool(_tool_name(inp.adapter, "design_run"), {"model": inp.model, "kind": kind})
    if inp.adapter == _ETABS_MCP_ADAPTER:  # no name-lists kind is stored on etabs-mcp runs (spec 0016 §4.10)
        combos = [row["name"] for row in await _data(ctx, inp.state.loads, "/combinations")]
    else:
        combos = list(await _data(ctx, inp.state.names, "/combinations"))
    parts = await ctx.parallel(  # step 13
        ctx.tool(_tool_name(inp.adapter, "read_analysis_messages"), {"model": inp.model}),
        ctx.tool(_tool_name(inp.adapter, "results_story_drifts"), {"model": inp.model, "cases": [], "combos": combos}),
        *[ctx.tool(_tool_name(inp.adapter, "design_results"), {"model": inp.model, "kind": kind}) for kind in kinds],
        ctx.tool(_tool_name(inp.adapter, "read_model_state"), {"model": inp.model}),
    )
    messages, drifts, *design_rows, framed = parts
    frames = _state(framed, inp.adapter)
    materials_key = framed.summary.get("materials") if inp.adapter == _ETABS_MCP_ADAPTER else None
    materials = _ref(materials_key) if materials_key is not None else None
    analysis = await ctx.calc(
        "harness.analysis_summary",
        {"messages": messages.ref, "drifts": drifts.ref, "basis": ctx.basis.record_ref()},
    )
    exceeding = await _data(ctx, analysis.ref, "/exceeding")
    drift_status = VerdictStatus.PASS if not exceeding else VerdictStatus.NEEDS_ENGINEER
    decided = await ctx.decide(
        "edit_cycle_analysis_messages",
        AnalysisAction,
        AnalysisState(
            has_errors=bool(await _data(ctx, analysis.ref, "/has_errors")),
            has_unclassified=bool(await _data(ctx, analysis.ref, "/has_unclassified")),
            drift_status=drift_status,
            refs=(analysis.ref,),
        ),
        [edit_rules.analysis_messages_clean],
        ANALYSIS_POLICY,
    )
    designs: list[tuple[str, Ref]] = []
    produced: list[Ref] = []  # the host design verdict results of this cycle, for the sign-off (step 17, B-670)
    if decided.choice is AnalysisAction.CONTINUE:  # step 14 design summaries after a continuing D-3
        prior = dict(inp.previous_designs)
        for kind, rows in zip(kinds, design_rows, strict=True):
            verdicts = await ctx.calc(
                "harness.host_design_verdicts",
                {"results": rows.ref, "kind": kind, "basis": ctx.basis.record_ref()},
            )
            produced.append(verdicts.ref)
            args: dict[str, Any] = {
                "verdicts": verdicts.ref,
                "frames": frames.frames,
                "basis": ctx.basis.record_ref(),
            }
            if kind in prior:
                args["previous"] = prior[kind]
            summary = await ctx.calc("harness.design_summary", args)
            designs.append((kind, summary.ref))
    if not inp.engineer_turn:
        return SummarizeOutput(
            analysis=analysis.ref, designs=tuple(designs), turn=None, verdicts=tuple(produced),
            sections=frames.sections, materials=materials,
        )  # fmt: skip
    readback_status = VerdictStatus.PASS
    if inp.readback is not None:
        readback_status = VerdictStatus(await _data(ctx, inp.readback, "/status"))
    analysis_status = VerdictStatus(await _data(ctx, analysis.ref, "/status"))
    design_status = VerdictStatus.NOT_APPLICABLE
    for _, ref in designs:
        design_status = _worse(design_status, VerdictStatus(await _data(ctx, ref, "/status")))
    refs = (analysis.ref, inp.diff, *(ref for _, ref in designs))
    if inp.readback is not None:
        refs = (inp.readback, *refs)
    turn = await ctx.decide(  # step 15
        "edit_cycle_engineer_turn",
        TurnAction,
        TurnState(
            readback_status=readback_status,
            analysis_status=analysis_status,
            design_status=design_status,
            counts=(
                f"readback {readback_status}",
                f"analysis {analysis_status}",
                f"design {design_status}",
            ),
            refs=refs,
        ),
        (),
        TURN_POLICY,
    )
    return SummarizeOutput(
        analysis=analysis.ref, designs=tuple(designs), turn=turn.choice, verdicts=tuple(produced),
        sections=frames.sections, materials=materials,
    )  # fmt: skip
