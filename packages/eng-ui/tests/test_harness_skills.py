"""Skills in the linked app (decided for v1): kept under the workspace, never installed anywhere else, and never demo
skills. A folder is read in place, an uploaded SKILL.md is saved under `<workspace>/skills/<name>/`, and the list with
each skill's settings survives a new gateway."""

import json
from pathlib import Path

import pytest
from eng_harness.testing import KIT_WORKFLOW, kit_services, write_kit_config

from eng_ui.gateway import GatewayError
from eng_ui.harness_link import LinkedGateway
from eng_ui.skills import SKILL_FILE, SkillRole, SkillSourceKind


def _skill_text(name: str, description: str = "Check a footing table. Use when the user says جدول القواعد.") -> bytes:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nSteps for the test.\n".encode()


def _gateway(tmp_path: Path) -> tuple[LinkedGateway, Path]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    return LinkedGateway({"ENG_WORKSPACE": str(root)}, services=kit_services(), report=False), root


def test_a_new_workspace_has_no_skills_and_no_loads(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path)
    assert tuple(gw.skills()) == ()  # never the demo's skills
    assert tuple(gw.skill_loads()) == ()


def test_an_uploaded_skill_is_saved_under_the_workspace_and_starts_disabled(tmp_path: Path) -> None:
    gw, root = _gateway(tmp_path)
    [added] = gw.add_skill(SkillSourceKind.FILE, "SKILL.md", _skill_text("footing-table"))
    assert added.name == "footing-table"
    assert added.enabled is False  # instructions to the model: read before enabling
    saved = root / "skills" / "footing-table" / SKILL_FILE
    assert saved.read_bytes() == _skill_text("footing-table")
    assert "Steps for the test." in gw.skill_file("footing-table", SKILL_FILE)


def test_settings_survive_a_new_gateway(tmp_path: Path) -> None:
    gw, root = _gateway(tmp_path)
    gw.add_skill(SkillSourceKind.FILE, "SKILL.md", _skill_text("footing-table"))
    gw.set_skill_enabled("footing-table", True)
    gw.set_skill_links("footing-table", [KIT_WORKFLOW], [SkillRole.LEADER, SkillRole.EXECUTOR])

    again = LinkedGateway({"ENG_WORKSPACE": str(root)}, services=kit_services(), report=False)
    skill = again.skill("footing-table")
    assert skill is not None
    assert skill.enabled is True
    assert skill.workflows == (KIT_WORKFLOW,)
    assert skill.roles == (SkillRole.LEADER, SkillRole.EXECUTOR)
    state = json.loads((root / "skills" / "skills.json").read_text(encoding="utf-8"))
    assert [entry["name"] for entry in state["skills"]] == ["footing-table"]


def test_a_folder_is_read_in_place_and_removing_leaves_it(tmp_path: Path) -> None:
    gw, root = _gateway(tmp_path)
    library = tmp_path / "library"
    for name in ("alpha-skill", "beta-skill"):
        (library / "01-general" / name).mkdir(parents=True)
        (library / "01-general" / name / SKILL_FILE).write_bytes(_skill_text(name))
    added = gw.add_skill(SkillSourceKind.FOLDER, str(library))
    assert sorted(s.name for s in added) == ["alpha-skill", "beta-skill"]
    assert {s.category for s in added} == {"01-general"}

    gw.remove_skill("alpha-skill")
    assert [s.name for s in gw.skills()] == ["beta-skill"]
    assert (library / "01-general" / "alpha-skill" / SKILL_FILE).exists()  # the folder is left as it is
    again = LinkedGateway({"ENG_WORKSPACE": str(root)}, services=kit_services(), report=False)
    assert [s.name for s in again.skills()] == ["beta-skill"]


def test_validation_reads_the_skill_again(tmp_path: Path) -> None:
    gw, root = _gateway(tmp_path)
    gw.add_skill(SkillSourceKind.FILE, "SKILL.md", _skill_text("footing-table"))
    (root / "skills" / "footing-table" / SKILL_FILE).write_bytes(_skill_text("footing-table", "A new description."))
    checked = gw.validate_skill("footing-table")
    assert checked.description == "A new description."
    assert [s.name for s in gw.validate_skills()] == ["footing-table"]


def test_what_is_not_offered_is_refused_in_words(tmp_path: Path) -> None:
    gw, _ = _gateway(tmp_path)
    with pytest.raises(GatewayError, match="clone it"):
        gw.add_skill(SkillSourceKind.REPO, "https://github.com/owner/skills")
    with pytest.raises(GatewayError, match="no skill named"):
        gw.set_skill_enabled("missing", True)
    with pytest.raises(GatewayError, match="valid name"):
        gw.add_skill(SkillSourceKind.FILE, "SKILL.md", b"---\nname: Bad Name\ndescription: x\n---\nbody\n")
