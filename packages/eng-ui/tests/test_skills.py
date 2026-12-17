"""Round six: skills. Reading and checking a SKILL.md, the demo library taken from the owner's eng-skills repository,
adding skills from a folder, a file or a repository, links to workflows and roles, and the skills a run loaded."""

import asyncio
import os
import re
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing.user import User

from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.demo_skills import ENG_SKILLS_COMMIT
from eng_ui.gateway import GatewayError, ServerDraft, Transport
from eng_ui.skills import (
    BODY_LINES_LIMIT,
    DESCRIPTION_LIMIT,
    MAX_FILE_BYTES,
    MAX_SKILL_BYTES,
    PROGRAM_NAMES,
    SKILL_FILE,
    IssueLevel,
    LoadOutcome,
    LoadReason,
    SkillDoc,
    SkillFile,
    SkillReadError,
    SkillRole,
    SkillSourceKind,
    category_name,
    check,
    discover,
    list_files,
    mentioned,
    parse,
    read_file,
    read_folder,
    read_text,
    triggers,
)

pytestmark = pytest.mark.anyio
KEY = re.compile(r"^[a-z_]+(\.[a-z_]+)+$")
GOOD = """---
name: demo-skill
description: Draw a demo sheet with dxf-mcp in AutoCAD. Use when the user says ارسم لوحة, لوحة الاعمدة.
---

# Demo skill

Read `eng-workflow` first. Use etabs-mcp to read ETABS, then see [notes](references/notes.md).

## Steps
"""


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def _codes(issues: object) -> set[str]:
    assert isinstance(issues, tuple)
    return {i.code for i in issues}


def _skill(folder: Path, name: str, text: str | None = None, refs: dict[str, str] | None = None) -> Path:
    where = folder / name
    where.mkdir(parents=True)
    (where / SKILL_FILE).write_text(text if text is not None else GOOD.replace("demo-skill", name), encoding="utf-8")
    for rel, body in (refs or {}).items():
        (where / rel).parent.mkdir(parents=True, exist_ok=True)
        (where / rel).write_text(body, encoding="utf-8")
    return where


def _set_of_two(tmp_path: Path) -> Path:
    root = tmp_path / "my-skills"
    _skill(root / "01-general", "demo-alpha", refs={"references/notes.md": "demo notes"})
    _skill(root / "03-drawing", "demo-beta", refs={"references/notes.md": "demo notes"})
    (root / ".git").mkdir()
    _skill(root / ".git", "hidden-skill")
    return root


# ---- reading ---------------------------------------------------------------------------------------------------------
def test_parse_reads_front_matter_and_what_the_text_names() -> None:
    doc = parse("\ufeff" + GOOD.replace("\n", "\r\n"))
    assert doc.frontmatter
    assert doc.name == "demo-skill"
    assert doc.description.startswith("Draw a demo sheet")
    assert doc.servers == ("dxf-mcp", "etabs-mcp")
    assert doc.programs == ("ETABS", "AutoCAD")
    assert doc.links == ("references/notes.md",)
    assert doc.headings == ("Demo skill", "Steps")
    assert doc.triggers == ("ارسم لوحة", "لوحة الاعمدة")
    assert doc.lines == len(GOOD.splitlines())


def test_parse_folded_and_quoted_values() -> None:
    doc = parse('---\nname: "demo-q"\ndescription: >\n  first part\n  second part\n# a comment\nother\n---\nbody')
    assert doc.name == "demo-q"
    assert doc.description == "first part second part"
    assert doc.body == "body"
    assert ("description", "first part second part") in doc.fields


def test_parse_without_front_matter() -> None:
    assert not parse("# just text").frontmatter
    assert not parse("---\nname: x\nno end").frontmatter
    assert _codes(check(parse("# just text"))) == {"no_frontmatter", "no_name", "no_description"}


def test_triggers_keep_latin_inside_an_arabic_phrase() -> None:
    phrase = "ارسم مودل من ملف ال" + "dxf"  # a Latin word joined to an Arabic one
    assert triggers(f"Use when the user says {phrase}, اضف الدور.") == (phrase, "اضف الدور")
    assert triggers("no Arabic here") == ()


def test_program_names_are_the_scanned_programs() -> None:
    assert PROGRAM_NAMES == ("ETABS", "SAFE", "SAP2000", "Revit", "AutoCAD", "IDEA StatiCa")


def test_check_finds_every_issue() -> None:
    doc = parse(GOOD)
    files = (SkillFile(SKILL_FILE, 10),)
    assert _codes(check(doc, folder="demo-skill", files=files)) == {
        "reference_missing",
        "server_missing",
        "program_missing",
    }
    clean = check(
        doc,
        folder="demo-skill",
        files=(*files, SkillFile("references/notes.md", 5)),
        servers=["dxf-mcp", "etabs-mcp"],
        programs=["ETABS", "AutoCAD"],
    )
    assert clean == ()
    assert _codes(check(doc, folder="other")) >= {"name_folder"}
    bad = SkillDoc("Demo_Skill", "x", "body")
    assert _codes(check(bad)) == {"bad_name", "no_when"}
    long = SkillDoc("demo", "y" * (DESCRIPTION_LIMIT + 1), "", lines=BODY_LINES_LIMIT + 1)
    assert _codes(check(long)) == {"long_description", "empty_body"}
    longer = SkillDoc("demo", "Use when asked", "text", lines=BODY_LINES_LIMIT + 1)
    issue = check(longer)[0]
    assert issue.code == "long_body"
    assert issue.level is IssueLevel.WARNING
    assert issue.detail == str(BODY_LINES_LIMIT + 1)
    assert [i.level for i in check(doc, folder="demo-skill")].count(IssueLevel.ERROR) == 1


def test_mentioned_and_category() -> None:
    doc = parse(GOOD)
    assert mentioned(doc, ["eng-workflow", "demo-skill", "workflow", "other"]) == ("eng-workflow",)
    assert category_name("02-modeling") == "modeling"
    assert category_name("general") == "general"


def test_discover_finds_skill_folders_and_skips_hidden_ones(tmp_path: Path) -> None:
    root = _set_of_two(tmp_path)
    found = discover(root)
    assert [p.name for p in found] == ["demo-alpha", "demo-beta"]
    assert discover(found[0]) == (found[0],)
    assert discover(tmp_path / "my-skills" / "01-general") == (found[0],)


def test_read_folder_lists_files_and_hashes_them(tmp_path: Path) -> None:
    where = _skill(tmp_path, "demo-skill", refs={"references/notes.md": "demo notes"})
    (where / ".hidden").write_text("x")
    doc, files, version = read_folder(where)
    assert doc.name == "demo-skill"
    assert [f.path for f in files] == [SKILL_FILE, "references/notes.md"]
    (where / "references" / "notes.md").write_text("demo notes, changed")
    assert read_folder(where)[2] != version
    with pytest.raises(SkillReadError):
        read_folder(tmp_path)


def test_links_are_not_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    where = _skill(tmp_path, "demo-skill")
    (where / "linked.md").write_text("what a link would reach")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "linked.md" or real(self))
    assert "linked.md" not in {f.path for f in list_files(where)}
    with pytest.raises(SkillReadError):
        read_file(where, "linked.md")


def test_read_file_refuses_what_is_not_a_text_file_of_the_skill(tmp_path: Path) -> None:
    where = _skill(tmp_path, "demo-skill", refs={"references/notes.md": "demo notes"})
    assert read_file(where, "references/notes.md") == "demo notes"
    (where / "image.bin").write_bytes(b"\0\1")
    (where / "big.md").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    for bad in ("../outside.md", "/etc/passwd", "missing.md", "image.bin", "big.md", ""):
        with pytest.raises(SkillReadError):
            read_file(where, bad)
    with pytest.raises(SkillReadError):
        read_text(b"x" * (MAX_SKILL_BYTES + 1), "demo")


def test_too_many_files_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import eng_ui.skills as skills

    where = _skill(tmp_path, "demo-skill", refs={f"references/{i}.md": "x" for i in range(4)})
    monkeypatch.setattr(skills, "MAX_FILES", 3)
    with pytest.raises(SkillReadError):
        list_files(where)


# ---- the demo library ------------------------------------------------------------------------------------------------
def test_the_library_is_the_eng_skills_repository(gateway: DemoGateway) -> None:
    installed = gateway.skills()
    assert len(installed) == 10
    assert {s.version for s in installed} == {ENG_SKILLS_COMMIT}
    assert {category_name(s.category) for s in installed} == {"general", "modeling", "drawing", "documents"}
    assert sum(1 for s in installed if s.enabled) == 9
    entry = gateway.skill("eng-workflow")
    assert entry is not None
    assert entry.roles == (SkillRole.LEADER, SkillRole.EXECUTOR)
    assert ("server_missing", "sasaah-csi-mcp") in {(i.code, i.detail) for i in entry.issues}
    assert entry.errors == ()
    assert "مودل ايتاب" in entry.doc.triggers
    assert len(entry.related) == 9
    design = gateway.skill("model-etabs-design")
    assert design is not None
    assert design.workflows == ("model_edit_cycle", "column_design")
    assert design.related == ("eng-workflow", "model-safe-foundations")
    for skill in installed:  # each seed's text says what the repository's says
        assert skill.doc.triggers == triggers(skill.description)
        assert skill.outline
        assert skill.files[0].path == SKILL_FILE
    row = gateway.doctor()[-1]
    assert (row.area, row.name, row.state) == ("skills", "10", "ok")


def test_issues_follow_the_servers_as_they_are_now(gateway: DemoGateway) -> None:
    def missing() -> set[str]:
        tank = gateway.skill("model-sap-water-tank")
        assert tank is not None
        return {i.detail for i in tank.issues if i.code == "server_missing"}

    assert missing() == {"sap2000-mcp"}
    gateway.save_server(
        ServerDraft("sap2000-mcp", Transport.STDIO, command=r"C:\demo\servers\sap2000-mcp.exe"), new=True
    )
    assert missing() == set()


def test_seeded_files_are_shown_as_outline(gateway: DemoGateway) -> None:
    text = gateway.skill_file("eng-workflow", SKILL_FILE)
    assert text.startswith("---\nname: eng-workflow\n")
    assert "## الأدوات" in text
    assert "demo:" in gateway.skill_file("eng-workflow", "references/mcp-quirks.md")
    with pytest.raises(GatewayError):
        gateway.skill_file("eng-workflow", "../secret")
    with pytest.raises(GatewayError):
        gateway.skill_file("no-such-skill", SKILL_FILE)


def test_add_a_folder_of_skills(gateway: DemoGateway, tmp_path: Path) -> None:
    root = _set_of_two(tmp_path)
    added = gateway.add_skill(SkillSourceKind.FOLDER, str(root))
    assert [s.name for s in added] == ["demo-alpha", "demo-beta"]
    alpha = gateway.skill("demo-alpha")
    assert alpha is not None
    assert not alpha.enabled  # read before enabling
    assert alpha.category == "01-general"
    assert alpha.source_kind is SkillSourceKind.FOLDER
    assert alpha.related == ("eng-workflow",)
    assert "reference_missing" not in _codes(alpha.issues)
    assert gateway.skill_file("demo-alpha", "references/notes.md") == "demo notes"
    gateway.set_skill_enabled("demo-alpha", True)
    gateway.set_skill_links("demo-alpha", ["column_design"], [SkillRole.EXECUTOR, SkillRole.LEADER])
    again = gateway.add_skill(SkillSourceKind.FOLDER, str(root / "01-general" / "demo-alpha"))
    assert again[0].enabled  # an update keeps the state and the links
    assert again[0].workflows == ("column_design",)
    assert again[0].roles == (SkillRole.LEADER, SkillRole.EXECUTOR)
    assert any("skill updated: demo-alpha" in e.text for e in gateway.audit())


def test_folder_refusals(gateway: DemoGateway, tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    twins = tmp_path / "twins"
    _skill(twins / "a", "demo-same")
    _skill(twins / "b", "demo-same")
    nameless = tmp_path / "nameless"
    _skill(nameless, "x", text="---\ndescription: d\n---\nbody")
    badly = tmp_path / "badly"
    _skill(badly, "x", text="---\nname: Bad Name\ndescription: d\n---\nbody")
    for where in (
        "",
        "relative/path",
        str(tmp_path / "missing"),
        str(empty_dir),
        str(twins),
        str(nameless),
        str(badly),
    ):
        with pytest.raises(GatewayError):
            gateway.add_skill(SkillSourceKind.FOLDER, where)
    clash = _skill(tmp_path / "clash", "eng-workflow")
    with pytest.raises(GatewayError, match="already installed"):
        gateway.add_skill(SkillSourceKind.FOLDER, str(clash))


def test_add_a_file(gateway: DemoGateway, tmp_path: Path) -> None:
    added = gateway.add_skill(SkillSourceKind.FILE, "SKILL.md", GOOD.encode())
    skill = added[0]
    assert skill.source_kind is SkillSourceKind.FILE
    assert skill.files == (SkillFile(SKILL_FILE, len(GOOD.encode())),)
    assert "reference_missing" in _codes(skill.errors)  # one file has no references
    with pytest.raises(GatewayError, match="errors"):
        gateway.set_skill_enabled("demo-skill", True)
    gateway.remove_skill("demo-skill")
    path = tmp_path / "single.md"
    path.write_text(GOOD.replace("references/notes.md", "nothing"), encoding="utf-8")
    from_path = gateway.add_skill(SkillSourceKind.FILE, str(path))[0]
    assert from_path.errors == ()
    assert from_path.source == "single.md"
    gateway.set_skill_enabled("demo-skill", True)
    for where in ("", "relative.md", str(tmp_path / "missing.md")):
        with pytest.raises(GatewayError):
            gateway.add_skill(SkillSourceKind.FILE, where)
    with pytest.raises(GatewayError):
        gateway.add_skill(SkillSourceKind.FILE, "big.md", b"x" * (MAX_SKILL_BYTES + 1))


def test_add_a_repository(gateway: DemoGateway) -> None:
    for bad in ("not a url", "https://example.invalid/x/y"):
        with pytest.raises(GatewayError, match="owner/name"):
            gateway.add_skill(SkillSourceKind.REPO, bad)
    with pytest.raises(GatewayError, match="harness"):
        gateway.add_skill(SkillSourceKind.REPO, "someone/other-skills@main")
    gateway.remove_skill("model-safe-slabs")
    assert gateway.skill("model-safe-slabs") is None
    synced = gateway.add_skill(SkillSourceKind.REPO, "https://github.com/AbdulkareemSasah/eng-skills.git@c8ce35d")
    assert len(synced) == 10
    back = gateway.skill("model-safe-slabs")
    assert back is not None
    assert not back.enabled


def test_links_and_roles(gateway: DemoGateway) -> None:
    with pytest.raises(GatewayError, match="no workflow"):
        gateway.set_skill_links("model-safe-slabs", ["no_such_workflow"], [SkillRole.EXECUTOR])
    with pytest.raises(GatewayError, match="who may load"):
        gateway.set_skill_links("model-safe-slabs", [], [])
    gateway.set_skill_links("model-safe-slabs", ["column_design", "column_design"], [SkillRole.LEADER])
    slabs = gateway.skill("model-safe-slabs")
    assert slabs is not None
    assert slabs.workflows == ("column_design",)
    assert slabs.roles == (SkillRole.LEADER,)
    for action in (
        lambda: gateway.set_skill_enabled("nothing", True),
        lambda: gateway.remove_skill("nothing"),
        lambda: gateway.validate_skill("nothing"),
        lambda: gateway.set_skill_links("nothing", [], [SkillRole.LEADER]),
    ):
        with pytest.raises(GatewayError):
            action()


def test_validate_reads_the_folder_again(gateway: DemoGateway, tmp_path: Path) -> None:
    where = _skill(tmp_path, "demo-skill", refs={"references/notes.md": "demo notes"})
    first = gateway.add_skill(SkillSourceKind.FOLDER, str(where))[0]
    gateway.set_skill_enabled("demo-skill", True)
    (where / SKILL_FILE).write_text(GOOD + "\nMore.\n", encoding="utf-8")
    checked = gateway.validate_skill("demo-skill")
    assert checked.version != first.version
    assert checked.enabled
    (where / "references" / "notes.md").unlink()
    broken = gateway.validate_skill("demo-skill")
    assert "reference_missing" in _codes(broken.errors)
    assert not broken.enabled  # a skill with errors is switched off
    (where / SKILL_FILE).write_text(GOOD.replace("demo-skill", "demo-renamed"), encoding="utf-8")
    assert "unreadable" in _codes(gateway.validate_skill("demo-skill").errors)
    for f in sorted(where.rglob("*"), reverse=True):
        f.unlink() if f.is_file() else f.rmdir()
    where.rmdir()
    assert "unreadable" in _codes(gateway.validate_skill("demo-skill").errors)
    assert len(gateway.validate_skills()) == 11


def test_what_each_run_loaded(gateway: DemoGateway) -> None:
    loads = gateway.skill_loads("run-demo-6")
    assert [x.skill for x in loads] == [
        "eng-workflow",
        "model-safe-foundations",
        "cad-structural-sheets",
        "note-quantity-takeoff",
    ]
    assert loads[0].role is SkillRole.LEADER
    assert loads[2].reason is LoadReason.MENTIONED
    assert loads[3].outcome is LoadOutcome.SKIPPED
    assert [x.at for x in loads] == sorted(x.at for x in loads)
    assert {x.run_id for x in gateway.skill_loads(skill="model-etabs-design")} == {"run-demo-1", "run-demo-2"}
    assert gateway.skill_loads("run-demo-5") == []
    with pytest.raises(GatewayError):
        gateway.skill_loads("no-such-run")
    names = {s.name for s in gateway.skills()}
    assert {x.skill for x in gateway.skill_loads()} <= names
    for x in gateway.skill_loads():
        detail = gateway.run(x.run_id)
        assert detail is not None
        assert x.step_id in {s.step_id for s in detail.steps}


# ---- screens ---------------------------------------------------------------------------------------------------------
async def test_the_library_filters_and_switches(user: User, gateway: DemoGateway) -> None:
    await user.open("/skills")
    await user.should_see("9 enabled of 10")
    await user.should_see(marker="skill-eng-workflow")
    _set(user, "skills-category", "modeling")
    await _settle()
    await user.should_not_see(marker="skill-eng-workflow")
    await user.should_see(marker="skill-model-safe-slabs")
    _set(user, "skills-category", "all")
    _set(user, "skills-state", "problems")
    await _settle()
    await user.should_not_see(marker="skill-model-safe-slabs")
    await user.should_see(marker="skill-model-steel-connections")
    _set(user, "skills-state", "disabled")
    await _settle()
    await user.should_see(marker="skill-note-quantity-takeoff")
    await user.should_not_see(marker="skill-eng-workflow")
    _set(user, "skills-state", "all")
    _set(user, "skills-search", "خزان")
    await _settle()
    await user.should_see(marker="skill-model-sap-water-tank")
    await user.should_not_see(marker="skill-model-safe-slabs")
    _set(user, "skills-search", "nothing-like-this")
    await _settle()
    await user.should_see("No skill matches the filters")
    _set(user, "skills-search", "")
    await _settle()
    _set(user, "enable-skill-note-quantity-takeoff", True)
    await _settle()
    quantity = gateway.skill("note-quantity-takeoff")
    assert quantity is not None
    assert quantity.enabled
    user.find(marker="skills-check-all").click()
    await _settle()
    assert any("skill checked: eng-workflow" in e.text for e in gateway.audit())


async def test_an_empty_library(user: User, gateway: DemoGateway) -> None:
    for skill in gateway.skills():
        gateway.remove_skill(skill.name)
    await user.open("/skills")
    await user.should_see("No skills yet")


async def test_add_a_folder_from_the_screen(user: User, gateway: DemoGateway, tmp_path: Path) -> None:
    where = _skill(tmp_path, "demo-skill", refs={"references/notes.md": "demo notes"})
    await user.open("/skills/new")
    _set(user, "skill-folder", "relative")
    user.find(marker="skill-add").click()
    await user.should_see("enter the folder's full path")
    _set(user, "skill-folder", str(where))
    user.find(marker="skill-add").click()
    await user.should_see(marker="skill-summary")
    assert gateway.skill("demo-skill") is not None
    await user.open("/skills/new")
    _set(user, "skill-folder", str(_set_of_two(tmp_path)))
    user.find(marker="skill-add").click()
    await user.should_see(marker="skills-list")


async def test_add_a_file_and_a_repository_from_the_screen(user: User, gateway: DemoGateway) -> None:
    await user.open("/skills/new")
    _set(user, "skill-kind", "repo")
    _set(user, "skill-repo", "someone/other@main")
    user.find(marker="skill-add").click()
    await user.should_see("clone it and add the folder meanwhile")
    _set(user, "skill-kind", "file")
    upload = user.find(marker="skill-upload").elements.pop()
    assert isinstance(upload, ui.upload)
    await upload.handle_uploads([SmallFileUpload("SKILL.md", "text/markdown", b"no front matter")])
    await user.should_see("has no name")
    await upload.handle_uploads([SmallFileUpload("SKILL.md", "text/markdown", GOOD.encode())])
    await user.should_see(marker="skill-summary")
    assert gateway.skill("demo-skill") is not None


async def test_a_skill_page(user: User, ctx: UiContext, gateway: DemoGateway) -> None:
    await user.open("/skills/model-sap-water-tank")
    await user.should_see("مودل ساب للخزان")
    await user.should_see(marker="need-sap2000-mcp")
    await user.should_see("It names the server sap2000-mcp, which is not added under servers")
    await user.should_see(marker="skill-text")
    await user.should_see("The team is one model now")
    user.find("Add the server").click()
    await user.should_see(marker="server-name")
    name = user.find(marker="server-name").elements.pop()
    assert isinstance(name, ValueElement)
    assert name.value == "sap2000-mcp"
    assert ctx.next_server == ("", "")
    await user.open("/skills/model-safe-slabs")
    await user.should_see(marker="skill-valid")
    _set(user, "skill-workflows", ["isolated_footing_design"])
    _set(user, "skill-role-leader", True)
    user.find(marker="skill-links-save").click()
    await _settle()
    slabs = gateway.skill("model-safe-slabs")
    assert slabs is not None
    assert slabs.workflows == ("isolated_footing_design",)
    assert slabs.roles == (SkillRole.LEADER, SkillRole.EXECUTOR)
    _set(user, "skill-role-leader", False)
    _set(user, "skill-role-executor", False)
    user.find(marker="skill-links-save").click()
    await user.should_see("choose who may load the skill")
    user.find(marker="skill-check").click()
    await _settle()
    _set(user, "skill-enabled", False)
    await _settle()
    slabs = gateway.skill("model-safe-slabs")
    assert slabs is not None
    assert not slabs.enabled


async def test_a_skill_page_shows_its_files_and_loads(user: User) -> None:
    await user.open("/skills/eng-workflow")
    await user.should_see(marker="skill-triggers")
    await user.should_see(marker="skill-related")
    await user.should_see(marker="skill-loads")
    _set(user, "skill-file-pick", "references/mcp-quirks.md")
    await _settle()
    await user.should_see(marker="skill-text")
    await user.open("/skills/note-quantity-takeoff")
    await user.should_see("It names no server and no program")


async def test_a_skill_with_errors_cannot_be_switched_on(user: User, gateway: DemoGateway) -> None:
    gateway.add_skill(SkillSourceKind.FILE, "SKILL.md", GOOD.encode())
    await user.open("/skills/demo-skill")
    await user.should_see("The skill has errors")
    await user.should_see(marker="issue-reference_missing")
    await user.should_see("No run has loaded it yet")
    _set(user, "skill-enabled", True)
    await user.should_see("fix them and check it again")
    skill = gateway.skill("demo-skill")
    assert skill is not None
    assert not skill.enabled
    user.find(marker="skill-remove").click()
    user.find(marker="confirm-yes").click()
    await _settle()
    assert gateway.skill("demo-skill") is None
    await user.open("/skills/demo-skill")
    await user.should_see("No skill with this name")


async def test_a_seeded_reference_file_is_not_read_from_a_folder(user: User, gateway: DemoGateway) -> None:
    await user.open("/skills/note-calculation-note")
    _set(user, "skill-file-pick", "references/capture-tricks.md")
    await _settle()
    await user.should_see(marker="skill-text")


async def test_a_file_that_vanished_shows_why(user: User, gateway: DemoGateway, tmp_path: Path) -> None:
    where = _skill(tmp_path, "demo-skill", refs={"references/notes.md": "demo notes"})
    gateway.add_skill(SkillSourceKind.FOLDER, str(where))
    os.remove(where / "references" / "notes.md")
    await user.open("/skills/demo-skill")
    _set(user, "skill-file-pick", "references/notes.md")
    await user.should_see("not a file of this skill")


async def test_the_run_tab_shows_which_skill_loaded_when_and_why(user: User) -> None:
    await user.open("/runs/run-demo-6")
    user.find(marker="tab-activity").click()
    await _settle()
    await user.should_see(marker="tab-skills")
    await _settle()
    await user.should_see(marker="run-skills")
    grid = user.find(marker="run-skills").elements.pop()
    assert isinstance(grid, ui.table)
    assert [r["skill"] for r in grid.rows] == [
        "eng-workflow",
        "model-safe-foundations",
        "cad-structural-sheets",
        "note-quantity-takeoff",
    ]
    assert grid.rows[2]["reason"] == "Another skill points to it"
    assert grid.rows[3]["outcome"] == "Skipped"
    assert grid.rows[1]["step"] == "s3 · Size and check"
    await user.open("/runs/run-demo-5")
    user.find(marker="tab-activity").click()
    await _settle()
    await user.should_see("Nothing in Skills yet")


async def test_workflows_and_team_show_the_skills(user: User) -> None:
    await user.open("/workflows")
    await user.should_see(marker="workflow-skills-column_design")
    await user.should_see("model-etabs-design")
    await user.open("/decisions")
    await user.should_see("Enabled skills the leader may load: 1 · the executors: 9")
    await user.open("/doctor")
    user.find(marker="doctor-run").click()
    await _settle()
    cells = {str(v) for t in user.find(ui.table).elements for row in t.rows for v in row.values()}
    assert "9 of 10 enabled, 0 with errors" in cells
    assert "Skills" in cells


async def test_skill_pages_have_no_missing_labels(user: User, ctx: UiContext, gateway: DemoGateway) -> None:
    gateway.add_skill(SkillSourceKind.FILE, "SKILL.md", b"---\nname: demo-x\n---\n")  # every issue at once
    ctx.lang = "ar"
    paths = ["/skills", "/skills/new", "/workflows", "/doctor", "/decisions", "/runs/run-demo-6"]
    paths += [f"/skills/{s.name}" for s in gateway.skills()]
    for path in paths:
        await user.open(path)
        texts = [e.text for e in user.find(kind=ui.label).elements if isinstance(e, ui.label)]
        texts += [str(e.props.get("label", "")) for e in user.find(kind=ui.element).elements]
        leaked = [t for t in texts if KEY.match(t)]  # a label key shown instead of its text
        assert leaked == [], (path, leaked)


def test_more_folder_cases(gateway: DemoGateway, tmp_path: Path) -> None:
    big = _skill(tmp_path / "big", "demo-big", text="x" * (MAX_SKILL_BYTES + 1))
    with pytest.raises(GatewayError, match="larger than"):
        gateway.add_skill(SkillSourceKind.FOLDER, str(big))
    where = _skill(tmp_path / "ok", "demo-skill", refs={"references/notes.md": "demo notes"})
    gateway.add_skill(SkillSourceKind.FOLDER, str(where))
    gateway.set_skill_enabled("demo-skill", True)
    (where / "references" / "notes.md").unlink()
    updated = gateway.add_skill(SkillSourceKind.FOLDER, str(where))[0]
    assert "reference_missing" in _codes(updated.errors)
    assert not updated.enabled  # an update that brings errors switches the skill off


def test_the_library_filters(gateway: DemoGateway) -> None:
    from eng_ui.screens.skills import matches, size_text

    slabs = gateway.skill("model-safe-slabs")
    quantity = gateway.skill("note-quantity-takeoff")
    assert slabs is not None
    assert quantity is not None
    assert matches(slabs, "modeling", "enabled", "")
    assert not matches(quantity, "all", "enabled", "")
    assert not matches(slabs, "documents", "all", "")
    assert matches(slabs, "all", "all", "SAFE بلاطة")
    assert not matches(slabs, "all", "all", "tank")
    assert size_text(512) == "512 B"
    assert size_text(2048) == "2.0 KB"


async def test_browse_picks_a_skill_folder(user: User, ctx: UiContext, tmp_path: Path) -> None:
    picked = str(tmp_path / "demo-skill" / SKILL_FILE)

    async def pick() -> str | None:
        return picked

    ctx.pick_file = pick
    await user.open("/skills/new")
    user.find("Browse").click()
    await _settle()
    folder = user.find(marker="skill-folder").elements.pop()
    assert isinstance(folder, ValueElement)
    assert folder.value == str(tmp_path / "demo-skill")
