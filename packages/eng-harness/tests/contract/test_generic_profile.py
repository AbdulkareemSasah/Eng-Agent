"""Contract test of the synthetic generic-mcp fake (plan 0022 T2; spec 0022 AC14).

The fake under `tests/fakes/generic_mcp/` is driven by the test profile in the
same folder: its tool list is generated from the profile's declared schemas, so
its fingerprint equals the profile's pinned one. It imports no server code and
runs on Linux and Windows.
"""

import json
from pathlib import Path
from typing import Any

from fakes.generic_mcp import server as fake_server

from eng_harness.adapters.generic_mcp import load_profile
from eng_harness.servers._buildcheck import tool_list_fingerprint

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "generic_mcp"
PROFILE = FAKE / "profile.toml"
SCHEMAS = FAKE / "schemas.json"


def _documented() -> dict[str, Any]:
    """The declared schemas the test profile pins (the sibling `schemas.json`)."""
    assert SCHEMAS.is_file(), "the T2 fake ships its declared schemas at tests/fakes/generic_mcp/schemas.json"
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_fake_schemas_match_profile() -> None:
    """AC14: the fake's tool list equals the test profile's declared schemas.

    The profile carries the third-party pin variant (the version only) with a
    synthetic fingerprint source, serves exactly the declared tool names, and
    its tool-list fingerprint equals the pinned one.
    """
    profile = load_profile(PROFILE.read_text(encoding="utf-8"), "profile.toml")
    assert profile.fingerprint_source == "synthetic"
    assert profile.build.version == "0.1.0"
    documented = _documented()
    schemas = {tool["name"]: tool["input_schema"] for tool in documented["tools"]}
    assert set(schemas) == {tool.name for tool in profile.tools}
    assert set(fake_server.TOOLS) == set(schemas)
    for name, schema in schemas.items():
        assert fake_server.TOOLS[name] == schema
    assert tool_list_fingerprint(schemas) == profile.fingerprint
