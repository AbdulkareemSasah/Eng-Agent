"""The critic's review left from the first pass (HANDOFF.md item 5): keyboard reach and names for every control,
numbers and units that read right in a right-to-left page, run setup offering the open project's model files, and the
visual fixes the headless-browser screenshots showed.
"""

import pytest
from nicegui import ui
from nicegui.element import Element
from nicegui.testing.user import User

from eng_ui import theme
from eng_ui.demo import DemoGateway
from eng_ui.display import project_title
from eng_ui.projects import FileKind
from eng_ui.screens._common import ltr, number, stamp

pytestmark = pytest.mark.anyio

# ---- helpers -------------------------------------------------------------------------------------------------------


def _one(user: User, marker: str) -> Element:
    found = user.find(marker=marker).elements
    assert len(found) == 1, f"{marker}: {len(found)} elements"
    return next(iter(found))


def _keyboard_reachable(element: Element, role: str) -> None:
    assert element.props.get("tabindex") == "0", element.props
    assert element.props.get("role") == role, element.props


# ---- keyboard reach ------------------------------------------------------------------------------------------------


async def test_side_navigation_is_reachable_and_opens_with_the_keyboard(user: User) -> None:
    await user.open("/")
    for marker in ("nav-/projects", "nav-/results", "nav-settings"):
        _keyboard_reachable(_one(user, marker), "link")
    user.find(marker="nav-settings").trigger("keydown.enter")
    await user.should_see(marker="settings-nav")
    for path in ("/settings", "/audit", "/connectors", "/about", "/profile"):  # Settings' own menu
        _keyboard_reachable(_one(user, f"nav-{path}"), "link")
    user.find(marker="nav-/audit").trigger("keydown.enter")
    await user.should_see("Every event and tool call, in the order it happened")


async def test_space_opens_a_navigation_entry_too(user: User) -> None:
    await user.open("/")
    user.find(marker="nav-/projects").trigger("keydown.space")
    await user.should_see(marker="project-prj-demo-tower")


async def test_waiting_runs_and_server_badges_are_reachable(user: User, gateway: DemoGateway) -> None:
    await user.open("/")
    waiting = [r.run_id for r in gateway.runs() if r.pending]
    assert waiting
    for run_id in waiting:
        _keyboard_reachable(_one(user, f"session-{run_id}"), "link")
    for entry in gateway.servers():
        if entry.enabled:
            _keyboard_reachable(_one(user, f"top-server-{entry.name}"), "link")
    user.find(marker=f"session-{waiting[0]}").trigger("keydown.enter")
    await user.should_see(marker="run-tabs")


async def test_cards_and_tiles_are_reachable(user: User, gateway: DemoGateway) -> None:
    await user.open("/projects")
    _keyboard_reachable(_one(user, "project-prj-demo-tower"), "link")
    await user.open("/settings")
    _keyboard_reachable(_one(user, "nav-/connectors"), "link")
    user.find(marker="nav-/connectors").trigger("keydown.enter")
    await user.should_see("Add server")
    await user.open("/results")
    first = gateway.previews()[0].preview_id
    _keyboard_reachable(_one(user, f"preview-{first}"), "link")


async def test_ask_card_choices_are_radios_the_keyboard_can_pick(user: User) -> None:
    await user.open("/inputs/inp-demo-1")
    marker = "ask-inp-demo-1-demo_choice-demo-option-b"
    option = _one(user, marker)
    _keyboard_reachable(option, "radio")
    assert option.props.get("aria-checked") == "false"  # never preselected
    user.find(marker=marker).trigger("keydown.enter")
    assert option.props.get("aria-checked") == "true"


# ---- names for icon-only controls ----------------------------------------------------------------------------------


async def test_icon_only_buttons_have_names(user: User, gateway: DemoGateway) -> None:
    await user.open("/")
    assert _one(user, "top-bell").props.get("aria-label") == "Notifications"
    assert _one(user, "top-search").props.get("aria-label") == "Search and commands"
    project = gateway.active_project()
    assert project is not None
    assert _one(user, "top-project").props.get("aria-label") == f"Open project: {project_title(project)}"
    await user.open(f"/previews/{gateway.previews()[0].preview_id}")
    names = {mark: _one(user, f"zoom-{mark}").props.get("aria-label") for mark in ("in", "out", "fit")}
    assert names == {"in": "Zoom in", "out": "Zoom out", "fit": "Fit to the window"}


# ---- numbers and units in a right-to-left page ---------------------------------------------------------------------


def test_numbers_never_use_an_exponent() -> None:
    assert number(1234567.0) == "1234567"
    assert number(1.5e-5) == "0.000015"
    assert number(41.0) == "41"
    assert number(2.75) == "2.75"
    assert number(-0.0) == "0"
    assert number(0.1 + 0.2) == "0.3"  # six significant digits, trailing zeros dropped


def test_left_to_right_isolation() -> None:
    assert ltr("2026-12-16 08:48") == "⁦2026-12-16 08:48⁩"
    assert ltr("") == ""


def test_table_cells_and_data_text_take_their_own_direction() -> None:
    sheet = theme.css()
    # a cell with "41 mm" or "2026-12-16 08:48" keeps its order inside an Arabic table, and stays aligned to the start
    assert ".q-table td { unicode-bidi: plaintext; }" in sheet
    assert "[dir=rtl] .q-table td { text-align: right !important; }" in sheet
    assert ".eng-data { unicode-bidi: plaintext; }" in sheet


async def test_run_header_isolates_the_start_time(user: User, gateway: DemoGateway) -> None:
    await user.open("/runs/run-demo-1")
    detail = gateway.run("run-demo-1")
    assert detail is not None
    shown = ltr(stamp(detail.summary.started_at))
    assert any(shown in label.text for label in user.find(kind=ui.label).elements if isinstance(label, ui.label))


async def test_limit_values_keep_their_unit_after_the_number(user: User) -> None:
    await user.open("/runs/run-demo-1")
    cells = {str(v) for t in user.find(ui.table).elements for row in t.rows for v in row.values()}
    assert "41 mm" in cells
    assert "70 mm" in cells


async def test_number_field_limits_use_plain_numbers(user: User) -> None:
    await user.open("/inputs/inp-demo-1")
    assert _one(user, "ask-inp-demo-1-demo_value").props["hint"] == "Minimum 0"


# ---- run setup offers the open project's model files ---------------------------------------------------------------


async def test_run_setup_offers_the_open_projects_model_files(user: User, gateway: DemoGateway) -> None:
    project = gateway.active_project()
    assert project is not None
    offered = [f for f in project.files if f.kind in (FileKind.MODEL, FileKind.CONNECTION) and f.size is not None]
    assert offered
    await user.open("/runs/new")
    for f in offered:
        await user.should_see(marker=f"setup-model-file-{f.name}")
    missing = [f for f in project.files if f.size is None]
    assert missing
    for f in missing:
        await user.should_not_see(marker=f"setup-model-file-{f.name}")
    user.find(marker=f"setup-model-file-{offered[0].name}").click()
    model = _one(user, "setup-model")
    assert isinstance(model, ui.input)
    assert model.value == offered[0].path


async def test_run_setup_offers_nothing_for_a_project_without_model_files(user: User, gateway: DemoGateway) -> None:
    gateway.create_project("Empty (demo)", r"C:\demo\empty")  # opens it, with no files linked
    await user.open("/runs/new")
    await user.should_see(marker="setup-model")
    await user.should_not_see(marker="setup-model-files")


# ---- visual fixes from the screenshot check ------------------------------------------------------------------------


def test_filter_pills_beat_the_quasar_button_color() -> None:
    sheet = theme.css()
    # Quasar's bg-primary carries !important too, so the pill needs the higher specificity to show its idle state
    assert ".q-btn.eng-pill { border-radius: 999px;" in sheet
    assert ".q-btn.eng-pill.is-active {" in sheet


def test_top_bar_buttons_keep_one_line_and_side_bar_titles_end_with_an_ellipsis() -> None:
    sheet = theme.css()
    assert ".eng-topbar .q-btn__content { flex-wrap: nowrap; white-space: nowrap; }" in sheet
    assert ".eng-session { min-width: 0; overflow: hidden;" in sheet


async def test_long_text_columns_wrap_instead_of_being_cut(user: User) -> None:
    await user.open("/runs/run-demo-1")
    wrapped = {
        column["name"]
        for t in user.find(ui.table).elements
        for column in t.columns
        if "eng-wrap" in str(column.get("classes", ""))
    }
    assert {"check", "ref"} <= wrapped  # the members' source column and the limits' reference
    assert ".q-table td.eng-wrap { white-space: normal;" in theme.css()


async def test_filter_pills_carry_no_quasar_color(user: User) -> None:
    await user.open("/audit")
    pills = [e for e in user.find(ui.button).elements if "eng-pill" in e.classes]
    assert pills
    assert all(p.props.get("color") is None for p in pills)  # no bg-primary class, so the pill's own colors show


async def test_top_bar_wraps_rather_than_running_off_the_window(user: User) -> None:
    await user.open("/")
    bar = _one(user, "top-bar")
    assert "no-wrap" not in bar.classes
    assert "wrap" in bar.classes


# ---- table rows that open something --------------------------------------------------------------------------------


def _row_link(user: User, marker: str, column: str) -> ui.table:
    grid = _one(user, marker)
    assert isinstance(grid, ui.table)
    slot = grid.slots.get(f"body-cell-{column}")
    assert slot is not None, f"{marker}: no link cell in {column}"
    template = str(slot.template)
    assert 'tabindex="0"' in template
    assert 'role="link"' in template
    assert "keydown.enter" in template
    assert "open_row" in template
    return grid


async def test_every_table_that_opens_a_row_has_a_keyboard_link(user: User, gateway: DemoGateway) -> None:
    loads = gateway.skill_loads()
    assert loads
    await user.open("/home")
    _row_link(user, "home-runs", "title")
    await user.open("/projects/prj-demo-tower")
    _row_link(user, "project-runs", "title")
    _row_link(user, "project-outputs", "name")
    await user.open(f"/skills/{loads[0].skill}")
    _row_link(user, "skill-loads", "run")
    await user.open(f"/runs/{loads[0].run_id}")
    _row_link(user, "run-skills", "skill")
    await user.open("/connectors/etabs-mcp")
    _row_link(user, "server-tools", "name")


async def test_the_keyboard_link_opens_the_row(user: User, gateway: DemoGateway) -> None:
    await user.open("/home")
    run = gateway.runs()[0]
    user.find(marker="home-runs").trigger("open_row", {"run_id": run.run_id, "title": run.title})
    await user.should_see(marker="run-tabs")


async def test_the_mouse_still_opens_the_row(user: User, gateway: DemoGateway) -> None:
    await user.open("/home")
    run = gateway.runs()[0]
    user.find(marker="home-runs").trigger("rowClick", [{}, {"run_id": run.run_id}, 0])
    await user.should_see(marker="run-tabs")
