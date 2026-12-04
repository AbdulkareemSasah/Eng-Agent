"""Spec 0010 AC15 and AC16 through the real cascade and scripted engineer."""

from pathlib import Path
from typing import Any, cast

from eng_harness.journal import _events as ev
from eng_harness.ports import InputAnswer, InputRequest

from .conftest import BY, Stand, build_stand, reaction_row, reactions_payload, shadow_model, subject, subjects_payload
from .test_block import (
    ATTEMPTS,
    DEPTH_STEP,
    FACTORED,
    LAYOUT,
    MOMENT,
    PLAN_STEP,
    RESIZE,
    SERVICE,
    SPACING_STEP,
    STATUS,
    assert_decisions,
    assert_resize,
    calls,
    capped_basis,
    choose,
    closure,
    closure_rows,
    completed,
    decisions,
    initial,
    play,
    ref,
    rows,
    screens,
    singleton,
    state,
)


def test_shadow_suggestion_not_applied(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis() | {ATTEMPTS: (2, None)})
    provider = shadow_model("combine_with_neighbor")
    stand.model = provider
    lx, ly, h, spacing = initial(stand.basis)
    out = play(stand, rounds=int(stand.number(ATTEMPTS)), responder=choose("increase_depth"))

    assert_decisions(stand, [("increase_depth", BY)], input_screens=["engine.decision"])
    (request,) = provider.requests
    assert request.point == "footing_fix_strategy"
    (made,) = decisions(stand)
    assert made.request_id == screens(stand)[0].request_id
    suggestions = [cast(dict[str, Any], suggestion) for suggestion in made.suggestions]
    assert [(s["tier"], s["choice"], s["outcome"], s["shadow"]) for s in suggestions] == [
        (2, "combine_with_neighbor", "shadow", True),
    ]
    assert len(calls(stand, RESIZE)) == 1
    assert_resize(
        stand,
        index=0,
        actions={"F1": "increase_depth"},
        expected={"F1": (lx, ly, h + stand.number(DEPTH_STEP), spacing)},
    )
    first, last = completed(stand, STATUS)
    state(stand, first, bearing="FAIL")
    state(stand, last, bearing="FAIL")
    closure(out, "F1", "ATTEMPTS_EXHAUSTED")


def test_no_provider(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis())
    out = play(stand, rounds=1, responder=choose("combine_with_neighbor"))
    assert_decisions(stand, [("combine_with_neighbor", BY)], input_screens=["engine.decision"])
    (made,) = decisions(stand)
    assert made.request_id == screens(stand)[0].request_id
    assert made.suggestions == []
    closure(out, "F1", "COMBINE_REQUESTED")
    assert calls(stand, RESIZE) == []


def _provide_dimensions(stand: Stand, shown: InputRequest, length: float, depth: float, spacing: float) -> InputAnswer:
    assert shown.kind == "block"
    return stand.give(
        shown,
        {
            field: {"value": value, "unit": "mm"}
            for field, value in zip(("L", "h", "s"), (length, depth, spacing), strict=True)
        },
    )


def _answer_refs(stand: Stand) -> list[dict[str, dict[str, str]]]:
    entered = {
        event.payload.request_id: event.payload.answer_ref
        for event in stand.events()
        if isinstance(event.payload, ev.InputProvided)
    }
    return [
        {
            f"engineer_{name}": {"$ref": f"{entered[screen.request_id]}#/fields/{field}/value"}
            for name, field in zip(("plan", "depth", "spacing"), ("L", "h", "s"), strict=True)
        }
        for screen in screens(stand)
        if screen.kind == "block"
    ]


def test_checked_footing_closing_at_later_layout_keeps_matched_schedule_rows(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis())
    stand.run_schedule = True
    _, _, depth, spacing = initial(stand.basis)
    # L1 gives zero clear bar span at L = 2c + db, even though R4 accepts the positive engineer size.
    narrow = 2 * stand.number("durability.cover_footing_mm") + stand.number("reinforcement.bar_diameter_mm")

    def respond(stand: Stand, shown: InputRequest) -> InputAnswer:
        if shown.kind == "engine.decision":
            return stand.choose(shown, "ask_engineer")
        return _provide_dimensions(stand, shown, narrow, depth, spacing)

    out = play(stand, rounds=2, responder=respond)
    assert_decisions(stand, [("ask_engineer", BY)], input_screens=["engine.decision", "block"])
    assert len(calls(stand, RESIZE)) == 1
    (answer,) = _answer_refs(stand)
    assert_resize(
        stand,
        index=0,
        actions={"F1": "engineer_set"},
        expected={"F1": (narrow, narrow, depth, spacing)},
        engineer_refs=answer,
    )
    (checked,) = calls(stand, STATUS)
    (status,) = completed(stand, STATUS)
    state(stand, status, bearing="FAIL")
    kept = closure(out, "F1", "WIDTH_TOO_SMALL")
    assert ref(kept["design_ref"]) == completed(stand, LAYOUT)[-1]
    assert closure_rows(stand, kept)["harness.footing_design/1"]["reason"] == "WIDTH_TOO_SMALL"
    assert ref(kept["status_ref"]) == status
    assert rows(stand, out["design"]) == rows(stand, checked["design"])
    assert rows(stand, out["status"]) == rows(stand, status)
    (scheduled,) = cast(list[dict[str, Any]], stand.store.payload(out["schedule"])["footings"])
    assert scheduled["design"] == rows(stand, checked["design"])["F1"]
    assert "WIDTH_TOO_SMALL" in scheduled["reasons"]


def _capped_footings(tmp_path: Path, *joints: str) -> Stand:
    return build_stand(
        tmp_path,
        subjects=subjects_payload(*(subject(f"F{i}", joint, f"C{i}") for i, joint in enumerate(joints, 1))),
        reactions=reactions_payload(
            *(
                row
                for joint in joints
                for row in (
                    reaction_row(joint, "S1", fz=SERVICE, my=MOMENT),
                    reaction_row(joint, "U1", fz=FACTORED),
                )
            )
        ),
        basis=capped_basis(),
    )


def test_two_engineer_answers_get_separate_resize_calls(tmp_path: Path) -> None:
    stand = _capped_footings(tmp_path, "J1", "J2")
    lx, _, h, s = initial(stand.basis)
    length = lx + 2 * stand.number(PLAN_STEP)
    spacing = s - stand.number(SPACING_STEP)
    depths = iter((h + stand.number(DEPTH_STEP), h + 2 * stand.number(DEPTH_STEP)))

    def respond(stand: Stand, shown: InputRequest) -> InputAnswer:
        if shown.kind == "engine.decision":
            return stand.choose(shown, "ask_engineer")
        return _provide_dimensions(stand, shown, length, next(depths), spacing)

    out = play(stand, rounds=2, responder=respond)
    assert_decisions(stand, [("ask_engineer", BY)] * 2, input_screens=["engine.decision", "block", "block"])
    assert len(calls(stand, RESIZE)) == 2
    answers = _answer_refs(stand)
    assert len(answers) == 2
    assert answers[0] != answers[1]
    for index, answer in enumerate(answers):
        key = f"F{index + 1}"
        depth = h + (index + 1) * stand.number(DEPTH_STEP)
        assert_resize(
            stand,
            index=index,
            actions={key: "engineer_set"},
            expected={key: (length, length, depth, spacing)},
            engineer_refs=answer,
        )
        state(stand, completed(stand, STATUS)[-1], key)
        closure(out, key, None)


def test_mixed_decisions_resize_only_the_two_action_groups(tmp_path: Path) -> None:
    stand = _capped_footings(tmp_path, "J1", "J2", "J3")
    before = initial(stand.basis)
    length = before[0] + 2 * stand.number(PLAN_STEP)
    depth = before[2] + stand.number(DEPTH_STEP)
    spacing = before[3] - stand.number(SPACING_STEP)
    options = ("ask_engineer", "enlarge_plan", "combine_with_neighbor")

    def respond(stand: Stand, shown: InputRequest) -> InputAnswer:
        if shown.kind != "engine.decision":
            return _provide_dimensions(stand, shown, length, depth, spacing)
        answer = stand.choose(shown, options[0])
        assert answer.choices is not None
        return answer.model_copy(update={"choices": dict(zip(answer.choices, options, strict=True))})

    out = play(stand, rounds=2, responder=respond)
    assert_decisions(stand, [(option, BY) for option in options], input_screens=["engine.decision", "block"])
    assert len(calls(stand, RESIZE)) == 2
    (answer,) = _answer_refs(stand)
    assert_resize(
        stand,
        index=0,
        actions={"F1": "engineer_set"},
        expected={"F1": (length, length, depth, spacing)},
        engineer_refs=answer,
    )
    assert_resize(stand, index=1, actions={"F2": "enlarge_plan"}, expected={"F2": before})
    closure(out, "F1", None)
    closure(out, "F2", "LIMIT_REACHED")
    closure(out, "F3", "COMBINE_REQUESTED")


def test_one_screen_per_round(tmp_path: Path) -> None:
    joints = ("J1", "J2", "J3")
    stand = build_stand(
        tmp_path,
        subjects=subjects_payload(*(subject(f"F{i}", joint, f"C{i}") for i, joint in enumerate(joints, 1))),
        reactions=reactions_payload(
            *(
                row
                for joint in joints
                for row in (
                    reaction_row(joint, "S1", fz=SERVICE, my=MOMENT),
                    reaction_row(joint, "U1", fz=FACTORED),
                )
            )
        ),
        basis=capped_basis(),
    )

    def respond(stand: Stand, shown: InputRequest) -> InputAnswer:
        assert shown.kind == "engine.decision"
        answer = stand.choose(shown, "combine_with_neighbor")
        assert answer.choices is not None
        assert len(answer.choices) == len(joints)
        return answer

    out = play(stand, rounds=1, responder=respond)
    assert_decisions(stand, [("combine_with_neighbor", BY)] * len(joints), input_screens=["engine.decision"])
    events = stand.events()
    (batch,) = [
        event for event in events if isinstance(event.payload, ev.StepStarted) and event.payload.kind == "decide_many"
    ]
    (shown,) = screens(stand)
    assert {made.request_id for made in decisions(stand)} == {shown.request_id}
    # The batch answer is stored in one step_completed result and journaled per choice as decision_made.
    (completion,) = [
        event.payload for event in events if event.path == batch.path and isinstance(event.payload, ev.StepCompleted)
    ]
    assert completion.result is not None
    assert completion.result.summary["decisions"] == [
        {"choice": "combine_with_neighbor", "decided_by": BY, "confidence": None} for _ in joints
    ]
    expected = {f"F{i}" for i in range(1, len(joints) + 1)}
    assert {record["id"] for record in out["closures"]} == expected
    (status_ref,) = completed(stand, STATUS)
    for footing in expected:
        state(stand, status_ref, footing, bearing="FAIL")
        closure(out, footing, "COMBINE_REQUESTED")
    assert calls(stand, RESIZE) == []
