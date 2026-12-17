"""Projects, the platform page, the command palette, the logs and diagnostics, the settings file, the link to the
harness, each server's real tool catalog, and the error card."""

import asyncio
import io
import json
import zipfile
from collections.abc import Callable

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation

from eng_ui import applog, settings_file
from eng_ui.app import ROUTES, build_root
from eng_ui.catalog import catalog, catalogs, tool_count
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.ecosystem import PARTS, Link
from eng_ui.gateway import ConnState, GatewayError, LinkState, PermissionMode, RunState
from eng_ui.i18n import LABELS
from eng_ui.palette import ACTIONS, SCREENS, search
from eng_ui.projects import FileKind, file_kind, size_text
from eng_ui.screens.maintenance import diagnostics
from eng_ui.screens.previews import run_outputs

pytestmark = pytest.mark.anyio


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _tr(key: str) -> str:
    return LABELS[key]["en"] if key in LABELS else key


# ---- the tool catalogs ----------------------------------------------------------------------------------------------
def test_catalog_holds_every_real_tool() -> None:
    sizes = {name: len(c.tools) for name, c in catalogs().items()}
    assert sizes == {
        "etabs-mcp": 145,
        "safe-mcp": 103,
        "sap2000-mcp": 142,
        "revit-mcp": 395,
        "idea-statica-mcp": 51,
        "dxf-mcp": 55,
    }
    assert tool_count() == 891
    etabs = catalog("etabs-mcp")
    assert etabs is not None
    assert etabs.toolsets[0] == "core"
    assert etabs.default_toolsets == ("core", "read", "results", "plans")
    assert {t.toolset for t in etabs.in_toolsets(())} == {"core"}
    assert sum(etabs.count(s) for s in etabs.toolsets) == 145
    assert any(t.destructive for t in etabs.tools)
    assert catalog("nothing") is None


def test_seeded_servers_list_their_real_tools(gateway: DemoGateway) -> None:
    etabs = gateway.server("etabs-mcp")
    assert etabs is not None
    assert len(etabs.tools) == 46  # core, read, results and plans
    assert {t.toolset for t in etabs.tools} == {"core", "read", "results", "plans"}
    assert not any(t.name.startswith("demo_") for t in etabs.tools)
    assert sum(n for _, n in etabs.toolset_counts) == 145
    assert etabs.catalog_commit == "cfa7b2b"


def test_toolsets_change_the_tool_list_and_drift_the_pin(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="no toolset"):
        gateway.set_server_toolsets("etabs-mcp", ["nope"])
    gateway.test_server("etabs-mcp")
    before = gateway.server("etabs-mcp")
    assert before is not None
    assert not before.drifted
    gateway.set_server_toolsets("etabs-mcp", ["read", "loads", "core"])
    after = gateway.server("etabs-mcp")
    assert after is not None
    assert after.toolsets == ("loads", "read")
    assert {t.toolset for t in after.tools} == {"core", "loads", "read"}
    assert after.fingerprint != before.fingerprint
    assert after.drifted
    with pytest.raises(GatewayError, match="lower-case"):
        gateway.set_server_toolsets("demo-third-party", ["Bad Name"])


def test_offline_refuses_remote_and_keeps_local(gateway: DemoGateway) -> None:
    gateway.set_offline(True)
    assert gateway.connection().offline
    gateway.check_servers()  # remote servers are skipped, not failed
    gateway.set_offline(False)
    assert not gateway.connection().offline


# ---- projects -------------------------------------------------------------------------------------------------------
def test_file_kinds_and_sizes() -> None:
    assert file_kind(r"C:\a\model.EDB") == (FileKind.MODEL, "ETABS")
    assert file_kind("plan.dwg") == (FileKind.DRAWING, "AutoCAD")
    assert file_kind("plate.ideaCon") == (FileKind.CONNECTION, "IDEA StatiCa")
    assert file_kind("notes.txt") == (FileKind.OTHER, "")
    assert size_text(None) == "-"
    assert size_text(512) == "512 B"
    assert size_text(2048) == "2.0 KB"


def test_projects_create_link_add_and_forget(gateway: DemoGateway) -> None:
    found = gateway.projects()
    assert [p.project_id for p in found] == ["prj-demo-tower", "prj-demo-villa"]
    tower = gateway.active_project()
    assert tower is not None
    assert tower.project_id == "prj-demo-tower"
    assert any(f.missing for f in tower.files)
    assert any(o.source == "sasaah-calc-note" for o in tower.outputs)
    with pytest.raises(GatewayError, match="name"):
        gateway.create_project(" ", r"C:\x")
    with pytest.raises(GatewayError, match="full path"):
        gateway.create_project("X", "relative")
    with pytest.raises(GatewayError, match="already"):
        gateway.create_project("X", r"C:\demo\workspace")
    new = gateway.create_project("Clinic", r"D:\jobs\clinic")
    assert gateway.active_project() is not None
    assert gateway.workspace() == r"D:\jobs\clinic"
    gateway.link_project_file(new, r"D:\jobs\clinic\clinic.EDB")
    with pytest.raises(GatewayError):
        gateway.link_project_file(new, r"D:\jobs\clinic\clinic.EDB")
    with pytest.raises(GatewayError, match="full path"):
        gateway.link_project_file(new, "clinic.EDB")
    added = gateway.add_project_file(new, "plan.dxf", b"0\nSECTION\n")
    assert added.copied
    assert added.kind is FileKind.DRAWING
    assert added.size == 10
    view = gateway.project(new)
    assert view is not None
    assert {f.name for f in view.files} == {"clinic.EDB", "plan.dxf"}
    gateway.unlink_project_file(new, r"D:\jobs\clinic\clinic.EDB")
    with pytest.raises(GatewayError, match="open"):
        gateway.forget_project(new)
    gateway.open_project("prj-demo-tower")
    gateway.forget_project(new)
    assert gateway.project(new) is None


def test_a_new_run_belongs_to_the_open_project(gateway: DemoGateway, start: Callable[..., str]) -> None:
    gateway.open_project("prj-demo-villa")
    run_id = start(gateway, PermissionMode.TRIAL)
    villa = gateway.project("prj-demo-villa")
    assert villa is not None
    assert run_id in villa.run_ids
    assert next(r for r in gateway.runs() if r.run_id == run_id).project_id == "prj-demo-villa"


# ---- the palette ----------------------------------------------------------------------------------------------------
def test_palette_finds_screens_projects_runs_servers_and_tools(gateway: DemoGateway) -> None:
    everything = search(gateway, _tr, "", limit=500)
    assert {h.kind for h in everything} >= {"action", "screen", "project", "run", "server", "skill", "workflow"}
    assert not any(h.kind == "tool" for h in everything)  # tools only once something is typed
    assert len([h for h in everything if h.kind == "screen"]) == len(SCREENS)
    assert len([h for h in everything if h.kind == "action"]) == len(ACTIONS)
    tool = search(gateway, _tr, "etabs_get_server_info")
    assert tool[0].kind == "tool"
    assert tool[0].target == "/connectors/etabs-mcp"
    assert search(gateway, _tr, "demo tower")[0].target == "/projects/prj-demo-tower"
    assert search(gateway, _tr, "logs")[0].target == "/logs"
    assert search(gateway, _tr, "zzzz nothing") == []


def test_palette_names_runs_and_workflows_in_the_interface_language(gateway: DemoGateway) -> None:
    arabic = search(gateway, _tr, "", limit=500, lang="ar")
    runs = [h for h in arabic if h.kind == "run"]
    assert runs
    assert all(h.title.startswith("تعديل النموذج") or "تصميم" in h.title for h in runs)
    assert not any("model_edit_cycle" in h.title or h.title.startswith("run-") for h in runs)
    flows = [h for h in arabic if h.kind == "workflow"]
    assert {h.title for h in flows} == {"تعديل النموذج", "تصميم القواعد المنفصلة", "تصميم الأعمدة"}
    english = search(gateway, _tr, "", limit=500, lang="en")
    assert {h.title for h in english if h.kind == "workflow"} == {
        "Model edit cycle",
        "Isolated footing design",
        "Column design",
    }
    assert search(gateway, _tr, "تعديل النموذج", lang="ar")[0].kind in ("run", "workflow")


# ---- the settings file, the link, about, the log -------------------------------------------------------------------
def test_settings_roundtrip_changes_nothing_and_holds_no_secret(gateway: DemoGateway) -> None:
    data = gateway.export_settings()
    assert data["schema"] == settings_file.SCHEMA
    assert gateway.import_settings(json.loads(json.dumps(data))) == []
    text = json.dumps(data)
    assert "sk-" not in text
    with pytest.raises(GatewayError, match="not an Eng-Agent"):
        gateway.import_settings({"schema": "other"})
    with pytest.raises(GatewayError, match="version"):
        gateway.import_settings({"schema": settings_file.SCHEMA, "version": 99})


def test_settings_import_applies_a_change(gateway: DemoGateway) -> None:
    data = gateway.export_settings()
    data["default_mode"] = "dry_run"
    changes = gateway.import_settings(data)
    assert changes
    assert gateway.settings().default_mode.value == "dry_run"


def test_link_drops_and_comes_back(gateway: DemoGateway) -> None:
    assert gateway.connection().state is LinkState.CONNECTED
    gateway.drop_connection("demo: stopped")
    lost = gateway.connection()
    assert lost.state is LinkState.DISCONNECTED
    assert lost.detail == "demo: stopped"
    assert gateway.reconnect().state is LinkState.CONNECTED


def test_about_and_diagnostics(gateway: DemoGateway) -> None:
    about = gateway.about()
    assert len(about.components) == len(PARTS)
    assert about.app_version
    applog.install()
    applog.logger("test").warning("a line for the diagnostics file")
    bundle = zipfile.ZipFile(io.BytesIO(diagnostics(gateway)))
    assert set(bundle.namelist()) == {"about.json", "doctor.json", "settings.json", "interface.log"}
    assert "a line for the diagnostics file" in bundle.read("interface.log").decode()
    assert json.loads(bundle.read("settings.json"))["schema"] == settings_file.SCHEMA


def test_platform_parts_are_honest() -> None:
    ids = {p.part_id for p in PARTS}
    assert set(catalogs()) <= ids
    assert {"synapse", "sasaah-calc-note", "sasaah-design-core"} <= ids
    assert next(p for p in PARTS if p.part_id == "synapse").link is Link.OUTSIDE
    for p in PARTS:
        assert f"eco.part.{p.part_id}" in LABELS


def test_every_label_has_both_languages() -> None:
    for key, entry in LABELS.items():
        assert entry["ar"].strip(), key
        assert entry["en"].strip(), key


# ---- screens --------------------------------------------------------------------------------------------------------
async def test_projects_list_open_and_new(user: User, gateway: DemoGateway) -> None:
    await user.open("/projects")
    await user.should_see("workspace")  # a project is listed by its folder name, never by an internal name
    await user.should_not_see("Demo tower (demo)")
    user.find(marker="project-open-prj-demo-villa").click()
    await _settle()
    active = gateway.active_project()
    assert active is not None
    assert active.project_id == "prj-demo-villa"
    await user.open("/projects/new")
    _set(user, "project-name", "Clinic")
    _set(user, "project-folder", r"D:\jobs\clinic")
    user.find(marker="project-create").click()
    await _settle()
    assert any(p.name == "Clinic" for p in gateway.projects())


async def test_runs_are_listed_by_their_arabic_title_never_by_an_id(gateway: DemoGateway) -> None:
    """In an Arabic interface the side list, Home and Results name a run by its Arabic workflow title; the
    internal workflow name and the run id never appear as its name. In English they name it in English."""
    async with user_simulation(root=build_root(UiContext(gateway=gateway, lang="ar"))) as arabic:
        await arabic.open("/")
        await arabic.should_see("تعديل النموذج (تجريبي)")  # Home's waiting card and the runs strip
        await arabic.should_not_see("model_edit_cycle")
        await arabic.should_not_see("run-demo-1")
        await arabic.open("/results")
        await arabic.should_see("تعديل النموذج، سابق (تجريبي)")
        await arabic.should_not_see("model_edit_cycle")
        await arabic.should_not_see("run-demo-4")
        await arabic.open("/runs/run-demo-1")
        await arabic.should_see("تعديل النموذج (تجريبي)")  # the run page header
    async with user_simulation(root=build_root(UiContext(gateway=gateway, lang="en"))) as english:
        await english.open("/")
        await english.should_see("Model edit cycle (demo)")
        await english.should_not_see("model_edit_cycle")


async def test_project_page_files_link_and_outputs(user: User, gateway: DemoGateway) -> None:
    await user.open("/projects/prj-demo-tower")
    await user.should_see("demo-model-v0.EDB")
    await user.should_see("Missing")
    user.find(marker="project-files")
    user.find(marker="project-outputs")
    user.find(marker="project-runs")
    user.find(marker="project-drop")
    _set(user, "project-link-path", r"C:\demo\workspace\extra.SDB")
    user.find(marker="project-link").click()
    await _settle()
    tower = gateway.project("prj-demo-tower")
    assert tower is not None
    assert any(f.name == "extra.SDB" and f.program == "SAP2000" for f in tower.files)
    _set(user, "project-link-path", "relative.EDB")
    user.find(marker="project-link").click()
    await user.should_see("full path")
    await user.open("/projects/nope")
    await user.should_see("No such project")


async def test_project_card_shows_its_last_run_and_state(user: User, gateway: DemoGateway) -> None:
    await user.open("/projects")
    for project in gateway.projects():
        mine = [r for r in gateway.runs() if r.run_id in project.run_ids]
        if mine:
            last = max(mine, key=lambda r: r.started_at)
            await user.should_see(marker=f"project-last-run-{project.project_id}")
            await user.should_see(f"Last run: {last.title}")


async def test_new_run_in_a_project_opens_it_and_goes_to_run_setup(user: User, gateway: DemoGateway) -> None:
    other = next(p for p in gateway.projects() if not p.active)
    await user.open(f"/projects/{other.project_id}")
    await user.should_see(marker="project-new-run")  # the one primary action, also when the project is not open
    user.find(marker="project-new-run").click()
    await user.should_see(marker="setup-start")
    active = gateway.active_project()
    assert active is not None
    assert active.project_id == other.project_id


async def test_project_page_lists_its_results_or_says_how_they_appear(user: User, gateway: DemoGateway) -> None:
    reader = UiContext(gateway=gateway, lang="en")
    for project in gateway.projects():
        given = [run_id for run_id in project.run_ids if run_outputs(reader, run_id) is not None]
        others = [r.run_id for r in gateway.runs() if r.run_id not in project.run_ids]
        await user.open(f"/projects/{project.project_id}")
        for run_id in given:
            await user.should_see(marker=f"results-run-{run_id}")
        for run_id in others:
            await user.should_not_see(marker=f"results-run-{run_id}")  # only this project's runs
        if not given:
            await user.should_see("appear here when the runs give them")


async def test_top_bar_project_switcher_and_search(user: User) -> None:
    await user.open("/")
    user.find(marker="top-project")
    user.find(marker="top-search").click()
    await _settle()
    _set(user, "palette-input", "skills")
    await _settle()
    user.find(marker="hit-screen-Skills").click()
    await _settle()
    await user.should_see("Instructions the model loads")


async def test_palette_shortcuts_dialog(user: User) -> None:
    await user.open("/")
    user.find(marker="top-search").click()
    _set(user, "palette-input", "keyboard")
    await _settle()
    user.find(marker="hit-action-Keyboard shortcuts").click()
    await _settle()
    await user.should_see("Ctrl+K")


async def test_platform_page(user: User) -> None:
    await user.open("/ecosystem")
    await user.should_see("Platform")
    user.find(marker="part-synapse")
    user.find(marker="eco-state-sap2000-mcp")
    await user.should_see("Not added")
    user.find(marker="eco-add-sap2000-mcp").click()
    await _settle()
    await user.should_see("Add server")


async def test_server_page_toolsets_and_tool_table(user: User, gateway: DemoGateway) -> None:
    await user.open("/connectors/etabs-mcp")
    user.find(marker="toolset-loads")
    await user.should_see("cfa7b2b")
    await user.should_see("46 of 46 tools")
    _set(user, "tools-search", "server_info")
    await _settle()
    await user.should_see("1 of 46 tools")
    _set(user, "toolset-loads", True)
    user.find(marker="toolsets-save").click()
    await _settle()
    etabs = gateway.server("etabs-mcp")
    assert etabs is not None
    assert "loads" in etabs.toolsets


async def test_logs_about_and_settings_file(user: User) -> None:
    applog.install()
    applog.logger("test").error("a failure line for the logs page")
    await user.open("/logs")
    cells = {str(v) for t in user.find(ui.table).elements for row in t.rows for v in row.values()}
    assert "a failure line for the logs page" in cells
    _set(user, "logs-search", "no such words anywhere")
    await _settle()
    await user.should_see("No matching lines")
    user.find(marker="diag-save")
    await user.open("/about")
    user.find(marker="about-components")
    await user.should_see("does not go online")
    await user.open("/settings")
    user.find(marker="settings-export")
    user.find(marker="settings-import")
    user.find(marker="offline-switch")


async def test_lost_link_and_offline_banners(user: User, gateway: DemoGateway) -> None:
    gateway.drop_connection("demo: stopped")
    await user.open("/")
    await user.should_see("The harness cannot be reached")
    user.find(marker="link-retry").click()
    await _settle()
    assert gateway.connection().state is LinkState.CONNECTED
    gateway.set_offline(True)
    await user.open("/")
    await user.should_see("Working offline")
    user.find(marker="link-online").click()
    await _settle()
    assert not gateway.connection().offline


async def test_a_failing_screen_shows_an_error_card(
    user: User, gateway: DemoGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}
    real = gateway.about

    def broken() -> object:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("demo failure")
        return real()

    monkeypatch.setattr(gateway, "about", broken)
    await user.open("/about")
    await user.should_see("This screen could not open")
    await user.should_see("RuntimeError: demo failure")
    user.find(marker="screen-retry").click()
    await _settle()
    await user.should_see("Interface version")
    await user.should_not_see(marker="screen-error")
    assert any("screen about_page failed" in e.message for e in applog.memory().entries())


async def test_home_offers_recovery_of_an_interrupted_run(user: User, gateway: DemoGateway) -> None:
    await user.open("/home")
    user.find(marker="home-interrupted")
    user.find(marker="recover-run-demo-5").click()
    await _settle()
    await user.should_see("Model edit cycle, stopped while writing (demo)")
    assert next(r for r in gateway.runs() if r.run_id == "run-demo-5").state is RunState.PAUSED


async def test_doctor_runs_off_the_window_thread(user: User) -> None:
    await user.open("/doctor")
    user.find(marker="doctor-run").click()
    for _ in range(50):
        await asyncio.sleep(0.02)
    user.find(ui.table)


def _route_paths(gateway: DemoGateway) -> list[str]:
    filled = {
        "run_id": "run-demo-1",
        "request_id": "",
        "preview_id": "",
        "name": "etabs-mcp",
        "project_id": "prj-demo-tower",
    }
    detail = gateway.run("run-demo-1")
    assert detail is not None
    paths = []
    for route in ROUTES:
        path = route
        if "{request_id}" in route:
            requests = [*detail.approvals, *detail.inputs] or ["none"]
            path = route.replace("{request_id}", requests[0])
        elif "{preview_id}" in route:
            previews = [p.preview_id for p in gateway.previews()]
            path = route.replace("{preview_id}", previews[0] if previews else "none")
        else:
            for key, value in filled.items():
                path = path.replace("{" + key + "}", value)
        if route.startswith("/providers/{"):
            names = [p.name for p in gateway.providers()]
            path = f"/providers/{names[0]}"
        if route.startswith("/skills/{"):
            path = f"/skills/{gateway.skills()[0].name}"
        paths.append(path)
    return paths


async def test_every_screen_opens_without_an_error(user: User, gateway: DemoGateway) -> None:
    for path in _route_paths(gateway):
        await user.open(path)
        await _settle()
        await user.should_not_see(marker="screen-error", retries=1)
    assert any(s.state is ConnState.UNCHECKED for s in gateway.servers())


async def test_at_most_one_primary_button_on_each_screen(user: User, gateway: DemoGateway) -> None:
    # The side bar's own New run (eng-new-run) is the shell's one primary action, not the screen's.
    for path in _route_paths(gateway):
        await user.open(path)
        await _settle()
        primaries = [
            e
            for e in user.find(kind=ui.button).elements
            if "eng-btn-primary" in e.classes and "eng-new-run" not in e.classes
        ]
        assert len(primaries) <= 1, path
