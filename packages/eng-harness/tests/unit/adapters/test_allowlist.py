"""Allowlist data, descriptors, escape-hatch refusal and release marks.

Plan 0002 T6 and T20; spec 0002 AC16, AC38, AC41 and AC42.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from eng_harness.adapters import Allowlist, AllowlistError, ToolDescriptor, load_allowlist
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.ports import HostInstance, ToolInfo

COMMIT = "a" * 40
SHA = "b" * 64
HEADER = (
    f'adapter = "test-adapter"\nsasaah_commit = "{COMMIT}"\nalso_tested_commits = []\n'
    f'fingerprint = {{ ETABS = "{SHA}" }}\nfingerprint_source = "s12-inventory"\n'
)
REQUIRED = ("name", "kind", "timeout_class", "effect", "action", "args_model", "units", "confirm", "products")


def _value(item: object) -> str:
    return "[" + ", ".join(_value(i) for i in item) + "]" if isinstance(item, list) else json.dumps(item)


def _tool(**over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": "csi_list_frames",
        "kind": "read",
        "timeout_class": "call",
        "effect": "read",
        "action": "plain",
        "args_model": "ListFramesArgs",
        "result_kind": "model.frame_placements/1",
        "units": "token",
        "confirm": "never",
        "products": ["ETABS"],
    }
    fields.update(over)
    return {key: value for key, value in fields.items() if value is not None}


def _text(*tools: dict[str, Any], header: str = HEADER) -> str:
    rows = ",\n".join("{ " + ", ".join(f"{k} = {_value(v)}" for k, v in t.items()) + " }" for t in tools)
    return f"{header}tool = [\n{rows}\n]\n"


def _load(*tools: dict[str, Any], header: str = HEADER, route: str | None = None) -> Allowlist:
    text = _text(*tools, header=header)
    if route is None:
        return load_allowlist(text, "test.toml")
    return load_allowlist(text, "test.toml", route=route)


def _unit(tool: str, field: str, status: str, unit: str | None = None) -> str:
    lines = ["[[unit]]", f'tool = "{tool}"', f'field = "{field}"', f'unit_status = "{status}"']
    if unit is not None:
        lines.append(f'unit = "{unit}"')
    return "\n".join(lines) + "\n"


def test_entries_complete() -> None:
    allowlist = _load(
        _tool(),
        _tool(
            name="csi_assign_frame_section",
            kind="write",
            effect="write",
            readback="frame_section",
            args_model="AssignFrameSectionArgs",
            units="none",
        ),
    )
    read, write = allowlist.tools
    assert isinstance(read, ToolDescriptor)
    assert (read.name, read.kind, read.timeout_class, read.effect, read.action) == (
        "csi_list_frames",
        "read",
        "call",
        "read",
        "plain",
    )
    assert (read.args_model, read.result_kind, read.units, read.confirm) == (
        "ListFramesArgs",
        "model.frame_placements/1",
        "token",
        "never",
    )
    assert (read.products, read.readback, read.release, read.release_record) == (("ETABS",), None, "released", None)
    assert write.readback == "frame_section"
    assert (allowlist.adapter, allowlist.sasaah_commit, allowlist.also_tested_commits) == ("test-adapter", COMMIT, ())
    assert (allowlist.tool_fingerprint, allowlist.fingerprint_source) == (SHA, "s12-inventory")
    assert allowlist.descriptor("csi_list_frames") is read


def test_descriptor_of_unlisted_tool_raises() -> None:
    with pytest.raises(KeyError, match="csi_nothing"):
        _load(_tool()).descriptor("csi_nothing")


@pytest.mark.parametrize("missing", REQUIRED)
def test_missing_field_refused(missing: str) -> None:
    with pytest.raises(AllowlistError, match=missing):
        _load(_tool(**{missing: None}))


@pytest.mark.parametrize(
    "over",
    [
        {"kind": "script"},
        {"timeout_class": "fast"},
        {"effect": "modify"},
        {"action": "run"},
        {"units": "metric"},
        {"confirm": "always"},
        {"products": []},
        {"args_model": "list_frames_args"},
        {"surprise": 1},
    ],
)
def test_invalid_values_refused(over: dict[str, Any]) -> None:
    with pytest.raises(AllowlistError, match="csi_list_frames|" + next(iter(over))):
        _load(_tool(**over))


def test_write_needs_a_readback_helper() -> None:
    with pytest.raises(AllowlistError, match="readback"):
        _load(_tool(name="csi_add_load_pattern", kind="write", effect="write"))


def test_duplicate_names_refused() -> None:
    with pytest.raises(AllowlistError, match="csi_list_frames"):
        _load(_tool(), _tool())


@pytest.mark.parametrize(
    "header",
    [
        HEADER.replace(COMMIT, "short"),
        HEADER.replace(SHA, "c" * 63),
        HEADER.replace("s12-inventory", "guess"),
        HEADER.replace("also_tested_commits = []", 'also_tested_commits = ["zz"]'),
        HEADER.replace('adapter = "test-adapter"\n', ""),
        HEADER + "routes = []\n",
    ],
)
def test_header_validated(header: str) -> None:
    with pytest.raises(AllowlistError):
        _load(_tool(), header=header)


def test_not_toml_refused() -> None:
    with pytest.raises(AllowlistError, match=r"test\.toml"):
        load_allowlist("tool = [", "test.toml")


ESCAPE_HATCH_NAMES = (
    "csi_run_script",
    "csi_db_tables_apply",
    "csi_invoke",
    "csi_object_add",
    "csi_object_delete",
    "csi_object_set",
    "csi_object_get",
    "idea_run_script",
    "compile_and_run",
    "revit_send_code_to_revit",
    "dev_hot_run",
    "dev_hot_unload",
    "run_baked_tool",
    "batch_execute",
    "run_synapse_command",
    "revit_accept_bake_suggestion",
    "revit_dismiss_bake_suggestion",
    "revit_list_bake_suggestions",
)


@pytest.mark.parametrize("name", ESCAPE_HATCH_NAMES)
def test_escape_hatches_refused(name: str) -> None:
    with pytest.raises(AllowlistError, match=name):
        _load(_tool(name=name))


@pytest.mark.parametrize("name", ["x_script_y", "x_invoke_y", "x_eval_y", "x_tables_apply", "csi_list_scripts"])
def test_escape_hatch_patterns_refused(name: str) -> None:
    with pytest.raises(AllowlistError, match=name):
        _load(_tool(name=name))


def test_packaged_allowlist_has_no_escape_hatch() -> None:
    names = {tool.name for tool in csi_allowlist().tools}
    assert names
    assert names.isdisjoint(ESCAPE_HATCH_NAMES)
    assert not [n for n in names if any(m in n for m in ("script", "invoke", "eval", "tables_apply"))]


def test_release_marks() -> None:
    plain = _tool()
    marked = _tool(
        name="csi_add_load_pattern",
        kind="write",
        effect="write",
        readback="load_pattern",
        release="unreleased",
        release_record="docs/gaps/csi-add-load-pattern.md",
    )
    assert _load(plain).unreleased_tools() == {}
    allowlist = _load(plain, marked)
    assert allowlist.unreleased_tools() == {"csi_add_load_pattern": "docs/gaps/csi-add-load-pattern.md"}
    assert allowlist.descriptor("csi_list_frames").release == "released"


@pytest.mark.parametrize(
    "over",
    [
        {"release": "unreleased"},
        {"release": "unreleased", "release_record": ""},
        {"release": "released", "release_record": "docs/gaps/x.md"},
        {"release_record": "docs/gaps/x.md"},
        {"release": "draft", "release_record": "docs/gaps/x.md"},
        {"release": "unreleased", "release_record": "/records/x.md"},
        {"release": "unreleased", "release_record": "C:/x.md"},
        {"release": "unreleased", "release_record": "../x.md"},
    ],
)
def test_release_marks_refused(over: dict[str, Any]) -> None:
    with pytest.raises(AllowlistError, match="release"):
        _load(_tool(**over))


def test_packaged_allowlist_has_no_unreleased_tool() -> None:
    allowlist = csi_allowlist()
    assert allowlist.adapter == "sasaah-csi-mcp"
    assert allowlist.unreleased_tools() == {}


ROUTES = HEADER + 'routes = ["native", "rest"]\n'


def test_routes_declared() -> None:
    """AC41: a header that declares routes requires every entry's routes to be a non-empty subset of them."""
    native = _tool(name="read_native", routes=["native"])
    both = _tool(name="read_both", routes=["native", "rest"])
    rest = _tool(name="read_rest", routes=["rest"])
    by_rest = _load(native, both, rest, header=ROUTES, route="rest")
    by_native = _load(native, both, rest, header=ROUTES, route="native")
    assert by_rest.routes == by_native.routes == ("native", "rest")
    assert {tool.name: tool.routes for tool in (*by_rest.tools, *by_native.tools)} == {
        "read_native": ("native",),
        "read_both": ("native", "rest"),
        "read_rest": ("rest",),
    }
    refused = (
        _tool(name="read_native"),
        _tool(name="read_native", routes=[]),
        _tool(name="read_native", routes=["other"]),
        _tool(name="read_native", routes=["native", "other"]),
    )
    for tool in refused:
        with pytest.raises(AllowlistError, match="routes"):
            _load(tool, header=ROUTES, route="native")
    with pytest.raises(AllowlistError, match="routes"):
        _load(_tool(routes=["native"]))
    with pytest.raises(AllowlistError, match="routes"):
        _load(_tool(), header=HEADER + "routes = []\n", route="native")


def test_route_filter() -> None:
    """AC41: one route is served; another route is refused; a route on an allowlist with none is a load error."""
    native = _tool(name="read_native", routes=["native"])
    both = _tool(name="read_both", routes=["native", "rest"])
    rest = _tool(name="read_rest", routes=["rest"])
    loaded = _load(native, both, rest, header=ROUTES, route="native")
    assert [tool.name for tool in loaded.tools] == ["read_native", "read_both"]
    assert loaded.tool_names == frozenset({"read_native", "read_both", "read_rest"})
    assert loaded.build_expectation().tool_names == loaded.tool_names
    assert loaded.descriptor("read_native").name == "read_native"
    with pytest.raises(KeyError, match="read_rest"):
        loaded.descriptor("read_rest")
    with pytest.raises(AllowlistError, match="route"):
        _load(native, both, rest, header=ROUTES)
    with pytest.raises(AllowlistError, match="route"):
        _load(native, both, rest, header=ROUTES, route="other")
    with pytest.raises(AllowlistError, match="route"):
        _load(_tool(), route="native")


def test_unit_header_entries() -> None:
    """AC42: [[unit]] entries are on Allowlist.units and on the descriptor of an allowlisted tool."""
    tables = (
        _unit("csi_list_frames", "length", "declared", "mm")
        + _unit("csi_list_frames", "force", "confirmed", "kN")
        + _unit("csi_list_frames", "note", "missing")
    )
    loaded = load_allowlist(_text(_tool()) + tables, "test.toml")
    assert [(item.tool, item.field, item.unit, item.unit_status) for item in loaded.units] == [
        ("csi_list_frames", "length", "mm", "declared"),
        ("csi_list_frames", "force", "kN", "confirmed"),
        ("csi_list_frames", "note", None, "missing"),
    ]
    assert loaded.descriptor("csi_list_frames").unit_header == loaded.units
    bad = (
        _unit("csi_list_frames", "length", "guessed", "mm"),
        _unit("csi_list_frames", "length", "missing", "mm"),
        _unit("csi_list_frames", "length", "declared"),
        _unit("csi_list_frames", "length", "confirmed"),
        _unit("not_a_tool", "length", "declared", "mm"),
        _unit("not_a_tool", "length", "confirmed", "kN"),
        _unit("idea_run_script", "body", "missing"),
        _unit("host_script_tool", "body", "missing"),
    )
    for table in bad:
        with pytest.raises(AllowlistError):
            load_allowlist(_text(_tool()) + table, "test.toml")
    with pytest.raises(AllowlistError, match="unit_header"):
        _load(_tool(unit_header=[]))


def test_unit_header_missing_on_unserved_tool() -> None:
    """AC42: status missing may name a tool the allowlist does not serve; it is on no descriptor."""
    loaded = load_allowlist(_text(_tool()) + _unit("host_set_loads", "force", "missing"), "test.toml")
    assert [(item.tool, item.field, item.unit, item.unit_status) for item in loaded.units] == [
        ("host_set_loads", "force", None, "missing"),
    ]
    assert loaded.descriptor("csi_list_frames").unit_header == ()
    assert [tool.name for tool in loaded.tools] == ["csi_list_frames"]
    assert loaded.tool_names == frozenset({"csi_list_frames"})
    with pytest.raises(KeyError, match="host_set_loads"):
        loaded.descriptor("host_set_loads")


HEADER_PRODUCTS = (
    f'adapter = "test-adapter"\nsasaah_commit = "{COMMIT}"\nalso_tested_commits = []\n'
    f'fingerprint = {{ ETABS = "{SHA}", SAFE = "{"c" * 64}" }}\nfingerprint_source = "s12-inventory"\n'
)


def test_tool_not_served_for_product() -> None:
    """AC3: loaded for a product, only the entries that list it are served; the others are not on the allowlist."""
    both = _tool(name="csi_list_frames", products=["ETABS", "SAFE"])
    etabs_only = _tool(name="csi_results_story_drifts", products=["ETABS"])
    text = _text(both, etabs_only, header=HEADER_PRODUCTS)
    safe = load_allowlist(text, "test.toml", product="SAFE")
    assert [tool.name for tool in safe.tools] == ["csi_list_frames"]
    assert safe.tool_names == frozenset({"csi_list_frames"})
    with pytest.raises(KeyError, match="csi_results_story_drifts"):
        safe.descriptor("csi_results_story_drifts")
    etabs = load_allowlist(text, "test.toml", product="ETABS")
    assert etabs.tool_names == frozenset({"csi_list_frames", "csi_results_story_drifts"})
    assert (etabs.tool_fingerprint, safe.tool_fingerprint) == (SHA, "c" * 64)
    assert etabs.build_expectation().product == "ETABS"
    assert safe.build_expectation().product == "SAFE"


def test_header_pins_every_listed_product_and_only_those() -> None:
    """Spec 0008 4.1: one fingerprint entry per product, none missing, none without an entry that lists it."""
    with pytest.raises(AllowlistError, match="no entry for product SAFE"):
        _load(_tool(products=["ETABS", "SAFE"]))
    with pytest.raises(AllowlistError, match="product SAFE is listed by no allowlist entry"):
        _load(_tool(), header=HEADER_PRODUCTS)
    with pytest.raises(AllowlistError, match="fingerprint"):  # the single value of spec 0002 is gone
        _load(_tool(), header=HEADER.replace("fingerprint = { ETABS =", "tool_fingerprint = { ETABS ="))
    with pytest.raises(AllowlistError, match="fingerprint"):
        _load(_tool(), header=HEADER.replace(SHA, "b" * 63))
    with pytest.raises(AllowlistError, match="fingerprint"):
        _load(_tool(), header=HEADER.replace("fingerprint = { ETABS = ", "fingerprint = {} #"))


def test_for_product() -> None:
    """The product a load serves: chosen once, repeatable, never switched; unchosen with several is an error."""
    text = _text(
        _tool(name="csi_list_frames", products=["ETABS", "SAFE"]), _tool(name="csi_results_story_drifts"),
        header=HEADER_PRODUCTS,
    )  # fmt: skip
    full = load_allowlist(text, "test.toml")
    assert len(full.tools) == 2
    with pytest.raises(ValueError, match="several products"):
        _ = full.product
    with pytest.raises(ValueError, match="several products"):
        full.build_expectation()
    safe = full.for_product("SAFE")
    assert (safe.product, safe.tool_fingerprint, [t.name for t in safe.tools]) == (
        "SAFE",
        "c" * 64,
        ["csi_list_frames"],
    )
    assert safe.for_product("SAFE") is safe
    with pytest.raises(AllowlistError, match="already loaded for product SAFE, not ETABS"):
        safe.for_product("ETABS")
    with pytest.raises(AllowlistError, match="no fingerprint for product STAAD"):
        full.for_product("STAAD")
    with pytest.raises(AllowlistError, match=r"test.toml: the header pins no fingerprint for product STAAD"):
        load_allowlist(text, "test.toml", product="STAAD")
    assert _load(_tool()).product == "ETABS"  # a header that pins one product needs no choice


def test_product_with_routes() -> None:
    """A route-filtered load still names every entry of the product in the fingerprint's tool set (AC41, AC4)."""
    header = HEADER_PRODUCTS + 'routes = ["native", "rest"]\n'
    both = ["ETABS", "SAFE"]
    text = _text(
        _tool(name="read_native", routes=["native"], products=both),
        _tool(name="read_rest", routes=["rest"], products=both),
        _tool(name="safe_native", routes=["native"], products=["SAFE"]),
        _tool(name="etabs_rest", routes=["rest"]),
        header=header,
    )
    by_route_first = load_allowlist(text, "test.toml", route="native").for_product("SAFE")
    by_both = load_allowlist(text, "test.toml", route="native", product="SAFE")
    for loaded in (by_route_first, by_both):
        assert [tool.name for tool in loaded.tools] == ["read_native", "safe_native"]
        assert loaded.tool_names == frozenset({"read_native", "read_rest", "safe_native"})
        assert loaded.tool_fingerprint == "c" * 64
    etabs = load_allowlist(text, "test.toml", route="native", product="ETABS")
    assert [tool.name for tool in etabs.tools] == ["read_native"]
    assert etabs.tool_names == frozenset({"read_native", "read_rest", "etabs_rest"})


_SAFE_TOOLS = frozenset(
    {
        "csi_status",
        "csi_launch",
        "csi_attach",
        "csi_exit",
        "csi_open_model",
        "csi_save_model",
        "csi_model_info",
        "csi_list_points",
        "csi_list_areas",
        "csi_list_frames",
        "csi_list_grids",
        "csi_list_area_sections",
        "csi_list_materials",
        "csi_list_load_patterns",
        "csi_list_load_cases",
        "csi_list_load_combos",
        "csi_db_table_read",
        "csi_db_table_fields",
        "csi_set_point_load",
        "csi_add_load_pattern",
        "csi_add_load_combo",
        "csi_delete_load_combo",
        "csi_assign_area_section",
        "csi_run_analysis",
        "csi_analysis_status",
        "csi_results_base_reactions",
        "csi_results_joint_reactions",
    }
)
_NOT_SAFE_TOOLS = (
    "csi_db_tables_apply",
    "csi_delete_object",
    "csi_new_model",
    "csi_new_blank_model",
    "csi_define_wall_section",
    "csi_design_run",
    "csi_design_results",
    "csi_results_story_drifts",
    "csi_list_stories",
    "csi_list_frame_sections",
    "csi_results_frame_forces",
    "csi_assign_frame_section",
    "csi_set_frame_load_distributed",
    "csi_set_area_load_uniform",
    "csi_set_point_restraint",
    "csi_detach",
)


def test_safe_entries_complete() -> None:
    """AC3, AC4: packaged CSI allowlist serves the 27 SAFE entries and keeps ETABS unchanged."""
    full = csi_allowlist()
    safe = full.for_product("SAFE")
    etabs = full.for_product("ETABS")
    assert safe.product == "SAFE"
    assert safe.build_expectation().product == "SAFE"
    assert safe.tool_names == _SAFE_TOOLS
    assert {tool.name for tool in safe.tools} == _SAFE_TOOLS
    for tool in safe.tools:
        assert "SAFE" in tool.products
        if tool.effect == "write":
            assert tool.readback is not None
    for excluded in _NOT_SAFE_TOOLS:
        assert excluded not in safe.tool_names
        with pytest.raises(KeyError, match=excluded):
            safe.descriptor(excluded)

    point_load = safe.descriptor("csi_set_point_load")
    assert (
        point_load.kind,
        point_load.timeout_class,
        point_load.effect,
        point_load.action,
        point_load.args_model,
        point_load.units,
        point_load.confirm,
        point_load.readback,
        point_load.products,
    ) == ("write", "call", "write", "plain", "SetPointLoadArgs", "token", "never", "point_load_table", ("SAFE",))

    base_reactions = safe.descriptor("csi_results_base_reactions")
    assert (
        base_reactions.kind,
        base_reactions.timeout_class,
        base_reactions.effect,
        base_reactions.action,
        base_reactions.args_model,
        base_reactions.result_kind,
        base_reactions.units,
        base_reactions.confirm,
        base_reactions.products,
    ) == (
        "read",
        "call",
        "read",
        "plain",
        "ResultsBaseReactionsArgs",
        "harness.base_reactions/1",
        "token",
        "never",
        ("SAFE", "SAP2000"),
    )

    load_cases = safe.descriptor("csi_list_load_cases")
    assert (load_cases.kind, load_cases.effect, load_cases.args_model, load_cases.units, load_cases.products) == (
        "read",
        "read",
        "ListLoadCasesArgs",
        "none",
        ("SAFE", "SAP2000"),
    )
    table_fields = safe.descriptor("csi_db_table_fields")
    assert (
        table_fields.kind,
        table_fields.effect,
        table_fields.args_model,
        table_fields.units,
        table_fields.products,
    ) == ("read", "read", "DbTableFieldsArgs", "none", ("SAFE", "SAP2000"))

    assert etabs.tool_fingerprint == "67e0f08ace144fdc41f43882b6671c4296899b36bbfb122433ef879c2e2ebdd1"
    for safe_only in ("csi_list_load_cases", "csi_db_table_fields", "csi_set_point_load", "csi_results_base_reactions"):
        assert safe_only not in etabs.tool_names


def test_escape_hatches_refused_for_safe() -> None:
    """AC3: escape hatches are absent from the SAFE allowlist and refused at load for product SAFE."""
    safe = csi_allowlist().for_product("SAFE")
    names = {tool.name for tool in safe.tools}
    assert names
    assert names.isdisjoint(ESCAPE_HATCH_NAMES)
    assert not [n for n in names if any(m in n for m in ("script", "invoke", "eval", "tables_apply"))]
    etabs_entry = _tool(name="csi_list_frames", products=["ETABS"])
    for name in (*ESCAPE_HATCH_NAMES, "x_script_y", "x_invoke_y", "x_eval_y", "x_tables_apply"):
        text = _text(etabs_entry, _tool(name=name, products=["SAFE"]), header=HEADER_PRODUCTS)
        with pytest.raises(AllowlistError, match=name):
            load_allowlist(text, "test.toml", product="SAFE")


def test_attended_class_and_deny_names() -> None:
    tool = _load(_tool(timeout_class="attended", confirm="host_dialog")).tools[0]
    assert (tool.timeout_class, tool.confirm) == ("attended", "host_dialog")
    names = (
        "send_code_to_revit",
        "compile_and_run",
        "dev_hot_run",
        "dev_hot_unload",
        "dev_hot_sessions",
        "run_baked_tool",
        "list_baked_tools",
        "list_bake_suggestions",
        "accept_bake_suggestion",
        "dismiss_bake_suggestion",
        "batch_execute",
        "run_synapse_command",
        "shutdown_bridge",
        "authenticate",
        "prepare_destructive",
        "switch_target",
        "get_change_records",
        "record_change",
    )
    for name in names:
        for prefix in ("", "revit_"):
            with pytest.raises(AllowlistError, match=prefix + name):
                _load(_tool(name=prefix + name))


def test_ports_revit_extensions() -> None:
    """`ToolInfo.attended` defaults to False and `HostInstance.pid` is optional (plan 0011 T1)."""
    plain = ToolInfo(name="revit_list_levels", effect="read", action="plain", host_key="revit")
    attended = ToolInfo(
        name="revit_change_element_type", effect="write", action="plain", host_key="revit", attended=True
    )
    assert plain.attended is False
    assert attended.attended is True
    ts = "2026-01-01T00:00:00.000Z"
    assert HostInstance(instance_id="pipe", process_started_at=ts, program="revit").pid is None
    assert HostInstance(instance_id="pipe", pid=1, process_started_at=ts, program="revit").pid == 1
    with pytest.raises(ValidationError):
        HostInstance(instance_id="pipe", pid=0, process_started_at=ts, program="revit")


_SAP2000_SPEC = Path(__file__).resolve().parents[3] / "docs" / "specs" / "0012-sap2000-adapter.md"
# Spec 0012 section 4.1: serve and serve-diff are on the allowlist; gap and not served are refused.
_ETABS_FINGERPRINT = "67e0f08ace144fdc41f43882b6671c4296899b36bbfb122433ef879c2e2ebdd1"
_SAFE_FINGERPRINT = "ccdab3c9461b60387569af2ec7acc214c0803bd7953a5d66ca380e1c87c38025"


def _coverage_tools(status_prefix: str) -> frozenset[str]:
    """Tool names whose coverage-table status starts with `status_prefix` (spec 0012 section 4.1)."""
    import re

    found: set[str] = set()
    for line in _SAP2000_SPEC.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `csi_"):
            continue
        parts = [part.strip() for part in line.strip("|").split("|")]
        tools_cell, status = parts[0], parts[1].lower()
        if not status.startswith(status_prefix):
            continue
        found.update(re.findall(r"csi_[a-z0-9_]+", tools_cell))
    return frozenset(found)


def test_sap2000_entries_match_coverage_table() -> None:
    """AC2: packaged CSI allowlist for SAP2000 is exactly the serve and serve-diff rows of spec 0012 section 4.1."""
    serve = _coverage_tools("serve")
    # `csi_design_run` also appears as a gap row for aluminum/coldformed; the tool itself is served (steel/concrete).
    assert "csi_design_run" in serve
    full = csi_allowlist()
    sap = full.for_product("SAP2000")
    etabs = full.for_product("ETABS")
    safe = full.for_product("SAFE")
    assert sap.product == "SAP2000"
    assert sap.build_expectation().product == "SAP2000"
    assert sap.tool_names == serve
    assert {tool.name for tool in sap.tools} == serve
    for tool in sap.tools:
        assert "SAP2000" in tool.products
        if tool.effect == "write":
            assert tool.readback is not None

    launch = sap.descriptor("csi_launch")
    assert (launch.kind, launch.effect, launch.args_model, launch.confirm, launch.products) == (
        "session",
        "write",
        "LaunchArgs",
        "never",
        ("ETABS", "SAFE", "SAP2000"),
    )
    unlock = sap.descriptor("csi_unlock_model")
    assert (
        unlock.kind,
        unlock.timeout_class,
        unlock.effect,
        unlock.action,
        unlock.args_model,
        unlock.units,
        unlock.confirm,
        unlock.readback,
        unlock.products,
    ) == ("write", "call", "write", "unlock", "UnlockModelArgs", "none", "approved", "locked", ("SAP2000",))
    add_frame = sap.descriptor("csi_add_frame_by_coord")
    assert (
        add_frame.kind,
        add_frame.effect,
        add_frame.args_model,
        add_frame.units,
        add_frame.readback,
        add_frame.products,
    ) == ("write", "write", "AddFrameByCoordArgs", "token", "frame", ("SAP2000",))
    design = sap.descriptor("csi_design_run")
    assert (design.kind, design.effect, design.action, design.confirm, design.products) == (
        "design",
        "write",
        "design",
        "approved",
        ("ETABS", "SAP2000"),
    )
    assert etabs.tool_fingerprint == _ETABS_FINGERPRINT
    assert safe.tool_fingerprint == _SAFE_FINGERPRINT
    assert "csi_unlock_model" not in etabs.tool_names
    assert "csi_add_frame_by_coord" not in etabs.tool_names
    assert "csi_list_stories" not in sap.tool_names


def test_sap2000_gap_tools_refused() -> None:
    """AC2: a tool marked gap or not served is absent from the SAP2000 allowlist (INVALID_ARGUMENT at the tool port)."""
    sap = csi_allowlist().for_product("SAP2000")
    serve = _coverage_tools("serve")
    refused = (_coverage_tools("gap") | _coverage_tools("not served") | _coverage_tools("refused")) - serve
    assert refused
    for name in sorted(refused):
        assert name not in sap.tool_names
        with pytest.raises(KeyError, match=name):
            sap.descriptor(name)


def test_escape_hatches_refused_for_sap2000() -> None:
    """AC2: escape hatches are absent from the SAP2000 allowlist and refused at load for product SAP2000."""
    sap = csi_allowlist().for_product("SAP2000")
    names = {tool.name for tool in sap.tools}
    assert names
    assert names.isdisjoint(ESCAPE_HATCH_NAMES)
    assert not [n for n in names if any(m in n for m in ("script", "invoke", "eval", "tables_apply"))]
    etabs_entry = _tool(name="csi_list_frames", products=["ETABS"])
    header = (
        f'adapter = "test-adapter"\nsasaah_commit = "{COMMIT}"\nalso_tested_commits = []\n'
        f'fingerprint = {{ ETABS = "{SHA}", SAP2000 = "{"d" * 64}" }}\nfingerprint_source = "s12-inventory"\n'
    )
    for name in (*ESCAPE_HATCH_NAMES, "x_script_y", "x_invoke_y", "x_eval_y", "x_tables_apply"):
        text = _text(etabs_entry, _tool(name=name, products=["SAP2000"]), header=header)
        with pytest.raises(AllowlistError, match=name):
            load_allowlist(text, "test.toml", product="SAP2000")


def test_idea_entries_match_classification() -> None:
    """AC2: the packaged IDEA allowlist serves exactly the 9 tools of spec 0014 section 4.4 with their fields."""
    from helpers.idea_classification import SERVED

    from eng_harness.adapters.idea import idea_allowlist

    allowlist = idea_allowlist()
    assert allowlist.adapter == "sasaah-idea-mcp"
    assert allowlist.routes == ("native", "rest")
    assert allowlist.product == "IDEA"
    assert allowlist.fingerprint_source == "s12-inventory"
    assert set(allowlist.tool_names) == SERVED
    assert len(allowlist.tools) == 9

    expected = {
        "idea_status": (
            "session",
            "session",
            "read",
            "plain",
            "never",
            ("native", "rest"),
            "harness.idea_status/1",
            None,
        ),
        "idea_open_project": (
            "session",
            "call",
            "write",
            "open",
            "never",
            ("rest",),
            "harness.idea_project/1",
            "idea_list_connections",
        ),
        "idea_close_project": (
            "session",
            "call",
            "write",
            "plain",
            "never",
            ("rest",),
            "harness.idea_project/1",
            "closed",
        ),
        "idea_list_connections": (
            "read",
            "call",
            "read",
            "plain",
            "never",
            ("rest",),
            "harness.idea_project/1",
            None,
        ),
        "idea_calculate": (
            "analysis",
            "long",
            "write",
            "analysis",
            "approved",
            ("rest",),
            "verdicts.set/1",
            "checks",
        ),
        "idea_get_check_results": (
            "read",
            "call",
            "read",
            "plain",
            "never",
            ("rest",),
            "verdicts.set/1",
            None,
        ),
        "idea_native_get_loads": (
            "read",
            "call",
            "read",
            "plain",
            "never",
            ("native",),
            "harness.idea_loads/1",
            None,
        ),
        "idea_native_set_loads": (
            "write",
            "call",
            "write",
            "plain",
            "approved",
            ("native",),
            "harness.idea_loads/1",
            "idea_native_get_loads",
        ),
        "idea_native_calculate": (
            "analysis",
            "long",
            "read",
            "analysis",
            "never",
            ("native",),
            "verdicts.set/1",
            None,
        ),
    }
    for tool in allowlist.tools:
        kind, timeout, effect, action, confirm, routes, result_kind, readback = expected[tool.name]
        assert tool.kind == kind
        assert tool.timeout_class == timeout
        assert tool.effect == effect
        assert tool.action == action
        assert tool.confirm == confirm
        assert tool.routes == routes
        assert tool.result_kind == result_kind
        assert tool.readback == readback
        assert tool.units == "none"
        assert tool.products == ("IDEA",)


def test_idea_gap_and_not_served_refused() -> None:
    """AC2: gap and not-served tools are absent from the allowlist (INVALID_ARGUMENT at the ToolPort)."""
    from helpers.idea_classification import GAP, NOT_SERVED, SERVED

    from eng_harness.adapters.idea import idea_allowlist

    allowlist = idea_allowlist()
    assert set(allowlist.tool_names) == SERVED
    for name in sorted(GAP | NOT_SERVED):
        with pytest.raises(KeyError):
            allowlist.descriptor(name)


def test_idea_run_script_refused() -> None:
    """AC2: idea_run_script is an escape hatch refused at allowlist load; the packaged file does not list it."""
    from eng_harness.adapters._allowlist import AllowlistError, load_allowlist
    from eng_harness.adapters.idea import idea_allowlist

    names = {tool.name for tool in idea_allowlist().tools}
    assert "idea_run_script" not in names
    assert not any("script" in n or "invoke" in n or "eval" in n or "tables_apply" in n for n in names)

    header = (
        'adapter = "sasaah-idea-mcp"\n'
        'sasaah_commit = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"\n'
        "also_tested_commits = []\n"
        'fingerprint = { IDEA = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" }\n'
        'fingerprint_source = "s12-inventory"\n'
        'routes = ["native", "rest"]\n'
    )
    entry = (
        'tool = [{ name = "idea_run_script", kind = "session", timeout_class = "session", '
        'effect = "read", action = "plain", args_model = "ScriptArgs", units = "none", '
        'confirm = "never", products = ["IDEA"], routes = ["native"] }]\n'
    )
    with pytest.raises(AllowlistError, match="idea_run_script"):
        load_allowlist(header + entry, "idea/_allowlist.toml", route="native")


_ETABS_EXPECTED: dict[str, tuple[str, str, str, str, str, str | None, str | None]] = {
    # name: (kind, timeout_class, effect, action, confirm, result_kind, readback); spec 0016 sections 4.4 to 4.7.
    "etabs_open_model": ("session", "call", "write", "open", "never", None, "model_file"),
    "etabs_save_model": ("session", "call", "write", "save", "approved", None, "model_file"),
    "etabs_save_model_as": ("session", "call", "write", "save", "approved", None, "model_file"),
    "etabs_get_server_info": ("session", "session", "read", "plain", "never", None, None),
    "etabs_check_model": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_model_status": ("read", "call", "read", "plain", "never", "harness.csi_model_status/1", None),
    "etabs_list_stories": ("read", "call", "read", "plain", "never", "model.stories/1", None),
    "etabs_list_grids": ("read", "call", "read", "plain", "never", "model.grid_system/1", None),
    "etabs_list_frames": ("read", "call", "read", "plain", "never", "model.frame_placements/1", None),
    "etabs_get_frame_details": ("read", "call", "read", "plain", "never", None, None),
    "etabs_list_frame_sections": ("read", "call", "read", "plain", "never", "model.sections/1", None),
    "etabs_list_area_sections": ("read", "call", "read", "plain", "never", "model.sections/1", None),
    "etabs_list_materials": ("read", "call", "read", "plain", "never", "model.materials/1", None),
    "etabs_list_areas": ("read", "call", "read", "plain", "never", "model.area_placements/1", None),
    "etabs_get_area_details": ("read", "call", "read", "plain", "never", None, None),
    "etabs_list_load_patterns": ("read", "call", "read", "plain", "never", "model.load_set/1", None),
    "etabs_list_load_cases": ("read", "call", "read", "plain", "never", "model.load_set/1", None),
    "etabs_list_load_combinations": ("read", "call", "read", "plain", "never", "model.load_set/1", None),
    "etabs_get_assigned_loads": ("read", "call", "read", "plain", "never", None, None),
    "etabs_list_joints": ("read", "call", "read", "plain", "never", "model.joint_restraints/1", None),
    "etabs_get_joint_reactions": ("read", "call", "read", "plain", "never", "forces.joint_reactions/1", None),
    "etabs_get_frame_forces": ("read", "call", "read", "plain", "never", "forces.member_end/1", None),
    "etabs_get_story_drifts": ("read", "call", "read", "plain", "never", "forces.story_drifts/1", None),
    "etabs_get_base_reactions": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_joint_displacements": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_modal_results": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_frame_joint_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_area_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_link_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_pier_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_spandrel_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_story_forces": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_analysis_status": ("read", "call", "read", "plain", "never", None, None),
    "etabs_list_tables": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_table_fields": ("read", "call", "read", "plain", "never", None, None),
    "etabs_read_table": ("read", "call", "read", "plain", "never", None, None),
    "etabs_run_analysis": ("analysis", "long", "write", "analysis", "never", None, "analysis_status"),
    "etabs_set_run_cases": ("write", "call", "write", "plain", "never", None, "run_flags"),
    "etabs_delete_analysis_results": ("write", "call", "write", "unlock", "approved", None, "locked"),
    "etabs_run_design": ("design", "long", "write", "design", "never", None, "design_results"),
    "etabs_get_design_results": ("read", "call", "read", "plain", "never", "harness.csi_design_results/1", None),
    "etabs_get_shear_wall_design_results": ("read", "call", "read", "plain", "never", None, None),
    "etabs_get_slab_design_results": ("read", "call", "read", "plain", "never", None, None),
    "etabs_list_design_combinations": ("read", "call", "read", "plain", "never", None, None),
    "etabs_reconcile_operation": ("read", "call", "read", "plain", "never", None, None),
    "etabs_define_frame_sections": ("write", "call", "write", "plain", "never", None, "frame_section"),
    "etabs_define_area_sections": ("write", "call", "write", "plain", "never", None, "area_section"),
    "etabs_define_materials": ("write", "call", "write", "plain", "never", None, "material"),
    "etabs_define_frame_section_reinforcement": (
        "write",
        "call",
        "write",
        "plain",
        "never",
        None,
        "frame_reinforcement",
    ),
    "etabs_define_load_patterns": ("write", "call", "write", "plain", "never", None, "load_pattern"),
    "etabs_define_load_combinations": ("write", "call", "write", "plain", "never", None, "load_combination"),
    "etabs_define_auto_seismic": ("write", "call", "write", "plain", "never", None, "auto_seismic"),
    "etabs_define_auto_wind": ("write", "call", "write", "plain", "never", None, "auto_wind"),
    "etabs_define_mass_source": ("write", "call", "write", "plain", "never", None, "mass_source"),
    "etabs_assign_frame_sections": ("write", "call", "write", "plain", "never", None, "frame_section"),
    "etabs_assign_area_sections": ("write", "call", "write", "plain", "never", None, "area_section"),
    "etabs_assign_frame_loads": ("write", "call", "write", "plain", "never", None, "frame_load"),
    "etabs_assign_area_loads": ("write", "call", "write", "plain", "never", None, "area_load"),
    "etabs_assign_joint_loads": ("write", "call", "write", "plain", "never", None, "joint_load"),
    "etabs_assign_restraints": ("write", "call", "write", "plain", "never", None, "restraint"),
    "etabs_assign_frame_local_axes": ("write", "call", "write", "plain", "never", None, "frame_axes"),
    "etabs_assign_frame_end_offsets": ("write", "call", "write", "plain", "never", None, "frame_offsets"),
    "etabs_assign_frame_releases": ("write", "call", "write", "plain", "never", None, "frame_releases"),
    "etabs_assign_frame_insertion_points": ("write", "call", "write", "plain", "never", None, "frame_insertion"),
    "etabs_assign_area_insertion_points": ("write", "call", "write", "plain", "never", None, "area_insertion"),
    "etabs_assign_frame_modifiers": ("write", "call", "write", "plain", "never", None, "frame_modifiers"),
    "etabs_assign_area_modifiers": ("write", "call", "write", "plain", "never", None, "area_modifiers"),
    "etabs_assign_diaphragms": ("write", "call", "write", "plain", "never", None, "diaphragm"),
    "etabs_assign_groups": ("write", "call", "write", "plain", "never", None, "group"),
    "etabs_assign_pier_labels": ("write", "call", "write", "plain", "never", None, "pier_label"),
    "etabs_assign_spandrel_labels": ("write", "call", "write", "plain", "never", None, "spandrel_label"),
    "etabs_move_objects": ("write", "call", "write", "plain", "never", None, "moved_objects"),
    "etabs_delete_objects": ("write", "call", "write", "delete", "approved", None, "objects"),
    "etabs_delete_definitions": ("write", "call", "write", "delete", "approved", None, "definitions"),
    "etabs_delete_loads": ("write", "call", "write", "delete", "approved", None, "loads"),
}

_ETABS_NOT_SERVED = frozenset(
    {
        # Never called by the spec 0016 mapping: session identity is by startup flags, models come from
        # files, views and plans are out of v1, and objects, stories, cases, links, tendons, springs,
        # diaphragms, groups and preferences are read or defined outside the v1 edit and state sets.
        "etabs_create_model",
        "etabs_close_model",
        "etabs_get_project_info",
        "etabs_set_project_info",
        "etabs_export_model",
        "etabs_export_joint",
        "etabs_get_analysis_messages",
        "etabs_get_selection",
        "etabs_get_joint_connectivity",
        "etabs_get_view_state",
        "etabs_list_windows",
        "etabs_list_links",
        "etabs_list_tendons",
        "etabs_list_link_properties",
        "etabs_list_spring_properties",
        "etabs_list_diaphragms",
        "etabs_list_groups",
        "etabs_list_pier_labels",
        "etabs_list_spandrel_labels",
        "etabs_add_areas",
        "etabs_add_frames",
        "etabs_add_joints",
        "etabs_add_links",
        "etabs_add_tendons",
        "etabs_add_grid_systems",
        "etabs_add_area_openings",
        "etabs_add_replicated_objects",
        "etabs_add_story",
        "etabs_delete_story",
        "etabs_edit_grid_lines",
        "etabs_edit_story",
        "etabs_set_merge_tolerance",
        "etabs_define_load_cases",
        "etabs_define_stories",
        "etabs_define_diaphragms",
        "etabs_define_groups",
        "etabs_define_pier_labels",
        "etabs_define_spandrel_labels",
        "etabs_define_link_properties",
        "etabs_define_spring_properties",
        "etabs_define_tendon_sections",
        "etabs_define_response_spectrum_functions",
        "etabs_define_rs_cases",
        "etabs_set_active_dof",
        "etabs_set_design_combinations",
        "etabs_set_design_overwrites",
        "etabs_set_design_preferences",
        "etabs_get_design_preferences",
        "etabs_assign_frame_material_overwrite",
        "etabs_assign_joint_mass",
        "etabs_assign_area_springs",
        "etabs_assign_joint_springs",
        "etabs_assign_tendon_properties",
        "etabs_assign_tendon_loads",
        "etabs_check_plan",
        "etabs_delete_plan",
        "etabs_get_plan",
        "etabs_list_plans",
        "etabs_run_plan",
        "etabs_save_plan",
        "etabs_export_view_image",
        "etabs_set_active_window",
        "etabs_set_app_window",
        "etabs_set_selection",
        "etabs_set_view",
        "etabs_set_view_options",
        "etabs_set_view_results",
        "etabs_set_view_zoom",
        "etabs_set_window_layout",
    }
)


def test_etabs_entries_complete() -> None:
    """AC7: the packaged etabs-mcp allowlist serves exactly the v1 surface of spec 0016 sections
    4.4 to 4.7, every entry complete, with no target parameter and no plans toolset."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    allowlist = etabs_mcp_allowlist()
    assert allowlist.adapter == "etabs-mcp"
    assert allowlist.product == "ETABS"
    assert set(allowlist.tool_names) == set(_ETABS_EXPECTED)
    assert {tool.name for tool in allowlist.tools} == set(_ETABS_EXPECTED)
    for tool in allowlist.tools:
        kind, timeout, effect, action, confirm, result_kind, readback = _ETABS_EXPECTED[tool.name]
        assert (tool.kind, tool.timeout_class, tool.effect, tool.action) == (kind, timeout, effect, action)
        assert (tool.confirm, tool.result_kind, tool.readback) == (confirm, result_kind, readback)
        assert tool.products == ("ETABS",)
        assert tool.routes is None  # the server has no routes; one topology serves everything
        assert tool.units == "none"  # every quantity is an explicit unit-suffixed field (spec 4.5 to 4.7)
        assert "target" not in tool.args_model.lower()  # no entry carries a target parameter (spec 4.3)
        if tool.effect == "write":
            assert tool.readback is not None
    for name in sorted(_ETABS_NOT_SERVED):
        with pytest.raises(KeyError, match=name):
            allowlist.descriptor(name)
    assert len(_ETABS_EXPECTED) == 75  # the v1 surface of the plan task; a new tool is a reviewed data change
    assert len(_ETABS_EXPECTED) + len(_ETABS_NOT_SERVED) == 144  # every catalog tool is classified exactly once


_SAP2000_MCP_SPEC = Path(__file__).resolve().parents[3] / "docs" / "specs" / "0018-sap2000-mcp-adapter.md"
# Spec 0018 section 4.3: kind, timeout class, effect, action, confirm (spec 0002 section 4.5.1), the argument
# model of the generated tool reference, and the read-back helper for writes. No entry carries `result_kind`
# in T1 (no reader is wired yet); every quantity is an explicit unit-suffixed field, so `units` is "none".
_SAP2000_MCP_EXPECTED: dict[str, tuple[str, str, str, str, str, str, str | None]] = {
    # name: (kind, timeout_class, effect, action, confirm, args_model, readback)
    "sap_get_server_info": ("session", "session", "read", "plain", "never", "GetServerInfoInput", None),
    "sap_get_model_status": ("read", "call", "read", "plain", "never", "GetModelStatusInput", None),
    "sap_reconcile_operation": ("session", "call", "read", "plain", "never", "ReconcileOperationInput", None),
    "sap_check_model": ("read", "call", "read", "plain", "never", "CheckModelInput", None),
    "sap_create_model": ("session", "call", "write", "open", "approved", "CreateModelInput", "model_file"),
    "sap_open_model": ("session", "call", "write", "open", "approved", "OpenModelInput", "model_file"),
    "sap_save_model": ("write", "call", "write", "save", "approved", "SaveModelInput", "model_file"),
    "sap_save_model_as": ("write", "call", "write", "save", "approved", "SaveModelAsInput", "model_file"),
    "sap_close_model": ("session", "call", "write", "plain", "approved", "CloseModelInput", "model_file"),
    "sap_delete_analysis_results": (
        "write",
        "call",
        "write",
        "unlock",
        "approved",
        "DeleteAnalysisResultsInput",
        "locked",
    ),
    "sap_list_joints": ("read", "call", "read", "plain", "never", "ListJointsInput", None),
    "sap_list_frames": ("read", "call", "read", "plain", "never", "ListFramesInput", None),
    "sap_list_areas": ("read", "call", "read", "plain", "never", "ListAreasInput", None),
    "sap_get_frame_details": ("read", "call", "read", "plain", "never", "GetFrameDetailsInput", None),
    "sap_get_area_details": ("read", "call", "read", "plain", "never", "GetAreaDetailsInput", None),
    "sap_get_joint_connectivity": ("read", "call", "read", "plain", "never", "GetJointConnectivityInput", None),
    "sap_get_assigned_loads": ("read", "call", "read", "plain", "never", "GetAssignedLoadsInput", None),
    "sap_get_selection": ("read", "call", "read", "plain", "never", "GetSelectionInput", None),
    "sap_list_materials": ("read", "call", "read", "plain", "never", "ListMaterialsInput", None),
    "sap_list_frame_sections": ("read", "call", "read", "plain", "never", "ListFrameSectionsInput", None),
    "sap_list_area_sections": ("read", "call", "read", "plain", "never", "ListAreaSectionsInput", None),
    "sap_list_load_patterns": ("read", "call", "read", "plain", "never", "ListLoadPatternsInput", None),
    "sap_list_load_cases": ("read", "call", "read", "plain", "never", "ListLoadCasesInput", None),
    "sap_list_load_combinations": ("read", "call", "read", "plain", "never", "ListLoadCombinationsInput", None),
    "sap_list_groups": ("read", "call", "read", "plain", "never", "ListGroupsInput", None),
    "sap_list_constraints": ("read", "call", "read", "plain", "never", "ListConstraintsInput", None),
    "sap_list_coordinate_systems": ("read", "call", "read", "plain", "never", "ListCoordinateSystemsInput", None),
    "sap_list_section_cuts": ("read", "call", "read", "plain", "never", "ListSectionCutsInput", None),
    "sap_define_materials": ("write", "call", "write", "plain", "approved", "DefineMaterialsInput", "material"),
    "sap_define_frame_sections": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "DefineFrameSectionsInput",
        "frame_section",
    ),
    "sap_define_area_sections": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "DefineAreaSectionsInput",
        "area_section",
    ),
    "sap_define_load_patterns": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "DefineLoadPatternsInput",
        "load_pattern",
    ),
    "sap_define_load_cases": ("write", "call", "write", "plain", "approved", "DefineLoadCasesInput", "load_case"),
    "sap_define_load_combinations": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "DefineLoadCombinationsInput",
        "load_combination",
    ),
    "sap_define_constraints": ("write", "call", "write", "plain", "approved", "DefineConstraintsInput", "constraint"),
    "sap_define_groups": ("write", "call", "write", "plain", "approved", "DefineGroupsInput", "group"),
    "sap_define_coordinate_systems": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "DefineCoordinateSystemsInput",
        "coordinate_system",
    ),
    "sap_define_mass_source": ("write", "call", "write", "plain", "approved", "DefineMassSourceInput", "mass_source"),
    "sap_define_functions": ("write", "call", "write", "plain", "approved", "DefineFunctionsInput", "function"),
    "sap_delete_definitions": (
        "write",
        "call",
        "write",
        "delete",
        "approved",
        "DeleteDefinitionsInput",
        "definitions",
    ),
    "sap_add_frames": ("write", "call", "write", "plain", "approved", "AddFramesInput", "frame"),
    "sap_add_areas": ("write", "call", "write", "plain", "approved", "AddAreasInput", "area"),
    "sap_assign_frame_sections": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "AssignFrameSectionsInput",
        "frame_section",
    ),
    "sap_assign_area_sections": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "AssignAreaSectionsInput",
        "area_section",
    ),
    "sap_assign_restraints": ("write", "call", "write", "plain", "approved", "AssignRestraintsInput", "restraint"),
    "sap_assign_joint_loads": ("write", "call", "write", "plain", "approved", "AssignJointLoadsInput", "joint_load"),
    "sap_assign_frame_loads": ("write", "call", "write", "plain", "approved", "AssignFrameLoadsInput", "frame_load"),
    "sap_assign_area_loads": ("write", "call", "write", "plain", "approved", "AssignAreaLoadsInput", "area_load"),
    "sap_assign_frame_local_axes": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "AssignFrameLocalAxesInput",
        "frame_axes",
    ),
    "sap_assign_area_local_axes": (
        "write",
        "call",
        "write",
        "plain",
        "approved",
        "AssignAreaLocalAxesInput",
        "area_axes",
    ),
    "sap_set_run_cases": ("write", "call", "write", "plain", "approved", "SetRunCasesInput", "run_flags"),
    "sap_run_analysis": ("analysis", "long", "write", "analysis", "approved", "RunAnalysisInput", "analysis_status"),
    "sap_get_analysis_status": ("read", "call", "read", "plain", "never", "GetAnalysisStatusInput", None),
    "sap_get_joint_reactions": ("read", "call", "read", "plain", "never", "ResultInput", None),
    "sap_get_frame_forces": ("read", "call", "read", "plain", "never", "ResultInput", None),
    "sap_get_base_reactions": ("read", "call", "read", "plain", "never", "ResultInput", None),
    "sap_run_design": ("design", "long", "write", "design", "approved", "RunDesignInput", "design_results"),
    "sap_get_design_results": ("read", "call", "read", "plain", "never", "GetDesignResultsInput", None),
    "sap_list_design_combinations": ("read", "call", "read", "plain", "never", "ListDesignCombinationsInput", None),
    "sap_list_tables": ("read", "call", "read", "plain", "never", "ListTablesInput", None),
    "sap_get_table_fields": ("read", "call", "read", "plain", "never", "GetTableFieldsInput", None),
    "sap_read_table": ("read", "call", "read", "plain", "never", "ReadTableInput", None),
    # Lane 9b: the real server annotates sap_export_joint as a write (it writes a package and
    # journals an op_id); the old read entry contradicted the server, so it becomes a write.
    "sap_export_joint": ("write", "call", "write", "plain", "approved", "ExportJointInput", "joint_package"),
}

# The `view` toolset of the generated tool reference (spec 0018 section 4.3): never enabled in v1.
_SAP2000_MCP_VIEW_TOOLS = frozenset(
    {
        "sap_list_windows",
        "sap_set_active_window",
        "sap_set_window_layout",
        "sap_set_app_window",
        "sap_get_view_state",
        "sap_set_view",
        "sap_set_view_zoom",
        "sap_set_view_options",
        "sap_set_view_results",
        "sap_set_selection",
        "sap_export_view_image",
    }
)


def _sap2000_mcp_coverage(status_prefix: str) -> frozenset[str]:
    """Tool names whose coverage-table status starts with `status_prefix` (spec 0018 section 4.3)."""
    import re

    found: set[str] = set()
    for line in _SAP2000_MCP_SPEC.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `sap_") and not line.startswith("| `plans` toolset ("):
            # Serve rows name each tool first; the plans row names the toolset first and the tools in
            # parentheses (spec 0018 section 4.3). The view row names no tool, so it stays uncovered here.
            continue
        parts = [part.strip() for part in line.strip("|").split("|")]
        tools_cell, status = parts[0], parts[1].lower()
        if not status.startswith(status_prefix):
            continue
        found.update(re.findall(r"sap_[a-z0-9_]+", tools_cell))
    return frozenset(found)


def test_sap2000_mcp_entries_match_coverage_table() -> None:
    """AC2: packaged sap2000-mcp allowlist is exactly the serve rows of spec 0018 section 4.3, every
    entry complete, with no instance target and neither the plans nor the view toolset."""
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    serve = _sap2000_mcp_coverage("serve")
    allowlist = sap2000_mcp_allowlist()
    assert allowlist.adapter == "sap2000-mcp"
    assert allowlist.product == "SAP2000"
    assert set(allowlist.tool_names) == serve
    assert {tool.name for tool in allowlist.tools} == serve
    assert set(_SAP2000_MCP_EXPECTED) == serve  # the table below classifies every serve row exactly once
    for tool in allowlist.tools:
        kind, timeout, effect, action, confirm, args_model, readback = _SAP2000_MCP_EXPECTED[tool.name]
        assert (tool.kind, tool.timeout_class, tool.effect, tool.action) == (kind, timeout, effect, action)
        assert (tool.confirm, tool.args_model, tool.readback) == (confirm, args_model, readback)
        assert tool.result_kind is None  # T1 wires no reader; later tasks map replies to kinds in code
        assert tool.products == ("SAP2000",)
        assert tool.routes is None  # the server has no routes; one topology serves everything
        assert tool.units == "none"  # every quantity is an explicit unit-suffixed field (spec 4.5 to 4.7)
        assert "target" not in tool.args_model.lower()  # no entry carries an instance target (spec 4.2)
        if tool.effect == "write":
            assert tool.readback is not None
    assert len(_SAP2000_MCP_EXPECTED) == 63  # the v1 serve surface; a new tool is a reviewed data change


def test_unlisted_tools_refused_for_sap2000_mcp() -> None:
    """AC2: a `not served` tool of the coverage table, or a `view` toolset tool, is absent from the
    sap2000-mcp allowlist (`INVALID_ARGUMENT` at the tool port once T3 wires it)."""
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    allowlist = sap2000_mcp_allowlist()
    refused = {name for name in _sap2000_mcp_coverage("not served") if not name.endswith("_")}
    refused |= _SAP2000_MCP_VIEW_TOOLS
    refused -= set(allowlist.tool_names)
    assert refused  # the plans toolset, the view toolset and the v1-out-of-scope tools
    assert "sap_run_plan" in refused  # the plans toolset is never enabled (spec 0018 section 4.1 rule 3)
    assert "sap_set_view" in refused  # the view toolset is not adopted in v1 (spec 0018 section 4.3)
    assert "sap_add_joints" in refused  # SP-8: no workflow names it in v1
    for name in sorted(refused):
        assert name not in allowlist.tool_names
        with pytest.raises(KeyError, match=name):
            allowlist.descriptor(name)


_IDEA_STATICA_SCHEMAS = Path(__file__).resolve().parents[2] / "fakes" / "idea_statica" / "schemas.json"
_IDEA_STATICA_ROUTES = {"legacy21": "21", "rest": "24"}


def _idea_statica_documented() -> dict[str, Any]:
    """The pinned coverage catalog of the synthetic fake (commit e3a38727), as reviewed data."""
    raw = json.loads(_IDEA_STATICA_SCHEMAS.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_idea_statica_entries_match_classification() -> None:
    """AC2: each route serves exactly the implemented non-view tools of that version, with the
    classification of the pinned coverage (timeout mapping, confirm on destructive, args model)."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    documented = {tool["name"]: tool for tool in _idea_statica_documented()["tools"]}
    for route, major in _IDEA_STATICA_ROUTES.items():
        allowlist = idea_statica_mcp_allowlist(route)
        assert allowlist.adapter == "idea-statica-mcp"
        assert allowlist.sasaah_commit == "e3a38727f57cf90065d9ad53c26eebced87c615c"
        assert allowlist.routes == ("legacy21", "rest")
        assert allowlist.route == route
        expected = {
            name
            for name, tool in documented.items()
            if tool["toolset"] != "view" and tool["support"][major] == "implemented"
        }
        assert set(allowlist.tool_names) == expected
        assert {tool.name for tool in allowlist.tools} == expected
        for tool in allowlist.tools:
            covered = documented[tool.name]
            assert tool.timeout_class == ("long" if covered["timeout_class"] == "long" else "call")
            assert tool.confirm == ("approved" if covered["annotations"]["destructive"] else "never")
            assert tool.args_model == covered["input_schema"]["title"]
            assert tool.result_kind == covered["output_kind"]
            assert tool.products == ("IDEA",)
            assert tool.units == "none"
            assert tool.routes is not None
            assert route in tool.routes
            if tool.effect == "write":
                assert tool.readback is not None
        # The destructive file operations carry the approval confirm of section 4.4.
        for name in ("idea_save_project", "idea_close_project"):
            assert allowlist.descriptor(name).confirm == "approved"
    assert len(idea_statica_mcp_allowlist("legacy21").tools) == 28  # the 21.x implemented set minus view
    assert len(idea_statica_mcp_allowlist("rest").tools) == 44  # the 24.x/26.x implemented set


def test_idea_statica_unsupported_refused() -> None:
    """AC2: a tool unsupported on the connected route is refused with NOT_SUPPORTED_BY_VERSION naming
    the recorded coverage reason, without serving it; the same tool serves on the other route."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist, refuse_tool

    documented = {tool["name"]: tool for tool in _idea_statica_documented()["tools"]}
    legacy = idea_statica_mcp_allowlist("legacy21")
    reason = documented["idea_list_templates"]["unsupported_reason"]["21"]
    assert reason
    with pytest.raises(ContractError) as refused:
        refuse_tool(legacy, "idea_list_templates")
    assert refused.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
    assert refused.value.detail.field == "tool"
    assert reason in refused.value.detail.message
    assert "idea_list_templates" not in legacy.tool_names
    # Every unsupported non-view tool of the route refuses the same way, with its own reason.
    for entry in legacy.unsupported:
        if "legacy21" not in entry.routes:
            continue
        with pytest.raises(ContractError) as refused_row:
            refuse_tool(legacy, entry.tool)
        assert refused_row.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
        assert entry.reason in refused_row.value.detail.message
    # The pass/fail split and the library repair are refused on every route.
    for route in _IDEA_STATICA_ROUTES:
        allowlist = idea_statica_mcp_allowlist(route)
        for name in (
            "idea_apply_pass_fail_split",
            "idea_apply_library_link_repair",
            "idea_create_connection_from_joint",
        ):
            with pytest.raises(ContractError) as refused_all:
                refuse_tool(allowlist, name)
            assert refused_all.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
    # Served on rest, refused tool in hand: the descriptor comes back.
    assert refuse_tool(idea_statica_mcp_allowlist("rest"), "idea_list_templates").name == "idea_list_templates"


def test_idea_statica_view_not_served() -> None:
    """AC2: view tools and unknown names are refused with INVALID_ARGUMENT and field `tool` on both routes."""
    from eng_contract.errors import ContractError, ErrorCode

    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist, refuse_tool

    documented = {tool["name"]: tool for tool in _idea_statica_documented()["tools"]}
    view = sorted(name for name, tool in documented.items() if tool["toolset"] == "view")
    assert len(view) == 4
    for route in _IDEA_STATICA_ROUTES:
        allowlist = idea_statica_mcp_allowlist(route)
        for name in (*view, "idea_no_such_tool"):
            assert name not in allowlist.tool_names
            with pytest.raises(ContractError) as refused:
                refuse_tool(allowlist, name)
            assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert refused.value.detail.field == "tool"
            assert refused.value.detail.received == name
