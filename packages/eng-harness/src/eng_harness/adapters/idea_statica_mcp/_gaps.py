"""IDEA StatiCa adapter gap registry (plan 0020 T6; spec 0020 section 4.4, AC2).

Purpose: the `NotImplementedGap` entries for version-unsupported refusals, read from the pinned
allowlist's unsupported table (the server coverage `gaps.toml` reasons at the pinned commit), so a
refusal names the same reason the allowlist refusal (`refuse_tool` in the package `__init__`) carries
as a contract error. Nothing is sent to the host for a gap tool. Units: none.

The harness-side gaps with no server entry concern the ETABS-to-IDEA load correspondence for
`idea_set_load_effects`: the server stores declared member-local forces as given, with no sign
flip (`idea-statica-mcp@5c154b5:tools/edit.py`, `LoadEffectItem` field descriptions), and no
document states a conversion from ETABS member-end rows to IDEA member-local rows for that tool.
The packaged load map is therefore `owner-unconfirmed` (spec 0020 IG-2, section 12 L4): the
production builder refuses to map `forces.member_end/1` components onto IDEA fields with it and
raises the IG-2 gap (`raise_load_map_gap`). A plan that asks for a sign/axis conversion is refused
with `raise_sign_conversion_gap` (IG-2S, plan 0020 T7a).
"""

from typing import NoReturn

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.errors import NotImplementedGap

__all__ = [
    "LOAD_MAP_GAP_ID",
    "LOAD_MAP_GAP_MESSAGE",
    "SIGN_CONVERSION_GAP_ID",
    "SIGN_CONVERSION_GAP_MESSAGE",
    "gap_reason",
    "raise_load_map_gap",
    "raise_sign_conversion_gap",
    "refuse_tool",
    "unsupported_tools",
]

SIGN_CONVERSION_GAP_ID = "IG-2S"
"""Gap id of the undocumented ETABS-to-IDEA sign/axis conversion (spec 0020 section 11, IG-2 in part)."""

SIGN_CONVERSION_GAP_MESSAGE = (
    "ETABS member-end to IDEA member-local sign/axis conversion for idea_set_load_effects is not "
    "documented: the server stores declared forces as given (no sign flip)"
)


def gap_reason(tool: str, allowlist: Allowlist) -> str | None:
    """The recorded refusal reason for `tool` on this allowlist load, or `None` when it has none."""
    route = allowlist.route
    for entry in allowlist.unsupported:
        if entry.tool == tool and (route is None or route in entry.routes):
            return entry.reason
    for view_entry in allowlist.not_served:
        if view_entry.tool == tool and (route is None or route in view_entry.routes):
            return view_entry.reason
    return None


def unsupported_tools(allowlist: Allowlist) -> tuple[str, ...]:
    """Every tool this load refuses as version-unsupported or not served, in allowlist order."""
    route = allowlist.route
    names: list[str] = [entry.tool for entry in allowlist.unsupported if route is None or route in entry.routes]
    names += [entry.tool for entry in allowlist.not_served if route is None or route in entry.routes]
    return tuple(dict.fromkeys(names))


def refuse_tool(tool: str, allowlist: Allowlist) -> NoReturn:
    """Raise `NotImplementedGap` for a version-unsupported `tool`; `KeyError` when none is recorded.

    The gap carries the coverage reason verbatim as its message and the tool name as evidence.
    """
    reason = gap_reason(tool, allowlist)
    if reason is None:
        raise KeyError(tool)
    raise NotImplementedGap(f"{tool}: {reason}", evidence=(tool,))


LOAD_MAP_GAP_ID = "IG-2"
"""Gap id of the owner-unconfirmed ETABS-to-IDEA component correspondence (spec 0020 IG-2, section 12 L4)."""

LOAD_MAP_GAP_MESSAGE = (
    "ETABS forces.member_end/1 to IDEA member-local component correspondence is owner-unconfirmed "
    "(spec 0020 IG-2, section 12 L4): no document states that P_kN, V2_kN, V3_kN, T_kNm, M2_kNm, "
    "M3_kNm map unchanged onto n_kN, qy_kN, qz_kN, mx_kNm, my_kNm, mz_kNm, and the owner must "
    "confirm it in the section 12 L4 live check before production loads are mapped"
)


def raise_load_map_gap() -> NoReturn:
    """Refuse mapping `forces.member_end/1` components with an unconfirmed load map (gap IG-2, L4)."""
    raise NotImplementedGap(LOAD_MAP_GAP_MESSAGE, evidence=(LOAD_MAP_GAP_ID,))


def raise_sign_conversion_gap() -> NoReturn:
    """Refuse a requested ETABS-to-IDEA sign/axis conversion (gap IG-2S); nothing is sent."""
    raise NotImplementedGap(SIGN_CONVERSION_GAP_MESSAGE, evidence=(SIGN_CONVERSION_GAP_ID,))
