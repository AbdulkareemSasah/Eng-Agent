"""The harness context layer of the conversation (lane 22, decided for v1): `eng_harness.agent`.

The language-model role answers through a fake chat-completions transport, scripted as a sequence of tool calls and a
final answer (no network). Pinned here: a question about one file reads that file only; an unrelated question in a
project of large files reads none; a summary is cached by the file's hash; an over-long read is refused with what is
left and the reply says what was not read; a value is never invented (a number without a read source is refused, a
value that contradicts its source is refused, a run the journal does not hold is refused); the engineer's facts are
kept as exact quotes through compaction; every turn is journalled with its context, tool calls and raw reply.
"""

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fakes.credential_stores import FakeCredentialStore
from pydantic import SecretStr

from eng_harness import agent, runs
from eng_harness.cli._config import HarnessConfig
from eng_harness.providers._config import LLMProviderConfig
from eng_harness.providers._llm import build_llm_provider

CONFIG = LLMProviderConfig(
    name="synthetic", model="fixture-model", model_version="fixture", base_url="https://model.invalid/v1",
    key_ref="fixture", request_timeout_ms=2000, max_output_tokens=500,
)  # fmt: skip
LOADS = "case,load_kN\nD,250\nL,120\n"

type Step = tuple[str, dict[str, Any]]


def _completion(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"id": f"call_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    return {
        "id": "fixture", "object": "chat.completion", "created": 0, "model": "fixture-model",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }  # fmt: skip


def _scripted(steps: Sequence[Step], seen: list[dict[str, Any]] | None = None) -> Callable[[], Any]:
    """A model that makes the tool calls of `steps` in order; the step named 'final' is the reply."""
    store = FakeCredentialStore()
    store.set("fixture", SecretStr("synthetic-key"))
    queue = list(steps)

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append(body)
        name, arguments = queue.pop(0)
        if name == "final":
            name = next(
                t["function"]["name"] for t in body["tools"] if t["function"]["name"].startswith("final_result")
            )
        return httpx2.Response(200, json=_completion(name, arguments))

    return lambda: build_llm_provider(CONFIG, store, transport=httpx2.MockTransport(handle))


def _final(result: str = "", values: Sequence[dict[str, str]] = (), **more: Any) -> Step:
    reply = {
        "understood": "the question", "result": result, "values": list(values), "needs": [], "next_step": "",
        "facts": [], "decisions": [], "propose": False, "workflow": "", "model_file": "",
    }  # fmt: skip
    return ("final", reply | more)


def _project(tmp_path: Path, **files: str) -> tuple[Any, Path]:
    folder = tmp_path / "project"
    folder.mkdir()
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return runs.open_workspace({"ENG_WORKSPACE": str(folder)}), folder


def _converse(workspace: Any, folder: Path, text: str, model: Callable[[], Any], **options: Any) -> agent.AgentTurn:
    return agent.converse(
        runs.production_services(), HarnessConfig(), workspace, folder, "c1", text, model=model, **options
    )


def test_a_question_about_one_file_reads_that_file_only_and_the_value_carries_its_source(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path, **{"loads.csv": LOADS, "other.csv": "x,y\n1,2\n", "notes.md": "# Notes\n"})
    source = "file loads.csv part rows 1-2"
    model = _scripted([
        ("read_part", {"path": "loads.csv", "part": "rows 1-2"}),
        _final("The dead load is 250 kN.", [{"value": "250", "unit": "kN", "source": source}]),
    ])  # fmt: skip
    turn = _converse(workspace, folder, "What is the dead load in loads.csv?", model)
    assert (turn.by_model, turn.result, turn.note) == (True, "The dead load is 250 kN.", "")
    assert (turn.read, turn.unread, turn.sources) == (("loads.csv: part rows 1-2",), (), (source,))
    [record] = agent.turns(folder, "c1")
    assert [call["path"] for call in record.tool_calls] == ["loads.csv"]  # no other file was opened
    assert record.raw is not None
    assert record.context["instructions"] == agent.INSTRUCTIONS_VERSION


def test_an_unrelated_question_in_a_project_of_large_files_reads_none(tmp_path: Path) -> None:
    big = "line of text\n" * 50_000
    workspace, folder = _project(tmp_path, **{f"big{n}.txt": big for n in range(5)})
    seen: list[dict[str, Any]] = []
    turn = _converse(
        workspace, folder, "Hello, what can you do?", _scripted([_final("I can read this project.")], seen)
    )
    assert (turn.read, turn.unread, turn.result) == ((), (), "I can read this project.")
    assert not (folder / ".eng" / "summaries").exists()  # nothing was summarised up front
    prompt = json.dumps(seen[0])
    assert "big0.txt" in prompt  # the index is given
    assert "line of text" not in prompt  # but no file content


def test_a_summary_is_made_by_code_once_and_reused_while_the_file_is_unchanged(tmp_path: Path) -> None:
    _, folder = _project(tmp_path, **{"loads.csv": LOADS})
    first, cached = agent.summary(folder, "loads.csv")
    assert (first, cached) == ("2 rows; columns: case, load_kN", False)
    assert agent.summary(folder, "loads.csv") == (first, True)
    (folder / "loads.csv").write_text(LOADS + "W,80\n", encoding="utf-8")
    assert agent.summary(folder, "loads.csv") == ("3 rows; columns: case, load_kN", False)


def test_an_over_long_read_is_refused_with_what_is_left_and_the_reply_says_what_was_not_read(tmp_path: Path) -> None:
    long_text = "\n".join(f"row {n}: value {n}" for n in range(1, 2001))
    workspace, folder = _project(tmp_path, **{"long.txt": long_text})
    seen: list[dict[str, Any]] = []
    model = _scripted([
        ("read_full", {"path": "long.txt"}),
        ("read_part", {"path": "long.txt", "part": "lines 1-3"}),
        _final("The first rows are read.", []),
    ], seen)  # fmt: skip
    turn = _converse(workspace, folder, "Read long.txt", model, budget_chars=500)
    assert turn.read == ("long.txt: part lines 1-3",)
    [unread] = turn.unread
    assert unread.startswith("long.txt (full): over this turn's budget, ")
    tool_reply = json.dumps(seen[1])
    assert "Not read" in tool_reply  # the model was told, never cut silently
    assert "are left this turn" in tool_reply


def test_a_number_without_a_read_source_is_refused_and_never_shown(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path, **{"loads.csv": LOADS})
    model = _scripted([_final("Use a slab of 200 mm.", [])])
    turn = _converse(workspace, folder, "How thick should the slab be?", model)
    assert turn.result == ""
    assert "200 mm in the answer has no source" in turn.note
    assert turn.needs


def test_a_value_that_contradicts_its_source_is_refused(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path, **{"loads.csv": LOADS})
    source = "file loads.csv part rows 1-2"
    model = _scripted([
        ("read_part", {"path": "loads.csv", "part": "rows 1-2"}),
        _final("The dead load is 300 kN.", [{"value": "300", "unit": "kN", "source": source}]),
    ])  # fmt: skip
    turn = _converse(workspace, folder, "What is the dead load?", model)
    assert turn.result == ""
    assert "300 kN is not in file loads.csv part rows 1-2" in turn.note


def test_a_claimed_run_the_journal_does_not_hold_is_refused(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    model = _scripted([_final("Done in run_01ARZ3NDEKTSV4RRFFQ69G5FAV.", [])])
    turn = _converse(workspace, folder, "Did you design it?", model)
    assert turn.result == ""
    assert "run_01ARZ3NDEKTSV4RRFFQ69G5FAV is not a run of this project" in turn.note


def test_a_value_the_engineer_stated_is_a_source_and_is_kept_as_an_exact_quote(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    text = "The soil bearing capacity is 150 kPa. Use it for the footings."
    stated = "The soil bearing capacity is 150 kPa."
    model = _scripted([
        _final("Noted: 150 kPa.", [{"value": "150", "unit": "kPa", "source": "engineer, turn 1"}],
               facts=[stated, "an invented fact"]),
    ])  # fmt: skip
    turn = _converse(workspace, folder, text, model)
    assert turn.result == "Noted: 150 kPa."
    memory = agent.memory(folder)
    assert [(q.text, q.turn) for q in memory.facts] == [(stated, 1)]  # only an exact quote is kept
    assert (folder / ".eng" / "memory.json").is_file()
    assert turn.wrote == ()  # the memory and the journal are the system's bookkeeping, not something written for him


def test_without_a_language_model_the_turn_says_so_and_offers_the_run_questions(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    turn = _converse(workspace, folder, "design the columns", lambda: "No language model is set up.")
    assert (turn.by_model, turn.note) == (False, "No language model is set up.")
    assert turn.proposal is not None
    assert [q.key for q in turn.proposal.questions] == ["workflow", "model_file", "basis", "mode"]


def test_long_conversations_are_compacted_and_the_facts_stay_exact(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    fact = "Concrete is C30."
    folded = []
    for n in range(1, 16):
        said = f"{fact} Turn {n}." if n == 1 else f"Question {n}."
        facts = [fact] if n == 1 else []
        turn = _converse(workspace, folder, said, _scripted([_final(f"Answer {n}.", [], facts=facts)]))
        folded.append(turn.compacted)
    assert folded == [0] * 12 + [1, 2, 3]  # each turn says how many earlier turns the memory holds as one line
    memory = agent.memory(folder)
    assert len(memory.turns) == 12
    assert len(memory.earlier) == 3
    assert memory.earlier[0].startswith("turn 1: Concrete is C30. Turn 1.")
    assert [(q.text, q.turn) for q in memory.facts] == [(fact, 1)]
    assert len(agent.turns(folder, "c1")) == 15


PLAN_DXF = "\n".join([
    "0", "SECTION", "2", "HEADER", "9", "$EXTMIN", "10", "0.0", "20", "0.0", "9", "$EXTMAX", "10", "12.0", "20", "8.0",
    "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES",
    "0", "CIRCLE", "8", "COLUMNS", "10", "0.0", "20", "0.0", "40", "0.3",
    "0", "CIRCLE", "8", "COLUMNS", "10", "6.0", "20", "0.0", "40", "0.3",
    "0", "CIRCLE", "8", "COLUMNS", "10", "12.0", "20", "0.0", "40", "0.3",
    "0", "TEXT", "8", "AXES", "10", "0.0", "20", "8.0", "1", "A",
    "0", "ENDSEC", "0", "EOF",
]) + "\n"  # fmt: skip


def test_an_empty_folder_one_dropped_dxf_and_one_sentence_give_a_sourced_answer(tmp_path: Path) -> None:
    """The owner's first use: an empty project folder, one DXF dropped in, one sentence; the answer names its source,
    everything the system writes is under .eng, and the engineer's folder keeps only the engineer's file."""
    workspace, folder = _project(tmp_path)
    (folder / "plan.dxf").write_text(PLAN_DXF, encoding="utf-8")
    source = "file plan.dxf summary"
    model = _scripted([
        ("summary", {"path": "plan.dxf"}),
        _final("plan.dxf holds 3 entities on layer COLUMNS.", [{"value": "COLUMNS 3", "unit": "", "source": source}]),
    ])  # fmt: skip
    turn = _converse(workspace, folder, "كم عمودا في المخطط؟", model)
    assert (turn.result, turn.sources, turn.read, turn.note) == (
        "plan.dxf holds 3 entities on layer COLUMNS.", ("الملف plan.dxf، ملخّص",), ("plan.dxf: ملخّص",), "",
    )  # fmt: skip  # shown in the engineer's language; file names unchanged
    [record] = agent.turns(folder, "c1")
    assert record.tool_calls[0]["source"] == source  # the journal keeps the key the checks use
    assert turn.wrote == ()  # no summaries cache, memory or journal listed
    assert sorted(p.name for p in folder.iterdir()) == [".eng", "plan.dxf"]


def test_a_completely_empty_folder_starts_from_the_engineers_words(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    seen: list[dict[str, Any]] = []
    text = "A two-storey villa. Concrete is C30."
    model = _scripted([_final("A two-storey villa project, concrete C30.", [], facts=["Concrete is C30."])], seen)
    turn = _converse(workspace, folder, text, model)
    assert turn.result == "A two-storey villa project, concrete C30."
    assert "0 files" in json.dumps(seen[0])
    assert agent.memory(folder).project == text


def test_a_draft_is_written_under_eng_only_and_delivered_only_on_request(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    model = _scripted([
        ("write_draft", {"name": "note.md", "content": "# Note\nDraft."}),
        _final("A draft note is in .eng/drafts/note.md.", []),
    ])  # fmt: skip
    turn = _converse(workspace, folder, "Write me a short note.", model)
    assert turn.wrote[0] == ".eng/drafts/note.md"
    assert sorted(p.name for p in folder.iterdir()) == [".eng"]  # nothing in the engineer's folder
    delivered = agent.deliver(folder, "note.md", "notes/note.md")
    assert delivered.read_text(encoding="utf-8") == "# Note\nDraft."
    for target in ("notes/note.md", "../outside.md", ".eng/x.md"):  # exists already, outside, inside .eng
        with pytest.raises(agent.ReadRefusedError):
            agent.deliver(folder, "note.md", target)
    assert agent.deliver(folder, "note.md", "notes/note.md", replace=True) == delivered


def test_a_refused_reasoning_level_ends_with_the_arabic_level_fix(tmp_path: Path) -> None:
    """A fake transport answering 400 with a level set: the note names the level, never a Latin code (lane 18 P2)."""
    workspace, folder = _project(tmp_path, **{"loads.csv": LOADS})
    store = FakeCredentialStore()
    store.set("fixture", SecretStr("synthetic-key"))
    config = CONFIG.model_copy(update={"reasoning_effort": "high"})

    def refused(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, text="refused")

    def model() -> Any:
        return build_llm_provider(config, store, transport=httpx2.MockTransport(refused))

    turn = _converse(workspace, folder, "كم الحمل الميت في loads.csv؟", model)
    assert turn.result == ""
    assert "رفض المزوّد الطلب" in turn.note
    assert "مستوى التفكير المختار قد لا يدعمه هذا النموذج" in turn.note
    assert "اختر مستوى آخر أو «دون مستوى» في الإعدادات > مزوّدو النماذج" in turn.note
    assert "http_status" not in turn.note
    assert not any("A" <= char <= "Z" or "a" <= char <= "z" for char in turn.note)


def test_the_turns_fixed_sentences_follow_the_engineers_language(tmp_path: Path) -> None:
    workspace, folder = _project(tmp_path)
    no_model = "No language model is set up (Settings, Model providers), so the run's questions are asked instead."
    arabic = _converse(workspace, folder, "عدّل النموذج وحلّله", lambda: no_model)
    assert arabic.note.startswith("لا يوجد نموذج لغوي")
    assert arabic.wrote == ()
    english = _converse(workspace, folder, "Edit the model and analyse it", lambda: no_model)
    assert english.note == no_model
