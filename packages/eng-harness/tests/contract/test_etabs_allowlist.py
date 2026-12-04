"""Contract tests of the synthetic etabs-mcp fake (plan 0016 T2; spec 0016 AC18)."""

import json
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE = PACKAGE_ROOT / "tests" / "fakes" / "etabs_mcp"
SCHEMAS = FAKE / "schemas.json"


def _documented() -> dict[str, Any]:
    """The documented schemas at the pinned commit (plan 0016 section 4.9, reviewed data)."""
    raw = json.loads(SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_fake_schemas_match_documented() -> None:
    """AC18: the fake's tool list equals the documented schemas for every allowlisted tool.

    The documented copy carries the pinned commit, serves exactly the allowlisted
    tool names, and its tool-list fingerprint equals the pinned one.
    """
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
    from eng_harness.servers._buildcheck import tool_list_fingerprint

    documented = _documented()
    allowlist = etabs_mcp_allowlist()
    assert documented["etabs_mcp_commit"] == allowlist.sasaah_commit
    schemas = {tool["name"]: tool["input_schema"] for tool in documented["tools"]}
    assert set(schemas) == set(allowlist.tool_names)
    assert tool_list_fingerprint(schemas) == allowlist.tool_fingerprint
