"""SAP2000 result readers and host design runs and results (plan 0018 T6; spec 0018 AC18, AC19).

The readers take a case/combo selection plus paging and map the suffixed server replies to their
kinds in canonical units through `eng_contract.units`, never by hand: joint reactions become
`forces.joint_reactions/1`, frame forces become `forces.member_end/1` (`host_local/1`, rows keep
`station` and `step_type`), base reactions become `harness.base_reactions/1`
(`host_unconfirmed/1`). The server applies the requested selection and restores its hidden original
afterwards; the adapter passes the selection and never changes the saved one otherwise. Design runs
and results for steel and concrete stay raw host output (`harness.csi_design_run/1` and
`harness.csi_design_results/1`), never a verdict; concrete results for named non-beam frames stay
`NotImplementedGap` (SP-3) and other design kinds are refused before any call until a workflow names
them. `sap_list_design_combinations` feeds the combo names. Units convert from the suffixed fields
(`_kN`, `_kNm`, `_mm`); step numbers have no neutral home and stay out while step types ride the
case reference. Errors: `NOT_SUPPORTED_BY_VERSION` for an unwired design kind, the SP-3 gap for
named concrete results, the session-path mapping of `_errors` for failure replies (`LIMIT_EXCEEDED`
keeps the received count), and `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without its rows.
"""

import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import wraps
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.kinds.forces import JointReactions, MemberEnd
from eng_contract.mcp import extract_raw_reply
from eng_contract.units import UnitError, convert
from pydantic import BaseModel, ConfigDict

from eng_harness._kinds import BaseReactions
from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.errors import NotImplementedGap
from eng_harness.kinds.csi import CsiDesignRun, CsiRows
from eng_harness.servers import CallEffect

__all__ = ["DesignCombination", "DesignCombinations", "SapMcpResults"]

_PAGE_LIMIT = 5000  # the server maximum (service/read.py MAX_LIMIT): page to the end with short pages

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result in JSON mode (`model_dump(by_alias=True, mode="json")`)."""

_WIRED_DESIGN = frozenset({"steel", "concrete"})
"""Design kinds wired in v1 (spec 0018 section 4.7); any other kind is refused before any call."""

_CONCRETE_GAP = "concrete design results for frames that are not beams are not implemented"
"""Gap SP-3 (spec 0018 section 4.13): concrete results stay a gap until the recorded row check."""

_JOINT_FIELDS = {
    "FX_kN": ("f1_kN", "kN"),
    "FY_kN": ("f2_kN", "kN"),
    "FZ_kN": ("f3_kN", "kN"),
    "MX_kNm": ("m1_kNm", "kN.m"),
    "MY_kNm": ("m2_kNm", "kN.m"),
    "MZ_kNm": ("m3_kNm", "kN.m"),
}
"""Contract field to (host key, canonical unit) for joint reactions."""

_FRAME_FIELDS = {
    "P_kN": ("p_kN", "kN"),
    "V2_kN": ("v2_kN", "kN"),
    "V3_kN": ("v3_kN", "kN"),
    "T_kNm": ("t_kNm", "kN.m"),
    "M2_kNm": ("m2_kNm", "kN.m"),
    "M3_kNm": ("m3_kNm", "kN.m"),
}
"""Contract field to (host key, canonical unit) for member-end forces."""

_BASE_FIELDS = {
    "FX_kN": ("fx_kN", "kN"),
    "FY_kN": ("fy_kN", "kN"),
    "FZ_kN": ("fz_kN", "kN"),
    "MX_kNm": ("mx_kNm", "kN.m"),
    "MY_kNm": ("my_kNm", "kN.m"),
    "MZ_kNm": ("mz_kNm", "kN.m"),
}
"""Contract field to (host key, canonical unit) for base reactions."""


class DesignCombination(BaseModel):
    """One design combination with its selection state, as the host reports it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    strength_selected: bool
    deflection_selected: bool
    supports_deflection: bool
    design_kind: str


class DesignCombinations(BaseModel):
    """`sap_list_design_combinations` as read: the combo names feeding the design runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    design_kind: str
    items: list[DesignCombination]


def _bad_reply(field: str, received: object, message: str = "") -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR,
        message or f"the host reply field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _mapped[**P, R](mapper: Callable[P, R]) -> Callable[P, R]:
    """`mapper` with a missing or unusable reply value raised as `UNEXPECTED_REPLY`, no bare error."""

    @wraps(mapper)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return mapper(*args, **kwargs)
        except ContractError as error:
            if isinstance(error, UnitError):
                _bad_reply("rows", None, f"{mapper.__name__}: a host value is not a finite number")
            raise
        except KeyError as error:
            _bad_reply("rows", None, f"{mapper.__name__}: the host reply has no field {error.args[0]}")
        except AttributeError, TypeError, ValueError:  # a row that is no object; pydantic's error is a ValueError
            _bad_reply("rows", None, f"{mapper.__name__}: a value of the host reply cannot be mapped")

    return run


def _num(value: object, *, field: str) -> float:
    """A host quantity as a finite float: bools and non-numbers are not quantities, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        _bad_reply(field, value)
    if not math.isfinite(value):
        _bad_reply(field, value)
    return float(value)


def _scaled(row: Mapping[str, Any], fields: Mapping[str, tuple[str, str]]) -> dict[str, float]:
    """The contract `fields` of `row` in the canonical unit each field names; missing keys raise."""
    return {name: convert(_num(row[key], field=key), unit, unit) for name, (key, unit) in fields.items()}


def _case(name: str, combos: Sequence[str], step_type: str) -> dict[str, Any]:
    """The case reference: a combination when the row's case was requested as a combo, else a case."""
    return {
        "case": name,
        "case_type": "load_combination" if name in combos else "load_case",
        "step": step_type,
    }


def _wired_design_kind(design_kind: str) -> str:
    """The design kind when steel or concrete; `NOT_SUPPORTED_BY_VERSION` before any call otherwise."""
    if design_kind not in _WIRED_DESIGN:
        raise ContractError(
            ErrorCode.NOT_SUPPORTED_BY_VERSION,
            f"Design kind {design_kind} is not supported by this version.",
            retryable=False,
        )
    return design_kind


def _concrete_gap(design_kind: str, names: Sequence[str] | None, target: str) -> None:
    """`NotImplementedGap` (SP-3) for concrete results filtered to members, whose beam-ness is unknown."""
    if design_kind == "concrete" and (names is not None or target != "object"):
        raise NotImplementedGap(_CONCRETE_GAP, evidence=("SP-3",))


@_mapped
def _item_rows(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `items` of a paged result reply; `UNEXPECTED_REPLY` for any other shape."""
    return [dict(row) for row in data["items"]]


@_mapped
def _joint_reactions(rows: list[dict[str, Any]], combos: Sequence[str]) -> JointReactions:
    """`forces.joint_reactions/1` from the suffixed rows, in global axes with canonical units."""
    return JointReactions.model_validate(
        {
            "axes": "global",
            "rows": [
                {
                    "joint": row["obj"],
                    "case": _case(row["load_case"], combos, row["step_type"]),
                    **_scaled(row, _JOINT_FIELDS),
                }
                for row in rows
            ],
        }
    )


@_mapped
def _member_forces(rows: list[dict[str, Any]], combos: Sequence[str]) -> MemberEnd:
    """`forces.member_end/1` (`host_local/1`): rows keep the object station and the step type."""
    return MemberEnd.model_validate(
        {
            "sign_convention": "host_local/1",
            "rows": [
                {
                    "member": row["obj"],
                    "case": _case(row["load_case"], combos, row["step_type"]),
                    "end": None,
                    "station_mm": convert(_num(row["obj_sta_mm"], field="obj_sta_mm"), "mm", "mm"),
                    **_scaled(row, _FRAME_FIELDS),
                }
                for row in rows
            ],
        }
    )


@_mapped
def _base_reactions(rows: list[dict[str, Any]], combos: Sequence[str]) -> BaseReactions:
    """`harness.base_reactions/1` (`host_unconfirmed/1`): the centroid has no neutral home."""
    return BaseReactions.model_validate(
        {
            "moment_reference": "host_unconfirmed/1",
            "rows": [
                {
                    "case": _case(row["load_case"], combos, row["step_type"]),
                    **_scaled(row, _BASE_FIELDS),
                }
                for row in rows
            ],
        }
    )


@_mapped
def _design_combos(design_kind: str, rows: list[dict[str, Any]]) -> DesignCombinations:
    """The combo names and selection state of one design family; `UNEXPECTED_REPLY` for other shapes."""
    return DesignCombinations(
        design_kind=design_kind,
        items=[
            DesignCombination(
                name=row["name"],
                strength_selected=row["strength_selected"],
                deflection_selected=row["deflection_selected"],
                supports_deflection=row["supports_deflection"],
                design_kind=row["design_kind"],
            )
            for row in rows
        ],
    )


@_mapped
def _design_run(data: Mapping[str, Any]) -> CsiDesignRun:
    """`harness.csi_design_run/1`: the host's run reply as it is, never a verdict."""
    return CsiDesignRun(reply=dict(data))


@_mapped
def _design_results(rows: list[dict[str, Any]]) -> CsiRows:
    """`harness.csi_design_results/1`: the host's raw program rows, never a verdict."""
    return CsiRows(rows=[dict(row) for row in rows])


_DETAIL_FIELDS = ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
"""ErrorDetail fields carried onto the raised `ContractError`, as in `_session_ops`."""


class SapMcpResults:
    """Result readers and design runs through `call` on the single role of the sap2000-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        self._call = call
        self._ids = ids

    async def joint_reactions(
        self,
        *,
        cases: Sequence[str] | None = None,
        combos: Sequence[str] | None = None,
        names: Sequence[str] | None = None,
        objects: Sequence[str] | None = None,
        steps: Sequence[float] | None = None,
        step_types: Sequence[str] | None = None,
    ) -> JointReactions:
        """`forces.joint_reactions/1` for the selection; the server restores its own selection after."""
        wanted = list(combos or [])
        data = await self._paged(
            "sap_get_joint_reactions",
            _selection(
                cases=cases,
                combos=wanted,
                names=names,
                objects=objects,
                steps=steps,
                step_types=step_types,
            ),
            CallEffect.READ,
        )
        return _joint_reactions(data, wanted)

    async def frame_forces(
        self,
        *,
        cases: Sequence[str] | None = None,
        combos: Sequence[str] | None = None,
        names: Sequence[str] | None = None,
        objects: Sequence[str] | None = None,
        steps: Sequence[float] | None = None,
        step_types: Sequence[str] | None = None,
    ) -> MemberEnd:
        """`forces.member_end/1` (`host_local/1`) for the selection; rows keep station and step type."""
        wanted = list(combos or [])
        data = await self._paged(
            "sap_get_frame_forces",
            _selection(
                cases=cases,
                combos=wanted,
                names=names,
                objects=objects,
                steps=steps,
                step_types=step_types,
            ),
            CallEffect.READ,
        )
        return _member_forces(data, wanted)

    async def base_reactions(
        self,
        *,
        cases: Sequence[str] | None = None,
        combos: Sequence[str] | None = None,
        names: Sequence[str] | None = None,
        objects: Sequence[str] | None = None,
        steps: Sequence[float] | None = None,
        step_types: Sequence[str] | None = None,
    ) -> BaseReactions:
        """`harness.base_reactions/1` (`host_unconfirmed/1`) for the selection."""
        wanted = list(combos or [])
        data = await self._paged(
            "sap_get_base_reactions",
            _selection(
                cases=cases,
                combos=wanted,
                names=names,
                objects=objects,
                steps=steps,
                step_types=step_types,
            ),
            CallEffect.READ,
        )
        return _base_reactions(data, wanted)

    async def design_combos(self, design_kind: str) -> DesignCombinations:
        """The combo names and selection state of one wired design family, paged to the end."""
        kind = _wired_design_kind(design_kind)
        return _design_combos(
            kind, await self._paged("sap_list_design_combinations", {"design_kind": kind}, CallEffect.READ)
        )

    async def run_design(self, design_kind: str, *, wait: bool = True) -> CsiDesignRun:
        """Run the design of one wired family on the `long` class; raw host output, never a verdict."""
        kind = _wired_design_kind(design_kind)
        data = await self._data(
            "sap_run_design",
            {"op_id": self._ids.new_ulid(), "design_kind": kind, "wait": wait},
            CallEffect.WRITE,
        )
        return _design_run(data)

    async def design_results(
        self,
        design_kind: str,
        *,
        names: Sequence[str] | None = None,
        target: str = "object",
    ) -> CsiRows:
        """Raw design rows of one wired family; named concrete members stay `NotImplementedGap` (SP-3)."""
        kind = _wired_design_kind(design_kind)
        _concrete_gap(kind, names, target)
        data = await self._paged(
            "sap_get_design_results",
            {
                "design_kind": kind,
                "names": None if names is None else list(names),
                "target": target,
            },
            CallEffect.READ,
        )
        return _design_results(data)

    async def _data(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """The `data` section of a success reply; errors raise through the session-path mapping."""
        raw = await self._call(tool, arguments, effect)
        reply: ErrorReply | None = parse_sap_error_reply(raw)
        if reply is not None:
            detail = SapErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id="")
            extra = {name: getattr(detail, name) for name in _DETAIL_FIELDS if getattr(detail, name) is not None}
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
        body = extract_raw_reply(raw)
        data = body.json_texts[0] if len(body.json_texts) == 1 else None
        if len(body.texts) != 1 or body.other_blocks or not isinstance(data, dict):
            _bad_reply(tool, None, f"{tool}: the host reply is not a success")
        if data.get("ok") is not True:
            _bad_reply(tool, data.get("ok"), f"{tool}: the host reply is not a success")
        sections = data.get("data")
        summary = data.get("summary")
        if not isinstance(sections, dict) or not isinstance(summary, dict):
            _bad_reply(tool, None, f"{tool}: the host reply has no data section")
        return sections

    async def _paged(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> list[dict[str, Any]]:
        """Every page to a short one; a `LIMIT_EXCEEDED` keeps the count received so far."""
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            try:
                items = _item_rows(
                    await self._data(tool, {**arguments, "offset": offset, "limit": _PAGE_LIMIT}, effect)
                )
            except ContractError as error:
                if error.detail.code is not ErrorCode.LIMIT_EXCEEDED:
                    raise
                raise ContractError(
                    ErrorCode.LIMIT_EXCEEDED,
                    f"{tool} exceeded its page limit after {len(rows)} received rows",
                    received=len(rows),
                ) from error
            rows.extend(items)
            if len(items) < _PAGE_LIMIT:
                return rows
            offset += len(items)


def _selection(
    *,
    cases: Sequence[str] | None,
    combos: Sequence[str] | None,
    names: Sequence[str] | None,
    objects: Sequence[str] | None,
    steps: Sequence[float] | None,
    step_types: Sequence[str] | None,
) -> dict[str, Any]:
    """The case/combo selection the server applies and restores; every list defaults to empty."""
    return {
        "cases": list(cases or []),
        "combos": list(combos or []),
        "names": list(names or []),
        "objects": list(objects or []),
        "steps": list(steps or []),
        "step_types": list(step_types or []),
    }
