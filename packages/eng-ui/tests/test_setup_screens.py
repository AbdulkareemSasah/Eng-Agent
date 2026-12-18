"""The setup pages: MCP servers, installed programs, model providers, decision models, guide, profile, system check,
workflows, settings, and the run additions (basis, reconciliation, checks and sign-off, report)."""

import asyncio

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User

from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.gateway import ConnState, PermissionMode, ProviderRole, ToolEffect

pytestmark = pytest.mark.anyio


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _type(user: User, marker: str, text: str) -> None:
    _set(user, marker, text)


# ---- MCP servers ---------------------------------------------------------------------------------------------------
async def test_server_list_test_all_and_toggle(user: User, gateway: DemoGateway) -> None:
    await user.open("/connectors")
    await user.should_see("MCP servers")
    await user.should_see("0 of 5 connected")
    await user.should_see("Third-party server")
    user.find("Test all").click()
    await _settle()
    await user.should_see("demo: the server did not answer in time")
    await user.should_see("Tools changed since pinning")  # dxf-mcp's tool list changed in the demo
    _set(user, "enable-demo-third-party", True)
    await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert entry.enabled
    user.find(marker="test-demo-third-party").click()
    await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert entry.state is ConnState.CONNECTED


async def test_add_a_server_from_the_form(user: User, gateway: DemoGateway) -> None:
    await user.open("/connectors")
    user.find(kind=ui.button, content="Add server").click()
    await user.should_see(marker="server-name")
    _type(user, "server-name", "my-mcp")
    _type(user, "server-command", "relative.exe")
    user.find(marker="server-save").click()
    await user.should_see("command: the full path of the server program")
    _type(user, "server-command", r"C:\servers\my-mcp.exe")
    _type(user, "server-args", "--demo\n\n--read-only")
    _type(user, "server-env", "LOG_LEVEL=info\nnot a pair")
    _type(user, "server-toolsets", "read, edit")
    _set(user, "server-program", "ETABS")
    user.find(marker="server-save").click()
    await user.should_see("not a pair: not a valid variable name")
    _type(user, "server-env", "LOG_LEVEL=info")
    user.find(marker="server-save").click()
    await user.should_see(marker="server-test")
    entry = gateway.server("my-mcp")
    assert entry is not None
    assert entry.args == ("--demo", "--read-only")
    assert entry.env == {"LOG_LEVEL": "info"}
    assert entry.toolsets == ("read", "edit")
    assert entry.program == "ETABS"


async def test_add_an_http_server_from_the_form(user: User, gateway: DemoGateway) -> None:
    await user.open("/connectors/new")
    _type(user, "server-name", "web-mcp")
    _set(user, "server-transport", "sse")
    await user.should_see("The harness runs stdio servers only today")
    _type(user, "server-url", "https://example.invalid/mcp")
    _type(user, "server-headers", "Authorization: Bearer demo")
    user.find(marker="server-save").click()
    await user.should_see("Authorization carries a credential")
    _type(user, "server-headers", "Accept-Language: ar\nX-Demo-Client: eng-ui")
    user.find(marker="server-save").click()
    await user.should_see(marker="server-test")
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert (entry.url, entry.transport.value) == ("https://example.invalid/mcp", "sse")
    assert entry.headers == {"Accept-Language": "ar", "X-Demo-Client": "eng-ui"}
    await user.should_see("Secret headers such as Authorization")
    _type(user, "secret-name", "Authorization")
    _type(user, "secret-value", "Bearer demo")
    user.find(marker="secret-store").click()
    await _settle()
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert entry.secret_env == ("Authorization",)
    user.find(marker="server-test").click()
    await _settle()
    entry = gateway.server("web-mcp")
    assert entry is not None
    assert entry.state is ConnState.CONNECTED


async def test_server_detail_test_declare_pin_and_secrets(user: User, gateway: DemoGateway) -> None:
    gateway.set_server_enabled("demo-third-party", True)
    await user.open("/connectors/demo-third-party")
    await user.should_see("Not one of the platform's servers")
    await user.should_see("Refused: free execution")
    assert len(user.find("Undeclared: treated as a write").elements) == 2
    user.find(marker="server-pin").click()
    await user.should_see("test the server first")
    user.find(marker="server-test").click()
    await _settle()
    user.find(marker="server-pin").click()
    await user.should_see("declare every tool before pinning")
    for tool in ("demo_search", "demo_update_record"):
        _set(user, f"effect-{tool}", "read")
        _set(user, f"confirm-{tool}", "never")
        user.find(marker=f"declare-{tool}").click()
        await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert {t.name: t.effect for t in entry.tools if t.declared} == {
        "demo_search": ToolEffect.READ,
        "demo_update_record": ToolEffect.READ,
    }
    user.find(marker="server-pin").click()
    await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert entry.pinned_fingerprint == entry.fingerprint
    # secret values: stored by name only, the value field is cleared
    _type(user, "secret-name", "API_TOKEN")
    _type(user, "secret-value", "demo-secret")
    user.find(marker="secret-store").click()
    await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert "API_TOKEN" in entry.secret_env
    await user.should_see(marker="secret-API_TOKEN")
    user.find(marker="secret-store").click()
    await user.should_see("not a valid header name")
    user.find(marker="secret-delete-Authorization").click()
    await _settle()
    entry = gateway.server("demo-third-party")
    assert entry is not None
    assert "Authorization" not in entry.secret_env


async def test_remove_a_server_asks_first(user: User, gateway: DemoGateway) -> None:
    await user.open("/connectors/dxf-mcp")
    user.find(marker="server-remove").click()
    await user.should_see("Remove the server dxf-mcp and its secret values?")
    user.find(marker="confirm-yes").click()
    await user.should_see("MCP servers")
    assert gateway.server("dxf-mcp") is None


async def test_unknown_server(user: User) -> None:
    await user.open("/connectors/nope")
    await user.should_see("No server by that name")


async def test_empty_server_list(user: User, gateway: DemoGateway) -> None:
    for entry in gateway.servers():
        gateway.remove_server(entry.name)
    await user.open("/connectors")
    await user.should_see("No servers yet")


# ---- programs ------------------------------------------------------------------------------------------------------
async def test_programs_page(user: User) -> None:
    await user.open("/programs")
    await user.should_see("This is not a Windows computer with the programs")
    await user.should_see(marker="program-ETABS")
    assert len(user.find("Not tested live").elements) == 4
    await user.should_see("Not found here")
    user.find(marker="programs-scan").click()
    await _settle()
    user.find(marker="add-server-Revit").click()
    await user.should_see(marker="server-name")
    name = user.find(marker="server-name").elements.pop()
    program = user.find(marker="server-program").elements.pop()
    assert isinstance(name, ValueElement)
    assert isinstance(program, ValueElement)
    assert (name.value, program.value) == ("revit-mcp", "Revit")


async def test_programs_page_with_a_real_scan(user: User, gateway: DemoGateway) -> None:
    from eng_ui.hosts import Found

    gateway._scanner = lambda: (Found("ETABS", "22.1.0", r"C:\CSI\ETABS 22", "etabs-mcp"),)
    gateway.scan_programs()
    await user.open("/programs")
    await user.should_see("Read from this computer's Windows registry")


async def test_no_program_found(user: User, gateway: DemoGateway) -> None:
    gateway._programs = ()
    await user.open("/programs")
    await user.should_see("No supported program found")


# ---- providers -----------------------------------------------------------------------------------------------------
async def test_provider_list_and_test(user: User, gateway: DemoGateway) -> None:
    gateway.assign_role(ProviderRole.DECISION, "demo-openrouter")
    await user.open("/providers")
    await user.should_see("Keys live in the keyring only")
    await user.should_see("Decision model")
    user.find(marker="ptest-demo-openrouter").click()
    await _settle()
    await user.should_see("No key stored")
    user.find(marker="popen-demo-local").click()
    await user.should_see("A local provider needs no key")


async def test_add_a_provider_store_a_key_and_test(user: User, gateway: DemoGateway) -> None:
    await user.open("/providers/new")
    _type(user, "provider-name", "my-llm")
    _set(user, "provider-kind", "anthropic-compatible")
    await user.should_see("The Anthropic style sends an output limit")
    _type(user, "provider-url", "https://example.invalid/v1")
    _type(user, "provider-model", "demo-model")
    _type(user, "provider-version", "1")
    _set(user, "provider-timeout", 20000)
    user.find(marker="provider-save").click()
    await user.should_see("set max output tokens")
    _type(user, "provider-url", "http://example.invalid/v1")
    _type(user, "provider-model", "demo-model")
    _type(user, "provider-version", "1")
    _set(user, "provider-timeout", 20000)
    _set(user, "provider-tokens", 1024)
    user.find(marker="provider-save").click()
    await user.should_see("http on this computer only")
    _type(user, "provider-url", "https://example.invalid/v1")
    user.find(marker="provider-save").click()
    await user.should_see(marker="provider-key")
    _type(user, "provider-key", "sk-demo")
    user.find(marker="provider-store").click()
    await _settle()
    view = next(p for p in gateway.providers() if p.name == "my-llm")
    assert view.key_stored
    user.find(marker="provider-test").click()
    await _settle()
    assert next(p for p in gateway.providers() if p.name == "my-llm").state is ConnState.CONNECTED
    user.find(marker="provider-delete-key").click()
    await _settle()
    assert not next(p for p in gateway.providers() if p.name == "my-llm").key_stored
    user.find(marker="provider-store").click()
    await user.should_see("enter the key")
    user.find(marker="provider-remove").click()
    user.find(marker="confirm-yes").click()
    await user.should_see("Model providers")
    assert all(p.name != "my-llm" for p in gateway.providers())


async def test_unknown_provider_and_empty_list(user: User, gateway: DemoGateway) -> None:
    await user.open("/providers/nope")
    await user.should_see("No provider by that name")
    for p in list(gateway.providers()):
        gateway.remove_provider(p.name)
    await user.open("/providers")
    await user.should_see("No providers yet")


# ---- decision models -----------------------------------------------------------------------------------------------
async def test_decisions_roles_local_only_and_points(user: User, gateway: DemoGateway) -> None:
    await user.open("/decisions")
    await user.should_see("Phase 1: the harness decides by rules and the engineer only")
    await user.should_see(marker="point-footing_review")
    _set(user, "role-decision", "demo-openrouter")
    await _settle()
    assert gateway.decisions().decision_provider == "demo-openrouter"
    await user.should_see("Answers in shadow over the OpenAI-compatible style")  # lane 22: the wire format is built
    _set(user, "local-only", True)
    await _settle()
    await user.should_see("not on this computer")
    assert not gateway.decisions().local_only
    _set(user, "role-llm", "demo-openrouter")
    await _settle()
    assert gateway.decisions().llm_provider == ""  # refused: no output limit
    _set(user, "confidence-footing_review", 0.95)
    _set(user, "engineer-footing_review", True)
    user.find(marker="save-footing_review").click()
    await _settle()
    point = next(p for p in gateway.decisions().points if p.point == "footing_review")
    assert (point.min_confidence, point.require_engineer) == (0.95, True)
    user.find(marker="release-footing_review").click()
    await user.should_see("write why this point may leave shadow mode")
    _type(user, "record-footing_review", "owner review")
    user.find(marker="release-footing_review").click()
    await _settle()
    await user.should_see("Released by record: owner review")
    user.find(marker="shadow-footing_review").click()
    await _settle()
    assert all(p.shadow for p in gateway.decisions().points)


async def test_point_policy_refusal(user: User) -> None:
    await user.open("/decisions")
    _set(user, "confidence-footing_review", 0.5)
    user.find(marker="save-footing_review").click()
    await user.should_see("minimum confidence")


# ---- guide, profile, system check, workflows, settings -------------------------------------------------------------
async def test_home_offers_the_guide_until_it_is_done(user: User, gateway: DemoGateway) -> None:
    await user.open("/home")
    await user.should_see(marker="home-guide")
    user.find(marker="open-guide").click()
    await user.should_see(marker="welcome-step-1")
    gateway.finish_setup()
    await user.open("/home")
    await user.should_not_see(marker="home-guide")


async def test_welcome_three_steps(user: User, gateway: DemoGateway, ctx: UiContext) -> None:
    await user.open("/welcome")
    await user.should_see("A provider is optional in phase 1")
    user.find(marker="welcome-test-demo-local").click()
    await _settle()
    user.find(marker="welcome-next").click()
    await user.should_see(marker="welcome-step-2")
    await user.should_see("No server connected yet")
    user.find(kind=ui.button, content="Test all").click()
    await _settle()
    await user.should_see("Ready: a provider and a server are connected")
    user.find(kind=ui.button, content="Scan again").click()
    await _settle()
    user.find(marker="welcome-back").click()
    await user.should_see(marker="welcome-step-1")
    user.find(marker="welcome-next").click()
    user.find(marker="welcome-next").click()
    await user.should_see(marker="welcome-step-3")
    user.find(marker="welcome-finish").click()
    await user.should_see("enter your name")
    _type(user, "welcome-name", "Demo Engineer")
    user.find(marker="welcome-finish").click()
    await user.should_see(marker="setup-start")
    assert gateway.setup_state().done
    assert ctx.engineer_name == "Demo Engineer"


async def test_welcome_skip(user: User, gateway: DemoGateway) -> None:
    await user.open("/welcome")
    user.find(marker="welcome-skip").click()
    await user.should_see(marker="conv-hello")
    assert gateway.setup_state().done


async def test_profile_page(user: User, gateway: DemoGateway, ctx: UiContext) -> None:
    await user.open("/profile")
    user.find(marker="profile-save").click()
    await user.should_see("enter your name")
    _type(user, "profile-name", "Demo Engineer")
    _type(user, "profile-role", "Structural engineer")
    user.find(marker="profile-save").click()
    await _settle()
    assert gateway.profile().name == "Demo Engineer"
    assert ctx.engineer_name == "Demo Engineer"
    await user.open("/")
    await user.should_see("Demo Engineer")  # the sidebar shows who signs


async def test_the_sidebar_shows_no_name_label_when_the_profile_name_is_empty(user: User, gateway: DemoGateway) -> None:
    assert gateway.profile().name == ""
    await user.open("/")
    await user.should_not_see("No name")
    await user.should_not_see(marker="side-engineer")


async def test_doctor_page(user: User) -> None:
    await user.open("/doctor")
    await user.should_see("The check has not run yet")
    user.find(marker="doctor-run").click()
    await user.should_see(ui.table, retries=100)  # the check runs off the event loop: a slower machine needs longer
    cells = {str(v) for table in user.find(ui.table).elements for row in table.rows for v in row.values()}
    assert {"safe-mcp", "demo-openrouter", "Error", "OK"} <= cells


async def test_workflows_catalog_starts_a_run_setup(user: User, ctx: UiContext) -> None:
    await user.open("/workflows")
    await user.should_see("The SAFE stage needs two servers in one run")
    user.find(marker="start-column_design").click()
    await user.should_see(marker="setup-start")
    chosen = user.find(marker="setup-workflow-column_design").elements.pop()
    assert chosen.props["aria-checked"] == "true"


async def test_settings_workspace_mode_and_tiles(user: User, gateway: DemoGateway) -> None:
    await user.open("/settings")
    _type(user, "workspace-path", "relative")
    user.find(marker="workspace-open").click()
    await user.should_see("give the full path")
    _type(user, "workspace-path", r"C:\demo\other")
    user.find(marker="workspace-open").click()
    await _settle()
    assert gateway.workspace() == r"C:\demo\other"
    await user.should_see(marker="top-project")  # the folder itself is in the project menu, not the bar
    _set(user, "default-mode", "dry_run")
    await _settle()
    assert gateway.settings().default_mode is PermissionMode.DRY_RUN
    user.find(marker="nav-/programs").click()
    await user.should_see("Installed programs")


async def test_settings_reopens_a_recent_workspace(user: User, gateway: DemoGateway) -> None:
    await user.open("/settings")
    user.find(marker="recent-1").click()
    await _settle()
    assert gateway.workspace() == r"C:\demo\workspace-old"


async def test_top_bar_checks_servers(user: User, gateway: DemoGateway) -> None:
    await user.open("/")
    await user.should_see(marker="top-roles")
    user.find(marker="top-check").click()
    await _settle()
    etabs = gateway.server("etabs-mcp")
    assert etabs is not None
    assert etabs.state is ConnState.CONNECTED
    user.find(marker="top-server-etabs-mcp").click()
    await user.should_see(marker="server-test")


# ---- run additions -------------------------------------------------------------------------------------------------
async def test_run_setup_refuses_until_every_section_is_confirmed(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/new")
    await user.should_see("Read from the model; confirm them like any other value")
    _type(user, "setup-model", "demo-model.EDB")
    user.find(marker="setup-start").click()
    await user.should_see("confirm the section")
    _set(user, "setup-mode", "production")
    await user.should_see("Writes to the file itself after you approve each change")
    user.find(marker="setup-workflow-isolated_footing_design").click()
    await _settle()
    assert len(gateway.runs()) == 6


async def test_reconcile_question(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-5")
    await user.should_see(marker="reconcile-s5")
    _type(user, "reconcile-engineer-s5", "eng")
    user.find(kind=ui.button, content="Resume").click()
    await user.should_see("answer the question about the interrupted write first")
    user.find(marker="applied-s5").click()
    await _settle()
    detail = gateway.run("run-demo-5")
    assert detail is not None
    assert detail.reconcile == ()


async def test_reconcile_not_applied(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-5")
    user.find(marker="not-applied-s5").click()
    await user.should_see("enter your name")
    _type(user, "reconcile-engineer-s5", "eng")
    user.find(marker="not-applied-s5").click()
    await _settle()
    detail = gateway.run("run-demo-5")
    assert detail is not None
    assert {s.step_id: s.state.value for s in detail.steps}["s5"] == "pending"


async def test_sign_off_needs_a_reason_for_each_exception(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-2")
    await user.should_see(marker="run-draft")
    verdicts = {str(row["verdict"]) for t in user.find(ui.table).elements for row in t.rows if "verdict" in row}
    assert {"Pass", "Fail", "Needs the engineer"} <= verdicts
    user.find(marker="details-s3").click()
    await user.open("/runs/run-demo-2/sign-off")
    await user.should_see("1 of 3 checks pass")
    user.find(kind=ui.input, content="Engineer").type("eng")
    user.find(marker="sign").click()
    await user.should_see("accepting it needs a written reason")
    _type(user, "reason-c2", "demo: accepted after review")
    _type(user, "reason-c3", "demo: checked by hand")
    user.find(marker="sign").click()
    await _settle()
    detail = gateway.run("run-demo-2")
    assert detail is not None
    assert detail.signed_by == "eng"
    await user.open("/runs/run-demo-2")
    await user.should_see(marker="run-signed")


async def test_report_download(user: User) -> None:
    await user.open("/runs/run-demo-4")
    await user.should_see("Signed by demo-engineer")
    user.find(marker="run-report").click()
    response = await user.download.next()
    assert "DEMO" in response.text
    assert "<script" not in response.text


async def test_audit_search_and_source(user: User) -> None:
    await user.open("/audit")
    _type(user, "audit-search", "approved")
    await _settle()
    user.find(marker="source-journal").click()
    await _settle()
    user.find(marker="source-all").click()
    await _settle()


async def test_arabic_pages_have_no_missing_labels(user: User, ctx: UiContext) -> None:
    ctx.lang = "ar"
    paths = (
        "/",
        "/workflows",
        "/runs/new",
        "/runs/run-demo-1",
        "/runs/run-demo-2",
        "/runs/run-demo-5",
        "/results",
        "/previews/pv-demo-plan",
        "/previews/pv-demo-model",
        "/previews/pv-demo-schedule",
        "/runs/run-demo-2/sign-off",
        "/approvals/apr-demo-1",
        "/inputs/inp-demo-1",
        "/audit",
        "/connectors",
        "/connectors/new",
        "/connectors/demo-third-party",
        "/programs",
        "/providers",
        "/providers/new",
        "/providers/demo-local",
        "/providers/demo-messages",
        "/notifications",
        "/decisions",
        "/welcome",
        "/profile",
        "/doctor",
        "/settings",
    )
    for path in paths:
        await user.open(path)
        texts = [e.text for e in user.find(kind=ui.label).elements if isinstance(e, ui.label)]
        texts += [str(e.props.get("label", "")) for e in user.find(kind=ui.element).elements]
        leaked = [t for t in texts if t.count(".") == 1 and t.replace(".", "").replace("_", "").isalpha()]
        assert leaked == [], (path, leaked)


async def test_settings_general_reads_as_an_engineer_reads_it(user: User, gateway: DemoGateway) -> None:
    s = gateway.settings()
    await user.open("/settings")
    await user.should_see(marker="workspace-name")
    await user.should_see(marker="details-workspace")  # the folder and harness.toml are behind Details
    await user.should_see(marker="settings-name")
    await user.should_see(marker="settings-name-change")
    await user.should_see("Trial on a copy of the file")
    details = user.find(marker="details-workspace").elements.pop()
    assert isinstance(details, ui.expansion)
    assert details.value is False  # closed until the engineer opens it
    assert s.config_path
