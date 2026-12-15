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
from eng_harness.adapters.generic_mcp._profile import path_like_params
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


def test_dxf_profile_declares_every_path_parameter() -> None:
    """B-990 (spec 0022 section 4.7): every path-like parameter of a profiled dxf tool is declared.

    The rule runs against the documented schemas snapshot and the packaged dxf profile, so a
    profile/schema drift (a new path argument on a profiled tool, or a stale declaration) fails here
    instead of reaching a live server ungated.
    """
    packaged = (
        PACKAGE_ROOT / "src" / "eng_harness" / "adapters" / "generic_mcp" / "profiles" / "dxf_mcp.toml"
    )
    profile = load_profile(packaged.read_text(encoding="utf-8"), "dxf_mcp.toml")
    documented = json.loads((PACKAGE_ROOT / "tests" / "contract" / "dxf_mcp_schemas.json").read_text(encoding="utf-8"))
    schemas = {tool["name"]: tool["input_schema"] for tool in documented["tools"]}
    for tool in profile.tools:
        detected = path_like_params(schemas[tool.name])
        assert set(detected) == set(tool.path_params), f"{tool.name}: detected {detected}, declared {tool.path_params}"
    # The known path-taking tools, against the snapshot at the pinned commit.
    assert profile.descriptor("dxf_open_drawing").path_params == ("path",)
    assert set(profile.descriptor("dxf_export_dwg").path_params) == {"dxf_path", "output_path"}
    assert profile.descriptor("dxf_export_pdf").path_params == ("output_path",)
    assert set(profile.descriptor("dxf_import_dwg").path_params) == {"path", "output_path"}
    assert profile.descriptor("dxf_save_drawing_as").path_params == ("path",)
    assert profile.descriptor("dxf_add_entities").path_params == ("style_profile",)


def test_fake_session_table_matches_profile() -> None:
    """AC17: the fake's `[session]` table names its profiled session tools; it adds no tools, so the
    pinned fingerprint over the tool schemas is unchanged by the table (spec 0022 section 4.10)."""
    profile = load_profile(PROFILE.read_text(encoding="utf-8"), "profile.toml")
    assert profile.session is not None
    session = profile.session
    by_name = {tool.name: tool for tool in profile.tools}
    assert by_name[session.open_tool].kind == "session"
    assert by_name[session.save_as_tool].kind == "session"
    assert by_name[session.status_tool].effect == "read"
    assert by_name[session.check_tool].effect == "read"
    assert session.import_tool is not None
    assert by_name[session.import_tool].effect == "write"
    assert session.close_tool in by_name
    assert session.units_param == "drawing_units"
    assert (session.native_extensions, session.import_extensions) == ((".dxf",), (".dwg",))
