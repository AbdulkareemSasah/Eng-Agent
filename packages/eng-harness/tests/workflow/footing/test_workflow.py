"""The isolated footing workflow end to end (spec 0010 AC21, AC22, AC29, AC30, AC36, Q34, Q35).

Every scenario runs the shipped workflow against the scripted ETABS answers of the stand: one column per
footing with reactions for every case, the composed state and the analysis guard. All values are synthetic.
"""

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from eng_harness.block import WorkflowDef, discover
from eng_harness.engine import PermissionMode, RunOutcome, RunStatus
from eng_harness.journal import _events as ev
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest

from .conftest import Stand, etabs_stand, play_flow, run_flow
from .test_block import args as step_args
from .test_block import capped_basis


def flow() -> WorkflowDef[Any, Any]:
    """The shipped footing workflow; missing until the T9 implementation lands."""
    found = next((block for block in discover().blocks if block.name == "isolated_footing_design"), None)
    assert isinstance(found, WorkflowDef), "isolated_footing_design is not registered as a workflow"
    return found


CASES_ANSWER: dict[str, Any] = {
    "service_cases": ["S1"],
    "factored_cases": ["U1"],
    "L": {"value": 900.0, "unit": "mm"},
    "h": {"value": 500.0, "unit": "mm"},
    "s": {"value": 100.0, "unit": "mm"},
}


def accept_all(stand: Stand, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
    """Answer cases, accept the review and approve the sign-off."""
    if isinstance(shown, ApprovalRequest):
        return stand.approve(shown)
    assert isinstance(shown, InputRequest)
    if shown.kind == "engine.decision":
        return stand.choose(shown, "accept")
    properties = cast(dict[str, Any], shown.fields_schema["properties"])
    assert "service_cases" in properties, f"unexpected screen: {shown.kind} {shown.title}"
    return stand.give(shown, CASES_ANSWER)


def output_of(outcome: RunOutcome) -> Any:
    """The workflow output, of the T9 model."""
    from eng_harness.workflows.isolated_footing import FootingOutput

    assert isinstance(outcome.output, FootingOutput)
    return outcome.output


def test_etabs_read_only(tmp_path: Path) -> None:
    """AC21: every model tool call is a read (session setup excluded, Q31); the original hash is unchanged."""
    stand, model = etabs_stand(tmp_path)
    before = model.read_bytes()
    play_flow(stand, flow(), model, responder=accept_all)
    steps = stand.steps("tool")
    assert {step.name for step in steps} == {
        "etabs_get_analysis_status",
        "etabs_read_model_state",
        "etabs_get_joint_reactions",
    }
    assert [step.effect for step in steps] == ["read"] * len(steps)
    assert model.read_bytes() == before


def test_not_analysed_stops(tmp_path: Path) -> None:
    """AC22: a model without analysis results stops NEEDS_ENGINEER before any sizing."""
    stand, model = etabs_stand(tmp_path, analysed=False)
    outcome = asyncio.run(run_flow(stand, flow(), model))
    assert outcome.status is RunStatus.NEEDS_ENGINEER
    assert outcome.escalation is not None
    assert outcome.escalation.reason == "block_escalation"
    assert "not_analysed" in outcome.escalation.detail
    assert [step.name for step in stand.steps("tool")] == ["etabs_get_analysis_status"]
    assert stand.steps("calc") == []
    assert stand.inputs.presented == []
    assert stand.approvals.presented == []


def test_unknown_cases_asked_again(tmp_path: Path) -> None:
    """AC22: case names outside the reactions are asked again, bounded by attempts.cases."""
    stand, model = etabs_stand(tmp_path)
    seen: list[str] = []

    def respond(stand: Stand, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
        if isinstance(shown, ApprovalRequest) or shown.kind == "engine.decision":
            return accept_all(stand, shown)
        assert isinstance(shown, InputRequest)
        names = ["Nope"] if not seen else ["S1"]
        seen.append(names[0])
        given: dict[str, Any] = {**CASES_ANSWER, "service_cases": names, "factored_cases": ["U1"]}
        return stand.give(shown, given)

    outcome = play_flow(stand, flow(), model, responder=respond)
    asked = {
        request.request_id
        for request in stand.inputs.presented
        if "service_cases" in cast(dict[str, Any], request.fields_schema["properties"])
    }
    assert asked
    assert len(asked) == len(seen) == 2
    assert output_of(outcome).schedule is not None


@pytest.mark.parametrize(("category", "special"), [("d", "no"), ("e", "no"), ("f", "no"), ("a", "yes")])
def test_seismic_refusal(tmp_path: Path, category: str, special: str) -> None:
    """AC22: seismic scope D to F or a special system stops the run before any sizing."""
    stand, model = etabs_stand(
        tmp_path, basis={"seismic.design_category": (category, None), "seismic.special_system": (special, None)}
    )
    outcome = asyncio.run(run_flow(stand, flow(), model))
    assert outcome.status is RunStatus.NEEDS_ENGINEER
    assert outcome.escalation is not None
    assert outcome.escalation.reason == "block_escalation"
    assert "seismic_out_of_scope" in outcome.escalation.detail
    assert [step.name for step in stand.steps("tool")] == ["etabs_get_analysis_status"]
    assert stand.steps("calc") == []
    assert stand.inputs.presented == []


@pytest.mark.parametrize(
    "mode", [PermissionMode.WORK_ON_COPY, PermissionMode.APPROVE_EACH_WRITE, PermissionMode.AUTONOMOUS_LOGGED]
)
def test_approvals_per_mode(tmp_path: Path, mode: PermissionMode) -> None:
    """AC30: the review is always on the page and the sign-off is always asked, in every permission mode."""
    stand, model = etabs_stand(tmp_path / mode.value)
    outcome = play_flow(stand, flow(), model, mode=mode, responder=accept_all)
    out = output_of(outcome)
    assert (out.accepted, out.signed) == (True, True)
    kinds = list(dict.fromkeys(request.kind for request in stand.approvals.presented))
    assert kinds == ["sign_off"]


def mixed_respond(stand: Stand, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
    """Combine the second footing, enlarge the first; accept the review and approve the sign-off."""
    if isinstance(shown, ApprovalRequest):
        return stand.approve(shown)
    assert isinstance(shown, InputRequest)
    if shown.kind == "engine.decision":
        props = cast(dict[str, Any], shown.fields_schema["properties"])
        enums = [prop.get("enum", []) for prop in props.values() if isinstance(prop, dict)]
        if any("accept" in enum for enum in enums):
            return stand.choose(shown, "accept")
        answer = stand.choose(shown, "enlarge_plan")
        keys = list(answer.choices or {})
        assert keys, shown
        return answer.model_copy(
            update={"choices": {key: ("combine_with_neighbor" if key == keys[-1] else "enlarge_plan") for key in keys}}
        )
    properties = cast(dict[str, Any], shown.fields_schema["properties"])
    assert "service_cases" in properties, f"unexpected screen: {shown.kind} {shown.title}"
    return stand.give(shown, CASES_ANSWER)


def schedule_rows(stand: Stand, schedule_ref: str) -> dict[str, dict[str, Any]]:
    """The schedule footings by id."""
    payload = cast(dict[str, Any], stand.store.payload(schedule_ref))
    rows = cast(list[dict[str, Any]], payload["footings"])
    return {row["design"]["id"]: row for row in rows}


def test_schedule_includes_earlier_closures(tmp_path: Path) -> None:
    """AC29: a footing closed with both rows reaches the schedule with its reason."""
    stand, model = etabs_stand(
        tmp_path,
        columns=(("C1", "J1", 400.0, 400.0, 0.0, 0.0), ("C2", "J2", 400.0, 400.0, 5000.0, 0.0)),
        basis=capped_basis(),
    )
    outcome = play_flow(stand, flow(), model, responder=mixed_respond)
    out = output_of(outcome)
    assert out.schedule is not None
    rows = schedule_rows(stand, out.schedule.ref)
    assert set(rows) == {"J1", "J2"}
    assert "COMBINE_REQUESTED" in rows["J2"]["reasons"]


def test_schedule_omits_early_closures(tmp_path: Path) -> None:
    """AC29: a footing closed at plan size has no status row and stays out of the schedule."""
    stand, model = etabs_stand(
        tmp_path,
        columns=(("C1", "J1", 400.0, 400.0, 0.0, 0.0), ("C2", "J2", 400.0, 400.0, 5000.0, 0.0)),
        service_joints=("J1",),
    )
    outcome = play_flow(stand, flow(), model, responder=accept_all)
    out = output_of(outcome)
    assert out.schedule is not None
    assert set(schedule_rows(stand, out.schedule.ref)) == {"J1"}


def test_schedule_skipped_when_all_close_early(tmp_path: Path) -> None:
    """AC29: with no footing holding both rows, step 13 skips the schedule calc."""
    stand, model = etabs_stand(tmp_path, basis={"foundation.allowable_bearing_kind": ("net", None)})
    outcome = play_flow(stand, flow(), model, responder=accept_all)
    out = output_of(outcome)
    assert out.schedule is None
    assert [step.name for step in stand.steps("calc") if step.name == "harness.footing_schedule"] == []
    assert out.accepted
    assert out.signed


def test_early_dimensions_with_cases(tmp_path: Path) -> None:
    """Q34: step 6 asks cases with L, h, s on one screen; the block takes references to the accepted answer."""
    stand, model = etabs_stand(tmp_path)

    seen: list[InputRequest] = []

    def respond(stand: Stand, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
        if isinstance(shown, ApprovalRequest) or shown.kind == "engine.decision":
            return accept_all(stand, shown)
        assert isinstance(shown, InputRequest)
        seen.append(shown)
        return stand.give(shown, CASES_ANSWER)

    play_flow(stand, flow(), model, responder=respond)
    (screen,) = [
        request for request in seen if "service_cases" in cast(dict[str, Any], request.fields_schema["properties"])
    ]
    assert set(cast(dict[str, Any], screen.fields_schema["properties"])) >= {
        "service_cases",
        "factored_cases",
        "L",
        "h",
        "s",
    }
    (provided,) = [
        event.payload
        for event in stand.events()
        if isinstance(event.payload, ev.InputProvided) and event.payload.request_id == screen.request_id
    ]
    (started,) = [step for step in stand.steps("block") if step.name == "design_isolated_footing"]
    args = step_args(stand, started)
    assert args["engineer_plan"] == {"$ref": f"{provided.answer_ref}#/fields/L/value"}
    assert args["engineer_depth"] == {"$ref": f"{provided.answer_ref}#/fields/h/value"}
    assert args["engineer_spacing"] == {"$ref": f"{provided.answer_ref}#/fields/s/value"}


def test_review_accept_signs(tmp_path: Path) -> None:
    """Q35: an accepted review signs off with the outputs and one item per exception."""
    stand, model = etabs_stand(tmp_path)
    outcome = play_flow(stand, flow(), model, responder=accept_all)
    out = output_of(outcome)
    assert (out.accepted, out.signed) == (True, True)
    (review_step,) = [step for step in stand.steps("decide") if step.name == "footing_review"]
    requests = cast(list[Any], step_args(stand, review_step)["requests"])
    review_state = cast(dict[str, Any], requests[0]["state"])
    assert review_state["counts"] == ["PASSED 1"]
    seen = list(dict.fromkeys(request.request_id for request in stand.approvals.presented))
    assert len(seen) == 1
    approval = next(request for request in stand.approvals.presented if request.request_id == seen[0])
    assert approval.kind == "sign_off"
    preview = cast(dict[str, Any], stand.store.payload(approval.preview_ref))
    entries = cast(list[dict[str, Any]], preview["items"])
    items = {item["id"]: item for item in entries}
    assert "out_0" in items
    exc = {key: item for key, item in items.items() if key.startswith("exc_")}
    assert list(exc) == ["exc_1"]
    assert "bearing_pressure_service" in exc["exc_1"]["label"]
    assert exc["exc_1"]["label"].endswith("FAIL")
    # Lane 22, decision 9 (spec 0006 4.4.6): the outcome, the counts of stored verdicts and a ref per exception.
    ids = [item["id"] for item in entries]
    assert ids.index("outcome") == ids.index("verdict_counts") - 1 < ids.index("exc_1")
    assert items["outcome"]["label"] == "Review accepted; footings by status: PASSED 1"
    set_refs = [ref.ref for ref in out.verdict_sets]
    assert items["verdict_counts"]["refs"] == [{"$ref": ref} for ref in set_refs]
    stored = [(ref, cast(list[dict[str, Any]], stand.store.payload(ref)["verdicts"])) for ref in set_refs]
    statuses = [verdict["status"] for _, verdicts in stored for verdict in verdicts]
    counted = ", ".join(
        f"{status} {statuses.count(status)}" for status in ("PASS", "FAIL", "NOT_APPLICABLE", "NEEDS_ENGINEER", "ERROR")
    )
    assert items["verdict_counts"]["label"] == f"Verdicts by status: {counted}"
    ref, index, verdict = next(
        (ref, i, v)
        for ref, verdicts in stored
        for i, v in enumerate(verdicts)
        if v["status"] not in ("PASS", "NOT_APPLICABLE")
    )
    trace = verdict.get("trace_ref")
    expected = f"{ref}#/verdicts/{index}" if trace is None else (f"{ref}{trace}" if trace.startswith("#") else trace)
    assert exc["exc_1"]["refs"] == [{"$ref": expected}]


def test_review_reject_skips_sign_off(tmp_path: Path) -> None:
    """Q35: a rejected review ends the run unsigned with no sign-off approval."""
    stand, model = etabs_stand(tmp_path)

    def respond(stand: Stand, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
        if isinstance(shown, ApprovalRequest):
            raise AssertionError(f"no approval is asked after a rejected review: {shown.kind}")
        assert isinstance(shown, InputRequest)
        if shown.kind == "engine.decision":
            return stand.choose(shown, "reject")
        return accept_all(stand, shown)

    outcome = play_flow(stand, flow(), model, responder=respond)
    out = output_of(outcome)
    assert (out.accepted, out.signed) == (False, False)
    assert stand.approvals.presented == []


def test_closures_in_output(tmp_path: Path) -> None:
    """Q35: FootingOutput.closures is the block's closures unchanged."""
    stand, model = etabs_stand(tmp_path)
    outcome = play_flow(stand, flow(), model, responder=accept_all)
    out = output_of(outcome)
    (block_done,) = [
        event.payload
        for event in stand.events()
        if isinstance(event.payload, ev.StepCompleted) and event.payload.output_ref is not None
    ]
    stored = cast(dict[str, Any], stand.store.payload(block_done.output_ref or ""))
    assert [closure.model_dump(mode="json") for closure in out.closures] == stored["value"]["closures"]
