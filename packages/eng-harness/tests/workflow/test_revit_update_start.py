"""Starting `column_revit_update` from the app (lane 15, decided for v1): its model files given by path as file records.

The workflow takes its ETABS and Revit models as references to `harness.file_input/1` records and the design record
of an earlier accepted `column_design` run. The proposal asks for the Revit file and that run only for this workflow;
`plan_start` checks the files without storing anything; the records are stored when the run starts, and a resume finds
the files again by base name and sha256 in the project folder. Every file and value here is synthetic.
"""

import hashlib
from pathlib import Path
from typing import Any

import pytest
from eng_contract.ids import FixedClock
from eng_contract.refs import Ref
from pydantic import BaseModel

from eng_harness import runs
from eng_harness.cli import _proposal, _ref_files
from eng_harness.cli._config import HarnessConfig
from eng_harness.engine import PermissionMode
from eng_harness.ports import RunClass

FLOW = "column_revit_update"
RECORD = "res_01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _project(tmp_path: Path) -> tuple[Any, Path, Path, Path]:
    """A project folder with an ETABS and a Revit file, and its `.eng` working folder as the workspace."""
    project = tmp_path / "فيلا"
    (project / ".eng").mkdir(parents=True)
    etabs = project / "villa.EDB"
    etabs.write_bytes(b"synthetic etabs")
    revit = project / "villa.rvt"
    revit.write_bytes(b"synthetic revit")
    workspace = runs.open_workspace({"ENG_WORKSPACE": str(project / ".eng")})
    return workspace, project, etabs, revit


def _request(ref_files: dict[str, Path], given: dict[str, Any] | None = None) -> runs.StartRequest:
    return runs.StartRequest(
        workflow=FLOW,
        mode=PermissionMode.APPROVE_EACH_WRITE,
        run_class=RunClass.TRIAL,
        input=given if given is not None else {"design_record": {"$ref": RECORD}},
        ref_files=ref_files,
    )


def test_the_proposal_asks_for_the_revit_file_and_the_design_only_for_the_revit_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, project, _etabs, revit = _project(tmp_path)
    designs = [
        _ref_files.AcceptedDesign("run_newer", "2026-12-17T10:00:00Z", RECORD),
        _ref_files.AcceptedDesign("run_older", "", RECORD),
    ]
    monkeypatch.setattr(_proposal, "accepted_column_designs", lambda _w, _s: designs)
    services = runs.production_services()
    proposal = runs.propose_run_setup(
        services, HarnessConfig(), workspace, "حدّث أعمدة ريفيت", {"workflow": FLOW}, model=lambda: "no model",
        project_folder=project,
    )  # fmt: skip
    asked = {q.key: q for q in proposal.questions}
    assert list(asked) == ["workflow", "model_file", "second_model_file", "from_run", "basis", "mode"]
    assert [s.value for s in asked["second_model_file"].suggestions] == [str(revit)]  # Revit files only
    offered = [(s.value, s.label, s.source) for s in asked["from_run"].suggestions]
    assert offered == [
        ("run_newer", "تصميم الأعمدة · 2026-12-17", "last run"),
        ("run_older", "تصميم الأعمدة", "last run"),
    ]
    assert asked["mode"].answer == ""  # asked: the update writes only after approval, never on a copy
    assert [m.value for m in asked["mode"].suggestions] == ["production"]
    other = runs.propose_run_setup(
        services, HarnessConfig(), workspace, "design", {"workflow": "column_design"}, model=lambda: "no model",
        project_folder=project,
    )  # fmt: skip
    assert [q.key for q in other.questions] == ["workflow", "model_file", "basis", "mode"]
    answered = runs.propose_run_setup(
        services, HarnessConfig(), workspace, "x", {"workflow": FLOW, "second_model_file": str(revit),
        "from_run": "run_newer"}, model=lambda: "no model", project_folder=project,
    )  # fmt: skip
    kept = {q.key: q.answer for q in answered.questions}
    assert (kept["second_model_file"], kept["from_run"]) == (str(revit), "run_newer")


def test_plan_start_takes_the_files_by_path_and_stores_nothing(tmp_path: Path) -> None:
    workspace, _project_folder, etabs, revit = _project(tmp_path)
    services = runs.production_services()
    plan = runs.plan_start(
        services, HarnessConfig(), _request({"etabs_model": etabs, "revit_model": revit}), "run_" + "0" * 26
    )
    assert dict(plan.files) == {"villa.EDB": etabs, "villa.rvt": revit}
    assert not (Path(workspace.root) / "results").exists() or not any((Path(workspace.root) / "results").iterdir())


@pytest.mark.parametrize(
    ("ref_files", "said"),
    [
        ({"etabs_model": Path("villa.EDB")}, "is not an absolute path"),
        ({"etabs_model": Path("/nowhere/villa.EDB")}, "is not an existing file"),
        ({"design_record": Path(__file__)}, "is not an existing file"),
    ],
)
def test_plan_start_refuses_a_bad_file(tmp_path: Path, ref_files: dict[str, Path], said: str) -> None:
    services = runs.production_services()
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.plan_start(services, HarnessConfig(), _request(ref_files), "run_" + "0" * 26)
    assert refused.value.kind is runs.RefusalKind.USAGE


def test_plan_start_refuses_two_files_with_one_base_name(tmp_path: Path) -> None:
    _workspace, project, etabs, _revit = _project(tmp_path)
    twin = project / "sub" / "villa.EDB"
    twin.parent.mkdir()
    twin.write_bytes(b"other")
    with pytest.raises(runs.RunRefusedError, match="same base name"):
        runs.plan_start(
            runs.production_services(),
            HarnessConfig(),
            _request({"etabs_model": etabs, "revit_model": twin}),
            "run_" + "0" * 26,
        )


def test_a_field_that_takes_no_file_is_refused() -> None:
    class Taking(BaseModel):
        model: Ref
        count: int

    with pytest.raises(runs.RunRefusedError, match="does not take a file"):
        _ref_files.checked_ref_files(Taking, {"count": Path(__file__).resolve()}, {})


def test_the_records_are_stored_at_start_and_found_again_on_resume(tmp_path: Path) -> None:
    workspace, project, etabs, revit = _project(tmp_path)
    store = runs.open_store(runs.production_services(), workspace)
    given = _ref_files.stored_input(
        {"design_record": {"$ref": RECORD}},
        {"etabs_model": etabs, "revit_model": revit},
        store,
        FixedClock(1_797_000_000_000),
    )
    held = given["etabs_model"]
    assert isinstance(held, dict)
    etabs_ref = str(held["$ref"])
    assert store.payload(etabs_ref) == {
        "name": "villa.EDB",
        "sha256": hashlib.sha256(b"synthetic etabs").hexdigest(),
        "size_bytes": len(b"synthetic etabs"),
    }

    class Taking(BaseModel):
        etabs_model: Ref
        revit_model: Ref
        design_record: Ref

    model = Taking.model_validate(given)
    assert _ref_files.resumed_files(model, store, workspace) == {"villa.EDB": etabs, "villa.rvt": revit}
    revit.write_bytes(b"changed since the start")  # a different file under the same name is not taken
    assert _ref_files.resumed_files(model, store, workspace) == {"villa.EDB": etabs}
    assert _ref_files.project_folder_of(workspace) == project


@pytest.mark.parametrize(
    ("etabs", "revit", "run", "said"),
    [
        ("", "r.rvt", "run_x", "give the ETABS model file"),
        ("e.EDB", "", "run_x", "give the Revit model file"),
        ("e.EDB", "r.rvt", "", "choose the column design to update"),
        ("e.EDB", "r.rvt", "run_01ARZ3NDEKTSV4RRFFQ69G5FAV", "is not an accepted column design"),
    ],
)
def test_the_revit_update_input_says_what_is_missing(
    tmp_path: Path, etabs: str, revit: str, run: str, said: str
) -> None:
    workspace, _project_folder, _etabs, _revit = _project(tmp_path)
    store = runs.open_store(runs.production_services(), workspace)
    with pytest.raises(runs.RunRefusedError, match=said):
        runs.revit_update_input(workspace, store, etabs, revit, run)
    assert runs.accepted_column_designs(workspace, store) == []


def test_a_mode_the_workflow_does_not_allow_is_refused_before_any_run() -> None:
    request = runs.StartRequest(workflow=FLOW, mode=PermissionMode.WORK_ON_COPY, run_class=RunClass.TRIAL)
    with pytest.raises(runs.RunRefusedError, match="runs only in mode approve_each_write"):
        runs.plan_start(runs.production_services(), HarnessConfig(), request, "run_" + "0" * 26)
