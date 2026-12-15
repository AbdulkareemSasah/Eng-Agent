"""Contract tests of the idea-statica-mcp allowlist against the pinned coverage (plan 0020 T3a; spec 0020 AC2, AC3)."""

import json
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "idea_statica"
SCHEMAS = FAKE / "schemas.json"
ROUTES = {"legacy21": ("21",), "rest": ("24", "26")}  # route -> coverage versions it stands for


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (reviewed data, fake source)."""
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_against_coverage() -> None:
    """AC2: served, unsupported and not-served classes partition the 51 registered names per version."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    documented = {tool["name"]: tool for tool in _documented()["tools"]}
    assert len(documented) == 51
    for route, majors in ROUTES.items():
        allowlist = idea_statica_mcp_allowlist(route)
        served = set(allowlist.tool_names)
        unsupported = {entry.tool for entry in allowlist.unsupported if route in entry.routes}
        not_served = {entry.tool for entry in allowlist.not_served if route in entry.routes}
        assert served.isdisjoint(unsupported)
        assert served.isdisjoint(not_served)
        assert unsupported.isdisjoint(not_served)
        assert served | unsupported | not_served == set(documented)
        for major in majors:
            implemented = {name for name, tool in documented.items() if tool["support"][major] == "implemented"}
            unsupported_by_server = {
                name for name, tool in documented.items() if tool["support"][major] == "unsupported"
            }
            assert implemented - not_served == served
            assert unsupported_by_server - not_served == unsupported
            for name in unsupported:
                assert documented[name]["unsupported_reason"][major] in {
                    entry.reason for entry in allowlist.unsupported if entry.tool == name
                }
        assert not_served == {name for name, tool in documented.items() if tool["toolset"] == "view"}


def test_fingerprint_from_coverage() -> None:
    """AC3: the pinned per-route fingerprint is tool_list_fingerprint over that route's served schemas."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    documented = {tool["name"]: tool for tool in _documented()["tools"]}
    full = idea_statica_mcp_allowlist()
    assert full.sasaah_commit == "5c154b5ae0a8c4c2052a2f7662b98c3c0a6c2ce1"
    for route, majors in ROUTES.items():
        allowlist = idea_statica_mcp_allowlist(route)
        schemas = {name: documented[name]["input_schema"] for name in allowlist.tool_names}
        assert tool_list_fingerprint(schemas) == allowlist.tool_fingerprint
        assert allowlist.route_fingerprint[route] == allowlist.tool_fingerprint
        assert majors  # both rest versions share the served set checked above
    union = {tool.name for tool in full.tools}
    union_schemas = {name: documented[name]["input_schema"] for name in union}
    assert tool_list_fingerprint(union_schemas) == full.fingerprint["IDEA"]
    assert full.tool_fingerprint == full.fingerprint["IDEA"]
