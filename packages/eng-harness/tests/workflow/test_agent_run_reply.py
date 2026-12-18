"""The run's reply in the thread (lane 22, decided for v1): `agent.run_reply`.

A real `Engine` over the fake host runs the shipped `read_model_state` (completes, one read step) or a one-approval
workflow (pauses for the engineer). Pinned here: without a model the reply gives the parts in fixed sentences, in the
engineer's language, from the run's journal and stored results; with a model, its wording is shown only when every
number is found in the source it names, and it is kept per run state so a redraw does not call the model again; a
wording that states a number the records do not hold is refused and the fixed sentences are shown with the reason.
"""

from pathlib import Path
from typing import Any

import pytest
from helpers.cli_deps import FakeInput, FakeOutput

from eng_harness import agent, runs
from eng_harness.block import Registry, workflow
from eng_harness.ctx import Preview, PreviewItem
from workflow.test_agent_context import _final, _scripted
from workflow.test_agent_model_read import CONFIG, MODEL, _setup
from workflow.test_run_layer import Approvals


class _Silent:
    async def present(self, request: object) -> None:
        return None

    async def answer(self, request_id: str, *, wait: bool) -> None:
        return None


def _read_run(tmp_path: Path) -> tuple[Any, Any, Path, str]:
    """A completed `read_model_state` run on the fake host."""
    _rig, services, workspace, folder = _setup(tmp_path)
    request = runs.StartRequest(
        "read_model_state", runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL,
        input={"model": str(folder / MODEL), "adapter": "etabs-mcp"},
    )  # fmt: skip
    engineer = runs.EngineerPorts(approvals=_Silent(), inputs=_Silent())
    result = runs.start_run(services, CONFIG, workspace, request, engineer, report=False)
    assert result.outcome.status is runs.RunStatus.COMPLETED
    return services, workspace, folder, result.outcome.run_id


def _no_call() -> Any:
    raise AssertionError("the model was called again for an unchanged run")


def test_without_a_model_the_reply_is_fixed_sentences_from_the_runs_records(tmp_path: Path) -> None:
    services, workspace, folder, run_id = _read_run(tmp_path)
    turn = agent.run_reply(services, CONFIG, workspace, folder, run_id, model=lambda: "none", arabic=False)
    assert (turn.turn_id, turn.by_model, turn.note) == (f"run:{run_id}", False, "")
    assert turn.understood == "Read a model: the run completed."
    assert turn.result.startswith("1 of 1 steps completed.")
    assert turn.sources[0] == f"run {run_id} journal"
    assert turn.read[0] == f"run {run_id}: journal"
    assert (turn.needs, turn.next_step) == ((), "Review the results below.")
    arabic = agent.run_reply(services, CONFIG, workspace, folder, run_id, model=lambda: "none", arabic=True)
    assert arabic.understood == "قراءة النموذج: اكتمل التشغيل."
    assert arabic.result.startswith("اكتملت 1 من 1 خطوات.")
    assert arabic.sources[0] == f"التشغيل {run_id}، السجل"
    assert arabic.next_step == "راجع النتائج أدناه."


def test_a_model_wording_is_shown_when_its_numbers_are_in_the_records_and_kept_for_the_run_state(
    tmp_path: Path,
) -> None:
    services, workspace, folder, run_id = _read_run(tmp_path)
    source = f"run {run_id} journal"
    model = _scripted([_final("The model was read; 1 step completed.", [{"value": "1", "unit": "", "source": source}])])
    turn = agent.run_reply(services, CONFIG, workspace, folder, run_id, model=model, arabic=False)
    assert (turn.by_model, turn.result, turn.sources, turn.note) == (
        True, "The model was read; 1 step completed.", (source,), "",
    )  # fmt: skip
    assert agent.run_reply(services, CONFIG, workspace, folder, run_id, model=_no_call, arabic=False) == turn
    assert (folder / ".eng" / "run_replies" / f"{run_id}.jsonl").is_file()  # the raw wording is journalled


def test_a_model_wording_with_a_number_the_records_do_not_hold_is_refused(tmp_path: Path) -> None:
    services, workspace, folder, run_id = _read_run(tmp_path)
    source = f"run {run_id} journal"
    model = _scripted([_final("12 columns were read.", [{"value": "12", "unit": "", "source": source}])])
    turn = agent.run_reply(services, CONFIG, workspace, folder, run_id, model=model, arabic=False)
    assert turn.by_model is False
    assert turn.result.startswith("1 of 1 steps completed.")
    assert turn.note.startswith("The model's answer was not used")
    assert "12" in turn.note


def test_a_paused_run_names_what_waits_for_the_engineer(tmp_path: Path) -> None:
    @workflow(name="one_approval", version=1, description="One approval.")
    async def one_approval(ctx: Any, inp: FakeInput) -> FakeOutput:
        preview = Preview(items=(PreviewItem(id="i1", label="One change", refs=()),), diff_ref=None, models=())
        await ctx.approve("Apply the change", preview)
        return FakeOutput()

    rig, _, workspace, folder = _setup(tmp_path)
    services = rig.deps(workflow_registry=Registry([one_approval]))
    engineer = runs.EngineerPorts(approvals=_Silent(), inputs=_Silent())
    request = runs.StartRequest("one_approval", runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL, input={})
    outcome = runs.start_run(services, CONFIG, workspace, request, engineer, report=False).outcome
    assert outcome.status is runs.RunStatus.PAUSED
    turn = agent.run_reply(services, CONFIG, workspace, folder, outcome.run_id, model=lambda: "none", arabic=False)
    assert turn.needs == ("Approve: Apply the change",)
    assert turn.next_step == "Answer “Apply the change” below."
    arabic = agent.run_reply(services, CONFIG, workspace, folder, outcome.run_id, model=lambda: "none", arabic=True)
    assert arabic.needs == ("موافقة: Apply the change",)
    approving = runs.EngineerPorts(approvals=Approvals(approve=True), inputs=_Silent())
    resumed = runs.resume_run(services, CONFIG, workspace, outcome.run_id, approving, report=False).outcome
    assert resumed.status is runs.RunStatus.COMPLETED
    after = agent.run_reply(services, CONFIG, workspace, folder, outcome.run_id, model=lambda: "none", arabic=False)
    assert (after.needs, after.next_step) == ((), "Review the results below.")  # the answered card is not asked again


def test_an_unknown_run_is_refused(tmp_path: Path) -> None:
    _, services, workspace, folder = _setup(tmp_path)
    with pytest.raises(runs.RunRefusedError):
        agent.run_reply(services, CONFIG, workspace, folder, "run_01KDVDNA00HTPY1BA7D7KV5H7N", model=lambda: "none")


def test_each_count_is_worded_by_its_kind_in_the_engineers_language() -> None:
    from eng_harness.agent._count_words import COUNT_WORDS, count_line

    assert count_line("verdicts", 13, arabic=True) == "الأحكام: 13"
    assert count_line("verdicts", 13, arabic=False) == "verdicts: 13"
    assert count_line("outcome_refs", 3, arabic=True) is None  # references are never shown
    latin = [ar for _, ar in COUNT_WORDS.values() if any("a" <= c.lower() <= "z" for c in ar.replace("SAFE", ""))]
    assert latin == []  # no payload key leaks into the Arabic words


def test_a_turn_after_a_run_completed_records_it_and_still_replies(tmp_path: Path) -> None:
    """Lane 22 (lane 15's walk): a run that completed after the last turn is added to the memory as done, and the
    next turn still gets its reply (the memory's turns stay turns, not dicts)."""
    _rig, services, workspace, folder = _setup(tmp_path)
    first = agent.converse(services, CONFIG, workspace, folder, "c1", "Hello.", model=_scripted([_final("Hello.")]))
    assert first.result == "Hello."
    request = runs.StartRequest(
        "read_model_state", runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL,
        input={"model": str(folder / MODEL), "adapter": "etabs-mcp"},
    )  # fmt: skip
    engineer = runs.EngineerPorts(approvals=_Silent(), inputs=_Silent())
    run_id = runs.start_run(services, CONFIG, workspace, request, engineer, report=False).outcome.run_id
    model = _scripted([_final("Still here.")])
    again = agent.converse(services, CONFIG, workspace, folder, "c1", "And now?", model=model)
    assert again.result == "Still here."
    assert [d.run_id for d in agent.memory(folder).done] == [run_id]


def test_a_draft_result_and_an_unapproved_calc_are_said_in_his_words() -> None:
    """Lane 22: a calc counts only once the owner approves it (his governance, unchanged); the reply says so instead
    of a bare 'review the results' or a raw CALC_NOT_APPROVED."""
    from types import SimpleNamespace

    from eng_harness.agent._run_reply import _DRAFT, _UNAPPROVED, _next

    assert _next("COMPLETED", [], None, arabic=True, draft=True) == _DRAFT[1]
    assert _next("COMPLETED", [], None, arabic=False, draft=False) == "Review the results below."
    stopped = SimpleNamespace(
        reason="unhandled_error", detail="ContractError: CALC_NOT_APPROVED: harness.model_fingerprint"
    )
    assert _next("NEEDS_ENGINEER", [], stopped, arabic=False) == _UNAPPROVED[0]
    assert "calcs/approvals.yaml" in _UNAPPROVED[1]
