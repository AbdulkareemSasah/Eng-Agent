"""The conversation's fixed questions (no language model): only what is unknown, each suggestion with its source."""

import os
from pathlib import Path

from eng_ui.demo import DemoGateway
from eng_ui.gateway import SETUP_KEYS, SUGGESTION_SOURCES, LastRun, PermissionMode, Suggestion, WorkflowOption
from eng_ui.proposals import fixed_proposal, model_files_in

WF = (
    WorkflowOption("model_edit_cycle", "edit@1", "Model edit cycle", "etabs"),
    WorkflowOption("column_design", "col@1", "Column design", "etabs"),
)
MODES = (PermissionMode.PRODUCTION, PermissionMode.TRIAL)

BASE_KEYS = tuple(k for k in SETUP_KEYS if k not in ("second_model_file", "from_run"))  # every run asks these


def test_with_no_answers_every_key_is_asked_in_order() -> None:
    p = fixed_proposal({}, workflows=WF, model_files=["C:/p/a.EDB"], last=None, modes=MODES)
    assert [q.key for q in p.questions] == list(BASE_KEYS)
    assert not p.by_model
    assert p.workflow_id == ""


def test_the_revit_update_also_asks_for_the_revit_file_and_the_column_design() -> None:
    flows = (*WF, WorkflowOption("column_revit_update", "col@1", "Revit update", "etabs"))
    design = Suggestion("run_01", "Column design · 2026-12-17", "last run")
    files = ["C:/p/villa.rvt", "C:/p/villa.EDB"]
    p = fixed_proposal(
        {"workflow": "column_revit_update"}, workflows=flows, model_files=files, last=None, modes=MODES,
        designs=(design,),
    )  # fmt: skip
    assert [q.key for q in p.questions] == ["model_file", "second_model_file", "from_run", "basis", "mode"]
    asked = {q.key: q for q in p.questions}
    assert [s.value for s in asked["second_model_file"].suggestions] == ["C:/p/villa.rvt"]  # Revit files only
    assert asked["from_run"].suggestions == (design,)
    answered = fixed_proposal(
        {"workflow": "column_revit_update", "second_model_file": "C:/p/villa.rvt", "from_run": "run_01"},
        workflows=flows, model_files=files, last=None, modes=MODES,
    )  # fmt: skip
    assert [q.key for q in answered.questions] == ["model_file", "basis", "mode"]


def test_suggestions_come_only_from_known_sources_and_trial_first() -> None:
    last = LastRun("r1", "column_design", "col@2", "C:/p/old.EDB", PermissionMode.TRIAL, {"fc": "28"})
    p = fixed_proposal({}, workflows=WF, model_files=["C:/p/new.EDB"], last=last, modes=MODES)
    for q in p.questions:
        assert all(s.source in SUGGESTION_SOURCES for s in q.suggestions)
    by_key = {q.key: q for q in p.questions}
    assert by_key["workflow"].suggestions[0].value == "column_design"  # the last run's workflow first
    assert by_key["model_file"].suggestions[0].value == "C:/p/old.EDB"
    assert by_key["model_file"].suggestions[0].source == "last run"
    assert [s.value for s in by_key["basis"].suggestions] == ["last", "template"]
    assert by_key["mode"].suggestions[0].value == PermissionMode.TRIAL.value


def test_answered_keys_are_not_asked_again_and_the_template_follows_the_last_run() -> None:
    last = LastRun("r1", "column_design", "col@2", "C:/p/old.EDB", PermissionMode.TRIAL, {"fc": "28"})
    answers = {"workflow": "column_design", "model_file": "C:/p/old.EDB", "basis": "last", "mode": "trial"}
    p = fixed_proposal(answers, workflows=WF, model_files=[], last=last, modes=MODES)
    assert p.questions == ()
    assert (p.workflow_id, p.template_id) == ("column_design", "col@2")
    assert p.settled == answers  # what was answered is settled, for the screen's summary and Start


def test_an_unknown_workflow_answer_is_asked_again() -> None:
    p = fixed_proposal({"workflow": "nope"}, workflows=WF, model_files=[], last=None, modes=MODES)
    assert p.questions[0].key == "workflow"


def test_model_files_are_found_newest_first_one_level_down(tmp_path: Path) -> None:
    old, new, deep = tmp_path / "old.EDB", tmp_path / "sub" / "new.fdb", tmp_path / "a" / "b" / "deep.EDB"
    new.parent.mkdir()
    deep.parent.mkdir(parents=True)
    for f in (old, new, deep):
        f.write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    os.utime(old, (1, 1))
    assert model_files_in(str(tmp_path)) == [str(new), str(old)]
    assert model_files_in(str(tmp_path / "missing")) == []


def test_the_demo_proposes_the_fixed_questions_with_its_project_files() -> None:
    gw = DemoGateway()
    p = gw.propose_run("صمم اعمدة مودل فيلا", {})
    assert not p.by_model
    assert p.model_note
    assert [q.key for q in p.questions] == list(BASE_KEYS)
    assert gw.last_run() is not None


def test_the_demo_delivers_nothing_into_the_project_folder() -> None:
    import pytest

    from eng_ui.gateway import GatewayError

    with pytest.raises(GatewayError, match="not linked"):
        DemoGateway().deliver("calc-note.html", "calc-note.html")
