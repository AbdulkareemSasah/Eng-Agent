"""SAFE gap registry G1 to G9 (plan 0017 T3; spec 0017 AC22, section 11).

Every gap raises `NotImplementedGap` naming its gap id before anything is sent: host slab design
and punching output, views, F2K import, tendon loads, design-strip definition, the FE result
extras, the read extras, and the two process gaps. Later tasks never rewire gaps, they replace the
design cases only (plan 0017 T11). No units are involved.
"""

from collections.abc import Mapping
from typing import NoReturn

from eng_harness.errors import NotImplementedGap

__all__ = [
    "GAPS",
    "STEP_GAPS",
    "design_results",
    "design_strips",
    "f2k_import",
    "fe_results",
    "raise_gap",
    "read_extras",
    "refuse_step",
    "slab_design",
    "tendon_loads",
    "views",
]

GAPS: Mapping[str, str] = {
    "G1": (
        "host slab design run and punching or flexure output are not implemented"
        " (the server has no host_design toolset)"
    ),
    "G2": "views and capture are not implemented (the server has no view toolset)",
    "G3": "F2K import is not implemented (the server opens native .FDB models only)",
    "G4": "tendon loads are not implemented in v1 (the tendon write has no verified read-back)",
    "G5": "design-strip definition is not implemented in v1 (the strip write has no verified read-back)",
    "G6": (
        "FE results beyond soil pressures are not implemented"
        " (frame and area forces and stresses, strip forces, displacements)"
    ),
    "G7": "read extras are not implemented (joint connectivity, selection)",
    "G8": "no proof that a host call abandoned at a timeout has ended (long tools reconcile as unknown)",
    "G9": "operation on an untested server version is not implemented",
}
"""Gap id to message (spec 0017 section 11); a later task replaces the G1 cases only (plan 0017 T11)."""

STEP_GAPS: Mapping[str, str] = {
    "slab_design": "G1",
    "design_results": "G1",
    "views": "G2",
    "f2k_import": "G3",
    "tendon_loads": "G4",
    "design_strips": "G5",
    "fe_results": "G6",
    "read_extras": "G7",
}
"""Session step to gap id (spec 0017 sections 4.4 and 11); G8 and G9 have no step and raise directly."""


def raise_gap(gap_id: str) -> NoReturn:
    """Raise `NotImplementedGap` for `gap_id`; `KeyError` for an unknown gap identifier."""
    raise NotImplementedGap(GAPS[gap_id], evidence=(gap_id,))


def refuse_step(step: str) -> NoReturn:
    """Raise the `NotImplementedGap` wired to `step`; `KeyError` when none is wired."""
    raise_gap(STEP_GAPS[step])


def slab_design() -> NoReturn:
    """Refuse a host slab design run (gap G1, AC22); nothing is sent."""
    refuse_step("slab_design")


def design_results() -> NoReturn:
    """Refuse host punching or flexure output (gap G1, AC22); nothing is sent."""
    refuse_step("design_results")


def views() -> NoReturn:
    """Refuse views and capture (gap G2, AC22); nothing is sent."""
    refuse_step("views")


def f2k_import() -> NoReturn:
    """Refuse F2K import (gap G3, AC22); nothing is sent."""
    refuse_step("f2k_import")


def tendon_loads() -> NoReturn:
    """Refuse tendon loads (gap G4, AC22); nothing is sent."""
    refuse_step("tendon_loads")


def design_strips() -> NoReturn:
    """Refuse design-strip definition (gap G5, AC22); nothing is sent."""
    refuse_step("design_strips")


def fe_results() -> NoReturn:
    """Refuse FE results beyond soil pressures (gap G6, AC22); nothing is sent."""
    refuse_step("fe_results")


def read_extras() -> NoReturn:
    """Refuse the read extras (gap G7, AC22); nothing is sent."""
    refuse_step("read_extras")
