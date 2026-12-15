"""Server profiles of the generic MCP adapter (plan 0022 T1; spec 0022 AC1, AC2)."""

from importlib.resources import files

import pytest

from eng_harness.adapters.generic_mcp._profile import (
    GenericProfile,
    GenericProfileError,
    check_profile_schemas,
    load_profile,
)

COMMIT = "a" * 40
LOCK = "b" * 64
VERSION = "0.1.0"
FINGERPRINT = "ab" * 32

OWNER_BUILD = f'''server_commit = "{COMMIT}"
uv_lock_sha256 = "{LOCK}"
version = "{VERSION}"'''

THIRD_PARTY_BUILD = f'version = "{VERSION}"'

TOOLS = """
[[tool]]
name = "test_reconcile_operation"
kind = "read"
timeout_class = "fast"
effect = "read"

[[tool]]
name = "test_open_drawing"
kind = "session"
timeout_class = "normal"
effect = "read"
confirm = "never"

[[tool]]
name = "test_add_entities"
kind = "write"
timeout_class = "normal"
effect = "write"
op_id_param = "op_id"
reconcile_tool = "test_reconcile_operation"
readback_tool = "test_check_model"

[[tool]]
name = "test_check_model"
kind = "read"
timeout_class = "normal"
effect = "read"
"""


def _profile(*, build: str = OWNER_BUILD, tools: str = TOOLS, extra: str = "") -> str:
    return f"""adapter = "generic-mcp"
server = "test-mcp"
fingerprint = "{FINGERPRINT}"
fingerprint_source = "recording"
{extra}
[build]
{build}
{tools}
"""


def test_profile_loads() -> None:
    """AC1: the loader holds the server, the owner pin variant, the fingerprint and the per-tool declarations."""
    profile = load_profile(_profile(), "test.toml")
    assert (profile.adapter, profile.server) == ("generic-mcp", "test-mcp")
    assert (profile.fingerprint, profile.fingerprint_source) == (FINGERPRINT, "recording")
    assert (profile.build.server_commit, profile.build.uv_lock_sha256, profile.build.version) == (
        COMMIT,
        LOCK,
        VERSION,
    )
    assert [tool.name for tool in profile.tools] == [
        "test_reconcile_operation",
        "test_open_drawing",
        "test_add_entities",
        "test_check_model",
    ]
    by_name = {tool.name: tool for tool in profile.tools}
    assert (by_name["test_add_entities"].kind, by_name["test_add_entities"].effect) == ("write", "write")
    # Writes default to approved, reads to never (spec 0022 section 4.2 rule 4); an explicit confirm is kept.
    assert by_name["test_add_entities"].confirm == "approved"
    assert by_name["test_reconcile_operation"].confirm == "never"
    assert by_name["test_check_model"].confirm == "never"
    assert by_name["test_open_drawing"].confirm == "never"
    assert by_name["test_add_entities"].op_id_param == "op_id"
    assert by_name["test_add_entities"].reconcile_tool == "test_reconcile_operation"
    assert by_name["test_add_entities"].readback_tool == "test_check_model"
    # path_params declares a tool's file/folder path arguments; undeclared tools carry none (B-990).
    assert by_name["test_open_drawing"].path_params == ()
    with_paths = load_profile(
        _profile(
            tools=TOOLS.replace('name = "test_open_drawing"', 'name = "test_open_drawing"\npath_params = ["path"]')
        ),
        "paths.toml",
    )
    assert with_paths.descriptor("test_open_drawing").path_params == ("path",)
    duplicate = TOOLS.replace(
        'name = "test_open_drawing"', 'name = "test_open_drawing"\npath_params = ["path", "path"]'
    )
    with pytest.raises(GenericProfileError, match="path_params"):
        load_profile(_profile(tools=duplicate), "duplicate.toml")
    # The third-party pin variant carries the version only, with no owner commit.
    third_party = load_profile(_profile(build=THIRD_PARTY_BUILD), "third.toml")
    assert (third_party.build.version, third_party.build.server_commit, third_party.build.uv_lock_sha256) == (
        VERSION,
        None,
        None,
    )


@pytest.mark.parametrize("level", ["top", "build", "tool"])
def test_unknown_key_refused(level: str) -> None:
    """AC1: an unknown key at any level is a load error naming the key, and nothing is served."""
    match level:
        case "top":
            text = _profile(extra='extra_key = "refused"')
        case "build":
            text = _profile(build=OWNER_BUILD + "\nextra_key = 1")
        case _:
            text = (
                _profile()
                + '[[tool]]\nname = "test_extra"\nkind = "read"\n'
                + 'timeout_class = "fast"\neffect = "read"\nextra_key = 1\n'
            )
    with pytest.raises(GenericProfileError, match="extra_key") as caught:
        load_profile(text, "test.toml")
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    ("change", "key"),
    [
        ("server", "server"),
        ("fingerprint", "fingerprint"),
        ("build", "build"),
        ("tool", "tool"),
        ("kind", "kind"),
        ("timeout_class", "timeout_class"),
        ("effect", "effect"),
        ("half-pin", "uv_lock_sha256"),
        ("bad-fingerprint", "fingerprint"),
        ("bad-adapter", "adapter"),
        ("bad-confirm", "confirm"),
    ],
)
def test_missing_field_refused(change: str, key: str) -> None:
    """AC1: a missing required field or a malformed value is a load error naming the key."""
    text = _profile()
    match change:
        case "server":
            text = text.replace('server = "test-mcp"\n', "")
        case "fingerprint":
            text = text.replace(f'fingerprint = "{FINGERPRINT}"\n', "")
        case "build":
            text = text.split("[build]")[0]
        case "tool":
            text = text.split("[[tool]]")[0]
        case "kind":
            text = text.replace('kind = "read"\n', "", 1)
        case "timeout_class":
            text = text.replace('timeout_class = "fast"\n', "", 1)
        case "effect":
            text = text.replace('effect = "read"\n', "", 1)
        case "half-pin":
            text = text.replace(f'uv_lock_sha256 = "{LOCK}"\n', "")
        case "bad-fingerprint":
            text = text.replace(FINGERPRINT, "not-hex")
        case "bad-adapter":
            text = text.replace('adapter = "generic-mcp"', 'adapter = "dxf-mcp"')
        case "bad-confirm":
            text = text.replace('confirm = "never"', 'confirm = "always"')
    with pytest.raises(GenericProfileError, match=key) as caught:
        load_profile(text, "test.toml")
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    "name",
    [
        "csi_run_script",
        "idea_run_script",
        "send_code_to_revit",
        "batch_execute",
        "my_script_tool",
        "tables_apply_all",
    ],
)
def test_escape_hatches_refused(name: str) -> None:
    """AC2: an escape-hatch tool is refused at load through the shared deny patterns."""
    tools = f"""
[[tool]]
name = "{name}"
kind = "read"
timeout_class = "fast"
effect = "read"
"""
    with pytest.raises(GenericProfileError, match=name) as caught:
        load_profile(_profile(tools=tools), "test.toml")
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    ("tool_kind", "field", "value"),
    [
        ("read", "op_id_param", '"op_id"'),
        ("read", "reconcile_tool", '"test_reconcile_operation"'),
        ("read", "readback_tool", '"test_check_model"'),
    ],
)
def test_write_only_keys_refused_on_reads(tool_kind: str, field: str, value: str) -> None:
    """AC1: the idempotency, reconcile and read-back keys are only for a write tool."""
    tools = f"""
[[tool]]
name = "test_plain_read"
kind = "{tool_kind}"
timeout_class = "fast"
effect = "read"
{field} = {value}
"""
    with pytest.raises(GenericProfileError, match=field) as caught:
        load_profile(_profile(tools=tools), "test.toml")
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    ("reconcile_tool", "readback_tool", "key"),
    [
        ("test_missing_tool", "test_check_model", "reconcile_tool"),
        ("test_add_entities", "test_check_model", "reconcile_tool"),
        ("test_reconcile_operation", "test_missing_tool", "readback_tool"),
    ],
)
def test_dangling_tool_refs_refused(reconcile_tool: str, readback_tool: str, key: str) -> None:
    """AC1: the reconcile tool must be a profiled read tool and the read-back tool a profiled tool."""
    tools = f"""
[[tool]]
name = "test_reconcile_operation"
kind = "read"
timeout_class = "fast"
effect = "read"

[[tool]]
name = "test_check_model"
kind = "read"
timeout_class = "normal"
effect = "read"

[[tool]]
name = "test_add_entities"
kind = "write"
timeout_class = "normal"
effect = "write"
op_id_param = "op_id"
reconcile_tool = "{reconcile_tool}"
readback_tool = "{readback_tool}"
"""
    with pytest.raises(GenericProfileError, match=key) as caught:
        load_profile(_profile(tools=tools), "test.toml")
    assert "test.toml" in str(caught.value)


def test_duplicate_tool_refused() -> None:
    """AC1: a tool listed twice is a load error naming the tool."""
    tools = """
[[tool]]
name = "test_check_model"
kind = "read"
timeout_class = "fast"
effect = "read"

[[tool]]
name = "test_check_model"
kind = "read"
timeout_class = "normal"
effect = "read"
"""
    with pytest.raises(GenericProfileError, match="test_check_model") as caught:
        load_profile(_profile(tools=tools), "test.toml")
    assert "test.toml" in str(caught.value)


def test_descriptor_serves_profiled_tools() -> None:
    """The profile answers the entry of a profiled tool; anything else raises KeyError (spec 0022 AC3)."""
    profile = load_profile(_profile(), "test.toml")
    assert profile.descriptor("test_add_entities").op_id_param == "op_id"
    with pytest.raises(KeyError, match="test_not_profiled"):
        profile.descriptor("test_not_profiled")


def test_unparseable_profile_refused() -> None:
    """Invalid TOML is a load error naming the source."""
    with pytest.raises(GenericProfileError, match=r"test\.toml"):
        load_profile("adapter = [generic-mcp", "test.toml")


def test_check_profile_schemas() -> None:
    """AC1: the loader checks the write idempotency names against the tool's inputSchema when schemas are given."""
    profile = load_profile(_profile(), "test.toml")
    live = {"test_add_entities": {"type": "object", "properties": {"op_id": {"type": "string"}}}}
    check_profile_schemas(profile, live)
    # A profiled tool the listing no longer names is the build check's mismatch, not the loader's.
    check_profile_schemas(profile, {})
    renamed = {"test_add_entities": {"type": "object", "properties": {"other": {"type": "string"}}}}
    with pytest.raises(GenericProfileError, match="op_id_param") as caught:
        check_profile_schemas(profile, renamed)
    assert "test_add_entities" in str(caught.value)


def test_check_profile_schemas_rejects_unknown_shapes() -> None:
    """A schema without the declared op_id name — or without properties at all — is a load error naming the tool."""
    profile = load_profile(_profile(), "test.toml")
    with pytest.raises(GenericProfileError, match="test_add_entities"):
        check_profile_schemas(profile, {"test_add_entities": {"type": "object"}})
    with pytest.raises(GenericProfileError, match="op_id_param"):
        check_profile_schemas(profile, {"test_add_entities": ["not", "a", "schema"]})


DXF_PROFILE = files("eng_harness.adapters.generic_mcp") / "profiles" / "dxf_mcp.toml"

DXF_COMMIT = "2811d7651824d21063d6fc208aa4433722a80826"
DXF_LOCK = "d17f8e7810ffeee90cde2493dabed728b41cec2d076029f33cd1f038db6b0d0b"
DXF_VERSION = "0.1.0"

DXF_PLANS_TOOLS = (
    "dxf_check_plan",
    "dxf_run_plan",
    "dxf_save_plan",
    "dxf_list_plans",
    "dxf_get_plan",
    "dxf_delete_plan",
)

# The two DWG conversions take no op_id and declare no reconcile tool (spec 0022 section 4.7 after B-870).
DXF_DWG_TOOLS = {"dxf_import_dwg", "dxf_export_dwg"}

DXF_EXPECTED_TOOLS = {
    "dxf_add_entities",
    "dxf_add_layouts",
    "dxf_add_table_rows",
    "dxf_add_tables",
    "dxf_apply_block_explosion",
    "dxf_check_model",
    "dxf_close_drawing",
    "dxf_copy_entities",
    "dxf_create_drawing",
    "dxf_define_blocks",
    "dxf_define_dimension_styles",
    "dxf_define_layers",
    "dxf_define_linetypes",
    "dxf_define_text_styles",
    "dxf_delete_entities",
    "dxf_export_dwg",
    "dxf_export_image",
    "dxf_export_pdf",
    "dxf_find_beam_centrelines",
    "dxf_find_closed_outlines",
    "dxf_find_line_families",
    "dxf_find_parallel_line_pairs",
    "dxf_find_slab_panels",
    "dxf_find_tables",
    "dxf_find_texts_near_points",
    "dxf_get_block_definition",
    "dxf_get_drawing_differences",
    "dxf_get_drawing_extents",
    "dxf_get_entities",
    "dxf_get_model_status",
    "dxf_get_server_info",
    "dxf_get_table",
    "dxf_get_texts",
    "dxf_import_dwg",
    "dxf_list_blocks",
    "dxf_list_dimension_styles",
    "dxf_list_layers",
    "dxf_list_layouts",
    "dxf_list_text_styles",
    "dxf_move_entities",
    "dxf_open_drawing",
    "dxf_read_grids",
    "dxf_reconcile_operation",
    "dxf_replace_region",
    "dxf_replace_text",
    "dxf_save_drawing_as",
    "dxf_set_drawing_units",
    "dxf_set_entity_properties",
    "dxf_set_texts",
}


def _dxf_profile() -> GenericProfile:
    return load_profile(DXF_PROFILE.read_text(encoding="utf-8"), "dxf_mcp.toml")


def test_dxf_entries_complete() -> None:
    """AC13: the dxf-mcp profile serves exactly its 49 entries, each complete, with the pinned build."""
    profile = _dxf_profile()
    assert (profile.adapter, profile.server) == ("generic-mcp", "dxf-mcp")
    assert profile.fingerprint_source == "documented"
    assert (profile.build.server_commit, profile.build.uv_lock_sha256, profile.build.version) == (
        DXF_COMMIT,
        DXF_LOCK,
        DXF_VERSION,
    )
    names = {tool.name for tool in profile.tools}
    assert names == DXF_EXPECTED_TOOLS
    assert len(profile.tools) == 49
    assert not names.intersection(DXF_PLANS_TOOLS)
    for tool in profile.tools:
        assert tool.kind in ("read", "write", "session")
        assert tool.timeout_class in ("fast", "normal", "long")
        assert tool.effect in ("read", "write")
        assert tool.confirm is not None
        assert tool.readback_tool is None
        if tool.effect == "write" and tool.name not in DXF_DWG_TOOLS:
            assert tool.op_id_param == "op_id"
            assert tool.reconcile_tool == "dxf_reconcile_operation"
        if tool.name in DXF_DWG_TOOLS:
            assert tool.op_id_param is None
            assert tool.reconcile_tool is None


DXF_STRUCTURAL_READ_TOOLS = ("dxf_find_beam_centrelines", "dxf_find_slab_panels", "dxf_read_grids")


@pytest.mark.parametrize("name", DXF_STRUCTURAL_READ_TOOLS)
def test_dxf_structural_reads_are_read_only(name: str) -> None:
    """Spec 0022 Q8: the three structural reads are read entries with no write keys."""
    tool = _dxf_profile().descriptor(name)
    assert (tool.kind, tool.effect, tool.timeout_class) == ("read", "read", "normal")
    assert tool.op_id_param is None
    assert tool.reconcile_tool is None
    assert tool.readback_tool is None


@pytest.mark.parametrize("name", DXF_PLANS_TOOLS)
def test_dxf_plans_refused(name: str) -> None:
    """AC2: a plans-toolset entry on the dxf-mcp profile is refused at load, naming the tool and the toolset."""
    tools = f"""
[[tool]]
name = "{name}"
kind = "read"
timeout_class = "fast"
effect = "read"
"""
    text = _profile(tools=tools).replace('server = "test-mcp"', 'server = "dxf-mcp"')
    with pytest.raises(GenericProfileError, match=name) as caught:
        load_profile(text, "dxf-mcp.toml")
    assert "plans" in str(caught.value)


def test_plans_tool_allowed_under_other_server() -> None:
    """AC2: the plans refusal names dxf-mcp only; the same tool name under another server loads."""
    tools = """
[[tool]]
name = "dxf_check_plan"
kind = "read"
timeout_class = "fast"
effect = "read"
"""
    profile = load_profile(_profile(tools=tools), "test.toml")
    assert profile.descriptor("dxf_check_plan").name == "dxf_check_plan"


SESSION_EXTRA_TOOLS = """
[[tool]]
name = "test_close_drawing"
kind = "session"
timeout_class = "normal"
effect = "read"
confirm = "never"

[[tool]]
name = "test_get_model_status"
kind = "read"
timeout_class = "fast"
effect = "read"

[[tool]]
name = "test_save_drawing_as"
kind = "session"
timeout_class = "normal"
effect = "write"
confirm = "approved"
op_id_param = "op_id"
reconcile_tool = "test_reconcile_operation"

[[tool]]
name = "test_import_drawing"
kind = "write"
timeout_class = "long"
effect = "write"
confirm = "approved"
"""

SESSION_TABLE = """
[session]
open_tool = "test_open_drawing"
units_param = "drawing_units"
close_tool = "test_close_drawing"
status_tool = "test_get_model_status"
check_tool = "test_check_model"
save_as_tool = "test_save_drawing_as"
import_tool = "test_import_drawing"
native_extensions = [".dxf"]
import_extensions = [".dwg"]
"""


def _session_profile(session: str = SESSION_TABLE) -> GenericProfile:
    return load_profile(_profile(tools=TOOLS + SESSION_EXTRA_TOOLS, extra=session), "test.toml")


def test_session_table_loads() -> None:
    """AC17: a `[session]` table loads with every key, and stays optional on a profile without one."""
    profile = _session_profile()
    assert profile.session is not None
    session = profile.session
    assert session.open_tool == "test_open_drawing"
    assert session.units_param == "drawing_units"
    assert session.close_tool == "test_close_drawing"
    assert session.status_tool == "test_get_model_status"
    assert session.check_tool == "test_check_model"
    assert session.save_as_tool == "test_save_drawing_as"
    assert session.import_tool == "test_import_drawing"
    assert session.native_extensions == (".dxf",)
    assert session.import_extensions == (".dwg",)
    assert load_profile(_profile(), "test.toml").session is None
    without_import = _session_profile(SESSION_TABLE.replace('import_tool = "test_import_drawing"\n', ""))
    assert without_import.session is not None
    assert without_import.session.import_tool is None


def test_session_unknown_key_refused() -> None:
    """AC17: an unknown key inside `[session]` is a load error naming the key (extras forbidden)."""
    session = SESSION_TABLE.replace('units_param = "drawing_units"', 'units_param = "drawing_units"\nextra_key = 1')
    with pytest.raises(GenericProfileError, match="extra_key") as caught:
        _session_profile(session)
    assert "test.toml" in str(caught.value)


def test_session_missing_key_refused() -> None:
    """AC17: a `[session]` table missing a required key is a load error naming the key."""
    session = SESSION_TABLE.replace('units_param = "drawing_units"\n', "")
    with pytest.raises(GenericProfileError, match="units_param") as caught:
        _session_profile(session)
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('open_tool = "test_open_drawing"', 'open_tool = "test_missing_tool"'),
        ('close_tool = "test_close_drawing"', 'close_tool = "test_missing_tool"'),
        ('status_tool = "test_get_model_status"', 'status_tool = "test_missing_tool"'),
        ('check_tool = "test_check_model"', 'check_tool = "test_missing_tool"'),
        ('save_as_tool = "test_save_drawing_as"', 'save_as_tool = "test_missing_tool"'),
        ('import_tool = "test_import_drawing"', 'import_tool = "test_missing_tool"'),
    ],
)
def test_session_unprofiled_tool_refused(old: str, new: str) -> None:
    """AC17: every tool a `[session]` table names must itself be profiled, else a load error."""
    with pytest.raises(GenericProfileError, match="is not a profiled tool") as caught:
        _session_profile(SESSION_TABLE.replace(old, new))
    assert "session." in str(caught.value)


@pytest.mark.parametrize(
    ("old", "new", "match"),
    [
        ('open_tool = "test_open_drawing"', 'open_tool = "test_check_model"', "session.open_tool"),
        ('status_tool = "test_get_model_status"', 'status_tool = "test_add_entities"', "session.status_tool"),
        ('check_tool = "test_check_model"', 'check_tool = "test_add_entities"', "session.check_tool"),
        ('save_as_tool = "test_save_drawing_as"', 'save_as_tool = "test_add_entities"', "session.save_as_tool"),
        ('import_tool = "test_import_drawing"', 'import_tool = "test_check_model"', "session.import_tool"),
    ],
)
def test_session_wrong_kind_or_effect_refused(old: str, new: str, match: str) -> None:
    """AC17: open/save-as must be session tools, status/check reads, and the import tool a write."""
    with pytest.raises(GenericProfileError, match=match) as caught:
        _session_profile(SESSION_TABLE.replace(old, new))
    assert "test.toml" in str(caught.value)


@pytest.mark.parametrize(
    ("old", "new", "match"),
    [
        ('native_extensions = [".dxf"]', 'native_extensions = ["dxf"]', "native_extensions"),
        ('native_extensions = [".dxf"]', 'native_extensions = [".DXF"]', "native_extensions"),
        ('native_extensions = [".dxf"]', 'native_extensions = [".dxf", ".dxf"]', "native_extensions"),
        ('import_extensions = [".dwg"]', 'import_extensions = [".dxf"]', "session extensions"),
    ],
)
def test_session_bad_extensions_refused(old: str, new: str, match: str) -> None:
    """AC17: extensions carry a leading dot, are lowercase, unrepeated, and not both native and imported."""
    with pytest.raises(GenericProfileError, match=match) as caught:
        _session_profile(SESSION_TABLE.replace(old, new))
    assert "test.toml" in str(caught.value)


def test_dxf_session_table() -> None:
    """AC17: the dxf-mcp profile's `[session]` table names its session tools and extensions (section 4.10)."""
    profile = _dxf_profile()
    assert profile.session is not None
    session = profile.session
    assert (session.open_tool, session.units_param, session.close_tool) == (
        "dxf_open_drawing",
        "drawing_units",
        "dxf_close_drawing",
    )
    assert (session.status_tool, session.check_tool, session.save_as_tool, session.import_tool) == (
        "dxf_get_model_status",
        "dxf_check_model",
        "dxf_save_drawing_as",
        "dxf_import_dwg",
    )
    assert session.native_extensions == (".dxf",)
    assert session.import_extensions == (".dwg",)
    # The table adds no tools: the 49 entries and the documented fingerprint stand (AC13, AC17).
    assert len(profile.tools) == 49
    assert profile.fingerprint == "8ceee30653e539f2722b3043deb1826a512ef55426bf79666cb7133d882559d6"
