"""IDEA StatiCa adapter gap registry (plan 0020 T6; spec 0020 section 4.4, AC2).

Purpose: the `NotImplementedGap` entries for version-unsupported refusals, read from the pinned
allowlist's unsupported table (the server coverage `gaps.toml` reasons at the pinned commit), so a
refusal names the same reason the allowlist refusal (`refuse_tool` in the package `__init__`) carries
as a contract error. Nothing is sent to the host for a gap tool. Units: none.

The one harness-side gap with no server entry is the ETABS-to-IDEA sign/axis conversion for
`idea_set_load_effects`: the server stores declared member-local forces as given, with no sign
flip (`idea-statica-mcp@5c154b5:tools/edit.py`, `LoadEffectItem` field descriptions), and no
document states a conversion from ETABS member-end rows to IDEA member-local rows for that tool.
The load builder therefore sends forces unchanged and refuses any plan that asks for a conversion
with `raise_sign_conversion_gap` (plan 0020 T7a).
"""

from typing import NoReturn

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.errors import NotImplementedGap

__all__ = [
    "SIGN_CONVERSION_GAP_ID",
    "SIGN_CONVERSION_GAP_MESSAGE",
    "gap_reason",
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


def raise_sign_conversion_gap() -> NoReturn:
    """Refuse a requested ETABS-to-IDEA sign/axis conversion (gap IG-2S); nothing is sent."""
    raise NotImplementedGap(SIGN_CONVERSION_GAP_MESSAGE, evidence=(SIGN_CONVERSION_GAP_ID,))
