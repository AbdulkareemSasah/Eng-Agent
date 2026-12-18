"""IDEA unit header (plan 0020 T3b; spec 0020 AC13, section 4.6)."""

import math

from eng_contract.units import convert
from pydantic import JsonValue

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


def test_read_back_loads_canonical() -> None:
    """AC13/AC8: read-back segments map to canonical kN / kN.m; tolerance comes from the basis."""
    from eng_contract.kinds.basis import BasisField, DesignBasis

    from eng_harness.adapters.idea_statica_mcp import _loads as loads
    from eng_harness.adapters.idea_statica_mcp._replies import parse_loads
    from eng_harness.adapters.idea_statica_mcp._tools import LoadEffectItem

    page = parse_loads(
        {
            "items": [
                {
                    "name": "LE1",
                    "id": None,
                    "active": True,
                    "segments": [
                        {
                            "member_id": 7,
                            "position": 0,
                            "nx_kN": 10.0,
                            "vy_kN": 1.0,
                            "vz_kN": -2.0,
                            "mx_kNm": 0.5,
                            "my_kNm": 3.0,
                            "mz_kNm": -4.0,
                        }
                    ],
                    "connection_id": "00000000-0000-0000-0000-000000000001",
                    "connection_name": "synthetic-connection",
                    "segment_count": 1,
                }
            ],
            "total": 1,
            "offset": 0,
            "limit": 200,
            "has_more": False,
        }
    )
    canonical = loads.canonical_effects(page)
    assert canonical[0]["name"] == "LE1"
    segment = canonical[0]["segments"][0]
    # Read-back vocabulary (nx/vy/vz) becomes the requested canonical vocabulary, values unchanged.
    assert segment == {
        "member_id": 7,
        "position": 0,
        "n_kN": 10.0,
        "qy_kN": 1.0,
        "qz_kN": -2.0,
        "mx_kNm": 0.5,
        "my_kNm": 3.0,
        "mz_kNm": -4.0,
    }

    item = LoadEffectItem(
        connection_id="00000000-0000-0000-0000-000000000001",
        load_effect_name="LE1",
        member_id=7,
        position=0,
        n_kN=10.0,
        qy_kN=1.0,
        qz_kN=-2.0,
        mx_kNm=0.5,
        my_kNm=3.0,
        mz_kNm=-4.0,
    )
    assert loads.compare_readback([item], page, tolerance_ratio=0.001, connection_id=item.connection_id) == []
    mismatched = loads.compare_readback([item], page, tolerance_ratio=0.0, connection_id=item.connection_id)
    assert [issue.code for issue in mismatched] == ["READBACK_UNAVAILABLE"]

    def _basis(value: JsonValue, *, confirmed: bool = True) -> DesignBasis:
        return DesignBasis(
            template=None,
            fields={
                "checks.readback_relative_tolerance_ratio": BasisField(
                    value=value,
                    unit="1",
                    source="engineer:test@2026-01-01T00:00:00.000Z",
                    confirmed=confirmed,
                    citation=None,
                )
            },
        )

    assert loads.readback_tolerance(_basis(0.002)) == 0.002
    assert loads.readback_tolerance(_basis(0.002, confirmed=False)) is None
    assert loads.readback_tolerance(DesignBasis(template=None, fields={})) is None


def test_compare_readback_requested_zero_must_read_back_exactly_zero() -> None:
    """AC8: a requested zero reads back only as exact zero; specs define no absolute tolerance.

    A small non-zero read-back (1e-6, far inside the old invented ``ratio x 1`` scale) is a
    `READBACK_MISMATCH`, while the relative comparison for a non-zero request is unchanged.
    """
    from eng_harness.adapters.idea_statica_mcp import _loads as loads
    from eng_harness.adapters.idea_statica_mcp._replies import StaticaLoadPage, parse_loads
    from eng_harness.adapters.idea_statica_mcp._tools import LoadEffectItem

    connection_id = "00000000-0000-0000-0000-000000000001"

    def _item(n: float) -> LoadEffectItem:
        return LoadEffectItem(
            connection_id=connection_id,
            load_effect_name="LE1",
            member_id=7,
            position=0,
            n_kN=n,
            qy_kN=0.0,
            qz_kN=0.0,
            mx_kNm=0.0,
            my_kNm=0.0,
            mz_kNm=0.0,
        )

    def _page(n: float) -> StaticaLoadPage:
        return parse_loads(
            {
                "items": [
                    {
                        "name": "LE1",
                        "id": None,
                        "active": True,
                        "segments": [
                            {
                                "member_id": 7,
                                "position": 0,
                                "nx_kN": n,
                                "vy_kN": 0.0,
                                "vz_kN": 0.0,
                                "mx_kNm": 0.0,
                                "my_kNm": 0.0,
                                "mz_kNm": 0.0,
                            }
                        ],
                        "connection_id": connection_id,
                        "connection_name": "synthetic-connection",
                        "segment_count": 1,
                    }
                ],
                "total": 1,
                "offset": 0,
                "limit": 200,
                "has_more": False,
            }
        )

    zero = _item(0.0)
    assert loads.compare_readback([zero], _page(0.0), tolerance_ratio=0.01, connection_id=connection_id) == []
    tiny = loads.compare_readback([zero], _page(1e-6), tolerance_ratio=0.01, connection_id=connection_id)
    assert [issue.code for issue in tiny] == ["READBACK_MISMATCH"]
    assert "field n_kN reads 1e-06, requested 0.0" in tiny[0].message

    # Relative case unchanged: within ratio x |wanted| passes, beyond it mismatches.
    wanted = _item(10.0)
    assert loads.compare_readback([wanted], _page(10.005), tolerance_ratio=0.001, connection_id=connection_id) == []
    beyond = loads.compare_readback([wanted], _page(10.02), tolerance_ratio=0.001, connection_id=connection_id)
    assert [issue.code for issue in beyond] == ["READBACK_MISMATCH"]
