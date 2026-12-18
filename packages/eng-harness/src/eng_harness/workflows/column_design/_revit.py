"""The `column_revit_update` workflow (spec 0013 section 4.6, steps R1 to R9; plan 0013 T13).

Purpose: after an accepted `column_design` run, take the ETABS model again through etabs-mcp, refuse when its
fingerprint is no longer the design record's, map the design's columns to Revit elements, plan the type changes by
reference (`harness.revit_column_update`), preview every write, duplicate new types, change element types and set the
new types' role values from the ETABS section references, then read Revit back (`harness.revit_column_readback`) and
ask for a sign-off. No promotion: the Revit document stays unsaved (RV R-G1, R-G2). The run is allowed only in
`approve_each_write` (spec 0013 section 4.9). Units: none here; the calcs and tool ports hold them. Errors: the step
errors of the ctx calls reach the engine unchanged; a declined Revit dialog fails that one write (`ToolFailed`) and is
never retried; a read-back `FAIL` goes to the engineer (`column_revit_readback_result`) and no restore is attempted.
"""

from typing import Any, cast

from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus
from pydantic import BaseModel, ConfigDict

from eng_harness.block import FieldSpec, workflow
from eng_harness.ctx import ApprovalKind, Preview, PreviewItem
from eng_harness.errors import ModelIntegrityError, ToolFailed
from eng_harness.rules.column_design import map_result_clean, readback_pass
from eng_harness.workflows._sign_off import sign_off_preview
from eng_harness.workflows.column_design._points import (
    COLUMN_POLICY,
    MapAction,
    MapState,
    RevitReadbackAction,
    RevitReadbackState,
)
from eng_harness.workflows.isolated_footing import ETABS_BUILD

__all__ = [
    "BASIS_FIELDS",
    "ETABS_BUILD",
    "REVIT_BUILD",
    "ColumnRevitInput",
    "ColumnRevitOutput",
    "column_revit_update",
]

REVIT_BUILD = "61da80f61a6562c8e3553168056bc107e3f93013"
"""The Sasaah Revit server build pinned in `adapters/revit/_allowlist.toml` (`sasaah_commit`)."""

_ROLES = ("section_b", "section_h", "section_D")
"""The section roles a column type carries (spec 0013 section 4.4.5 U1, U2)."""


def _quantity(path: str, label: str, unit: str) -> FieldSpec:
    return FieldSpec(path=path, kind="quantity", label=label, unit=unit)


def _count(path: str, label: str) -> FieldSpec:
    return FieldSpec(path=path, kind="count", label=label)


BASIS_FIELDS: tuple[FieldSpec, ...] = (
    _quantity("compare.length_mm", "Comparison tolerance of lengths", "mm"),
    _quantity("mapping.offset_x_mm", "ETABS to Revit mapping offset in x", "mm"),
    _quantity("mapping.offset_y_mm", "ETABS to Revit mapping offset in y", "mm"),
    _quantity("mapping.offset_z_mm", "ETABS to Revit mapping offset in z", "mm"),
    _quantity("checks.readback_relative_tolerance_ratio", "Relative tolerance of the host read-back check", "1"),
    _count("attempts.approval_void", "Returns to the model read after a voided approval"),
)
"""Table B of spec 0013 section 4.7; no value, bound or default (spec 0004 Q8)."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ColumnRevitInput(_Model):
    """The ETABS and Revit model files and the accepted design record of an earlier `column_design` run."""

    etabs_model: Ref
    revit_model: Ref
    design_record: Ref


class ColumnRevitOutput(_Model):
    """The update plan, its read-back, how many elements were written, and the sign-off outcome."""

    plan: Ref | None
    readback: Ref | None
    written: int
    revit_unsaved: bool
    signed: bool


def _ref(text: str) -> Ref:
    """A stored-result reference from its full reference string."""
    return Ref.model_validate({"$ref": text})


def _result_id(ref: Ref) -> str:
    """The result id of a reference (the part before any pointer)."""
    return ref.ref.partition("#")[0]


async def _data(ctx: Any, ref: Ref, pointer: str = "") -> Any:
    """The decoded value of a stored result at `pointer`."""
    return (await ctx.read(ref, pointer)).data


def _row_ref(base: str, field: str, index: int) -> Ref:
    """A reference to one row field of a stored list result."""
    return _ref(f"{base}#/{field}/{index}")


def _index_of(rows: Any, key: str, wanted: Any) -> int | None:
    """The index of the row whose `key` field equals `wanted` (ids compare as text), else `None`."""
    for index, row in enumerate(rows or []):
        if str(row.get(key)) == str(wanted):
            return index
    return None


def _role_statuses(structure: Any) -> dict[str, dict[str, str]]:
    """Family role statuses from the Revit read: a role a family type carries reads as `reference`, else `unmapped`.

    The validated RV section 4.8 statuses are server configuration (Q15); the read carries only the roles the reader
    mapped, so a `candidate` role that was read is treated as `reference` here.
    """
    statuses: dict[str, dict[str, str]] = {}
    for type_row in structure.get("types") or []:
        entry = statuses.setdefault(str(type_row.get("family")), {})
        for role in _ROLES:
            if role in (type_row.get("parameters") or {}) or entry.get(role) == "reference":
                entry[role] = "reference"
            else:
                entry[role] = "unmapped"
    return statuses


def _target_ref(targets: Any, ref: Ref) -> Ref:
    """The type reference of a duplication result: its first target's `type_id`."""
    base = _result_id(ref)
    for index, _target in enumerate(targets or []):
        return _ref(f"{base}#/targets/{index}/type_id")
    return _ref(base)


@workflow(
    name="column_revit_update",
    version=6,
    description="Update the Revit column types to the accepted column design: map, plan, preview, write, read back.",
    min_server_builds={"etabs_mcp": ETABS_BUILD, "revit": REVIT_BUILD},
    basis_fields=BASIS_FIELDS,
    copy_on_open=True,
    allowed_modes=("approve_each_write",),
)
async def column_revit_update(ctx: Any, inp: ColumnRevitInput) -> ColumnRevitOutput:
    """Steps R1 to R9 of spec 0013 section 4.6."""
    etabs_key = str(await _data(ctx, inp.etabs_model, "/name"))
    revit_key = str(await _data(ctx, inp.revit_model, "/name"))
    recorded = str(await _data(ctx, inp.design_record, "/fingerprint"))
    state = await ctx.tool("etabs_read_model_state", {"model": etabs_key})
    parts = {key: _ref(str(value)) for key, value in state.summary.items()}
    # The same seven parts the column design record was fingerprinted over (no grids), so an unchanged model matches
    fingerprint = await ctx.calc(
        "harness.model_fingerprint",
        {
            "stories": parts["stories"],
            "frames": parts["frames"],
            "areas": parts["areas"],
            "sections": parts["sections"],
            "materials": parts["materials"],
            "loads": parts["loads"],
            "restraints": parts["restraints"],
        },
    )
    current = str(await _data(ctx, fingerprint.ref, "/fingerprint"))
    if current != recorded:
        raise ModelIntegrityError(
            f"etabs_revision: the ETABS model changed after the design (recorded {recorded}, current {current})",
            evidence=(recorded, current),
        )
    await ctx.tool("revit_open_model", {"model": revit_key, "path": revit_key})
    before_read = await ctx.tool("revit_read_model_state", {"model": revit_key})
    before_parts = {key: _ref(str(value)) for key, value in before_read.summary.items()}
    before_structure_ref = before_parts["structure"]
    revit_frames_ref = before_parts["frames"]
    structure = await _data(ctx, before_structure_ref)
    elements = structure.get("elements") or []
    types = structure.get("types") or []
    mapped = await ctx.calc(
        "harness.frame_element_map",
        {
            "frames": parts["frames"],
            "elements": revit_frames_ref,
            "structure": before_structure_ref,
            "basis": ctx.basis.record_ref(),
        },
    )
    found = await _data(ctx, mapped.ref)
    map_state = MapState(
        has_ambiguous=bool(found.get("ambiguous")),
        has_unmatched_frames=bool(found.get("unmatched_frames")),
        has_conflicts=bool(found.get("conflicts")),
        complete=bool(found.get("complete")),
    )
    decision = await ctx.decide("column_revit_map_result", MapAction, map_state, [map_result_clean], COLUMN_POLICY)
    if decision.choice is MapAction.STOP:
        return ColumnRevitOutput(plan=None, readback=None, written=len(()), revit_unsaved=False, signed=False)
    plan = await ctx.calc(
        "harness.revit_column_update",
        {
            "map": mapped.ref,
            "frames": parts["frames"],
            "sections": parts["sections"],
            "revit": before_structure_ref,
            "role_statuses": _role_statuses(structure),
            "revit_placements": revit_frames_ref,
            "changed": _ref(f"{_result_id(inp.design_record)}#/changed"),
            "basis": ctx.basis.record_ref(),
        },
    )
    planned = await _data(ctx, plan.ref)
    items: list[PreviewItem] = []
    for index, new_type in enumerate(planned.get("new_types") or []):
        items.append(
            PreviewItem(
                id=f"dup_{index}",
                label=f"New Revit type {new_type['name']} in {new_type['family']} ({', '.join(new_type['origins'])})",
                refs=(plan.ref,),
            )
        )
    for assignment in planned.get("assignments") or []:
        items.append(
            PreviewItem(
                id=f"assign_{assignment['unique_id']}",
                label=f"Assign {assignment['unique_id']} origin {assignment['origin']}",
                refs=(plan.ref,),
            )
        )
    for new_type in planned.get("new_types") or []:
        for role, role_ref in (new_type.get("roles") or {}).items():
            items.append(
                PreviewItem(
                    id=f"set_{new_type['name']}_{role}",
                    label=f"Set {role} of {new_type['name']}",
                    refs=(plan.ref, _ref(str(role_ref))),
                )
            )
    for row in planned.get("orientation") or []:
        refs: list[Ref] = []
        for rotation in row.get("rotations") or []:
            refs.append(_ref(str(rotation)))
        items.append(
            PreviewItem(
                id=f"orient_{row['frame_id']}",
                label=f"ORIENTATION_UNVERIFIED for {row['frame_id']}",
                refs=tuple(refs),
            )
        )
    shown = Preview(items=tuple(items), diff_ref=plan.ref, models=(etabs_key, revit_key))
    approval = await ctx.approve(
        "Revit column update",
        shown,
        kind=ApprovalKind.CHANGE_SET,
    )
    structure_id = _result_id(before_structure_ref)
    revit_dirty = False

    async def _refresh_structure() -> None:
        nonlocal structure_id, structure, elements, types, revit_dirty, approval
        refreshed = await ctx.tool("revit_read_model_state", {"model": revit_key})
        refreshed_parts = {key: _ref(str(value)) for key, value in refreshed.summary.items()}
        refreshed_structure_ref = refreshed_parts["structure"]
        structure_id = _result_id(refreshed_structure_ref)
        structure = await _data(ctx, refreshed_structure_ref)
        elements = structure.get("elements") or []
        types = structure.get("types") or []
        revit_dirty = False
        # The read's model check expired the change-set approval (spec 4.9): approve the same preview again.
        approval = await ctx.approve("Revit column update", shown, kind=ApprovalKind.CHANGE_SET)

    def element_ref(unique_id: str) -> Ref | None:
        index = _index_of(elements, "unique_id", unique_id)
        return None if index is None else _row_ref(structure_id, "elements", index)

    def type_ref(type_id: Any) -> Ref | None:
        index = _index_of(types, "type_id", type_id)
        return None if index is None else _ref(f"{structure_id}#/types/{index}/type_id")

    duplicated: dict[str, Ref] = {}
    for index, new_type in enumerate(planned.get("new_types") or []):
        if not approval.accepts(f"dup_{index}"):
            continue
        if revit_dirty:
            await _refresh_structure()
            if not approval.accepts(f"dup_{index}"):
                continue
        from_index = _index_of(elements, "unique_id", new_type["from_unique_id"])
        if from_index is None:
            continue
        source = type_ref(elements[from_index].get("type_id"))
        if source is None:
            continue
        try:
            result = await ctx.tool(
                "revit_duplicate_family_type",
                {"model": revit_key, "source_type_id": source, "new_type_name": str(new_type["name"])},
                under=approval,
                item=f"dup_{index}",
            )
        except ToolFailed:
            continue
        duplicated[str(new_type["name"])] = result.ref
        revit_dirty = True
    groups: dict[str, list[Any]] = {}
    for assignment in planned.get("assignments") or []:
        key = str(assignment.get("new_type_name") or assignment.get("type_id"))
        groups.setdefault(key, []).append(assignment)
    assigned: dict[str, list[int]] = {}
    done: list[Any] = []
    failed: list[Any] = []
    for assignment in cast("list[Any]", planned.get("assignments") or []):
        target_name = assignment.get("new_type_name")
        if target_name is not None and str(target_name) not in duplicated:
            continue
        if not approval.accepts(f"assign_{assignment['unique_id']}"):
            continue
        key = str(assignment.get("new_type_name") or assignment.get("type_id"))
        accepted = [row for row in groups[key] if approval.accepts(f"assign_{row['unique_id']}")]
        first = next(iter(accepted), None)
        if first is None or assignment is not first:
            continue
        if revit_dirty:
            await _refresh_structure()
            accepted = [row for row in groups[key] if approval.accepts(f"assign_{row['unique_id']}")]
            if assignment not in accepted:
                continue
        refs = [ref for row in accepted if (ref := element_ref(str(row["unique_id"]))) is not None]
        if not refs:
            continue
        named = _index_of(types, "name", str(target_name)) if target_name is not None else None
        listed = type_ref(types[named].get("type_id")) if named is not None else None
        if listed is not None:  # the new type as the latest read lists it: a ref of the model's current revision
            target = listed
        elif target_name is not None:
            targets = await _data(ctx, duplicated[str(target_name)], "/targets")
            target = _target_ref(targets, duplicated[str(target_name)])
        else:
            found_ref = type_ref(assignment.get("type_id"))
            if found_ref is None:
                continue
            target = found_ref
        try:
            await ctx.tool(
                "revit_change_element_type",
                {"model": revit_key, "element_ids": refs, "type_id": target},
                under=approval,
                item=f"assign_{assignment['unique_id']}",
            )
        except ToolFailed:
            failed.extend(accepted)  # not written: the outcome says so, never counted as written
            continue
        for row in accepted:
            done.append(row)
            if target_name is not None:
                assigned.setdefault(str(target_name), []).append(int(row["element_id"]))
        revit_dirty = True
    for new_type in planned.get("new_types") or []:
        name = str(new_type["name"])
        if name not in duplicated or name not in assigned:
            continue
        targets = await _data(ctx, duplicated[name], "/targets")
        target = _target_ref(targets, duplicated[name])
        for role, role_ref in (new_type.get("roles") or {}).items():
            item = f"set_{name}_{role}"
            if not approval.accepts(item):
                continue
            try:
                await ctx.tool(
                    "revit_set_type_parameter_values",
                    {
                        "model": revit_key,
                        "type_ids": [target],
                        "parameter_name": str(role),
                        "value_mm": _ref(str(role_ref)),
                        "expected_instances": assigned[name],
                    },
                    under=approval,
                    item=item,
                )
            except ToolFailed:
                continue
    after_read = await ctx.tool("revit_read_model_state", {"model": revit_key})
    after_parts = {key: _ref(str(value)) for key, value in after_read.summary.items()}
    readback = await ctx.calc(
        "harness.revit_column_readback",
        {
            "plan": plan.ref,
            "before": before_structure_ref,
            "after": after_parts["structure"],
            "sections": parts["sections"],
            "basis": ctx.basis.record_ref(),
        },
    )
    checked = await _data(ctx, readback.ref)
    issues = tuple(str(row.get("code")) for row in checked.get("issues") or [])
    await ctx.decide(
        "column_revit_readback_result",
        RevitReadbackAction,
        RevitReadbackState(status=VerdictStatus(str(checked.get("status"))), issues=issues),
        [readback_pass],
        COLUMN_POLICY,
    )
    refused = f"; {len(failed)} not written (the program refused them)" if failed else ""
    shown = await sign_off_preview(
        ctx,
        outputs=(("Revit column update plan", plan.ref), ("Revit column read-back", readback.ref)),
        outcome=f"Read-back {checked.get('status')}; {len(done)} changes written{refused}; "
        "the Revit model is not saved",
        outcome_refs=(readback.ref,),
        models=(etabs_key, revit_key),
    )
    sign = await ctx.approve("Sign off the Revit column update", shown, kind=ApprovalKind.SIGN_OFF)
    return ColumnRevitOutput(
        plan=plan.ref, readback=readback.ref, written=len(done), revit_unsaved=True, signed=sign.approved
    )
