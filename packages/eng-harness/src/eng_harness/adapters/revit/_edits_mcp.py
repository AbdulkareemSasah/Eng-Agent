"""Revit-MCP edit kinds, value encoding and write preconditions (plan 0019 T8; spec 0019 §4.8).

The four implemented kinds map to `revit_create_family_type`,
`revit_set_family_type_parameters`, `revit_set_element_type` and
`revit_set_element_parameters` with typed element, type and parameter references, a fresh
journaled `op_id` per call, `confirm: true` only on destructive tools, and batches of at most
500 items (`LIMIT_EXCEEDED` above that). Before every write the active document is checked
against the bound `model_id` (AC11, `_state_mcp.check_active_document`) and the ledger entry is
appended before the send. Write preconditions: the shared-type exact-set rule (AC14, nothing is
sent on `CONFLICT`), the duplicate type-name refusal (AC15, `CONFLICT` before the call, no
overrides), and parameter resolution from the prior read (AC16, `_parameters_mcp`). Numbers are
sent in the metric unit of their suffix through `_units_mcp.encode_write_value`; an unmapped
suffix raises `NotImplementedGap` and nothing is sent (AC17). Edit kinds with no allowlisted
tool (materials, rebar, loads, analytical model, delete, move, create elements) raise
`NotImplementedGap`.

Caller arguments keep the 0011 §4.8 shape: `element_ids` carries references (ints, typed ref
objects, prior-read rows or `$ref` objects into the prior read), `type_id`/`type_ids`/
`source_type_id` carry type references (a stale write-result `type_id` is accepted when the
caller also carries its `unique_id` or family and name, per 0011 Q12), and lengths arrive as
`value_mm`. The built write reply carries its `changes` block beside the envelope (observed on
the pinned server's fake mode); the created type id of AC15 is read from there.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, NoReturn

from eng_contract.canonical import payload_sha256
from eng_contract.errors import ContractError, ContractWarning, ErrorCode
from eng_contract.ids import FixedClock, IdSource, SeededIdSource, SystemClock

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._parameters_mcp import resolve_parameter_ref, typed_parameter_ref
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.adapters.revit._state_mcp import check_active_document
from eng_harness.adapters.revit._units_mcp import encode_write_value
from eng_harness.errors import NotImplementedGap
from eng_harness.kinds.revit import RevitWriteResult, WriteTarget
from eng_harness.servers import CallEffect

__all__ = [
    "BATCH_LIMIT",
    "DESTRUCTIVE_TOOLS",
    "EDIT_KINDS",
    "EDIT_TOOLS",
    "GAP_KINDS",
    "EditResult",
    "build_edit_args",
    "send_edit",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
EditKind = Literal[
    "create_family_type",
    "set_family_type_parameters",
    "set_element_type",
    "set_element_parameters",
]

BATCH_LIMIT = 500  # the server write batch ceiling (PLAN §6.1: at most 500 entries)

EDIT_TOOLS: dict[str, str] = {
    "create_family_type": "revit_create_family_type",
    "set_family_type_parameters": "revit_set_family_type_parameters",
    "set_element_type": "revit_set_element_type",
    "set_element_parameters": "revit_set_element_parameters",
}
EDIT_KINDS: tuple[str, ...] = tuple(EDIT_TOOLS)
# The one destructive allowlisted tool takes server-side `confirm: true` (spec 0019 §4.4);
# none of the four edit kinds above is destructive, so they never carry it.
DESTRUCTIVE_TOOLS: frozenset[str] = frozenset({"revit_apply_document_checkpoint"})
GAP_KINDS: frozenset[str] = frozenset(
    {
        "analytical",
        "create_element",
        "create_elements",
        "delete",
        "delete_elements",
        "loads",
        "materials",
        "move",
        "move_elements",
        "rebar",
        "set_analytical_model",
        "set_loads",
        "set_material",
        "set_materials",
        "set_rebar",
    }
)
_GAP_TOKENS = ("material", "rebar", "analytical", "load")
_UNIT_SUFFIX: dict[str, str] = {
    "mm": "_mm",
    "m2": "_m2",
    "m3": "_m3",
    "deg": "_deg",
    "kN": "_kN",
    "kN.m": "_kNm",
    "kN/m": "_kN_m",
    "kPa": "_kPa",
}
_SUFFIX_UNIT: dict[str, str] = {suffix: unit for unit, suffix in _UNIT_SUFFIX.items()}


@dataclass(frozen=True)
class EditResult:
    """One sent write: its tool and `op_id`, targets, the server `changes`, and envelope warnings."""

    tool: str
    op_id: str
    targets: tuple[WriteTarget, ...]
    changes: Mapping[str, Any] | None
    warnings: tuple[ContractWarning, ...]
    created_type_id: int | None = None
    created_type_unique_id: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    def as_write_result(self) -> RevitWriteResult:
        """The `harness.revit_write_result/1` payload of this write (spec 0019 §4.5)."""
        summary = self.data.get("model_revision")
        return RevitWriteResult(
            tool=self.tool,
            op_id=self.op_id,
            targets=list(self.targets),
            reply_summary=f"{self.tool} op_id={self.op_id} model_revision={summary}",
        )


def _invalid(message: str, *, field: str) -> ContractError:
    return ContractError(ErrorCode.INVALID_ARGUMENT, message, field=field, retryable=False)


def _rows(prior: Mapping[str, Any] | None, key: str) -> list[dict[str, Any]]:
    """The prior-read rows of `key` (a list, or a mapping's values), as plain dicts."""
    if prior is None:
        return []
    raw = prior.get(key)
    if isinstance(raw, Mapping):
        return [dict(row) for row in raw.values() if isinstance(row, Mapping)]
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        return [dict(row) for row in raw if isinstance(row, Mapping)]
    return []


def _ref_index(ref: str, prefix: str) -> int | None:
    """The `<index>` of a `#/<prefix>/<index>...` `$ref`, or `None` for any other shape."""
    parts = ref.lstrip("#/").split("/")
    if len(parts) >= 2 and parts[0] == prefix and parts[1].isdigit():
        return int(parts[1])
    return None


def _element_ref(value: Any, prior: Mapping[str, Any] | None) -> dict[str, Any]:
    """One wire element reference: `{"unique_id": ...}` or `{"element_id": ...}` (server §9.3)."""
    elements = _rows(prior, "elements")
    pairs = _rows(prior, "pairs")
    if isinstance(value, Mapping) and isinstance(value.get("$ref"), str):
        ref = value["$ref"]
        index = _ref_index(ref, "elements")
        row = elements[index] if index is not None and index < len(elements) else None
        if row is None:
            index = _ref_index(ref, "pairs")
            row = pairs[index] if index is not None and index < len(pairs) else None
        if row is None:
            raise _invalid(f"element reference {ref!r} does not select a prior-read element", field="element_ids")
        value = row
    if isinstance(value, bool):
        raise _invalid("an element reference must not be a boolean", field="element_ids")
    if isinstance(value, int):
        row = next((item for item in elements if item.get("element_id") == value), None)
        if row is not None and isinstance(row.get("unique_id"), str):
            return {"unique_id": row["unique_id"]}
        return {"element_id": value}
    if isinstance(value, str) and value:
        return {"unique_id": value}
    if isinstance(value, Mapping):
        if isinstance(value.get("unique_id"), str) and value["unique_id"]:
            return {"unique_id": value["unique_id"]}
        element_id = value.get("element_id")
        if isinstance(element_id, int) and not isinstance(element_id, bool):
            return {"element_id": element_id}
    raise _invalid(f"element reference {value!r} is not an id or a typed ref", field="element_ids")


def _type_row_by_id(types: Sequence[Mapping[str, Any]], type_id: int) -> Mapping[str, Any] | None:
    return next(
        (row for row in types if row.get("type_id") == type_id or row.get("element_id") == type_id),
        None,
    )


def _type_ref(
    value: Any,
    prior: Mapping[str, Any] | None,
    *,
    unique_id: str | None = None,
    family: str | None = None,
    type_name: str | None = None,
) -> tuple[dict[str, Any], Mapping[str, Any] | None]:
    """One wire family-type reference plus its prior row (server §9.3: `unique_id`, or family+type).

    A `type_id` int resolves through the prior read; a stale write-result `type_id` that the
    prior read does not hold is accepted only with its `unique_id` or family and name carried
    alongside (0011 Q12), because the wire ref cannot name a type by element id alone.
    """
    types = _rows(prior, "types")
    if isinstance(value, Mapping) and isinstance(value.get("$ref"), str):
        ref = value["$ref"]
        index = _ref_index(ref, "types")
        row = types[index] if index is not None and index < len(types) else None
        if row is None:
            targets = _rows(prior, "targets")
            index = _ref_index(ref, "targets")
            row = targets[index] if index is not None and index < len(targets) else None
        if row is None:
            raise _invalid(f"type reference {ref!r} does not select a prior-read type", field="type_id")
        value = row.get("type_id", row)
    if isinstance(value, bool):
        raise _invalid("a type reference must not be a boolean", field="type_id")
    if isinstance(value, int):
        found = _type_row_by_id(types, value)
        if found is not None:
            return _wire_type_ref(found), found
        if unique_id:
            return {"unique_id": unique_id}, None
        if family and type_name:
            return {"family": family, "type": type_name}, None
        raise _invalid(
            f"type_id {value} is not in the prior read and carries no unique_id or family and name",
            field="type_id",
        )
    if isinstance(value, str) and value:
        return {"unique_id": value}, None
    if isinstance(value, Mapping):
        if set(value) == {"unique_id"} and isinstance(value.get("unique_id"), str) and value["unique_id"]:
            row = next((item for item in types if item.get("unique_id") == value["unique_id"]), None)
            return {"unique_id": value["unique_id"]}, row
        if set(value) == {"family", "type"}:
            fam, typ = value.get("family"), value.get("type")
            fam = fam.get("name") if isinstance(fam, Mapping) else fam
            typ = typ.get("name") if isinstance(typ, Mapping) else typ
            if isinstance(fam, str) and fam and isinstance(typ, str) and typ:
                row = next(
                    (item for item in types if item.get("family") == fam and item.get("name") == typ),
                    None,
                )
                return {"family": fam, "type": typ}, row
        # A whole prior-read row passed through as the reference.
        if isinstance(value.get("unique_id"), str) and value["unique_id"]:
            return _wire_type_ref(value), value
    raise _invalid(f"type reference {value!r} is not a type id or a typed ref", field="type_id")


def _wire_type_ref(row: Mapping[str, Any]) -> dict[str, Any]:
    """The wire ref of one prior type row: its `unique_id`, else its family and name."""
    if isinstance(row.get("unique_id"), str) and row["unique_id"]:
        return {"unique_id": row["unique_id"]}
    family, name = row.get("family"), row.get("name")
    if isinstance(family, str) and family and isinstance(name, str) and name:
        return {"family": family, "type": name}
    raise _invalid("a type row with neither unique_id nor family and name cannot be sent", field="type_id")


def _type_target(row: Mapping[str, Any] | None, ref: Mapping[str, Any]) -> WriteTarget:
    """The write-result target of one type reference (its integer `type_id` when the row knows it)."""
    type_id = row.get("type_id") if row is not None else None
    if not isinstance(type_id, int) or isinstance(type_id, bool):
        type_id = row.get("element_id") if row is not None else None
    unique_id = row.get("unique_id") if row is not None else ref.get("unique_id")
    return WriteTarget(
        unique_id=unique_id if isinstance(unique_id, str) and unique_id else None,
        type_id=type_id if isinstance(type_id, int) and not isinstance(type_id, bool) else None,
    )


def _parameters_of(row: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if row is None:
        return []
    raw = row.get("parameters")
    return [item for item in raw if isinstance(item, Mapping)] if isinstance(raw, list) else []


def _spec_ref(spec: Mapping[str, Any]) -> dict[str, str]:
    """The typed parameter reference of one caller parameter spec."""
    raw = spec.get("parameter")
    if isinstance(raw, Mapping):
        return typed_parameter_ref(raw)
    name = spec.get("parameter_name") or spec.get("name")
    if isinstance(name, str) and name:
        return typed_parameter_ref({"name": name})
    raise _invalid("a parameter write needs a typed parameter ref or a parameter_name", field="parameter")


def _spec_value(spec: Mapping[str, Any], matched: Sequence[Mapping[str, Any]]) -> tuple[Any, str | None]:
    """The wire `(value, unit)` of one parameter spec, numbers encoded through `_units_mcp` (AC17).

    `value_mm` is a length in millimetres. A numeric `value` takes its unit from the spec or the
    matched prior record; with a unit it is encoded in that suffix's metric unit, so a suffix
    with no table entry raises `NotImplementedGap` before anything is sent. Strings and booleans
    pass through unchanged.
    """
    if spec.get("value_mm") is not None:
        raw_mm = spec["value_mm"]
        if isinstance(raw_mm, bool) or not isinstance(raw_mm, int | float):
            raise _invalid("value_mm must be a number", field="value_mm")
        unit = _matched_unit(spec, matched) or "mm"
        suffix = _UNIT_SUFFIX.get(unit, f"_{unit}")
        encoded = encode_write_value(f"value{suffix}", float(raw_mm), "mm")
        return encoded[f"value{suffix}"], _SUFFIX_UNIT.get(suffix, unit)
    if "value" not in spec:
        raise _invalid("a parameter write needs value or value_mm", field="value")
    value = spec["value"]
    if isinstance(value, bool) or not isinstance(value, int | float):
        if isinstance(value, str | bool):
            return value, spec.get("unit") if isinstance(spec.get("unit"), str) else None
        raise _invalid("a parameter value must be a string, number or boolean", field="value")
    matched_unit = _matched_unit(spec, matched)
    if matched_unit is None:
        return value, None
    suffix = _UNIT_SUFFIX.get(matched_unit, f"_{matched_unit}")
    encoded = encode_write_value(f"value{suffix}", float(value), matched_unit)
    return encoded[f"value{suffix}"], _SUFFIX_UNIT.get(suffix, matched_unit)


def _matched_unit(spec: Mapping[str, Any], matched: Sequence[Mapping[str, Any]]) -> str | None:
    """The unit a numeric write is sent in: the spec's, else the matched prior record's."""
    unit = spec.get("unit") or spec.get("source_unit")
    if isinstance(unit, str) and unit and unit != "none":
        return unit
    for record in matched:
        reported = record.get("unit")
        if isinstance(reported, str) and reported and reported != "none":
            return reported
    return None


def _parameter_entries(
    specs: Sequence[Mapping[str, Any]],
    targets: Sequence[Sequence[Mapping[str, Any]]],
    warnings: list[ContractWarning],
) -> list[dict[str, Any]]:
    """Wire `{parameter, value, unit?}` entries, each ref resolved against the prior read (AC16)."""
    if not specs:
        raise _invalid("a parameter write needs at least one parameter", field="parameters")
    entries: list[dict[str, Any]] = []
    for spec in specs:
        if not isinstance(spec, Mapping):
            raise _invalid("each parameter write must be an object", field="parameters")
        resolved = resolve_parameter_ref(_spec_ref(spec), targets)
        if resolved.warning is not None:
            warnings.append(resolved.warning)
        value, unit = _spec_value(spec, resolved.matched)
        entry: dict[str, Any] = {"parameter": resolved.ref, "value": value}
        if unit is not None:
            entry["unit"] = unit
        entries.append(entry)
    return entries


def _single_spec(kwargs: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The parameter specs of a call: its `parameters` list, else the top-level single-spec kwargs."""
    raw = kwargs.get("parameters")
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        return [dict(item) for item in raw if isinstance(item, Mapping)]
    spec: dict[str, Any] = {}
    for key in ("parameter", "parameter_name", "name", "value", "value_mm", "unit", "source_unit"):
        if kwargs.get(key) is not None:
            spec[key] = kwargs[key]
    return [spec] if spec else []


def _check_batch(items: Sequence[Any]) -> None:
    if len(items) > BATCH_LIMIT:
        raise ContractError(
            ErrorCode.LIMIT_EXCEEDED,
            f"a write batch holds at most {BATCH_LIMIT} items, not {len(items)}",
            received=len(items),
        )


def _check_shared_type(
    type_row: Mapping[str, Any] | None,
    ref: Mapping[str, Any],
    expected: Sequence[Any],
    elements: Sequence[Mapping[str, Any]],
) -> None:
    """Refuse unless `expected_instances` equals the type's instances in the prior read (AC14)."""
    if not expected:
        raise _invalid("expected_instances must name the type's instances exactly", field="expected_instances")
    if type_row is None:
        raise _invalid("the type's instances can only be checked against a prior read of the type", field="type_id")
    actual_ids = [item for item in type_row.get("instance_ids") or () if isinstance(item, int)]
    actual_uids = {
        str(row["unique_id"])
        for row in elements
        if row.get("element_id") in actual_ids
        or str(row.get("type_unique_id") or "") == str(ref.get("unique_id") or "\0")
        if isinstance(row.get("unique_id"), str)
    }
    wanted_ids: set[int] = set()
    wanted_uids: set[str] = set()
    for item in expected:
        if isinstance(item, int) and not isinstance(item, bool):
            wanted_ids.add(item)
        elif isinstance(item, str):
            wanted_uids.add(item)
        elif isinstance(item, Mapping) and isinstance(item.get("unique_id"), str):
            wanted_uids.add(str(item["unique_id"]))
        elif isinstance(item, Mapping) and isinstance(item.get("element_id"), int):
            wanted_ids.add(int(item["element_id"]))
    if wanted_uids and not wanted_ids:
        matches = wanted_uids == actual_uids
    else:
        matches = wanted_ids == set(actual_ids) and wanted_uids <= actual_uids
    if not matches:
        raise ContractError(
            ErrorCode.CONFLICT,
            f"the type has {len(actual_ids)} instance(s) in the prior read; "
            f"expected_instances names {len(wanted_ids) or len(wanted_uids)}",
            field="expected_instances",
        )


def _element_target(ref: Mapping[str, Any]) -> WriteTarget:
    """The write-result target of one wire element reference (its `unique_id` or `element_id`)."""
    unique_id = ref.get("unique_id")
    element_id = ref.get("element_id")
    return WriteTarget(
        unique_id=unique_id if isinstance(unique_id, str) and unique_id else None,
        element_id=element_id if isinstance(element_id, int) and not isinstance(element_id, bool) else None,
    )


def _element_row(ref: Mapping[str, Any], elements: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    return next(
        (
            row
            for row in elements
            if (ref.get("unique_id") is not None and row.get("unique_id") == ref["unique_id"])
            or (ref.get("element_id") is not None and row.get("element_id") == ref["element_id"])
        ),
        None,
    )


def _build(
    kind: str, prior: Mapping[str, Any] | None, kwargs: Mapping[str, Any]
) -> tuple[str, dict[str, Any], list[ContractWarning], list[WriteTarget]]:
    """`(tool, args without op_id/confirm, warnings, targets)` for one edit kind, fully validated."""
    tool = EDIT_TOOLS.get(kind)
    if tool is None:
        if kind in GAP_KINDS or any(token in kind for token in _GAP_TOKENS):
            raise NotImplementedGap(
                f"the Revit-MCP edit kind {kind!r} has no allowlisted tool",
                evidence=("R-MCP-EDIT-KIND", kind),
            )
        raise _invalid(f"unknown edit kind {kind!r}", field="kind")
    warnings: list[ContractWarning] = []
    elements = _rows(prior, "elements")

    if kind == "create_family_type":
        if kwargs.get("type_parameter_overrides") is not None:
            raise _invalid("type_parameter_overrides are refused", field="type_parameter_overrides")
        family_raw = kwargs.get("family")
        family = family_raw.get("name") if isinstance(family_raw, Mapping) else family_raw or kwargs.get("family_name")
        if not isinstance(family, str) or not family:
            source_id = kwargs.get("source_type_id")
            source = _type_row_by_id(_rows(prior, "types"), source_id) if isinstance(source_id, int) else None
            family = source.get("family") if source is not None else None
        if not isinstance(family, str) or not family:
            raise _invalid("create_family_type needs a family", field="family")
        name = kwargs.get("new_type_name") or kwargs.get("name")
        if not isinstance(name, str) or not name:
            raise _invalid("create_family_type needs a new type name", field="name")
        requests = kwargs.get("items")
        entries = (
            [dict(item) for item in requests if isinstance(item, Mapping)]
            if isinstance(requests, Sequence) and not isinstance(requests, str)
            else [{"family": {"name": family}, "name": name}]
        )
        _check_batch(entries)
        existing = {
            str(row.get("name"))
            for row in _rows(prior, "types")
            if row.get("family") == family and isinstance(row.get("name"), str)
        }
        for entry in entries:
            entry_family = entry.get("family")
            entry_family = entry_family.get("name") if isinstance(entry_family, Mapping) else entry_family
            if entry.get("name") in existing and entry_family == family:
                raise ContractError(
                    ErrorCode.CONFLICT,
                    f"type name {entry.get('name')!r} already exists in family {family!r}",
                )
        return tool, {"items": entries}, warnings, []

    if kind == "set_family_type_parameters":
        type_value: Any = kwargs.get("type")
        if type_value is None:
            type_ids = kwargs.get("type_ids")
            if isinstance(type_ids, Sequence) and not isinstance(type_ids, str):
                if len(type_ids) != 1:
                    raise _invalid("a type parameter write carries exactly one type", field="type_ids")
                type_value = type_ids[0] if type_ids else None
            else:
                type_value = kwargs.get("type_id")
        if type_value is None:
            raise _invalid("a type parameter write needs a type", field="type_id")
        ref, row = _type_ref(
            type_value,
            prior,
            unique_id=kwargs.get("type_unique_id") if isinstance(kwargs.get("type_unique_id"), str) else None,
            family=kwargs.get("type_family") if isinstance(kwargs.get("type_family"), str) else None,
            type_name=kwargs.get("type_name") if isinstance(kwargs.get("type_name"), str) else None,
        )
        expected = kwargs.get("expected_instances")
        _check_shared_type(row, ref, list(expected) if isinstance(expected, Sequence) else [], elements)
        entries = _parameter_entries(_single_spec(kwargs), [_parameters_of(row)], warnings)
        _check_batch([ref])
        return tool, {"items": [{"type": ref, "parameters": entries}]}, warnings, [_type_target(row, ref)]

    if kind == "set_element_type":
        type_value = kwargs.get("type", kwargs.get("type_id"))
        if type_value is None:
            raise _invalid("assigning a type needs the target type", field="type_id")
        ref, row = _type_ref(
            type_value,
            prior,
            unique_id=kwargs.get("type_unique_id") if isinstance(kwargs.get("type_unique_id"), str) else None,
            family=kwargs.get("type_family") if isinstance(kwargs.get("type_family"), str) else None,
            type_name=kwargs.get("type_name") if isinstance(kwargs.get("type_name"), str) else None,
        )
        raw_ids = kwargs.get("element_ids")
        if not isinstance(raw_ids, Sequence) or isinstance(raw_ids, str) or not raw_ids:
            raise _invalid("element_ids must be a non-empty list of references", field="element_ids")
        refs = [_element_ref(item, prior) for item in raw_ids]
        _check_batch(refs)
        targets = [_element_target(item) for item in refs]
        items = [{"element": element_ref, "type": dict(ref)} for element_ref in refs]
        return tool, {"items": items}, warnings, targets

    # set_element_parameters
    raw_ids = kwargs.get("element_ids")
    if not isinstance(raw_ids, Sequence) or isinstance(raw_ids, str) or not raw_ids:
        raise _invalid("element_ids must be a non-empty list of references", field="element_ids")
    refs = [_element_ref(item, prior) for item in raw_ids]
    _check_batch(refs)
    per_target = [_parameters_of(_element_row(ref, elements)) for ref in refs]
    entries = _parameter_entries(_single_spec(kwargs), per_target, warnings)
    targets = [_element_target(item) for item in refs]
    return (
        tool,
        {"items": [{"element": ref, "parameters": entries} for ref in refs]},
        warnings,
        targets,
    )


def build_edit_args(kind: str, /, prior: Mapping[str, Any] | None = None, **kwargs: Any) -> tuple[str, dict[str, Any]]:
    """`(tool, wire arguments without op_id/confirm)` for one edit kind, preconditions checked."""
    tool, args, _, _ = _build(kind, prior, kwargs)
    return tool, args


def _structured_body(result: Mapping[str, Any]) -> dict[str, Any]:
    """The reply envelope object of one raw MCP result (`structuredContent`, else the result itself)."""
    structured = result.get("structuredContent") or result.get("structured_content")
    if isinstance(structured, Mapping):
        return dict(structured)
    return dict(result)


def _raise_detail(detail: Any) -> NoReturn:
    """Raise `ContractError` carrying every field of one mapped error detail."""
    extra: dict[str, Any] = {}
    for key in (
        "host_code",
        "op_id",
        "incident_id",
        "hint",
        "field",
        "precondition",
        "expected",
        "received",
    ):
        value = getattr(detail, key, None)
        if value is not None:
            extra[key] = value
    raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


async def send_edit(
    call: HostCall,
    ledger: WriteLedger,
    target: HostTarget,
    *,
    bound_model_id: str,
    kind: str,
    prior: Mapping[str, Any] | None = None,
    op_id: str | None = None,
    ids: IdSource | None = None,
    **kwargs: Any,
) -> EditResult:
    """Validate, journal and send one edit (AC11 to AC17); failure replies map through §4.7.

    The active document is re-read before the send (`model_id` must equal the bound document's),
    the ledger entry is appended before the host call, and a fresh `op_id` is minted per call
    unless the caller journaled one. `confirm: true` is added only for a destructive tool.
    """
    tool, args, warnings, targets = _build(kind, prior, kwargs)
    await check_active_document(call, bound_model_id)
    fresh_op_id = op_id or (f"op-{ids.new_ulid()}" if ids is not None else f"op-{uuid.uuid4().hex}")
    wire_args: dict[str, Any] = {**args, "op_id": fresh_op_id}
    if tool in DESTRUCTIVE_TOOLS:
        wire_args["confirm"] = True
    ledger.append(
        LedgerEntry(
            op_id=fresh_op_id,
            tool=tool,
            args_sha256=payload_sha256(wire_args),
            target=target,
            pre_image_ref=None,
            sent_at=SystemClock().now(),
        )
    )
    raw = await call(tool, wire_args, CallEffect.WRITE)
    parsed = parse_revit_mcp_reply(dict(raw))
    if parsed.raw_error is not None:
        error_data = parsed.raw_error
        mapper_ids = ids
        if mapper_ids is None:  # the mapper only mints an incident id for INTERNAL replies
            mapper_ids = SeededIdSource(b"revit-mcp-edits", FixedClock(1_700_000_000_000, 1))
        code_value = error_data.get("code")
        detail = RevitMcpErrorMapper(mapper_ids).map(
            ErrorReply(
                code=code_value if isinstance(code_value, str) else None,
                message=str(error_data.get("message") or f"{tool} failed"),
                data={str(key): value for key, value in error_data.items()},
            ),
            effect=CallEffect.WRITE,
            tool=tool,
            op_id=fresh_op_id,
        )
        _raise_detail(detail)
    body = _structured_body(raw)
    changes_raw = body.get("changes")
    changes = dict(changes_raw) if isinstance(changes_raw, Mapping) else None
    created_type_id: int | None = None
    created_unique_id: str | None = None
    if changes is not None and isinstance(changes.get("created"), list) and changes["created"]:
        first = changes["created"][0]
        if isinstance(first, Mapping):
            if isinstance(first.get("element_id"), int) and not isinstance(first.get("element_id"), bool):
                created_type_id = int(first["element_id"])
            if isinstance(first.get("unique_id"), str):
                created_unique_id = str(first["unique_id"])
    if kind == "create_family_type":
        targets = (
            [WriteTarget(unique_id=created_unique_id, type_id=created_type_id)]
            if created_type_id is not None or created_unique_id is not None
            else targets
        )
    return EditResult(
        tool=tool,
        op_id=fresh_op_id,
        targets=tuple(targets),
        changes=changes,
        warnings=(*warnings, *parsed.warnings),
        created_type_id=created_type_id,
        created_type_unique_id=created_unique_id,
        data=dict(parsed.data or {}),
    )
