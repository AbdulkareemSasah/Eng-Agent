"""IDEA unit header (plan 0020 T3b; spec 0020 AC13, section 4.6)."""

import math

from eng_contract.units import convert

from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist


def test_declared_units_and_status() -> None:
    """AC13: the header declares boundary kN, kN.m, mm, MPa, deg with the exact section 4.6 factors
    (1000, 1000, 1000, 1000000, 180/pi), and every declared read carries status `declared`."""
    allowlist = idea_statica_mcp_allowlist()

    scales = [(s.quantity, s.boundary_unit, s.internal_unit, s.factor) for s in allowlist.unit_scale]
    assert scales == [
        ("force", "kN", "N", 1000.0),
        ("moment", "kN.m", "N.m", 1000.0),
        ("length", "mm", "m", 1000.0),
        ("stress", "MPa", "Pa", 1000000.0),
        ("angle", "deg", "rad", 180.0 / math.pi),
    ]
    # Each declared factor is the contract conversion for its pair, in the server constant's direction
    # (host/units.py: N_PER_KN and PA_PER_MPA count internal per boundary unit; MM_PER_M and DEG_PER_RAD
    # count boundary units per internal unit).
    by_quantity = {s.quantity: s for s in allowlist.unit_scale}
    assert convert(1.0, "kN", "N") == by_quantity["force"].factor
    assert convert(1.0, "kN.m", "N.m") == by_quantity["moment"].factor
    assert convert(1.0, "m", "mm") == by_quantity["length"].factor
    assert convert(1.0, "MPa", "Pa") == by_quantity["stress"].factor
    assert convert(1.0, "rad", "deg") == by_quantity["angle"].factor

    rows = {(e.tool, e.field, e.unit, e.unit_status) for e in allowlist.units}
    assert rows == {
        ("idea_list_load_effects", "force", "kN", "declared"),
        ("idea_list_load_effects", "moment", "kN.m", "declared"),
        ("idea_get_connection", "force", "kN", "declared"),
        ("idea_get_connection", "moment", "kN.m", "declared"),
        ("idea_get_connection", "length", "mm", "declared"),
        ("idea_get_connection", "angle", "deg", "declared"),
        ("idea_list_materials", "stress", "MPa", "declared"),
    }
    assert all(entry.unit_status == "declared" for entry in allowlist.units)  # missing nowhere (IG-1 closed)

    header = allowlist.descriptor("idea_list_load_effects").unit_header
    assert {(e.field, e.unit, e.unit_status) for e in header} == {
        ("force", "kN", "declared"),
        ("moment", "kN.m", "declared"),
    }
    # The declaration holds on both route loads (the named reads serve on both routes).
    for route in ("legacy21", "rest"):
        routed = idea_statica_mcp_allowlist(route)
        assert routed.descriptor("idea_list_load_effects").unit_header == header
        assert routed.unit_scale == allowlist.unit_scale
