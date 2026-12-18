"""Footing acceptance audits F2 and F4 (spec 0010 AC31) over the T8 and T9 scenarios.

F2 reuses the value-source audit of plan 0007 T10: every write tool step argument at an
engineering parameter must be a reference to a basis record. The footing block and workflow
drive ETABS reads only, pass references through the calcs, and take the rest from engineer
answers, so the audit finds nothing; the test also asserts no write tool step exists at all
(the ETABS side of F3; the SAFE stage of T11 is not merged yet). F4 counts the engineer
screens per round from the journal: at most one decision screen per round besides the
review, each dimension ask answering an `ask_engineer` choice, the case screen bounded by
`attempts.cases`, the review decided once per workflow run and at most one sign-off.
"""

from contextlib import closing
from pathlib import Path
from typing import Any, cast

from eng_harness.adapters.csi._tools import engineering_params
from eng_harness.engine import RunStatus
from eng_harness.journal import Event, JournalReader
from eng_harness.journal import _events as ev
from eng_harness.ports import InputAnswer, InputRequest
from eng_harness.report import footing_notes
from eng_harness.report._edit_cycle import audit_value_sources
from eng_harness.report._model import fold_report
from eng_harness.report._sections import render_sections

from .conftest import Stand, etabs_stand, play_flow
from .test_block import capped_basis, initial, singleton
from .test_workflow import accept_all, flow, mixed_respond, schedule_rows

_TITLES = ("Footing schedule", "Footing closures", "Calculation notes")


def ask_engineer_dimensions(stand: Stand, shown: InputRequest) -> InputAnswer:
    """Choose `ask_engineer`, then give a plan size, depth and spacing (T8 engineer path)."""
    if shown.kind == "engine.decision":
        return stand.choose(shown, "ask_engineer")
    assert shown.kind == "block"
    length = initial(stand.basis)[0] + 2 * stand.number("foundation.plan_increment_mm")
    depth = initial(stand.basis)[2] + stand.number("foundation.depth_increment_mm")
    spacing = initial(stand.basis)[3] - stand.number("reinforcement.spacing_increment_mm")
    return stand.give(
        shown,
        {
            "L": {"value": length, "unit": "mm"},
            "h": {"value": depth, "unit": "mm"},
            "s": {"value": spacing, "unit": "mm"},
        },
    )


def refuse_screen(stand: Stand, shown: InputRequest) -> InputAnswer:
    """The rule decides alone: no engineer screen may appear."""
    raise AssertionError(f"unexpected screen: {shown.kind} {shown.title}")


def journals(tmp_path: Path) -> list[tuple[str, Stand, list[Event]]]:
    """Play two block and two workflow scenarios; return each journal with its stand."""
    enlarge = singleton(tmp_path / "block-enlarge")
    enlarge.play(refuse_screen)
    asked = singleton(tmp_path / "block-ask", basis=capped_basis())
    asked.play(ask_engineer_dimensions)
    accepted, accepted_model = etabs_stand(tmp_path / "flow-accept")
    play_flow(accepted, flow(), accepted_model, responder=accept_all)
    mixed, mixed_model = etabs_stand(
        tmp_path / "flow-mixed",
        columns=(("C1", "J1", 400.0, 400.0, 0.0, 0.0), ("C2", "J2", 400.0, 400.0, 5000.0, 0.0)),
        basis=capped_basis(),
    )
    play_flow(mixed, flow(), mixed_model, responder=mixed_respond)
    found = []
    for name, stand in (
        ("block-enlarge", enlarge),
        ("block-ask", asked),
        ("flow-accept", accepted),
        ("flow-mixed", mixed),
    ):
        with closing(JournalReader(stand.workspace.root / "runs" / stand.run_id)) as reader:
            found.append((name, stand, list(reader.events())))
    return found


def screens(events: list[Event]) -> tuple[list[ev.InputRequested], list[ev.DecisionMade], int]:
    """The input requests, the decisions and the approval count of one journal, by payload type."""
    asked: list[ev.InputRequested] = []
    decided: list[ev.DecisionMade] = []
    approvals = 0
    for event in events:
        payload = event.payload
        if isinstance(payload, ev.InputRequested):
            asked.append(payload)
        elif isinstance(payload, ev.DecisionMade):
            decided.append(payload)
        elif isinstance(payload, ev.ApprovalRequested):
            approvals += 1
    return asked, decided, approvals


def test_value_sources_and_prompts(tmp_path: Path) -> None:
    """AC31 (F2, F4): no unsourced engineering value; at most one engineer screen per round."""
    params = engineering_params()
    for name, stand, events in journals(tmp_path):
        assert [step.name for step in stand.steps("tool") if step.effect == "write"] == [], name
        with closing(JournalReader(stand.workspace.root / "runs" / stand.run_id)) as reader:
            assert audit_value_sources(reader, stand.store, params) == [], name
        asked, decided, approvals = screens(events)
        assert {request.kind for request in asked} <= {"block", "engine.decision"}, name
        strategy = {item.request_id for item in decided if item.point == "footing_fix_strategy"}
        per_round: dict[int | None, int] = {}
        for event in events:
            payload = event.payload
            if isinstance(payload, ev.InputRequested) and payload.request_id in strategy:
                per_round[event.attempt] = per_round.get(event.attempt, 0) + 1
        assert all(count <= 1 for count in per_round.values()), (name, per_round)
        assert sum(item.point == "footing_review" for item in decided) == (1 if name.startswith("flow-") else 0), name
        assert approvals <= 1, name
        engineer_asks = sum(str(item.choice) == "ask_engineer" for item in decided)
        assert (
            sum(request.kind == "block" and "Dimensions for footing" in request.title for request in asked)
            == engineer_asks
        ), name
        assert sum(request.kind == "block" and "Footing cases" in request.title for request in asked) <= (
            int(stand.number("attempts.cases")) if name.startswith("flow-") else 0
        ), name
    _report_lists_schedule_and_notes(tmp_path)


def _report_lists_schedule_and_notes(tmp_path: Path) -> None:
    """AC29 over the mixed journal: the report lists the schedule, the closures and the notes."""
    mixed, mixed_model = etabs_stand(
        tmp_path / "flow-report",
        columns=(("C1", "J1", 400.0, 400.0, 0.0, 0.0), ("C2", "J2", 400.0, 400.0, 5000.0, 0.0)),
        basis=capped_basis(),
    )
    outcome = play_flow(mixed, flow(), mixed_model, responder=mixed_respond)
    assert outcome.status is RunStatus.COMPLETED
    out = cast(Any, outcome.output)
    assert out.schedule is not None
    assert set(schedule_rows(mixed, out.schedule.ref)) == {"J1", "J2"}
    with closing(JournalReader(mixed.workspace.root / "runs" / mixed.run_id)) as reader:
        model = fold_report(reader, mixed.store)
        results = render_sections(model, reader, mixed.store)
        for title in _TITLES:
            assert title in results, title
        assert "COMBINE_REQUESTED" in results
        verdicts = [entry.result_id for entry in model.results if entry.kind == "verdicts.set/1"]
        assert verdicts, "the mixed journal holds no verdict set"
        assert set(footing_notes(mixed.store, verdicts)) == {f"{result_id}.html" for result_id in verdicts}
