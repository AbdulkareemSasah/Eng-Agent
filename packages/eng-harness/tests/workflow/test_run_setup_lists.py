"""The run-setup lists of `eng_harness.runs`: workflows, shipped templates and the basis draft (linking item 3)."""

import re
from pathlib import Path

import pytest
from helpers.cli_deps import FILE_FLOW, WORKFLOW, Rig

from eng_harness import runs
from eng_harness.basis import EngineerValues
from workflow.test_cli_basis import BASIS_FLOW, BASIS_REGISTRY

VALUES = EngineerValues.model_validate(
    {
        "name": "Engineer A",
        "values": {
            "materials.concrete_fc_MPa": {"value": 35, "unit": "MPa"},
            "limits.ratio_limit_ratio": {"value": 0.95, "unit": "1"},
        },
    }
)


def test_list_workflows_gives_what_the_run_setup_shows(tmp_path: Path) -> None:
    listed = runs.list_workflows(Rig(tmp_path).deps())
    assert [w.name for w in listed] == ["fake_flow", "file_flow", "needs_basis"]  # by name
    by_name = {w.name: w for w in listed}
    fake, files, basis = by_name[WORKFLOW], by_name[FILE_FLOW], by_name["needs_basis"]
    assert (fake.version, fake.description) == (1, "A workflow for the command-line tests.")
    assert (fake.model_file_fields, fake.required_basis, fake.allowed_modes) == ((), (), ())
    properties = fake.options.get("properties")  # the options model's JSON schema
    assert isinstance(properties, dict)
    assert set(properties) == {"title", "count", "load"}
    assert files.model_file_fields == ("model_file", "other_file")
    assert files.options == {}
    assert basis.required_basis == ("materials.fc_MPa",)


def test_list_workflows_of_the_production_registry() -> None:
    listed = runs.list_workflows(runs.production_services())
    assert listed
    assert [w.name for w in listed] == sorted(w.name for w in listed)
    assert all(w.version >= 1 and w.description for w in listed)


def test_each_shipped_workflow_and_the_kit_list_their_title_and_purpose_in_both_languages() -> None:
    """Lane 22 (decided for v1): the New run screen's titles and one-line purposes, declared in English and Arabic
    beside the workflows and copied by list_workflows; the Arabic uses the glossary's terms (no اعتماد, no مودل)."""
    from eng_harness import testing

    listed = [*runs.list_workflows(runs.production_services()), *runs.list_workflows(testing.kit_services())]
    names = {flow.name for flow in listed}
    assert {"model_edit_cycle", "column_design", "column_revit_update", "isolated_footing_design"} <= names
    assert testing.KIT_WORKFLOW in names
    for flow in listed:
        texts = (flow.title_en, flow.title_ar, flow.purpose_en, flow.purpose_ar)
        assert all(text.strip() for text in texts), flow.name
        assert not any(word in flow.title_ar + flow.purpose_ar for word in ("اعتماد", "مودل", "سيرفر")), flow.name


def test_list_workflows_without_a_registry_is_refused(tmp_path: Path) -> None:
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.list_workflows(Rig(tmp_path).deps(workflow_registry=None))
    assert refused.value.kind is runs.RefusalKind.USAGE


def test_list_templates_gives_the_shipped_templates() -> None:
    listed = runs.list_templates()
    blank = next(t for t in listed if t.name == "blank")
    assert (blank.ref, blank.version, blank.status, blank.synthetic, blank.extends) == (
        "blank@0.1.0",
        "0.1.0",
        "draft",
        False,
        None,
    )
    assert blank.description.startswith("Blank design basis template")
    assert [t.ref for t in listed] == sorted(t.ref for t in listed)


def test_draft_basis_shows_the_rows_with_missing_values_and_is_stable(tmp_path: Path) -> None:
    services = Rig(tmp_path).deps(workflow_registry=BASIS_REGISTRY)
    view = runs.draft_basis(services, BASIS_FLOW, template="blank@0.1.0")
    assert view is not None
    assert view.workflow == BASIS_FLOW
    assert [s.name for s in view.sections] == ["limits", "materials", "modeling"]
    rows = {row.path: row for section in view.sections for row in section.rows}
    assert rows["materials.concrete_fc_MPa"].state == "missing"
    assert not next(s for s in view.sections if s.name == "materials").confirmable
    again = runs.draft_basis(services, BASIS_FLOW, template="blank@0.1.0")
    assert again is not None
    assert again.draft_sha256 == view.draft_sha256  # the run shows the same draft for the same inputs
    filled = runs.draft_basis(services, BASIS_FLOW, template="blank@0.1.0", values=VALUES)
    assert filled is not None
    filled_rows = {row.path: row for section in filled.sections for row in section.rows}
    assert filled_rows["materials.concrete_fc_MPa"].state == "provided"
    assert all(s.confirmable for s in filled.sections)
    assert filled.draft_sha256 != view.draft_sha256


def test_draft_basis_of_a_workflow_without_basis_and_refusals(tmp_path: Path) -> None:
    services = Rig(tmp_path).deps(workflow_registry=BASIS_REGISTRY)
    assert runs.draft_basis(Rig(tmp_path).deps(), WORKFLOW) is None
    for name, template, kind in (
        ("nope", None, runs.RefusalKind.REFUSED),
        (BASIS_FLOW, "blank", runs.RefusalKind.USAGE),
    ):
        with pytest.raises(runs.RunRefusedError) as refused:
            runs.draft_basis(services, name, template=template)
        assert refused.value.kind is kind


@pytest.mark.parametrize(
    ("workflow", "template", "first"),
    [
        ("needs_basis", "blank", "declaration_mismatch"),  # declaration before template
        ("needs_basis", None, "declaration_mismatch"),  # declaration before the basis file
        (BASIS_FLOW, "blank", "template 'blank' must have the form NAME@VERSION"),  # template before the basis file
    ],
)
def test_basis_refusals_keep_the_build_v1_order(
    tmp_path: Path, workflow: str, template: str | None, first: str
) -> None:
    """The basis step checks the declaration, then the template, then reads the values file (as on build/v1)."""
    registry = BASIS_REGISTRY if workflow == BASIS_FLOW else Rig(tmp_path).deps().workflow_registry
    services = Rig(tmp_path).deps(workflow_registry=registry)
    rig = Rig(tmp_path)
    rig.workspace.mkdir(parents=True)
    workspace = runs.open_workspace({"ENG_WORKSPACE": str(rig.workspace)})
    request = runs.StartRequest(
        workflow, runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL, template=template,
        basis_file=tmp_path / "missing.yaml",
    )  # fmt: skip
    with pytest.raises((runs.RunRefusedError, runs.ContractError), match=re.escape(first)) as refused:
        runs.check_start(services, runs.load_config(None), workspace, request)
    assert "cannot read the basis file" not in str(refused.value)
