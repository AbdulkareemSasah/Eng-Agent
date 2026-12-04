"""Server profiles of the generic MCP adapter (plan 0022 T1; spec 0022 AC1, AC2)."""

import pytest

from eng_harness.adapters.generic_mcp._profile import GenericProfileError, check_profile_schemas, load_profile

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
