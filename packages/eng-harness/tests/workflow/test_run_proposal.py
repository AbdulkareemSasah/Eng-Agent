"""The conversation's run setup (lane 22, decided for v1): `runs.propose_run_setup` and `runs.last_run_settings`.

The language-model role answers through a fake transport (no network): it may only pick a shipped workflow and one
of the project folder's model files; every suggested answer comes from the harness; a malformed answer, or no model,
is said in words and every question is asked.
"""

import os
import time
from pathlib import Path
from typing import Any

import httpx2
from fakes.credential_stores import FakeCredentialStore
from fakes.recorded_providers import completion
from pydantic import SecretStr

from eng_harness import runs, testing
from eng_harness.cli._config import HarnessConfig
from eng_harness.providers._config import LLMProviderConfig
from eng_harness.providers._llm import build_llm_provider
from workflow.test_testing_kit import ALL_STEPS, _ports, _request, _services
from workflow.test_testing_kit import _workspace as _kit_workspace

CONFIG = LLMProviderConfig(
    name="synthetic", model="fixture-model", model_version="fixture", base_url="https://model.invalid/v1",
    key_ref="fixture", request_timeout_ms=1000, max_output_tokens=200,
)  # fmt: skip
ASKED = "أي قيم لأساس التصميم؟"


def _model(arguments: object) -> Any:
    store = FakeCredentialStore()
    store.set("fixture", SecretStr("synthetic-key"))

    def build() -> Any:
        transport = httpx2.MockTransport(lambda request: completion(request, arguments))
        return build_llm_provider(CONFIG, store, transport=transport)

    return build


def _project(tmp_path: Path) -> tuple[Any, Path, Path]:
    """A workspace whose folder holds two model files (the villa newer) and one inside a run folder (left out)."""
    root = tmp_path / "ws"
    (root / "Villa Ghamdi").mkdir(parents=True)
    (root / "runs" / "run_x").mkdir(parents=True)
    older = root / "old.EDB"
    older.write_bytes(b"x")
    os.utime(older, (time.time() - 3600, time.time() - 3600))
    villa = root / "Villa Ghamdi" / "villa.EDB"
    villa.write_bytes(b"x")
    (root / "runs" / "run_x" / "copy.EDB").write_bytes(b"x")
    return runs.open_workspace({"ENG_WORKSPACE": str(root)}), older, villa


def _by_key(proposal: runs.RunSetupProposal) -> dict[str, runs.ProposedQuestion]:
    return {q.key: q for q in proposal.questions}


def test_the_model_picks_the_workflow_and_the_file_and_asks_only_what_it_cannot_answer(tmp_path: Path) -> None:
    workspace, older, villa = _project(tmp_path)
    said = {
        "understood": "تصميم أعمدة نموذج فيلا الغامدي", "workflow": "column_design", "model_file": str(villa),
        "questions": [{"key": "basis", "prompt": ASKED}],
    }  # fmt: skip
    proposal = runs.propose_run_setup(
        runs.production_services(), HarnessConfig(), workspace, "صمم اعمدة مودل فيلا الغامدي", {}, model=_model(said)
    )
    assert (proposal.by_model, proposal.workflow, proposal.understood) == (True, "column_design", said["understood"])
    asked = _by_key(proposal)
    assert list(asked) == ["workflow", "model_file", "basis", "mode"]
    assert (asked["workflow"].answer, asked["model_file"].answer, asked["basis"].answer) == (
        "column_design", str(villa), "",
    )  # fmt: skip
    assert asked["basis"].prompt == ASKED  # the model's own words, in the engineer's language
    assert asked["mode"].answer == "trial"  # not asked: a trial on a copy
    files = [(s.value, s.source) for s in asked["model_file"].suggestions]
    assert files == [(str(villa), "model"), (str(older), "project folder")]  # newest first; run folders left out
    assert [s.source for s in asked["basis"].suggestions] == ["template"]  # no last run to offer
    assert asked["workflow"].suggestions[0].label == "تصميم الأعمدة"  # the workflow's Arabic title


def test_a_workflow_or_file_the_model_was_not_shown_is_dropped(tmp_path: Path) -> None:
    workspace, _, _ = _project(tmp_path)
    said = {"understood": "x", "workflow": "made_up_flow", "model_file": "C:/elsewhere/x.EDB", "questions": []}
    proposal = runs.propose_run_setup(
        runs.production_services(), HarnessConfig(), workspace, "design", {}, model=_model(said)
    )
    asked = _by_key(proposal)
    assert (proposal.workflow, asked["workflow"].answer, asked["model_file"].answer) == ("", "", "")


def test_a_malformed_answer_is_said_in_words_and_every_question_is_asked(tmp_path: Path) -> None:
    workspace, _, _ = _project(tmp_path)
    said = {"understood": "x", "workflow": "column_design", "model_file": "", "questions": [{"key": "weather"}]}
    proposal = runs.propose_run_setup(
        runs.production_services(), HarnessConfig(), workspace, "design columns", {}, model=_model(said)
    )
    assert proposal.by_model is False
    assert "could not be used" in proposal.note  # lane 18 P2: worded by `refusal_note`, no raw code
    assert "(invalid_output)" not in proposal.note
    assert all(q.answer == "" for q in proposal.questions)
    assert all(q.suggestions for q in proposal.questions)


def test_without_a_language_model_the_questions_are_fixed_and_the_reason_is_given(tmp_path: Path) -> None:
    workspace, _, _ = _project(tmp_path)
    proposal = runs.propose_run_setup(runs.production_services(), HarnessConfig(), workspace, "design columns", {})
    assert proposal.by_model is False
    assert "no language model is set up" in proposal.note
    assert [q.key for q in proposal.questions] == ["workflow", "model_file", "basis", "mode"]


def test_answers_already_given_are_kept(tmp_path: Path) -> None:
    workspace, older, _ = _project(tmp_path)
    given = {"workflow": "model_edit_cycle", "model_file": str(older), "basis": "template", "mode": "production"}
    proposal = runs.propose_run_setup(
        runs.production_services(), HarnessConfig(), workspace, "edit", given, model=lambda: "no model"
    )
    assert {q.key: q.answer for q in proposal.questions} == given
    assert proposal.workflow == "model_edit_cycle"


def test_the_last_run_settings_come_from_its_journal_and_are_offered(tmp_path: Path) -> None:
    config, workspace = _kit_workspace(tmp_path)
    services = _services()
    runs.start_run(services, config, workspace, _request(ALL_STEPS), _ports(answering=True), report=False)
    last = runs.last_run_settings(services, workspace)
    assert last is not None
    assert (last.workflow, last.mode, dict(last.basis), last.model_file) == (testing.KIT_WORKFLOW, "trial", {}, "")
    assert last.ended_at
    assert runs.last_run_settings(services, workspace, "column_design") is None
    proposal = runs.propose_run_setup(services, config, workspace, "test", {}, model=lambda: "no model")
    first = _by_key(proposal)["workflow"].suggestions[0]
    assert (first.value, first.source) == (testing.KIT_WORKFLOW, "last run")
