"""The conversation as a working partner over several turns (lane 22, night list item 3, decided for v1).

The language model is the scripted fake transport of `test_agent_context`. Pinned here: a fact the engineer stated in
an earlier turn is given to the model from the project memory and is accepted later as the source 'engineer, turn N',
also after the conversation was compacted, while a value credited to a turn that stated no such fact is refused; the
shipped workflows are listed to the model, so a request no workflow covers is answered plainly with the nearest one,
and a workflow name that is not shipped is never proposed; a file added between two turns is in the next turn's index
and is read by need, the reply naming what it read.
"""

import json
from pathlib import Path
from typing import Any

from eng_harness import agent
from workflow.test_agent_context import LOADS, _converse, _final, _project, _scripted

STATED = "The soil bearing capacity is 150 kPa."


def _said(workspace: Any, folder: Path, text: str, *, facts: list[str] | None = None) -> None:
    _converse(workspace, folder, text, _scripted([_final("Noted.", [], facts=facts or [])]))


def _index(request: dict[str, Any]) -> str:
    """The user message of a model request (memory, index, workflows, the engineer's words)."""
    return next(str(m["content"]) for m in request["messages"] if m["role"] == "user")


def test_a_fact_from_an_earlier_turn_is_used_later_from_the_project_memory(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    _said(workspace, folder, f"{STATED} Concrete is C30.", facts=[STATED])
    _said(workspace, folder, "Thanks, the drawings come tomorrow.")
    seen: list[dict[str, Any]] = []
    answer = "The footings use 150 kPa."
    model = _scripted([_final(answer, [{"value": "150", "unit": "kPa", "source": "engineer, turn 1"}])], seen)
    turn = _converse(workspace, folder, "What bearing capacity do the footings use?", model)
    assert (turn.result, turn.sources, turn.note) == (answer, ("engineer, turn 1",), "")
    assert STATED in json.dumps(seen[0], ensure_ascii=False)  # given from the memory, not asked again
    wrong = _scripted([_final(answer, [{"value": "150", "unit": "kPa", "source": "engineer, turn 2"}])])
    refused = _converse(workspace, folder, "And the footings?", wrong)
    assert (refused.result, refused.note.startswith("The model's answer was not used")) == ("", True)


def test_a_stated_fact_stays_a_source_after_the_conversation_is_compacted(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    _said(workspace, folder, STATED, facts=[STATED])
    for n in range(2, 16):
        _said(workspace, folder, f"Question {n}.")
    memory = agent.memory(folder)
    assert (len(memory.turns), [(q.text, q.turn) for q in memory.facts]) == (12, [(STATED, 1)])
    answer = "Use 150 kPa."
    model = _scripted([_final(answer, [{"value": "150", "unit": "kPa", "source": "engineer, turn 1"}])])
    turn = _converse(workspace, folder, "Which bearing capacity again?", model)
    assert (turn.result, turn.note) == (answer, "")


def test_a_request_no_workflow_covers_is_answered_plainly_and_nothing_unshipped_is_proposed(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    seen: list[dict[str, Any]] = []
    plain = "This system has no wind tunnel workflow; the nearest is the model edit cycle (model_edit_cycle)."
    model = _scripted([_final(plain, [], propose=True, workflow="wind_tunnel_study")], seen)
    turn = _converse(workspace, folder, "Run a wind tunnel study for the tower.", model)
    prompt = json.dumps(seen[0])
    assert all(name in prompt for name in ("model_edit_cycle", "column_design", "isolated_footing_design"))
    assert turn.result == plain
    assert turn.proposal is None  # an unshipped workflow is never proposed: the plain answer stands alone
    model = _scripted([_final("Proposed.", [], propose=True, workflow="column_design")])
    assert _converse(workspace, folder, "Design the columns.", model).proposal.workflow == "column_design"  # type: ignore[union-attr]


def test_a_file_added_between_turns_is_in_the_next_index_and_read_by_need(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    first: list[dict[str, Any]] = []
    _converse(workspace, folder, "Hello.", _scripted([_final("Hello.")], first))
    assert "nothing read yet), 0 files" in _index(first[0])
    (folder / "loads.csv").write_text(LOADS, encoding="utf-8")
    second: list[dict[str, Any]] = []
    source = "file loads.csv part rows 1-2"
    model = _scripted(
        [
            ("read_part", {"path": "loads.csv", "part": "rows 1-2"}),
            _final("The dead load is 250 kN.", [{"value": "250", "unit": "kN", "source": source}]),
        ],
        second,
    )
    turn = _converse(workspace, folder, "I added the loads; what is the dead load?", model)
    assert "nothing read yet), 1 files:\nloads.csv | " in _index(second[0])  # the new file is in this turn's index
    assert (turn.read, turn.sources, turn.note) == (("loads.csv: part rows 1-2",), (source,), "")


def test_each_model_call_is_recorded_with_the_providers_own_figures(tmp_path: Path) -> None:
    """Lane 22: a turn's figures go to the project's usage ledger and the turn's journal; nothing is estimated."""
    workspace, folder = _project(tmp_path)
    _converse(workspace, folder, "Hello.", _scripted([_final("Hello.")]))
    (entry,) = agent.usage(folder)
    assert (entry.kind, entry.ref, entry.provider, entry.model) == ("turn", "c1:1", "synthetic", "fixture-model")
    assert (entry.input_tokens, entry.output_tokens, entry.cache_read_tokens) == (10, 5, 0)
    (record,) = agent.turns(folder, "c1")
    assert record.context["usage"]["output_tokens"] == 5
    _converse(workspace, folder, "No model.", lambda: "No language model is set up.")
    assert len(agent.usage(folder)) == 1  # a turn without a model call records nothing


def test_a_corrected_fact_supersedes_the_old_one_which_is_kept_and_no_longer_used(tmp_path: Path) -> None:
    import pytest

    workspace, folder = _project(tmp_path)
    _said(workspace, folder, STATED, facts=[STATED])
    corrected = "The soil bearing capacity is 200 kPa."
    agent.correct_fact(folder, STATED, corrected, at="2026-12-18T03:00:00+00:00")
    facts = agent.memory(folder).facts
    assert [(q.text, q.state, q.source) for q in facts] == [
        (STATED, "superseded", "engineer, turn 1"),
        (corrected, "current", "engineer, correction 1"),
    ]
    new = _scripted([_final("Use 200 kPa.", [{"value": "200", "unit": "kPa", "source": "engineer, correction 1"}])])
    assert _converse(workspace, folder, "Which bearing capacity?", new).note == ""
    old = _scripted([_final("Use 150 kPa.", [{"value": "150", "unit": "kPa", "source": "engineer, turn 1"}])])
    assert _converse(workspace, folder, "And before?", old).note.startswith("The model's answer was not used")
    with pytest.raises(agent.MemoryRefusedError):
        agent.correct_fact(folder, STATED, "again", at="2026-12-18T03:01:00+00:00")  # already superseded


def test_a_forgotten_fact_is_kept_marked_and_never_used_as_a_source(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    _said(workspace, folder, STATED, facts=[STATED])
    agent.forget_fact(folder, STATED)
    assert [(q.text, q.state) for q in agent.memory(folder).facts] == [(STATED, "forgotten")]
    seen: list[dict[str, Any]] = []
    model = _scripted([_final("Use 150 kPa.", [{"value": "150", "unit": "kPa", "source": "engineer, turn 1"}])], seen)
    turn = _converse(workspace, folder, "Which bearing capacity?", model)
    assert turn.note.startswith("The model's answer was not used")
    assert '"facts (exact quotes, current only)": []' in _index(seen[0])  # the model is not given it
