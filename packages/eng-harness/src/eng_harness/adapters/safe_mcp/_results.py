"""SAFE result readers: soil pressures, base and joint reactions (plan 0017 T8; spec 0017 AC20, AC21, 4.6).

Every reader takes the explicit case list the server requires (at least one of `cases`
or `combos`; refused with `INVALID_ARGUMENT` naming `load_cases` before any call is
sent), joins pages only when every page is `complete`, and resolves the case kind from
the requested lists (`load_combination` for a requested combination, else `load_case`;
a row for a name neither list holds is `UNEXPECTED_REPLY`). Step identity rides in the
case reference (lane 12): a stepped row's `step` is `"<step_type>/<step_num>"`, an
unstepped row's is `None` whatever numeric filler it reports. Soil pressures carry the
(`area`, `joint`, `case`, `step`) unique key with `ks`, `u3` and `spring` evidence,
`field_map_status` pinned to `"reference"` and a `host_unconfirmed/1` sign convention;
base reactions carry the host centroid as evidence with the same moment reference.
Units: `kPa`, `kN`, `kN.m`, `mm`.
"""

import math

from typing import Any, Literal, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.kinds.forces import JointReaction, JointReactions

from eng_harness._kinds import (
    BaseReactionRow,
    BaseReactions,
    HarnessCaseRef,
    SafeSoilPressureRow,
    SafeSoilPressures,
    SafeSoilPressureSummary,
)
from eng_harness.adapters.safe_mcp._checks import invoke_tool
from eng_harness.adapters.safe_mcp._errors import page_items
from eng_harness.adapters.safe_mcp._state import _PAGE_LIMIT as _SERVER_PAGE_LIMIT
from eng_harness.adapters.safe_mcp._state import HostCall, _num

__all__ = [
    "map_base_row",
    "map_joint_row",
    "map_soil_row",
    "read_base_reactions",
    "read_joint_reactions",
    "read_soil_pressures",
]

_SOIL_TOOL = "safe_get_soil_pressures"
_BASE_TOOL = "safe_get_base_reactions"
_JOINT_TOOL = "safe_get_joint_reactions"

_SOURCE_TAG = "computed_from_spring_ks_and_joint_u3"  # the kind source tag of the server formula (spec 0017 4.6)

CaseKind = Literal["load_case", "load_combination"]
"""The two case kinds an explicit result selection can name (spec 0017 section 4.6)."""


def _bad(tool: str, field: str, message: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply value outside the documented shape."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{tool}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=tool,
        field=field,
    )


def _name(value: Any, *, tool: str, field: str) -> str:
    """A required host name: a non-empty string, else `UNEXPECTED_REPLY`."""
    if not isinstance(value, str) or not value:
        _bad(tool, field, "the host names nothing")
    return value


def _checked_selection(tool: str, cases: list[str], combos: list[str]) -> tuple[list[str], list[str]]:
    """The explicit case lists, stripped and deduped; `INVALID_ARGUMENT` when both are empty."""
    kept_cases = list(dict.fromkeys(name.strip() for name in cases if name and name.strip()))
    kept_combos = list(dict.fromkeys(name.strip() for name in combos if name and name.strip()))
    if not kept_cases and not kept_combos:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            f"{tool}: an explicit case list is required (load_cases or load_combinations)",
            field="load_cases",
        )
    return kept_cases, kept_combos


def _step_ref(row: dict[str, Any], *, tool: str) -> str | None:
    """The case-ref step of one result row: `"<step_type>/<step_num>"` when stepped, else `None`.

    A row with no step type is not stepped, so its step is `None` whatever numeric filler the
    host reports (the etabs-mcp reader's rule); a stepped row's number must be a finite number.
    """
    step_type = row.get("step_type")
    if step_type is None or step_type == "":
        return None
    if not isinstance(step_type, str):
        _bad(tool, "items", f"a result row has a step_type outside the documented shape: {step_type!r}")
    step_num = row.get("step_num")
    if isinstance(step_num, bool) or not isinstance(step_num, int | float) or not math.isfinite(step_num):
        _bad(tool, "items", f"a stepped result row has no usable step_num: {step_num!r}")
    return f"{step_type}/{float(step_num):g}"


def _case_kind(name: str, cases: list[str], combos: list[str], *, tool: str) -> CaseKind:
    """The requested list holding `name`; a row for an unrequested name is unexpected."""
    if name in combos:
        return "load_combination"
    if name in cases:
        return "load_case"
    _bad(tool, "load_cases", f"a result row names a case neither list requested: {name!r}")


async def _paged_data(
    call: HostCall, ids: IdSource, tool: str, arguments: dict[str, Any], page_limit: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every item of a paged results read with the first page's data section, in order.

    Pages join only when every page is `complete` (`LIMIT_EXCEEDED` on the first
    incomplete page via `page_items`); a page the host truncates without rows is
    `UNEXPECTED_REPLY`.
    """
    body = await invoke_tool(call, ids, tool, {**arguments, "offset": 0, "limit": page_limit})
    items, truncated = page_items(body, tool=tool)
    rows = list(items)
    first = body["data"]
    offset = len(items)
    while truncated:
        if not items:
            _bad(tool, "items", "the host truncated a page without rows")
        body = await invoke_tool(call, ids, tool, {**arguments, "offset": offset, "limit": page_limit})
        items, truncated = page_items(body, tool=tool)
        rows.extend(items)
        offset += len(items)
    return rows, first


def map_soil_row(row: Any, *, cases: list[str], combos: list[str]) -> SafeSoilPressureRow:
    """One `safe_get_soil_pressures` row as a harness row with its spring evidence (AC20)."""
    if not isinstance(row, dict):
        _bad(_SOIL_TOOL, "items", "a soil-pressure row is not an object")
    name = _name(row.get("load_case"), tool=_SOIL_TOOL, field="items")
    kind = _case_kind(name, cases, combos, tool=_SOIL_TOOL)
    step = row.get("step_type")
    if step is not None and not isinstance(step, str):
        _bad(_SOIL_TOOL, "items", f"a soil-pressure row has a step outside the documented shape: {step!r}")
    return SafeSoilPressureRow(
        area=_name(row.get("area"), tool=_SOIL_TOOL, field="items"),
        element=None,
        joint=_name(row.get("joint"), tool=_SOIL_TOOL, field="items"),
        case=HarnessCaseRef(case=name, case_type=kind, step=_step_ref(row, tool=_SOIL_TOOL)),
        step_type=step,
        case_type=None,
        pressure_kpa=_num(row.get("pressure_kPa"), field="pressure_kPa", tool=_SOIL_TOOL),
        spring=_name(row.get("spring"), tool=_SOIL_TOOL, field="items"),
        ks_kn_m3=_num(row.get("ks_kN_m3"), field="ks_kN_m3", tool=_SOIL_TOOL),
        u3_mm=_num(row.get("u3_mm"), field="u3_mm", tool=_SOIL_TOOL),
        nonlinearity=_name(row.get("nonlinearity"), tool=_SOIL_TOOL, field="items"),
    )


def map_base_row(row: Any, *, cases: list[str], combos: list[str]) -> BaseReactionRow:
    """One `safe_get_base_reactions` row as a harness row in canonical units (AC21)."""
    if not isinstance(row, dict):
        _bad(_BASE_TOOL, "items", "a base reaction row is not an object")
    name = _name(row.get("load_case"), tool=_BASE_TOOL, field="items")
    kind = _case_kind(name, cases, combos, tool=_BASE_TOOL)
    return BaseReactionRow(
        case=HarnessCaseRef(case=name, case_type=kind, step=_step_ref(row, tool=_BASE_TOOL)),
        fx_kn=_num(row.get("fx_kN"), field="fx_kN", tool=_BASE_TOOL),
        fy_kn=_num(row.get("fy_kN"), field="fy_kN", tool=_BASE_TOOL),
        fz_kn=_num(row.get("fz_kN"), field="fz_kN", tool=_BASE_TOOL),
        mx_knm=_num(row.get("mx_kNm"), field="mx_kNm", tool=_BASE_TOOL),
        my_knm=_num(row.get("my_kNm"), field="my_kNm", tool=_BASE_TOOL),
        mz_knm=_num(row.get("mz_kNm"), field="mz_kNm", tool=_BASE_TOOL),
    )


def map_joint_row(row: Any, *, cases: list[str], combos: list[str]) -> JointReaction:
    """One `safe_get_joint_reactions` row as a neutral row in global axes (AC21)."""
    if not isinstance(row, dict):
        _bad(_JOINT_TOOL, "items", "a joint reaction row is not an object")
    name = _name(row.get("load_case"), tool=_JOINT_TOOL, field="items")
    kind = _case_kind(name, cases, combos, tool=_JOINT_TOOL)
    return JointReaction.model_validate(
        {
            "joint": _name(row.get("joint"), tool=_JOINT_TOOL, field="items"),
            "case": {"case": name, "case_type": kind, "step": _step_ref(row, tool=_JOINT_TOOL)},
            "FX_kN": _num(row.get("f1_kN"), field="f1_kN", tool=_JOINT_TOOL),
            "FY_kN": _num(row.get("f2_kN"), field="f2_kN", tool=_JOINT_TOOL),
            "FZ_kN": _num(row.get("f3_kN"), field="f3_kN", tool=_JOINT_TOOL),
            "MX_kNm": _num(row.get("m1_kNm"), field="m1_kNm", tool=_JOINT_TOOL),
            "MY_kNm": _num(row.get("m2_kNm"), field="m2_kNm", tool=_JOINT_TOOL),
            "MZ_kNm": _num(row.get("m3_kNm"), field="m3_kNm", tool=_JOINT_TOOL),
        }
    )


async def read_soil_pressures(
    call: HostCall,
    ids: IdSource,
    *,
    cases: list[str],
    combos: list[str],
    area: str | None = None,
    group: str | None = None,
    page_limit: int = _SERVER_PAGE_LIMIT,
) -> SafeSoilPressures:
    """Soil pressures for the explicit case list with the group/footing filters (AC20).

    Pages join only when every page is `complete`; the (`area`, `joint`, `case`, `step`)
    key is unique across the joined rows, else `UNEXPECTED_REPLY`.
    """
    kept_cases, kept_combos = _checked_selection(_SOIL_TOOL, cases, combos)
    arguments: dict[str, Any] = {}
    if area is not None:
        arguments["area"] = area
    if group is not None:
        arguments["group"] = group
    items, _ = await _paged_data(
        call,
        ids,
        _SOIL_TOOL,
        {**arguments, "load_cases": kept_cases, "load_combinations": kept_combos},
        page_limit,
    )
    rows = [map_soil_row(row, cases=kept_cases, combos=kept_combos) for row in items]
    seen: set[tuple[str | None, str | None, str, str | None]] = set()
    for row in rows:
        key = (row.area, row.joint, row.case.case, row.case.step)
        if key in seen:
            _bad(_SOIL_TOOL, "items", f"the (area, joint, case, step) key is not unique: {key!r}")
        seen.add(key)
    pressures = [row.pressure_kpa for row in rows]
    return SafeSoilPressures(
        source_table=_SOURCE_TAG,
        sign_convention="host_unconfirmed/1",
        field_map_status="reference",
        rows=rows,
        summary=SafeSoilPressureSummary(
            count=len(rows),
            min_kpa=min(pressures) if pressures else None,
            max_kpa=max(pressures) if pressures else None,
        ),
    )


async def read_base_reactions(
    call: HostCall,
    ids: IdSource,
    *,
    cases: list[str],
    combos: list[str],
    page_limit: int = _SERVER_PAGE_LIMIT,
) -> BaseReactions:
    """Base reactions for the explicit case list with the host centroid as evidence (AC21)."""
    kept_cases, kept_combos = _checked_selection(_BASE_TOOL, cases, combos)
    items, data = await _paged_data(
        call,
        ids,
        _BASE_TOOL,
        {"load_cases": kept_cases, "load_combinations": kept_combos},
        page_limit,
    )
    return BaseReactions(
        moment_reference="host_unconfirmed/1",
        centroid_x_mm=_num(data.get("centroid_x_mm"), field="centroid_x_mm", tool=_BASE_TOOL),
        centroid_y_mm=_num(data.get("centroid_y_mm"), field="centroid_y_mm", tool=_BASE_TOOL),
        rows=[map_base_row(row, cases=kept_cases, combos=kept_combos) for row in items],
    )


async def read_joint_reactions(
    call: HostCall,
    ids: IdSource,
    *,
    cases: list[str],
    combos: list[str],
    joint: str | None = None,
    group: str | None = None,
    page_limit: int = _SERVER_PAGE_LIMIT,
) -> JointReactions:
    """Joint reactions for the explicit case list in global axes (AC21)."""
    kept_cases, kept_combos = _checked_selection(_JOINT_TOOL, cases, combos)
    arguments: dict[str, Any] = {"load_cases": kept_cases, "load_combinations": kept_combos}
    if joint is not None:
        arguments["joint"] = joint
    if group is not None:
        arguments["group"] = group
    items, _ = await _paged_data(call, ids, _JOINT_TOOL, arguments, page_limit)
    return JointReactions(
        axes="global",
        rows=[map_joint_row(row, cases=kept_cases, combos=kept_combos) for row in items],
    )
