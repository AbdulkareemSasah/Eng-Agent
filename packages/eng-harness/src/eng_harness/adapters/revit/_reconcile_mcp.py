"""Revit-MCP reconciliation: server op first, then reading (plan 0019 T10; spec 0019 section 4.10, AC18).

For any write failure other than `TIMEOUT_NO_EFFECT` (certain not applied, never reconciled), the
adapter first calls `revit_reconcile_operation` with the write's `op_id` and answers from the
server journal (`applied` or `not_applied`; the server answers a success envelope with
`reason: unknown_op_id` for a key it never journaled, observed at the pin). It then verifies by
reading, with the recorded ledger target and pre-image, per the section 4.10 table: setters are
`applied` when every target equals the requested value and `not_applied` when every target equals
the pre-image (requested differing from it); `set_element_type` compares by `unique_id` (an element
not found by `unique_id` is `unknown`); `create_family_type` is `applied` when a type of the
requested name exists in the family and was absent in the pre-image; open and save-as compare the
active document path from `revit_get_model_status`. Mixed or unreadable targets are `unknown`.
`revit_list_change_records` and `revit_get_change_impact` are read as extra evidence and stored
with the decision. The result of a reconciled `applied` is built from the read, not from the lost
reply: `observe` returns the state a write left, in the same observation shape the pre-image is
recorded in. A reconciliation that times out is `unknown` and reaches the engineer. A duplicate
application of an idempotent setter (the same `op_id` and inputs replayed by the server journal)
is `applied`: the read equals the requested value and the server journal answers `applied`.

Requested state comes from the wire arguments the port journaled (`requested`), or, for a direct
`LostWrite`, from its canonical model dump. Lengths compare within the basis tolerance when one is
wired (never a constant here); without one only exact equality proves a length applied, and
anything else is `unknown`, never a wrong `not_applied`. Units: parameter values compare in the
unit they were sent in (the server's suffixed wire unit), converted from the reported unit.
Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reconcile report without its
status; a `NOT_FOUND` reconcile answer is `not_applied` from the server (nothing was ever applied
under the key); any other host failure propagates, and a timed-out read is `unknown` (decided here
and stored as evidence).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import PureWindowsPath
from typing import Any, Literal, cast

from eng_contract.errors import ContractError, ErrorCode
from pydantic import JsonValue

from eng_harness.adapters._toolport import Decision, HostRead, LostWrite
from eng_harness.servers import CallEffect

__all__ = ["RevitMcpReconciler", "wants_from_wire"]

_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_Outcome = Literal["applied", "not_applied", "unknown"]
_TargetState = Literal["requested", "preimage", "both", "other", "unreadable"]


class _UnavailableError(Exception):
    """A verification read could not be read (its target is unreadable, so the outcome is unknown)."""


def _unexpected(field: str, received: object) -> ContractError:
    return ContractError(
        ErrorCode.HOST_ERROR,
        f"the reconcile report field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _data(body: Mapping[str, Any], tool: str) -> dict[str, Any]:
    data = body.get("data")
    if not isinstance(data, dict):
        raise _UnavailableError(f"the {tool} reply carries no data object")
    return data


def _as_dicts(value: object) -> list[dict[str, Any]]:
    return [dict(row) for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _ref_key(ref: Mapping[str, Any]) -> str:
    """The observation key of one typed parameter ref (`name:b`, `guid:...`, ...)."""
    kind, wanted = next(iter(ref.items()))
    return f"{kind}:{wanted}"


def _matches_param(record: Mapping[str, Any], ref: Mapping[str, str]) -> bool:
    kind, wanted = next(iter(ref.items()))
    if kind == "name":
        return record.get("name") == wanted or record.get("key") == wanted
    return wanted in {record.get("key"), record.get("guid"), record.get("builtin")}


def _param_value(record: Mapping[str, Any], want_value: Any, want_unit: str | None) -> Any:
    """The observed value of one parameter, converted to the requested unit when it reported another."""
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int | float) or want_unit is None:
        return value
    reported = record.get("unit")
    if isinstance(reported, str) and reported and reported != "none" and reported != want_unit:
        from eng_contract.units import UnitError, convert

        try:
            return convert(float(value), reported, want_unit)
        except UnitError as error:
            raise _UnavailableError(str(error)) from error
    return float(value)


def _subject_key(ref: Mapping[str, Any]) -> str:
    """The observation key of one element or type reference."""
    if isinstance(ref.get("unique_id"), str):
        return str(ref["unique_id"])
    if isinstance(ref.get("element_id"), int):
        return f"element_id:{ref['element_id']}"
    if isinstance(ref.get("family"), str) and isinstance(ref.get("type"), str):
        return f"{ref['family']}:{ref['type']}"
    return "unknown"


def _type_key(ref: Mapping[str, Any] | None) -> str | None:
    """The comparable type key of a requested type ref (`unique_id`, else `family:name`)."""
    if ref is None:
        return None
    if isinstance(ref.get("unique_id"), str):
        return str(ref["unique_id"])
    if isinstance(ref.get("family"), str) and isinstance(ref.get("type"), str):
        return f"{ref['family']}:{ref['type']}"
    if isinstance(ref.get("element_id"), int):
        return f"element_id:{ref['element_id']}"
    return None


def _row_type_key(row: Mapping[str, Any]) -> str | None:
    """The comparable type key of one element detail row."""
    raw = row.get("type")
    detail: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    if isinstance(row.get("type_unique_id"), str):
        return str(row["type_unique_id"])
    if isinstance(detail.get("unique_id"), str):
        return str(detail["unique_id"])
    if isinstance(detail.get("family"), str) and isinstance(detail.get("name"), str):
        return f"{detail['family']}:{detail['name']}"
    return None


def _spec_wants(specs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Requested `(ref, value, unit)` triples from canonical parameter specs."""
    wants: list[dict[str, Any]] = []
    for spec in specs:
        ref = spec.get("parameter") if isinstance(spec.get("parameter"), Mapping) else None
        if ref is None:
            name = spec.get("parameter_name") or spec.get("name")
            if not isinstance(name, str) or not name:
                continue
            ref = {"name": name}
        if spec.get("value_mm") is not None:
            value, unit = spec["value_mm"], spec.get("unit") if isinstance(spec.get("unit"), str) else "mm"
        else:
            value = spec.get("value")
            unit = spec.get("unit") if isinstance(spec.get("unit"), str) else None
        wants.append({"ref": dict(ref), "value": value, "unit": unit})
    return wants


def _model_wants(tool: str, dump: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The requested targets of a write from its canonical model dump (the direct-LostWrite path)."""
    if tool == "revit_create_family_type":
        return [
            {
                "kind": "create",
                "family": dump.get("family"),
                "name": dump.get("new_type_name") or dump.get("name"),
            }
        ]
    if tool in ("revit_open_document", "revit_save_document_as"):
        return [{"kind": "document_path", "path": dump.get("path")}]
    if tool == "revit_save_document":
        return [{"kind": "save"}]
    specs: list[Mapping[str, Any]] = []
    raw_specs = dump.get("parameters")
    if isinstance(raw_specs, list) and raw_specs:
        specs = [row for row in raw_specs if isinstance(row, Mapping)]
    else:
        single: dict[str, Any] = {}
        for key in ("parameter", "parameter_name", "name", "value", "value_mm", "unit"):
            if dump.get(key) is not None:
                single[key] = dump[key]
        specs = [single] if single else []
    values = _spec_wants(specs)
    if tool == "revit_set_family_type_parameters":
        ref: dict[str, Any] = {}
        if isinstance(dump.get("type_unique_id"), str):
            ref = {"unique_id": dump["type_unique_id"]}
        elif isinstance(dump.get("type_family"), str) and isinstance(dump.get("type_name"), str):
            ref = {"family": dump["type_family"], "type": dump["type_name"]}
        elif isinstance(dump.get("type_id"), int):
            ref = {"element_id": dump["type_id"]}
        return [{"kind": "parameters", "subject_kind": "type", "subject": ref, "values": values}]
    if tool == "revit_set_element_parameters":
        return [
            {"kind": "parameters", "subject_kind": "element", "subject": _element_ref(entry), "values": values}
            for entry in dump.get("element_ids") or ()
        ]
    if tool == "revit_set_element_type":
        type_ref: dict[str, Any] = {}
        if isinstance(dump.get("type_unique_id"), str):
            type_ref = {"unique_id": dump["type_unique_id"]}
        elif isinstance(dump.get("type_family"), str) and isinstance(dump.get("type_name"), str):
            type_ref = {"family": dump["type_family"], "type": dump["type_name"]}
        elif isinstance(dump.get("type_id"), int):
            type_ref = {"element_id": dump["type_id"]}
        return [
            {"kind": "element_type", "subject": _element_ref(entry), "type": type_ref}
            for entry in dump.get("element_ids") or ()
        ]
    return [{"kind": "server_only"}]


def _element_ref(entry: Any) -> dict[str, Any]:
    """One wire element reference from a canonical entry (int, string or typed dict)."""
    if isinstance(entry, bool):
        return {}
    if isinstance(entry, int):
        return {"element_id": entry}
    if isinstance(entry, str) and entry:
        return {"unique_id": entry}
    if isinstance(entry, Mapping):
        if isinstance(entry.get("unique_id"), str):
            return {"unique_id": entry["unique_id"]}
        if isinstance(entry.get("element_id"), int):
            return {"element_id": entry["element_id"]}
        if isinstance(entry.get("$ref"), str):
            return {"$ref": entry["$ref"]}
    return {}


def wants_from_wire(tool: str, args: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The requested targets of a write from its wire arguments (the journaled port path)."""
    if tool == "revit_create_family_type":
        wants = []
        for item in args.get("items") or ():
            if not isinstance(item, Mapping):
                continue
            family = item.get("family")
            family_name = family.get("name") if isinstance(family, Mapping) else family
            wants.append({"kind": "create", "family": family_name, "name": item.get("name")})
        return wants
    if tool in ("revit_open_document", "revit_save_document_as"):
        return [{"kind": "document_path", "path": args.get("path")}]
    if tool == "revit_save_document":
        return [{"kind": "save"}]
    wants = []
    for item in args.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        if tool == "revit_set_element_type":
            wants.append(
                {
                    "kind": "element_type",
                    "subject": dict(item.get("element") or {}),
                    "type": dict(item.get("type") or {}),
                }
            )
        elif tool in ("revit_set_family_type_parameters", "revit_set_element_parameters"):
            subject = dict(item.get("type") or item.get("element") or {})
            values = [
                {
                    "ref": dict(entry["parameter"]),
                    "value": entry.get("value"),
                    "unit": entry.get("unit") if isinstance(entry.get("unit"), str) else None,
                }
                for entry in item.get("parameters") or ()
                if isinstance(entry, Mapping) and isinstance(entry.get("parameter"), Mapping)
            ]
            wants.append(
                {
                    "kind": "parameters",
                    "subject_kind": "type" if tool == "revit_set_family_type_parameters" else "element",
                    "subject": subject,
                    "values": values,
                }
            )
    return wants or [{"kind": "server_only"}]


def _wants(lost: LostWrite, requested: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The requested targets: the journaled wire arguments when given, else the canonical dump."""
    if requested is not None:
        return wants_from_wire(lost.descriptor.name, requested)
    dump = lost.model.model_dump(mode="json", exclude_none=True)
    return _model_wants(lost.descriptor.name, cast("Mapping[str, Any]", dump))


class RevitMcpReconciler:
    """Server-op-first reconciliation with read verification (spec 0019 section 4.10)."""

    def __init__(self, *, tolerance: Callable[[], float | None] | None = None) -> None:
        """`tolerance` reads the frozen `checks.readback_relative_tolerance_ratio` basis field."""
        self._tolerance = tolerance or (lambda: None)

    async def decide(
        self, lost: LostWrite, read: HostRead, op_id: str = "", requested: Mapping[str, Any] | None = None
    ) -> Decision:
        """The outcome of `lost`: the server journal answer first, then the section 4.10 reading.

        `unknown` when the reconciliation itself times out, when the reading is mixed or
        unreadable, or when the reading contradicts the server journal. A duplicate application
        of an idempotent setter is `applied` (the journal replayed the first result).
        """
        wants = _wants(lost, requested)
        evidence: dict[str, JsonValue] = {"tool": lost.descriptor.name, "op_id": op_id}
        try:
            report = await read("revit_reconcile_operation", {"op_id": op_id}, CallEffect.READ)
        except ContractError as error:
            if error.detail.code in _TIMEOUTS:
                evidence["server_reconcile"] = f"timeout: {error.detail.code.value}"
                return Decision(outcome="unknown", evidence=evidence)
            if error.detail.code is ErrorCode.NOT_FOUND:
                evidence["server"] = {"status": "not_applied", "reason": "no journal entry (NOT_FOUND)"}
                server_status: _Outcome = "not_applied"
            else:
                raise
        else:
            data = report.get("data")
            if not isinstance(data, dict) or data.get("status") not in ("applied", "not_applied"):
                raise _unexpected("status", report)
            server_status = cast("_Outcome", data["status"])
            evidence["server"] = cast("dict[str, JsonValue]", data)
        for tool, key in (
            ("revit_list_change_records", "change_records"),
            ("revit_get_change_impact", "change_impact"),
        ):
            try:
                body = await read(tool, {}, CallEffect.READ)
                evidence[key] = cast("dict[str, JsonValue]", _data(body, tool))
            except (ContractError, _UnavailableError) as error:
                code = error.detail.code.value if isinstance(error, ContractError) else "unavailable"
                evidence[key] = {"unavailable": code}
        try:
            current = await self._observe(wants, read)
        except ContractError as error:
            if error.detail.code in _TIMEOUTS:
                evidence["read_failed"] = error.detail.code.value
                return Decision(outcome="unknown", evidence=evidence)
            raise
        evidence["observed"] = cast("dict[str, JsonValue]", current)
        pre_image = lost.pre_image if lost.known else None
        verdict = self._verdict(wants, pre_image, current)
        evidence["read_verdict"] = verdict
        if verdict == "defer":
            outcome: _Outcome = server_status
        elif verdict == server_status:
            outcome = server_status
        elif verdict == "unreadable":
            outcome = "unknown"
        else:
            outcome = "unknown"
        return Decision(outcome=outcome, evidence=evidence)

    async def observe(
        self, lost: LostWrite, read: HostRead, requested: Mapping[str, Any] | None = None
    ) -> dict[str, JsonValue] | None:
        """The state `lost`'s tool left (or, before a write, the pre-image), in observation shape."""
        wants = _wants(lost, requested)
        if wants == [{"kind": "server_only"}]:
            return None
        return cast("dict[str, JsonValue]", await self._observe(wants, read))

    async def _observe(self, wants: Sequence[Mapping[str, Any]], read: HostRead) -> dict[str, Any]:
        """Read every wanted target once and return its observation (unreadable targets stay marked)."""
        targets: dict[str, Any] = {}
        for want in wants:
            kind = want.get("kind")
            try:
                if kind == "parameters":
                    key, observed = await self._observe_parameters(want, read)
                    targets[key] = observed
                    alias = _subject_key(want["subject"])
                    if alias != key:
                        targets[alias] = observed  # the pre-image is keyed alike, by the same wants
                elif kind == "element_type":
                    observed = await self._observe_element_type(want, read)
                    resolved_key = str(observed.pop("_key"))
                    targets[resolved_key] = observed
                    alias = _subject_key(want["subject"])
                    if alias != resolved_key:
                        targets[alias] = observed
                elif kind == "create":
                    targets[f"{want.get('family')}:{want.get('name')}"] = await self._observe_create(want, read)
                elif kind == "document_path":
                    targets["document"] = await self._observe_document_path(read)
                elif kind == "save":
                    targets["document"] = await self._observe_save(read)
                else:
                    targets["server_only"] = {"unreadable": True}
            except _UnavailableError:
                targets[
                    _subject_key(want.get("subject") or {})
                    if kind != "create"
                    else f"{want.get('family')}:{want.get('name')}"
                ] = {"unreadable": True}
        return {"targets": targets}

    async def _resolve_type_ref(self, ref: Mapping[str, Any], read: HostRead) -> dict[str, Any]:
        """A type ref by element id resolved to its `unique_id` through the family list."""
        if not (isinstance(ref.get("element_id"), int) and "unique_id" not in ref):
            return dict(ref)
        body = await read("revit_list_family_types", {"offset": 0, "limit": 5000}, CallEffect.READ)
        for row in _as_dicts(_data(body, "revit_list_family_types").get("items")):
            if row.get("element_id") == ref["element_id"] and isinstance(row.get("unique_id"), str):
                return {"unique_id": row["unique_id"]}
        raise _UnavailableError(f"type element_id {ref['element_id']} was not found")

    async def _observe_parameters(self, want: Mapping[str, Any], read: HostRead) -> tuple[str, dict[str, Any]]:
        values = [value for value in want.get("values") or () if isinstance(value, Mapping)]
        if want.get("subject_kind") == "type":
            ref = await self._resolve_type_ref(want["subject"], read)
            tool = "revit_get_type_parameters"
            body = await read(tool, {"type": ref}, CallEffect.READ)
            key = _subject_key(ref)
        else:
            ref = dict(want["subject"])
            tool = "revit_get_element_parameters"
            body = await read(tool, {"element": ref}, CallEffect.READ)
            key = _subject_key(ref)
        data = _data(body, tool)
        records = _as_dicts(data.get("parameters"))
        observed: dict[str, Any] = {}
        for spec in values:
            param_ref = cast("dict[str, str]", spec["ref"])
            record = next((row for row in records if _matches_param(row, param_ref)), None)
            if record is not None:
                observed[_ref_key(param_ref)] = _param_value(record, spec.get("value"), spec.get("unit"))
        type_row = data.get("type")
        if (
            want.get("subject_kind") == "type"
            and isinstance(type_row, Mapping)
            and isinstance(type_row.get("unique_id"), str)
        ):
            key = str(type_row["unique_id"])
        return key, {"parameters": observed}

    async def _observe_element_type(self, want: Mapping[str, Any], read: HostRead) -> dict[str, Any]:
        subject = dict(want["subject"])
        body = await read("revit_get_elements", {"elements": [subject]}, CallEffect.READ)
        rows = _as_dicts(_data(body, "revit_get_elements").get("items"))
        if "$ref" in subject:
            raise _UnavailableError("an unresolved element reference cannot be read by unique_id")
        row = next((item for item in rows if _element_matches(item, subject)), None)
        if row is None:
            return {"_key": _subject_key(subject), "missing": True, "type": None}
        resolved = await self._resolve_type_ref(dict(want.get("type") or {}), read)
        return {
            "_key": str(row.get("unique_id") or _subject_key(subject)),
            "type": _row_type_key(row),
            "requested_type": _type_key(resolved),
        }

    async def _observe_create(self, want: Mapping[str, Any], read: HostRead) -> dict[str, Any]:
        offset = 0
        while True:
            body = await read("revit_list_family_types", {"offset": offset, "limit": 5000}, CallEffect.READ)
            data = _data(body, "revit_list_family_types")
            rows = _as_dicts(data.get("items"))
            found = next(
                (
                    row
                    for row in rows
                    if row.get("name") == want.get("name") and row.get("family") == want.get("family")
                ),
                None,
            )
            if found is not None:
                return {"present": True, "unique_id": found.get("unique_id")}
            total = data.get("total")
            offset += len(rows)
            if not rows or (isinstance(total, int) and offset >= total):
                return {"present": False, "unique_id": None}

    async def _observe_document_path(self, read: HostRead) -> dict[str, Any]:
        body = await read("revit_get_model_status", {}, CallEffect.READ)
        return {"path": _data(body, "revit_get_model_status").get("path")}

    async def _observe_save(self, read: HostRead) -> dict[str, Any]:
        body = await read("revit_get_model_status", {}, CallEffect.READ)
        data = _data(body, "revit_get_model_status")
        return {"dirty": data.get("dirty"), "model_revision": data.get("model_revision")}

    def _verdict(self, wants: Sequence[Mapping[str, Any]], pre_image: object, current: Mapping[str, Any]) -> str:
        """`applied`/`not_applied`/`defer`/`unknown` of the reading against the pre-image (section 4.10)."""
        if any(want.get("kind") == "server_only" for want in wants):
            return "defer"
        pre_targets = _pre_targets(pre_image)
        states: list[_TargetState] = []
        for want in wants:
            states.append(self._target_state(want, pre_targets, current))
        if any(state == "unreadable" for state in states):
            return "unreadable"
        if all(state in ("requested", "both") for state in states) and "requested" in states:
            return "applied"
        if all(state in ("preimage", "both") for state in states) and "preimage" in states:
            return "not_applied"
        if all(state == "both" for state in states):
            return "defer"
        return "unknown"

    def _target_state(
        self, want: Mapping[str, Any], pre_targets: Mapping[str, Any] | None, current: Mapping[str, Any]
    ) -> _TargetState:
        """One target against the request and the pre-image: requested, preimage, both, other or unreadable."""
        kind = want.get("kind")
        raw_targets = current.get("targets")
        current_targets: Mapping[str, Any] = raw_targets if isinstance(raw_targets, Mapping) else {}
        if kind == "parameters":
            key = self._current_key(want, current_targets)
            observed = current_targets.get(key) if key else None
            if not isinstance(observed, Mapping) or observed.get("unreadable") is True:
                return "unreadable"
            raw_values = observed.get("parameters")
            current_values: Mapping[str, Any] = raw_values if isinstance(raw_values, Mapping) else {}
            requested_match = all(
                _value_matches(current_values.get(_ref_key(spec["ref"])), spec, self._tolerance())
                for spec in want.get("values") or ()
                if isinstance(spec, Mapping)
            )
            if pre_targets is None:
                return "requested" if requested_match else "other"
            pre_observed = pre_targets.get(key) if key else None
            if not isinstance(pre_observed, Mapping):
                return "requested" if requested_match else "other"
            raw_pre_values = pre_observed.get("parameters")
            pre_values: Mapping[str, Any] = raw_pre_values if isinstance(raw_pre_values, Mapping) else {}
            preimage_match = all(
                current_values.get(_ref_key(spec["ref"])) == pre_values.get(_ref_key(spec["ref"]))
                for spec in want.get("values") or ()
                if isinstance(spec, Mapping)
            )
            return _combine(requested_match, preimage_match)
        if kind == "element_type":
            key = _subject_key(want["subject"])
            observed = current_targets.get(key)
            if (
                not isinstance(observed, Mapping)
                or observed.get("unreadable") is True
                or observed.get("missing") is True
            ):
                return "unreadable"
            requested_match = _type_matches(observed.get("type"), want.get("type")) or (
                observed.get("requested_type") is not None and observed.get("type") == observed.get("requested_type")
            )
            if pre_targets is None:
                return "requested" if requested_match else "other"
            pre_observed = pre_targets.get(key)
            preimage_match = bool(
                isinstance(pre_observed, Mapping) and observed.get("type") == pre_observed.get("type")
            )
            return _combine(requested_match, preimage_match)
        if kind == "create":
            key = f"{want.get('family')}:{want.get('name')}"
            observed = current_targets.get(key)
            if not isinstance(observed, Mapping) or observed.get("unreadable") is True:
                return "unreadable"
            present = observed.get("present") is True
            if pre_targets is None:
                return "requested" if present else "other"
            pre_observed = pre_targets.get(key)
            was_present = isinstance(pre_observed, Mapping) and pre_observed.get("present") is True
            if present and not was_present:
                return "requested"
            if not present and not was_present:
                return "preimage"
            return "other"
        if kind == "document_path":
            observed = current_targets.get("document")
            if not isinstance(observed, Mapping) or observed.get("unreadable") is True:
                return "unreadable"
            requested_match = _paths_equal(observed.get("path"), want.get("path"))
            if pre_targets is None:
                return "requested" if requested_match else "other"
            pre_observed = pre_targets.get("document")
            preimage_match = bool(
                isinstance(pre_observed, Mapping) and observed.get("path") == pre_observed.get("path")
            )
            return _combine(requested_match, preimage_match)
        if kind == "save":
            observed = current_targets.get("document")
            if not isinstance(observed, Mapping) or observed.get("unreadable") is True:
                return "unreadable"
            requested_match = observed.get("dirty") is False
            if pre_targets is None:
                return "requested" if requested_match else "other"
            pre_observed = pre_targets.get("document")
            preimage_match = bool(
                isinstance(pre_observed, Mapping) and observed.get("dirty") == pre_observed.get("dirty")
            )
            return _combine(requested_match, preimage_match)
        return "unreadable"

    def _current_key(self, want: Mapping[str, Any], current_targets: Mapping[str, Any]) -> str | None:
        """The observation key of a parameters target (aliased to its subject key when resolved)."""
        base = _subject_key(want.get("subject") or {})
        return base if base in current_targets else None


def _pre_targets(pre_image: object) -> Mapping[str, Any] | None:
    """The targets object of a recorded pre-image observation, or `None` when none is on record."""
    if not isinstance(pre_image, Mapping):
        return None
    targets = pre_image.get("targets")
    return targets if isinstance(targets, Mapping) else None


def _combine(requested_match: bool, preimage_match: bool) -> _TargetState:
    if requested_match and preimage_match:
        return "both"
    if requested_match:
        return "requested"
    if preimage_match:
        return "preimage"
    return "other"


def _value_matches(observed: Any, spec: Mapping[str, Any], tolerance: float | None) -> bool:
    """One observed parameter value against its requested value (lengths within the basis tolerance)."""
    wanted = spec.get("value")
    if isinstance(observed, bool) or isinstance(wanted, bool):
        return observed is wanted
    if isinstance(observed, int | float) and isinstance(wanted, int | float):
        if spec.get("unit") == "mm" and tolerance is not None:
            return abs(float(observed) - float(wanted)) <= tolerance * abs(float(wanted))
        return float(observed) == float(wanted)
    return bool(observed == wanted)


def _element_matches(row: Mapping[str, Any], subject: Mapping[str, Any]) -> bool:
    if isinstance(subject.get("unique_id"), str):
        return bool(row.get("unique_id") == subject["unique_id"])
    if isinstance(subject.get("element_id"), int):
        return bool(row.get("element_id") == subject["element_id"])
    return False


def _type_matches(observed_key: object, requested_ref: object) -> bool:
    """The observed element type key against the requested type ref (resolved by element id later)."""
    if not isinstance(requested_ref, Mapping) or not isinstance(observed_key, str):
        return False
    wanted = _type_key(requested_ref)
    return wanted is not None and observed_key == wanted


def _paths_equal(left: object, right: object) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return str(PureWindowsPath(left)).casefold() == str(PureWindowsPath(right)).casefold()
