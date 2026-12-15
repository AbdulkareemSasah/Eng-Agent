"""Contract test of the dxf-mcp profile against the documented schemas (plan 0022 T6; spec 0022 AC13).

The snapshot `dxf_mcp_schemas.json` beside this file is the documented tool list of dxf-mcp at the pinned
commit (generated from the server's own tool registry, amendment B-870): every profiled entry must match it
on timeout class, effect, the `op_id` presence and the `confirm` need, and the profile's fingerprint must
be the tool-list fingerprint over the profiled schemas.
"""

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from eng_harness.adapters.generic_mcp._profile import check_profile_schemas, load_profile
from eng_harness.servers._buildcheck import tool_list_fingerprint

DXF_PROFILE = files("eng_harness.adapters.generic_mcp") / "profiles" / "dxf_mcp.toml"
SNAPSHOT = Path(__file__).with_name("dxf_mcp_schemas.json")


def _snapshot() -> dict[str, Any]:
    assert SNAPSHOT.is_file(), "the documented dxf-mcp schemas ship beside this contract test"
    raw = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_profile_schemas_match_documented() -> None:
    """AC13: every profiled entry equals the documented schema at the pinned commit, fingerprint included."""
    profile = load_profile(DXF_PROFILE.read_text(encoding="utf-8"), "dxf_mcp.toml")
    snapshot = _snapshot()
    assert snapshot["dxf_mcp_commit"] == profile.build.server_commit
    documented = {tool["name"]: tool for tool in snapshot["tools"]}
    schemas = {name: tool["input_schema"] for name, tool in documented.items()}
    for entry in profile.tools:
        assert entry.name in documented, f"{entry.name} is not in the documented tool list"
        tool = documented[entry.name]
        properties = tool["input_schema"].get("properties", {})
        assert entry.timeout_class == tool["timeout_class"], entry.name
        assert entry.effect == ("read" if tool["annotations"]["read_only"] else "write"), entry.name
        # Only writes carry an op_id_param: the read `dxf_reconcile_operation` takes its own `op_id`
        # (the id of the write to reconcile), which is not a declaration on the entry.
        if entry.effect == "write":
            assert (entry.op_id_param is not None) == ("op_id" in properties), entry.name
            if entry.op_id_param is not None:
                assert entry.op_id_param == "op_id", entry.name
        else:
            assert entry.op_id_param is None, entry.name
        if entry.effect == "write":
            expected_confirm = "approved" if "confirm" in properties else "never"
            assert entry.confirm == expected_confirm, entry.name
    check_profile_schemas(profile, schemas)
    profiled = {entry.name: schemas[entry.name] for entry in profile.tools}
    assert tool_list_fingerprint(profiled) == profile.fingerprint
