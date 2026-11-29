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
    MOMENT,
    RESIZE,
    SERVICE,
    STATUS,
    assert_decisions,
    assert_resize,
    calls,
    capped_basis,
    choose,
    closure,
    completed,
    decisions,
    initial,
    play,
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
    assert len(stand.steps("decide_many")) == 1
    (shown,) = screens(stand)
    assert {made.request_id for made in decisions(stand)} == {shown.request_id}
    assert len([event for event in stand.events() if isinstance(event.payload, ev.InputProvided)]) == 1
    expected = {f"F{i}" for i in range(1, len(joints) + 1)}
    assert {record["id"] for record in out["closures"]} == expected
    (status_ref,) = completed(stand, STATUS)
    for footing in expected:
        state(stand, status_ref, footing, bearing="FAIL")
        closure(out, footing, "COMBINE_REQUESTED")
    assert calls(stand, RESIZE) == []
