from dataclasses import replace
from typing import Any

import pytest

from eng_ui.demo import DemoGateway
from eng_ui.demo_system import check_url, fingerprint, is_escape
from eng_ui.gateway import (
    Confirm,
    ConnState,
    GatewayError,
    NoticeKind,
    NotifyPrefs,
    PermissionMode,
    ProviderDraft,
    ProviderKind,
    ProviderRole,
    ServerDraft,
    ToolEffect,
    Transport,
)
from eng_ui.hosts import Found

COMMAND = r"C:\servers\my-mcp\my-mcp.exe"


def _input_hash(gw: Any, request_id: str) -> str:
    """The hash of the input request as the ask card showed it (what an answer must quote)."""
    view = gw.input_request(request_id)
    assert view is not None
    return str(view.shown_sha256)


def _sign_off_hash(gw: Any, run_id: str) -> str:
    """The hash of the sign-off as the sign-off page showed it (what a sign-off must quote)."""
    detail = gw.run(run_id)
    assert detail is not None
    return str(detail.sign_off_sha256)


def _draft(**changes: Any) -> ServerDraft:
    base = ServerDraft("my-mcp", Transport.STDIO, command=COMMAND, args=("--demo",), env={"LOG_LEVEL": "info"})
    return replace(base, **changes)


def _provider(**changes: Any) -> ProviderDraft:
    base = ProviderDraft(
        "my-provider", ProviderKind.OPENAI_COMPATIBLE, "https://example.invalid/v1", "demo-model", "1", 1500
    )
    return replace(base, **changes)


# ---- addresses and helpers -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    ["https://example.invalid/v1", "http://127.0.0.1:8080/v1", "http://localhost:1234", "http://[::1]:9/x"],
)
def test_allowed_addresses(url: str) -> None:
    check_url(url)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ftp://example.invalid", "https"),
        ("http://example.invalid/v1", "this computer"),
        ("https://user:key@example.invalid", "key store"),
        ("https://example.invalid/v1?key=1", "query"),
        ("https://example.invalid/v1#x", "fragment"),
        ("https://", "https"),
        ("http://[::1", "valid URL"),
    ],
)
def test_refused_addresses(url: str, message: str) -> None:
    with pytest.raises(GatewayError, match=message):
        check_url(url)


def test_a_local_provider_must_be_on_this_computer() -> None:
    with pytest.raises(GatewayError, match="local provider"):
        check_url("https://example.invalid/v1", local=True)
    check_url("http://127.0.0.1:8080", local=True)


def test_escape_hatches_are_recognised() -> None:
    assert is_escape("run_script")
    assert is_escape("Invoke_Method")
    assert is_escape("tables_apply_edits")
    assert not is_escape("read_model")


def test_fingerprint_ignores_order(gateway: DemoGateway) -> None:
    entry = gateway.server("etabs-mcp")
    assert entry is not None
    tools = entry.tools
    assert fingerprint(tools) == fingerprint(tuple(reversed(tools)))


# ---- servers -------------------------------------------------------------------------------------------------------
def test_seeded_servers(gateway: DemoGateway) -> None:
    names = {e.name: e for e in gateway.servers()}
    assert set(names) == {"etabs-mcp", "safe-mcp", "dxf-mcp", "idea-statica-mcp", "demo-third-party"}
    assert names["etabs-mcp"].adapter == "etabs-mcp"
    assert names["dxf-mcp"].adapter == "generic-mcp"
    assert names["demo-third-party"].third_party
    assert names["demo-third-party"].secret_env == ("Authorization",)
    assert gateway.server("nope") is None


def test_add_a_stdio_server_then_test_declare_and_pin(gateway: DemoGateway) -> None:
    gateway.save_server(_draft(toolsets=("read",), program="ETABS"), new=True)
    entry = gateway.server("my-mcp")
    assert entry is not None
    assert entry.adapter == "generic-mcp"
    assert entry.third_party
    assert entry.state is ConnState.UNCHECKED
    with pytest.raises(GatewayError, match="test the server first"):
        gateway.pin_fingerprint("my-mcp")
    tested = gateway.test_server("my-mcp")
    assert tested.state is ConnState.CONNECTED
    assert tested.fingerprint
    with pytest.raises(GatewayError, match="declare every tool"):
        gateway.pin_fingerprint("my-mcp")
    for tool in tested.tools:
        gateway.declare_tool("my-mcp", tool.name, ToolEffect.READ, Confirm.NEVER)
    gateway.pin_fingerprint("my-mcp")
    entry = gateway.server("my-mcp")
    assert entry is not None
    assert entry.pinned_fingerprint == entry.fingerprint
    assert not entry.drifted


def test_a_changed_command_resets_the_connection(gateway: DemoGateway) -> None:
    gateway.save_server(_draft(), new=True)
    gateway.test_server("my-mcp")
    gateway.save_server(_draft(command=r"C:\servers\other.exe"), new=False)
    entry = gateway.server("my-mcp")
    assert entry is not None
    assert entry.state is ConnState.UNCHECKED
    gateway.save_server(_draft(command=r"C:\servers\other.exe", args=("--x",)), new=False)
    assert gateway.server("my-mcp") is not None


def test_add_an_http_server(gateway: DemoGateway) -> None:
    gateway.save_server(_draft(transport=Transport.HTTP, url="https://example.invalid/mcp", command=""), new=True)
    entry = gateway.server("my-mcp")
    assert entry is not None
    assert entry.transport is Transport.HTTP
    assert entry.command == ""
    with pytest.raises(GatewayError, match="https"):
        gateway.save_server(_draft(transport=Transport.HTTP, url="http://example.invalid/mcp"), new=False)


@pytest.mark.parametrize(
    ("draft", "new", "message"),
    [
        (_draft(name="My Server"), True, "server name"),
        (_draft(name="etabs-mcp"), True, "already exists"),
        (_draft(name="ghost-mcp"), False, "no server"),
        (_draft(command="my-mcp.exe"), True, "full path"),
        (_draft(env={"1BAD": "x"}), True, "variable name"),
        (_draft(env={"API_KEY": "x"}), True, "secret values"),
        (_draft(env={"DB_PASSWORD": "x"}), True, "secret values"),
        (_draft(toolsets=("bad set",)), True, "toolset"),
        (_draft(program="Excel"), True, "supported program"),
    ],
)
def test_server_rules(gateway: DemoGateway, draft: ServerDraft, new: bool, message: str) -> None:
    with pytest.raises(GatewayError, match=message):
        gateway.save_server(draft, new=new)


def test_owner_servers_keep_their_adapter(gateway: DemoGateway) -> None:
    gateway.save_server(_draft(name="sap2000-mcp", program="SAP2000"), new=True)
    entry = gateway.server("sap2000-mcp")
    assert entry is not None
    assert entry.adapter == "sap2000-mcp"
    assert not entry.third_party


def test_secret_values_keep_only_their_names(gateway: DemoGateway) -> None:
    gateway.set_server_secret("etabs-mcp", "LICENSE_TOKEN", "demo-value")
    entry = gateway.server("etabs-mcp")
    assert entry is not None
    assert entry.secret_env == ("LICENSE_TOKEN",)
    assert "demo-value" not in repr(entry)
    assert all("demo-value" not in e.text for e in gateway.audit())
    with pytest.raises(GatewayError, match="variable name"):
        gateway.set_server_secret("etabs-mcp", "bad name", "x")
    with pytest.raises(GatewayError, match="value"):
        gateway.set_server_secret("etabs-mcp", "OTHER", " ")
    gateway.delete_server_secret("etabs-mcp", "LICENSE_TOKEN")
    entry = gateway.server("etabs-mcp")
    assert entry is not None
    assert entry.secret_env == ()


def test_disabled_server_is_not_tested(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="enable"):
        gateway.test_server("demo-third-party")
    gateway.set_server_enabled("demo-third-party", True)
    entry = gateway.test_server("demo-third-party")
    assert entry.state is ConnState.CONNECTED
    gateway.set_server_enabled("demo-third-party", False)
    entry2 = gateway.server("demo-third-party")
    assert entry2 is not None
    assert entry2.state is ConnState.DISABLED


def test_escape_hatch_cannot_be_declared(gateway: DemoGateway) -> None:
    entry = gateway.server("demo-third-party")
    assert entry is not None
    refused = {t.name: t.refused for t in entry.tools}
    assert refused == {"demo_search": False, "demo_update_record": False, "demo_run_script": True}
    with pytest.raises(GatewayError, match="escape hatch"):
        gateway.declare_tool("demo-third-party", "demo_run_script", ToolEffect.READ, Confirm.NEVER)
    # A generic-mcp server declares a tool its profile does not know (lane 18 D5); a dedicated one refuses.
    gateway.declare_tool("demo-third-party", "demo_own_read", ToolEffect.READ, Confirm.NEVER)
    declared = gateway.server("demo-third-party")
    assert declared is not None
    assert any(t.name == "demo_own_read" and t.declared for t in declared.tools)
    with pytest.raises(GatewayError, match="lists no tool"):
        gateway.declare_tool("etabs-mcp", "ghost", ToolEffect.READ, Confirm.NEVER)


def test_check_servers_shows_error_and_drift(gateway: DemoGateway) -> None:
    statuses = {s.name: s for s in gateway.check_servers()}
    assert set(statuses) == {"etabs-mcp", "safe-mcp", "dxf-mcp", "idea-statica-mcp", "demo-third-party"}
    states = {e.name: e.state for e in gateway.servers()}
    assert states["safe-mcp"] is ConnState.ERROR
    assert states["etabs-mcp"] is ConnState.CONNECTED
    assert states["demo-third-party"] is ConnState.DISABLED
    assert statuses["demo-third-party"].reachable is None
    assert "switched off" in statuses["demo-third-party"].detail
    dxf = gateway.server("dxf-mcp")
    assert dxf is not None
    assert dxf.drifted
    etabs = gateway.server("etabs-mcp")
    assert etabs is not None
    assert not etabs.drifted


def test_remove_a_server(gateway: DemoGateway) -> None:
    gateway.remove_server("demo-third-party")
    assert gateway.server("demo-third-party") is None
    with pytest.raises(GatewayError, match="no server"):
        gateway.remove_server("demo-third-party")


# ---- programs ------------------------------------------------------------------------------------------------------
def test_programs_fall_back_to_demo(gateway: DemoGateway) -> None:
    found = gateway.programs()
    assert {p.program for p in found} == {"AutoCAD", "ETABS", "Revit", "SAFE"}
    assert {p.source for p in found} == {"demo"}
    assert all(not p.tested_live for p in found)


def test_programs_from_the_scanner() -> None:
    gateway = DemoGateway(scanner=lambda: (Found("ETABS", "22.0.0", r"C:\CSI\ETABS 22", "etabs-mcp"),))
    found = gateway.scan_programs()
    assert [(p.program, p.version, p.source) for p in found] == [("ETABS", "22.0.0", "this computer")]
    gateway.test_server("etabs-mcp")
    assert gateway.programs()[0].server_state is ConnState.CONNECTED


# ---- providers -----------------------------------------------------------------------------------------------------
def test_add_test_and_key_a_provider(gateway: DemoGateway) -> None:
    gateway.save_provider(_provider(), new=True)
    assert gateway.test_provider("my-provider").error == "no_key"
    gateway.set_key("my-provider", "sk-demo")
    view = gateway.test_provider("my-provider")
    assert view.state is ConnState.CONNECTED
    assert view.key_stored
    assert all("sk-demo" not in e.text for e in gateway.audit())
    gateway.delete_key("my-provider")
    assert not next(p for p in gateway.providers() if p.name == "my-provider").key_stored
    with pytest.raises(GatewayError, match="enter the key"):
        gateway.set_key("my-provider", " ")
    gateway.remove_provider("my-provider")
    assert all(p.name != "my-provider" for p in gateway.providers())


def test_a_local_provider_needs_no_key(gateway: DemoGateway) -> None:
    assert gateway.test_provider("demo-local").state is ConnState.CONNECTED


@pytest.mark.parametrize(
    ("draft", "new", "message"),
    [
        (_provider(name="Bad Name"), True, "provider name"),
        (_provider(name="demo-local"), True, "already exists"),
        (_provider(name="ghost"), False, "no provider"),
        (_provider(model=""), True, "model:"),
        (_provider(model_version=""), True, "model version"),
        (_provider(request_timeout_ms=None), True, "request timeout"),
        (_provider(request_timeout_ms=0), True, "request timeout"),
        (_provider(max_output_tokens=0), True, "output limit"),
        (_provider(base_url="http://example.invalid"), True, "this computer"),
        (_provider(local=True), True, "local provider"),
    ],
)
def test_provider_rules(gateway: DemoGateway, draft: ProviderDraft, new: bool, message: str) -> None:
    with pytest.raises(GatewayError, match=message):
        gateway.save_provider(draft, new=new)


def test_roles_follow_the_kinds(gateway: DemoGateway) -> None:
    gateway.save_provider(
        _provider(name="claude", kind=ProviderKind.ANTHROPIC_COMPATIBLE, max_output_tokens=1024), new=True
    )
    gateway.assign_role(ProviderRole.DECISION, "claude")  # either API style serves either role
    gateway.assign_role(ProviderRole.LLM, "claude")
    gateway.save_provider(_provider(name="jev-only", kind=ProviderKind.TYPESAFE), new=True)
    with pytest.raises(GatewayError, match="cannot serve the llm role"):
        gateway.assign_role(ProviderRole.LLM, "jev-only")
    with pytest.raises(GatewayError, match="output limit"):
        gateway.assign_role(ProviderRole.LLM, "demo-openrouter")
    gateway.save_provider(_provider(name="jev", kind=ProviderKind.TYPESAFE), new=True)
    gateway.assign_role(ProviderRole.DECISION, "jev")
    with pytest.raises(GatewayError, match="cannot serve"):
        gateway.save_provider(_provider(name="claude", kind=ProviderKind.TYPESAFE), new=False)
    with pytest.raises(GatewayError, match="output limit"):
        gateway.save_provider(_provider(name="claude", kind=ProviderKind.ANTHROPIC_COMPATIBLE), new=False)
    with pytest.raises(GatewayError, match="serves a decision role"):
        gateway.remove_provider("jev")
    view = gateway.decisions()
    assert (view.decision_provider, view.llm_provider, view.phase) == ("jev", "claude", 1)
    gateway.assign_role(ProviderRole.DECISION, "")
    gateway.remove_provider("jev")


def test_local_only_keeps_requests_on_this_computer(gateway: DemoGateway) -> None:
    gateway.assign_role(ProviderRole.DECISION, "demo-openrouter")
    with pytest.raises(GatewayError, match="not on this computer"):
        gateway.set_local_only(True)
    gateway.assign_role(ProviderRole.DECISION, "demo-local")
    gateway.set_local_only(True)
    assert gateway.decisions().local_only
    gateway.save_provider(_provider(name="remote-llm", max_output_tokens=256), new=True)
    with pytest.raises(GatewayError, match="local models only"):
        gateway.assign_role(ProviderRole.LLM, "remote-llm")
    local = next(p for p in gateway.providers() if p.name == "demo-local")
    with pytest.raises(GatewayError, match="must stay local"):
        gateway.save_provider(
            ProviderDraft(
                "demo-local",
                local.kind,
                "https://example.invalid/v1",
                local.model,
                local.model_version,
                local.request_timeout_ms,
                local.max_output_tokens,
                local=False,
            ),
            new=False,
        )


# ---- decision points -----------------------------------------------------------------------------------------------
def test_points_start_in_shadow_with_the_spec_defaults(gateway: DemoGateway) -> None:
    points = gateway.decisions().points
    assert len(points) == 7
    for p in points:
        assert p.shadow
        assert (p.model, p.llm, p.min_confidence, p.timeout_ms_model, p.timeout_ms_llm) == (
            True,
            False,
            0.85,
            1500,
            20000,
        )
        assert p.evaluation is not None
        assert not p.evaluation.eligible


def test_point_policy_bounds_and_release(gateway: DemoGateway) -> None:
    point = gateway.decisions().points[0]
    with pytest.raises(GatewayError, match=r"0\.85"):
        gateway.set_point_policy(replace(point, min_confidence=0.5))
    with pytest.raises(GatewayError, match="timeouts"):
        gateway.set_point_policy(replace(point, timeout_ms_llm=0))
    with pytest.raises(GatewayError, match="no decision point"):
        gateway.set_point_policy(replace(point, point="ghost"))
    gateway.set_point_policy(replace(point, min_confidence=0.9, require_engineer=True, title="changed"))
    changed = gateway.decisions().points[0]
    assert (changed.min_confidence, changed.require_engineer, changed.title) == (0.9, True, point.title)
    # Stricter only (lane 18 D3): nothing the override tightened can be loosened again.
    with pytest.raises(GatewayError, match="stricter"):
        gateway.set_point_policy(replace(changed, require_engineer=False))
    with pytest.raises(GatewayError, match="stricter"):
        gateway.set_point_policy(replace(changed, llm=True))
    with pytest.raises(GatewayError, match=r"0\.85"):
        gateway.set_point_policy(replace(changed, min_confidence=0.85))
    gateway.set_point_policy(replace(changed, model=False))
    with pytest.raises(GatewayError, match="stricter"):
        gateway.set_point_policy(replace(gateway.decisions().points[0], model=True))
    with pytest.raises(GatewayError, match="record"):
        gateway.release_point(point.point, " ")
    with pytest.raises(GatewayError, match="no decision point"):
        gateway.release_point("ghost", "x")
    gateway.release_point(point.point, "owner review 2026-12-16")
    assert not gateway.decisions().points[0].shadow
    gateway.return_to_shadow(point.point)
    assert gateway.decisions().points[0].shadow
    with pytest.raises(GatewayError, match="no decision point"):
        gateway.return_to_shadow("ghost")


# ---- profile, workspace, guide, system check -----------------------------------------------------------------------
def test_profile_workspace_and_mode(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="name"):
        gateway.save_profile(" ", "")
    gateway.save_profile("Demo Engineer", "Structural engineer")
    assert gateway.profile().name == "Demo Engineer"
    with pytest.raises(GatewayError, match="full path"):
        gateway.open_workspace("relative")
    for i in range(6):
        gateway.open_workspace(rf"C:\demo\ws{i}")
    settings = gateway.settings()
    assert settings.workspace == r"C:\demo\ws5"
    assert len(settings.recent_workspaces) == 5
    gateway.set_default_mode(PermissionMode.DRY_RUN)
    assert gateway.settings().default_mode is PermissionMode.DRY_RUN


def test_setup_state_and_guide(gateway: DemoGateway) -> None:
    state = gateway.setup_state()
    assert (state.provider_ok, state.programs_found, state.server_ok, state.done) == (False, True, False, False)
    gateway.test_provider("demo-local")
    gateway.test_server("etabs-mcp")
    gateway.finish_setup()
    state = gateway.setup_state()
    assert (state.provider_ok, state.server_ok, state.done) == (True, True, True)


def test_doctor_covers_every_area(gateway: DemoGateway) -> None:
    rows = gateway.doctor()
    assert {r.area for r in rows} == {"workspace", "server", "provider", "program", "decisions", "skills"}
    states = {(r.area, r.name): r.state for r in rows}
    assert states[("server", "safe-mcp")] == "error"
    assert states[("server", "dxf-mcp")] == "error"  # its tools drifted
    assert states[("server", "demo-third-party")] == "idle"
    assert states[("provider", "demo-openrouter")] == "error"
    assert states[("provider", "demo-local")] == "ok"


# ---- remote servers: headers and secret headers ----------------------------------------------------------------------
def _remote(**changes: Any) -> ServerDraft:
    base = ServerDraft("web-mcp", Transport.SSE, url="https://example.invalid/sse", headers={"Accept-Language": "ar"})
    return replace(base, **changes)


def test_a_remote_server_keeps_plain_headers_and_secret_headers(gateway: DemoGateway) -> None:
    gateway.save_server(_remote(), new=True)
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert (entry.transport, entry.headers, entry.command) == (Transport.SSE, {"Accept-Language": "ar"}, "")
    gateway.set_server_secret("web-mcp", "Authorization", "Bearer demo")
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert entry.secret_env == ("Authorization",)
    assert all("Bearer demo" not in e.text for e in gateway.audit())
    assert gateway.test_server("web-mcp").state is ConnState.CONNECTED
    gateway.save_server(_remote(headers={"Accept-Language": "en"}), new=False)
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert entry.state is ConnState.UNCHECKED  # changed headers: test it again


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"Authorization": "Bearer x"}, "carries a credential"),
        ({"X-Api-Key": "x"}, "carries a credential"),
        ({"Cookie": "a=b"}, "carries a credential"),
        ({"Bad Header": "x"}, "not a valid header name"),
        ({"": "x"}, "not a valid header name"),
        ({"X-Demo": ""}, "Name: value"),
        ({"X-Demo": "a\nb"}, "one line"),
    ],
)
def test_plain_header_rules(gateway: DemoGateway, headers: dict[str, str], message: str) -> None:
    with pytest.raises(GatewayError, match=message):
        gateway.save_server(_remote(headers=headers), new=True)


def test_secret_header_rules(gateway: DemoGateway) -> None:
    gateway.save_server(_remote(), new=True)
    with pytest.raises(GatewayError, match="not a valid header name"):
        gateway.set_server_secret("web-mcp", "Bad Name", "x")
    with pytest.raises(GatewayError, match="already a plain header"):
        gateway.set_server_secret("web-mcp", "accept-language", "x")
    with pytest.raises(GatewayError, match="one line"):
        gateway.set_server_secret("web-mcp", "Authorization", "a\r\nb")


def test_switching_transport_asks_to_delete_secrets_first(gateway: DemoGateway) -> None:
    gateway.save_server(_remote(), new=True)
    gateway.set_server_secret("web-mcp", "Authorization", "Bearer demo")
    with pytest.raises(GatewayError, match="delete the stored secret values first"):
        gateway.save_server(_remote(transport=Transport.STDIO, command=COMMAND), new=False)
    gateway.delete_server_secret("web-mcp", "Authorization")
    gateway.save_server(_remote(transport=Transport.STDIO, command=COMMAND), new=False)
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert (entry.transport, entry.url, entry.headers) == (Transport.STDIO, "", {})


# ---- providers by API style ------------------------------------------------------------------------------------------
def test_any_provider_in_the_anthropic_style(gateway: DemoGateway) -> None:
    draft = _provider(
        name="any-messages", kind=ProviderKind.ANTHROPIC_COMPATIBLE, base_url="http://127.0.0.1:4000/v1", local=True
    )
    with pytest.raises(GatewayError, match="set max output tokens"):
        gateway.save_provider(draft, new=True)
    gateway.save_provider(replace(draft, max_output_tokens=512), new=True)  # a local endpoint in that style is fine
    gateway.test_provider("any-messages")
    assert any("any-messages (POST {base}/messages): ok" in e.text for e in gateway.audit())
    seeded = next(p for p in gateway.providers() if p.name == "demo-messages")
    assert seeded.kind is ProviderKind.ANTHROPIC_COMPATIBLE


# ---- notifications ---------------------------------------------------------------------------------------------------
def test_notices_follow_what_waits_and_what_happened(gateway: DemoGateway) -> None:
    kinds = {n.kind.value for n in gateway.notices()}
    assert kinds == {"approval", "input", "sign_off", "reconcile", "run_failed", "run_done"}
    gateway.set_server_enabled("safe-mcp", True)
    gateway.test_server("safe-mcp")  # fails in the demo
    server = [n for n in gateway.notices() if n.kind.value == "server_error"]
    assert [(n.subject, n.link) for n in server] == [("safe-mcp", "/connectors/safe-mcp")]
    assert all(not n.read for n in gateway.notices())


def test_mark_read_one_and_all(gateway: DemoGateway) -> None:
    first = gateway.notices()[0]
    gateway.mark_read(first.notice_id)
    assert [n.notice_id for n in gateway.notices() if n.read] == [first.notice_id]
    gateway.mark_read(None)
    assert all(n.read for n in gateway.notices())


def test_answering_removes_the_waiting_notice(gateway: DemoGateway) -> None:
    gateway.answer_input(
        "inp-demo-1",
        {"demo_value": "1", "demo_choice": "demo-option-a"},
        "demo engineer",
        shown_sha256=_input_hash(gateway, "inp-demo-1"),
    )
    assert all(n.notice_id != "input:inp-demo-1" for n in gateway.notices())


def test_notify_prefs(gateway: DemoGateway) -> None:
    prefs = gateway.notify_prefs()
    assert not prefs.desktop
    assert prefs.kinds == frozenset(NoticeKind)
    gateway.set_notify_prefs(NotifyPrefs(desktop=True, kinds=frozenset({NoticeKind.APPROVAL})))
    assert gateway.notify_prefs() == NotifyPrefs(True, frozenset({NoticeKind.APPROVAL}))
    assert any("notifications: desktop on; approval" in e.text for e in gateway.audit())
