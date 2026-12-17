"""The `column_revit_update` workflow over the synthetic stand (plan 0013 T13; spec 0013 AC23 to AC28).

Every value is synthetic and says so in the stand (`_revit_stand.py`); lengths travel by reference (engine
invariant 2), never as literals in block code. The engineer is scripted: approvals approve (or reject the named
items), decisions take the queued options.
"""

import asyncio
from pathlib import Path

import pytest
from pydantic import JsonValue

from eng_harness.engine import PermissionMode, RunStatus
from eng_harness.errors import RunRefused
from eng_harness.journal import _events as ev
from eng_harness.workflows.column_design import ColumnRevitOutput

from ._revit_stand import ETABS_NAME, build_stand


def test_mode_refused(tmp_path: Path) -> None:
    """AC23: a mode other than `approve_each_write` is refused before `run_started`; nothing is opened."""
    from eng_harness.errors import HarnessCode

    stand = build_stand(tmp_path / "mode")
    engine = stand.engine()

    async def start() -> None:
        await engine.start(stand.request(mode=PermissionMode.WORK_ON_COPY))

    with pytest.raises(RunRefused) as raised:
        asyncio.run(start())
    assert raised.value.code is HarnessCode.MODE_NOT_ALLOWED
    assert stand.host.ledger == []
    assert not stand.run_dir.exists()


def test_etabs_changed_after_design(tmp_path: Path) -> None:
    """AC24: a fingerprint differing from the design record's stops the run before Revit is opened."""
    stand = build_stand(tmp_path / "changed", altered_fingerprint=True)
    outcome = stand.play()
    assert outcome.status is RunStatus.NEEDS_ENGINEER, outcome
    assert stand.host.tool_names() == ["etabs_read_model_state"]
    assert not any(name.startswith("revit_") for name in stand.host.tool_names())
    assert "etabs_revision" in str(outcome)


def test_update_by_reference(tmp_path: Path) -> None:
    """AC25: duplicate, change, set in R7 order; the read-back passes and the document stays unsaved."""
    stand = build_stand(tmp_path / "update")
    outcome = stand.play()
    assert outcome.status is RunStatus.COMPLETED, outcome
    output = outcome.output
    assert isinstance(output, ColumnRevitOutput)
    assert output.written == 2
    assert output.revit_unsaved is True
    assert output.signed is True
    names = stand.host.tool_names()
    assert names[0] == "etabs_read_model_state"
    assert names[1] == "revit_open_model"
    writes = [
        name
        for name in names
        if name.startswith("revit_") and name != "revit_open_model" and name != "revit_read_model_state"
    ]
    assert writes == [
        "revit_duplicate_family_type",
        "revit_change_element_type",
        "revit_change_element_type",
        "revit_set_type_parameter_values",
        "revit_set_type_parameter_values",
    ]
    assert stand.host.element_type("col-3001")[1] == "C500x500"
    assert stand.host.element_type("col-3002")[1] == "C450x450"
    assert stand.host.element_type("col-3003")[1] == "C305x305"
    assert stand.host.type_parameters("C500x500") == {"section_b": 500.0, "section_h": 500.0}
    assert stand.host.saved == []
    assert stand.host.restores == 0
    plan_ref = output.plan
    readback_ref = output.readback
    assert plan_ref is not None
    assert readback_ref is not None
    readback = stand.store.payload(readback_ref.ref)
    assert readback["status"] == "PASS", readback
    plan = stand.store.payload(plan_ref.ref)
    assignments = plan["assignments"]
    assert isinstance(assignments, list)
    origins: dict[str, JsonValue] = {}
    for row in assignments:
        assert isinstance(row, dict)
        origins[str(row["unique_id"])] = row["origin"]
    assert origins == {"col-3001": "changed_in_design", "col-3002": "preexisting"}
    assert plan["no_change"] == [{"unique_id": "col-3003", "type_id": "2003"}]


def test_sign_off_shows_the_outputs_the_outcome_and_zero_verdict_counts(tmp_path: Path) -> None:
    """Lane 22, decision 9 (spec 0006 4.4.6): the plan and the read-back as outputs, the outcome from the read-back and
    the elements written, and the verdict counts, zero because this stage stores no verdict result."""
    stand = build_stand(tmp_path / "signoff")
    outcome = stand.play()
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert outcome.output is not None
    assert outcome.output.plan is not None
    assert outcome.output.readback is not None
    (request,) = {a.request_id: a for a in stand.approvals.presented if a.kind == "sign_off"}.values()
    preview = stand.store.payload(request.preview_ref)
    items = [(item["id"], item["label"], item["refs"]) for item in preview["items"]]
    assert items == [
        ("out_0", "Revit column update plan", [{"$ref": outcome.output.plan.ref}]),
        ("out_1", "Revit column read-back", [{"$ref": outcome.output.readback.ref}]),
        (
            "outcome",
            "Read-back PASS; 2 changes written; the Revit model is not saved",
            [{"$ref": outcome.output.readback.ref}],
        ),
        ("verdict_counts", "Verdicts by status: PASS 0, FAIL 0, NOT_APPLICABLE 0, NEEDS_ENGINEER 0, ERROR 0", []),
    ]
    assert len(preview["models"]) == 2  # the ETABS and the Revit model, as before


def test_readback_before_is_initial_pre_write_snapshot(tmp_path: Path) -> None:
    """The read-back `"before"` is the first (pre-write) Revit structure, not a refresh snapshot."""
    stand = build_stand(tmp_path / "readback-before")
    outcome = stand.play()
    assert outcome.status is RunStatus.COMPLETED, outcome

    def _structure_refs() -> list[str]:
        refs: list[str] = []
        for started in stand.events():
            if not isinstance(started.payload, ev.StepStarted) or started.payload.name != "revit_read_model_state":
                continue
            completed = [
                e.payload for e in stand.events() if isinstance(e.payload, ev.StepCompleted) and e.path == started.path
            ]
            assert completed
            result = completed[0].result
            assert result is not None
            refs.append(str(result.summary["structure"]))
        return refs

    structure_refs = _structure_refs()
    assert len(structure_refs) >= 2, structure_refs  # initial read plus at least one refresh

    readbacks = [s for s in stand.steps("calc") if s.name == "harness.revit_column_readback"]
    assert len(readbacks) == 1
    step = readbacks[0]
    if step.args is not None:
        args: object = step.args
    else:
        assert step.args_ref is not None
        args = stand.store.payload(step.args_ref)["value"]
    assert isinstance(args, dict)
    before = args["before"]
    before_text = str(before["$ref"]) if isinstance(before, dict) else str(before)
    assert before_text == structure_refs[0]
    assert before_text not in structure_refs[1:]


def test_lengths_by_reference(tmp_path: Path) -> None:
    """AC26: every length sent to Revit is a reference into this run's ETABS `model.sections/1` read."""
    stand = build_stand(tmp_path / "lengths")
    outcome = stand.play()
    assert outcome.status is RunStatus.COMPLETED, outcome
    reads = [
        e
        for e in stand.events()
        if isinstance(e.payload, ev.StepStarted) and e.payload.name == "etabs_read_model_state"
    ]
    assert reads
    completed = [
        e.payload for e in stand.events() if isinstance(e.payload, ev.StepCompleted) and e.path == reads[0].path
    ]
    assert completed
    result = completed[0].result
    assert result is not None
    sections_ref = str(result.summary["sections"])
    assert stand.store.get(sections_ref).kind == "model.sections/1"
    sets = [s for s in stand.steps("tool") if s.name == "revit_set_type_parameter_values"]
    assert len(sets) == 2
    for step in sets:
        assert step.args is not None
        value_ref = step.args["value_mm"]
        assert isinstance(value_ref, dict)
        assert "$ref" in value_ref
        text = str(value_ref["$ref"])
        result_id, _, pointer = text.partition("#")
        assert result_id == sections_ref
        assert pointer.startswith("/frame_sections/")
        assert pointer.endswith(("/shape/b_mm", "/shape/h_mm"))
        node: object = stand.store.payload(result_id)
        for token in pointer.split("/"):
            if token:
                if isinstance(node, list):
                    node = node[int(token)]
                elif isinstance(node, dict):
                    node = node[token]
        assert node in (500.0,)


def test_unmatched_never_written(tmp_path: Path) -> None:
    """AC27: ambiguous and unmatched columns reach the engineer; on continue only matched pairs are written."""
    stand = build_stand(tmp_path / "unmatched", unmatched=True)
    stand.decisions = ["continue_matched"]
    outcome = stand.play()
    assert outcome.status is RunStatus.COMPLETED, outcome
    output = outcome.output
    assert isinstance(output, ColumnRevitOutput)
    assert output.written == 1
    assert stand.host.element_type("col-3002")[1] == "C450x450"
    for unique_id in ("col-3001", "col-3004"):
        assert stand.host.element_type(unique_id)[1] == "C300x300"
    assert not any(call.tool == "revit_duplicate_family_type" for call in stand.host.ledger)
    assert any(r.kind == "engine.decision" for r in stand.inputs.presented)


def test_declined_and_readback_failure(tmp_path: Path) -> None:
    """AC28: a declined dialog is not applied or retried; a failed read-back goes to the engineer, no restore."""
    declined = build_stand(tmp_path / "declined", decline_changes=frozenset({"col-3001"}))
    declined.decisions = ["abandon"]
    outcome = declined.play()
    assert outcome.status is RunStatus.COMPLETED, outcome
    output = outcome.output
    assert isinstance(output, ColumnRevitOutput)
    assert output.written == 1
    assert declined.host.element_type("col-3001")[1] == "C300x300"
    attempts = [call for call in declined.host.ledger if call.tool == "revit_change_element_type"]
    assert len(attempts) == 2  # one declined call for col-3001 (not retried), one for col-3002
    assert declined.host.restores == 0
    assert declined.host.saved == []
    readback_ref = output.readback
    assert readback_ref is not None
    assert declined.store.payload(readback_ref.ref)["status"] == "FAIL"

    silent = build_stand(tmp_path / "silent", noop_changes=frozenset({"col-3002"}))
    silent.decisions = ["accept"]
    outcome2 = silent.play()
    assert outcome2.status is RunStatus.COMPLETED, outcome2
    output2 = outcome2.output
    assert isinstance(output2, ColumnRevitOutput)
    assert silent.host.element_type("col-3002")[1] == "C300x300"
    assert silent.host.restores == 0
    assert silent.host.saved == []
    readback_ref2 = output2.readback
    assert readback_ref2 is not None
    assert silent.store.payload(readback_ref2.ref)["status"] == "FAIL"
    assert ETABS_NAME.endswith(".EDB")
