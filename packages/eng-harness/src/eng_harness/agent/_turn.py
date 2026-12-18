"""One conversation turn: the context assembled, the model's tools, the reply checked against the records.

Purpose (lane 22, decided for v1, owner may change): each model call is assembled from fixed instructions, the
project memory, the file index (nothing opened), the recent turns and the engineer's text. File content reaches the
model only through the read tools, in levels and under a per-turn budget it is told about; over budget a read is
refused with what is left, never cut silently, and the reply lists what was read and what was not. The reply has a
fixed shape. Before it is returned the harness checks it: every engineering value must be found, as written, in the
content of the source the model names (a file part read this turn, or the engineer's own words); every number with a
unit in the result must be one of those values; every run id must be one the journal holds. A reply that fails is not
shown: the turn says why and what it needs. Every turn, its assembled context, each tool call and the model's raw
reply are recorded in `<project>/.eng/conversations/<id>.jsonl`, so an answer traces to what the model was given.

Units: the budget is in characters. Errors: `RunRefusedError` from the run layer; a provider failure becomes the
turn's note, never an exception.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from eng_contract.store import Workspace
from pydantic import BaseModel, ConfigDict, Field

from eng_harness import runs
from eng_harness.agent import _readers as readers
from eng_harness.agent._errors import ReadRefusedError
from eng_harness.agent._memory import (
    Done,
    ProjectMemory,
    Quoted,
    Turn,
    compacted,
    current,
    load_memory,
    now,
    save_memory,
)
from eng_harness.agent._readers import ENG_DIR
from eng_harness.agent._usage import record_usage
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._proposal import RunSetupProposal, _effort_of, propose_run_setup
from eng_harness.cli._runlayer import RunServices, list_runs, load_providers
from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.providers._llm import image_content
from eng_harness.providers._words import refusal_note

INSTRUCTIONS_VERSION = "agent-4"
BUDGET_CHARS = 60_000
_SEEN = "the model's own reading of an image"  # an image read: never a checked source
IMAGE_COST = 3_000  # characters of the turn's budget one image counts as
_MAX_REQUESTS = 12
_INDEX_SHOWN = 200
_RUN_ID = re.compile(r"\brun_[0-7][0-9A-HJKMNP-TV-Z]{25}\b")
_UNITS = (
    "mm", "cm", "m", "m2", "m²", "m3", "m³", "kN", "kN/m", "kN/m2", "kN/m²", "kN.m", "kNm", "kN·m", "kPa", "MPa",
    "GPa", "N/mm2", "N/mm²", "kg", "t", "ton", "%",
)  # fmt: skip
_QUANTITY = re.compile(
    r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*("
    + "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
    + r")(?![\w/²³])"
)

_INSTRUCTIONS = """You answer a structural engineer about the project in front of you, in the language they write in.
Rules you must keep:
- Read files only through the tools, cheapest level first: the index is given; call summary(path) for an outline; call
  read_part(path, part) for the part the question needs; call read_full(path) only when the task needs the whole file.
  Never read a file the request does not concern. You have a budget of file characters for this turn.
- Every engineering value in your result must come from a file you read this turn or from the engineer's own words,
  written exactly as it appears there, and listed in `values` with its source as the tool returned it (for example
  'file loads.csv part rows 1-5') or the fact's own source ('engineer, turn N' or 'engineer, correction N').
  Never use general knowledge for a value: put what is missing in `needs` and ask.
- Write every number with its unit. Never say something was done unless a run id from the memory shows it.
- `facts` and `decisions`: copy, word for word, any fact or decision the engineer states in this message.
- The shipped workflows are listed with the message; they are the only runs this system can start. To start one, set
  `propose` with its exact name and the model file; the engineer presses Start. When the request matches none of them,
  say so in one plain sentence and name the nearest listed workflow; never propose a name that is not listed.
- Facts and decisions in the project memory are the engineer's own words from earlier turns: use them as values with
  the source 'engineer, turn N' of the turn they came from, and do not ask again for what they already give.
- Files you make go into the project's .eng folder through write_draft; you never write into the engineer's folder.
  Say what you wrote; the engineer moves a draft into the project folder from the app when they want it there.
- When a request needs something this system cannot do yet, say so in one plain sentence and offer the nearest thing
  it can do. Changes to a model in a host program happen only through a run, with the engineer's approval.
- The folder may be empty: work from what the engineer says and ask only for what the next step needs."""


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=60)
    unit: str = Field(max_length=20)
    source: str = Field(max_length=300)


class _Reply(BaseModel):
    """The model's draft of the reply; the harness checks it before anything is shown."""

    model_config = ConfigDict(extra="forbid")

    understood: str = Field(max_length=500)
    result: str = Field(max_length=4000)
    values: list[_Value] = Field(max_length=50)
    needs: list[str] = Field(max_length=10)
    next_step: str = Field(max_length=500)
    facts: list[str] = Field(max_length=20)
    decisions: list[str] = Field(max_length=20)
    propose: bool
    workflow: str = Field(max_length=100)
    model_file: str = Field(max_length=300)


@dataclass(frozen=True)
class AgentTurn:
    """The reply of one turn, in its fixed order; built and checked by the harness, rendered as it is."""

    turn_id: str
    understood: str
    result: str
    sources: tuple[str, ...]
    needs: tuple[str, ...]
    wrote: tuple[str, ...]
    next_step: str
    read: tuple[str, ...]
    unread: tuple[str, ...]
    proposal: RunSetupProposal | None
    by_model: bool
    note: str = ""
    to_open: tuple[str, ...] = ()  # model files the model asked to read: the thread offers to open each (one click)
    compacted: int = 0  # earlier turns the project memory holds as one line each; facts and decisions stay exact


@dataclass(frozen=True)
class TurnRecord:
    """One turn as the conversation journal holds it."""

    turn: int
    at: str
    text: str
    context: Mapping[str, Any]
    tool_calls: tuple[Mapping[str, Any], ...]
    raw: Mapping[str, Any] | None
    reply: Mapping[str, Any]


class TurnModel(Protocol):
    """The language-model role's tool-using call (`providers.LlmProvider.agent_turn`)."""

    async def agent_turn[M: BaseModel](
        self,
        system: str,
        user: str,
        output: type[M],
        tools: Sequence[Callable[..., object]],
        *,
        max_requests: int,
        fixed: str = "",
    ) -> M: ...

    async def aclose(self) -> None: ...


@dataclass
class _Reads:
    """What this turn read: the budget spent, each source's content, the files and levels, what was not read."""

    folder: Path
    budget: int
    spent: int = 0
    contents: dict[str, str] = field(default_factory=dict)
    read: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    summarised: dict[str, str] = field(default_factory=dict)
    drafts: list[Path] = field(default_factory=list)
    to_open: list[str] = field(default_factory=list)

    def take(self, tool: str, path: str, level: str, source: str, produce: Callable[[], str]) -> str:
        record: dict[str, Any] = {"tool": tool, "path": path, "level": level}
        try:
            content = produce()
        except ReadRefusedError as refused:
            record["refused"] = str(refused)
            self.unread.append(f"{path} ({level}): {refused}")
            self.calls.append(record)
            return f"Not read: {refused}"
        left = self.budget - self.spent
        if len(content) > left:
            record["over_budget"] = len(content)
            self.unread.append(f"{path} ({level}): over this turn's budget, {len(content)} characters")
            self.calls.append(record)
            return (
                f"Not read: this {level} is {len(content)} characters and {left} are left this turn. "
                "Read a smaller part, or ask the engineer which part matters."
            )
        self.spent += len(content)
        self.contents[source] = content
        self.read.append(f"{path}: {level}")
        record.update(source=source, chars=len(content))
        self.calls.append(record)
        return f"[source: {source}] [budget left: {self.budget - self.spent}]\n{content}"


def converse(
    services: RunServices,
    config: HarnessConfig,
    workspace: Workspace,
    project_folder: Path,
    conversation_id: str,
    text: str,
    *,
    budget_chars: int = BUDGET_CHARS,
    model: Callable[[], TurnModel | str] | None = None,
    images: bool | None = None,
    open_models: Collection[str] = (),
) -> AgentTurn:
    """Answer one message of the conversation `conversation_id` about the project in `project_folder`.

    `model` builds the language-model role or returns why there is none; by default it is built from `[providers]`.
    """
    memory = _with_done(load_memory(project_folder), workspace)
    number = memory.next_turn
    turn_id = f"{conversation_id}:{number}"
    entries = readers.index(project_folder)
    reads = _Reads(project_folder, budget_chars)
    fixed, user = _assemble(memory, entries, number, text, budget_chars, _shipped(services))
    context = {
        "instructions": INSTRUCTIONS_VERSION,
        "memory_sha256": hashlib.sha256(json.dumps(asdict(memory), sort_keys=True).encode()).hexdigest(),
        "turns_included": [t.turn for t in memory.turns],
        "index_entries": len(entries),
        "budget_chars": budget_chars,
    }
    built = model() if model is not None else _default_model(services, config)
    arabic = bool(_ARABIC.search(text))
    raw: dict[str, Any] | None = None
    if isinstance(built, str):
        reply = _no_model(services, config, workspace, project_folder, text, turn_id, _said(built, arabic=arabic))
    else:
        try:
            opener = _ModelOpener(services, config, workspace, project_folder, frozenset(open_models))
            seeing = images if images is not None else bool(getattr(built, "accepts_images", False))
            draft = _ask(built, user, _tools(reads, entries, images=seeing, opener=opener), fixed)
            used = dict(getattr(built, "last_usage", {}) or {})  # the provider's own figures for this turn
            context["usage"] = used
            record_usage(project_folder, "turn", turn_id, used)
        except ProviderError as error:
            effort = _effort_of(services, config, built)
            note = refusal_note(error.code, arabic=arabic, effort=effort)
            refused_level = error.code is ProviderErrorCode.HTTP_STATUS and bool(effort)
            needs = () if refused_level else (_said("Ask again", arabic=arabic),)
            reply = _reply(turn_id, reads, note=note, needs=needs)
        else:
            raw = draft.model_dump()
            reply = _checked(
                draft, reads, memory, number, text, workspace, services, config, project_folder, turn_id, arabic=arabic
            )
    wrote = _remember(project_folder, conversation_id, memory, number, text, reply, reads, raw, context)
    folded = len(load_memory(project_folder).earlier)
    return AgentTurn(
        turn_id=reply.turn_id, understood=reply.understood, result=reply.result,
        sources=tuple(_source_said(s, arabic=arabic) for s in reply.sources),
        needs=reply.needs, wrote=wrote, next_step=reply.next_step,
        read=tuple(_read_said(r, arabic=arabic) for r in reply.read), unread=reply.unread,
        proposal=reply.proposal, by_model=reply.by_model, note=reply.note, to_open=tuple(dict.fromkeys(reads.to_open)),
        compacted=folded,
    )  # fmt: skip


def _default_model(services: RunServices, config: HarnessConfig) -> TurnModel | str:
    from eng_harness.providers import KeyringCredentialStore  # only when a model is asked
    from eng_harness.providers._llm import build_llm_provider

    providers = load_providers(services, config)
    if providers.llm is None:
        return "No language model is set up (Settings, Model providers), so the run's questions are asked instead."
    if config.decisions.local_only and not providers.llm.local:
        return "Only models on this computer may be used (local only), so the run's questions are asked instead."
    return build_llm_provider(providers.llm, KeyringCredentialStore())


def _shipped(services: RunServices) -> list[runs.WorkflowListing]:
    """The workflows this build can start; none when it has no workflow registry."""
    try:
        return runs.list_workflows(services)
    except runs.RunRefusedError:
        return []


def _assemble(
    memory: ProjectMemory, entries: Sequence[readers.FileEntry], number: int, text: str, budget: int,
    flows: Sequence[runs.WorkflowListing] = (),
) -> tuple[str, str]:  # fmt: skip
    """The user part of the call in two: the fixed part (the shipped workflows, the same every turn: cached by a
    provider that caches) and the rest (memory, file index by name, the budget and the message)."""
    listed = "\n".join(f"{f.name} | {f.title_en or f.name} | {f.purpose_en or f.description}" for f in flows)
    remembered = {
        "project": memory.project,
        "facts (exact quotes, current only)": [
            {"text": q.text, "source": q.source, "at": q.at} for q in current(memory.facts)
        ],
        "decisions (exact quotes)": [asdict(q) for q in memory.decisions],
        "files": memory.files,
        "done (from the journal)": [asdict(d) for d in memory.done],
        "earlier turns": list(memory.earlier),
        "recent turns": [asdict(t) for t in memory.turns],
    }
    shown = [f"{e.path} | {e.kind} | {e.size} bytes | {e.modified}" for e in entries[:_INDEX_SHOWN]]
    more = (
        f"\n... and {len(entries) - _INDEX_SHOWN} more files (call list_files)" if len(entries) > _INDEX_SHOWN else ""
    )
    fixed = f"Shipped workflows (name | title | purpose):\n{listed or 'none'}"
    return fixed, (
        f"Project memory:\n{json.dumps(remembered, ensure_ascii=False)}\n\n"
        f"Project files (index only, nothing read yet), {len(entries)} files:\n" + "\n".join(shown) + more + "\n\n"
        f"File characters you may read this turn: {budget}.\n\n"
        f"The engineer wrote (turn {number}):\n{text}"
    )


def _tools(
    reads: _Reads, entries: Sequence[readers.FileEntry], *, images: bool, opener: _ModelOpener
) -> list[Callable[..., object]]:
    folder = reads.folder

    def list_files() -> str:
        """The whole project file index: path, type, size and date of each file. Nothing is opened."""
        return "\n".join(f"{e.path} | {e.kind} | {e.size} bytes | {e.modified}" for e in entries)

    def summary(path: str) -> str:
        """A short outline of one file made by code (cached by the file's hash). Cheapest look inside a file."""

        def made() -> str:
            text, cached = readers.summary(folder, path)
            reads.summarised[path] = text
            return text + (" (cached)" if cached else "")

        return reads.take("summary", path, "summary", f"file {path} summary", made)

    def read_part(path: str, part: str) -> str:
        """One part of a file: 'lines A-B' (text), 'rows A-B' (CSV, row 1 is the first data row), 'layer NAME' (DXF),
        'pages A-B' (PDF), 'sheet NAME', 'sheet NAME range A1:D20' or 'sheet NAME rows A-B' (spreadsheet)."""
        return reads.take(
            "read_part", path, f"part {part}", f"file {path} part {part}", lambda: readers.part(folder, path, part)
        )

    def read_full(path: str) -> str:
        """The whole file; only when the task truly needs all of it."""
        return reads.take("read_full", path, "full", f"file {path} full", lambda: readers.full(folder, path))

    def write_draft(name: str, content: str) -> str:
        """Write a text file the task needs (a note, a table, a calculation draft) into the project's .eng/drafts
        folder. It never writes into the engineer's folder: the engineer moves a draft there from the app."""
        try:
            path = write_draft_file(folder, name, content)
        except ReadRefusedError as refused:
            reads.calls.append({"tool": "write_draft", "path": name, "refused": str(refused)})
            return f"Not written: {refused}"
        written = path.relative_to(folder).as_posix()
        reads.drafts.append(path)
        reads.calls.append({"tool": "write_draft", "path": written, "chars": len(content)})
        return f"Written: {written}"

    def view_image(path: str) -> object:
        """Show one image file to you, only when the request concerns that image. Refused when this model is not set
        to accept images; the image is then listed only."""
        if not images:
            reads.unread.append(f"{path} (image): this model is not set to accept images")
            reads.calls.append({"tool": "view_image", "path": path, "refused": "images off"})
            return "Not shown: this model is not set to accept images; the image is listed only."
        try:
            shown = readers.image(folder, path)
        except ReadRefusedError as refused:
            reads.unread.append(f"{path} (image): {refused}")
            reads.calls.append({"tool": "view_image", "path": path, "refused": str(refused)})
            return f"Not shown: {refused}"
        if reads.budget - reads.spent < IMAGE_COST:
            reads.unread.append(f"{path} (image): over this turn's budget")
            reads.calls.append({"tool": "view_image", "path": path, "over_budget": IMAGE_COST})
            return f"Not shown: an image counts as {IMAGE_COST} characters and fewer are left this turn."
        reads.spent += IMAGE_COST
        reads.contents[f"file {path} image"] = _SEEN  # the model's own reading: a value from it is offered, not quoted
        reads.read.append(f"{path}: image")
        reads.calls.append(
            {"tool": "view_image", "path": path, "bytes": len(shown.data), "source": f"file {path} image"}
        )
        return [
            f"[source: file {path} image] Describe it as your reading. A number read here is not checked: list it "
            "in values with this source and it is offered to the engineer to confirm.",
            image_content(shown.data, shown.media_type),
        ]

    def read_model(path: str) -> str:
        """Read a model file's state (stories, frames, areas, loads, ...) through its program, on a working copy.
        Only for a model the request concerns. The engineer confirms opening a model first; until then it is listed
        but not opened, and you ask them to confirm."""
        if path not in opener.confirmed:
            reads.to_open.append(path)
            reads.unread.append(f"{path} (model): listed, not opened; the engineer has not confirmed opening it")
            reads.calls.append({"tool": "read_model", "path": path, "refused": "not confirmed"})
            return "Not opened: the model is listed but not opened. Ask the engineer to confirm opening it."
        return reads.take("read_model", path, "model state", f"model {path} state", lambda: opener.read(path))

    tools: list[Callable[..., object]] = [
        list_files,
        summary,
        read_part,
        read_full,
        write_draft,
        view_image,
        read_model,
    ]
    return tools


def _ask(built: TurnModel, user: str, tools: list[Callable[..., object]], fixed: str = "") -> _Reply:
    async def call() -> _Reply:
        try:
            return await built.agent_turn(_INSTRUCTIONS, user, _Reply, tools, max_requests=_MAX_REQUESTS, fixed=fixed)
        finally:
            await built.aclose()

    with ThreadPoolExecutor(max_workers=1) as pool:  # its own event loop, whatever thread the screen calls from
        return pool.submit(asyncio.run, call()).result()


@dataclass(frozen=True)
class _Draft:
    turn_id: str
    understood: str = ""
    result: str = ""
    sources: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    wrote: tuple[str, ...] = ()
    next_step: str = ""
    read: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()
    proposal: RunSetupProposal | None = None
    by_model: bool = True
    note: str = ""
    facts: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()


def _reply(turn_id: str, reads: _Reads, **fields: Any) -> _Draft:
    return _Draft(turn_id=turn_id, read=tuple(reads.read), unread=tuple(reads.unread), **fields)


def _no_model(
    services: RunServices, config: HarnessConfig, workspace: Workspace, folder: Path, text: str, turn_id: str, why: str
) -> _Draft:
    proposal = propose_run_setup(services, config, workspace, text, {}, model=lambda: why, project_folder=folder)
    return _Draft(turn_id=turn_id, by_model=False, note=why, proposal=proposal)


def _checked(
    draft: _Reply, reads: _Reads, memory: ProjectMemory, number: int, text: str, workspace: Workspace,
    services: RunServices, config: HarnessConfig, folder: Path, turn_id: str, *, arabic: bool = False,
) -> _Draft:  # fmt: skip
    """The draft as the reply, or a refusal saying which value or claim the records do not hold."""
    said = {q.source: q.text for q in current(memory.facts)} | {f"engineer, turn {number}": text}  # current only
    known = reads.contents | said
    problems: list[str] = []
    to_confirm = [v for v in draft.values if known.get(v.source) is _SEEN]  # read from an image: his to confirm
    for value in draft.values:
        content = known.get(value.source)
        if content is _SEEN:
            continue
        if content is None:
            problems.append(f"{value.value} {value.unit} names a source not read this turn ({value.source})")
        elif not _found(value.value, content):
            problems.append(f"{value.value} {value.unit} is not in {value.source}")
    stated = {(_number(v.value), v.unit.strip().lower()) for v in draft.values}
    for amount, unit in _QUANTITY.findall(draft.result):
        if (_number(amount), unit.lower()) not in stated:
            problems.append(f"{amount} {unit} in the answer has no source")
    recorded = {listing.run_id for listing in list_runs(workspace)}
    problems += [f"{run} is not a run of this project" for run in _RUN_ID.findall(draft.result) if run not in recorded]
    if problems:
        lead = (
            "لم تُستخدم إجابة النموذج لأنها لا تطابق ما قُرئ: "
            if arabic
            else ("The model's answer was not used because it does not match what was read: ")
        )
        needs = (_said("Ask again, or name the file that holds it", arabic=arabic),)
        return _reply(turn_id, reads, understood=draft.understood, needs=needs, note=lead + "; ".join(problems[:5]))
    proposal = None
    unshipped = bool(draft.workflow) and draft.workflow not in {f.name for f in _shipped(services)}
    if draft.propose and not unshipped:  # a workflow that is not shipped is never proposed: the plain answer stands
        answers = {k: v for k, v in (("workflow", draft.workflow), ("model_file", draft.model_file)) if v}
        proposal = propose_run_setup(
            services, config, workspace, text, answers, model=lambda: "set from the conversation", project_folder=folder
        )
    confirm = tuple(_confirm_line(v, arabic=arabic) for v in to_confirm)
    seen_label = " (قراءة النموذج، تنتظر تأكيدك)" if arabic else " (the model's reading, to confirm)"
    return _reply(
        turn_id, reads,
        understood=draft.understood, result=draft.result,
        sources=tuple(dict.fromkeys(v.source + (seen_label if v in to_confirm else "") for v in draft.values)),
        needs=(*draft.needs, *confirm), next_step=draft.next_step, proposal=proposal,
        facts=tuple(f for f in draft.facts if f and f in text),
        decisions=tuple(d for d in draft.decisions if d and d in text),
    )  # fmt: skip


def _confirm_line(value: _Value, *, arabic: bool) -> str:
    """The line asking the engineer to confirm a value the model read in an image; only his words can be quoted."""
    image = value.source.removeprefix("file ").removesuffix(" image")
    amount = f"{value.value} {value.unit}".strip()
    return f"أكّد القيمة {amount} كما قرأها النموذج من {image}" if arabic else f"Confirm {amount} as read in {image}"


def _number(text: str) -> str:
    return text.strip().replace(",", ".")


def _found(value: str, content: str) -> bool:
    """The value as written, or with a decimal comma for a point, in the source's content."""
    plain = value.strip()
    return bool(plain) and (
        plain in content or plain.replace(".", ",") in content or plain.replace(",", ".") in content
    )


def _with_done(memory: ProjectMemory, workspace: Workspace) -> ProjectMemory:
    """The memory with every completed run of the workspace recorded as done, from the journal only."""
    known = {d.run_id for d in memory.done}
    added = tuple(
        Done(
            what=listing.view.workflow,
            run_id=listing.run_id,
            result=listing.view.status,
            at=listing.view.ended_at or "",
        )
        for listing in list_runs(workspace)
        if listing.view is not None and listing.view.status == "COMPLETED" and listing.run_id not in known
    )
    if not added:
        return memory
    return replace(memory, done=memory.done + added)  # asdict would turn its turns and quotes into dicts


def _remember(
    folder: Path, conversation_id: str, memory: ProjectMemory, number: int, text: str, reply: _Draft, reads: _Reads,
    raw: Mapping[str, Any] | None, context: Mapping[str, Any],
) -> tuple[str, ...]:  # fmt: skip
    """Update the memory and append the turn to the conversation journal; returns the drafts the turn wrote."""
    at = now()
    files = dict(memory.files) | {path: text_.split(".")[0][:200] for path, text_ in reads.summarised.items()}
    updated = compacted(
        ProjectMemory(
            project=memory.project or (text if number == 1 else ""),
            facts=memory.facts + tuple(Quoted(f, number, at) for f in reply.facts),
            decisions=memory.decisions + tuple(Quoted(d, number, at) for d in reply.decisions),
            files=files,
            done=memory.done,
            turns=(*memory.turns, Turn(number, text, reply.understood, reply.result)),
            earlier=memory.earlier,
        )
    )
    save_memory(folder, updated)
    journal = folder / ENG_DIR / "conversations" / f"{_safe(conversation_id)}.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    shown = {k: v for k, v in asdict(reply).items() if k != "proposal"}
    record = {
        "turn": number, "at": at, "text": text, "context": dict(context), "tool_calls": reads.calls, "raw": raw,
        "reply": shown | {"proposal": reply.proposal is not None},
    }  # fmt: skip
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    # the system's own bookkeeping (memory, journal, summaries) is not something the engineer asked for
    return tuple(p.relative_to(folder).as_posix() for p in reads.drafts)


def _safe(conversation_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", conversation_id)[:80] or "conversation"


def turns(project_folder: Path, conversation_id: str) -> tuple[TurnRecord, ...]:
    """The recorded turns of a conversation, oldest first; empty when it has none."""
    journal = project_folder / ENG_DIR / "conversations" / f"{_safe(conversation_id)}.jsonl"
    if not journal.is_file():
        return ()
    records = []
    for line in journal.read_text(encoding="utf-8").splitlines():
        data = json.loads(line)
        records.append(
            TurnRecord(
                turn=data["turn"],
                at=data["at"],
                text=data["text"],
                context=data["context"],
                tool_calls=tuple(data["tool_calls"]),
                raw=data["raw"],
                reply=data["reply"],
            )
        )
    return tuple(records)


_DRAFT_NAME = re.compile(r"[\w\- .()؀-ۿ]{1,100}\.(md|txt|csv|json)")
DRAFT_CHARS = 200_000


def write_draft_file(project_folder: Path, name: str, content: str) -> Path:
    """Write a draft into `<project>/.eng/drafts`, never over an earlier draft (a new name is taken instead).

    Raises:
        ReadRefusedError: the name is not a plain file name ending .md, .txt, .csv or .json, or the content is over
            the bound.
    """
    if not _DRAFT_NAME.fullmatch(name) or name != name.strip(" ."):  # no leading or trailing dot or space
        raise ReadRefusedError("name the draft as a plain file name ending .md, .txt, .csv or .json")
    if len(content) > DRAFT_CHARS:
        raise ReadRefusedError(f"a draft holds at most {DRAFT_CHARS} characters")
    drafts = project_folder / ENG_DIR / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem, Path(name).suffix
    target, number = drafts / name, 1
    while target.exists():
        number += 1
        target = drafts / f"{stem} ({number}){suffix}"
    target.write_text(content, encoding="utf-8")
    return target


def deliver(project_folder: Path, draft: str, target: str, *, replace: bool = False) -> Path:
    """Copy a draft from `.eng/drafts` into the engineer's folder as `target`: the one way the system writes there,
    called only on the engineer's own action (the app's "put in the project folder").

    Raises:
        ReadRefusedError: no such draft, a target outside the project folder or inside .eng, or an existing file
            when `replace` is false.
    """
    drafts = (project_folder / ENG_DIR / "drafts").resolve()
    source = (drafts / draft).resolve()
    if not source.is_relative_to(drafts) or not source.is_file():
        raise ReadRefusedError(f"there is no draft {draft}")
    root = project_folder.resolve()
    destination = (project_folder / target).resolve()
    if not destination.is_relative_to(root) or destination == root or ENG_DIR in destination.relative_to(root).parts:
        raise ReadRefusedError(f"{target} is not a place in the project folder")
    if destination.exists() and not replace:
        raise ReadRefusedError(f"{target} exists already; choose another name or confirm the replacement")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())
    return destination


_ADAPTER_OF_SUFFIX = {".edb": ("etabs-mcp", "sasaah-csi-mcp"), ".fdb": ("safe-mcp",)}


class _Silent:
    """Engineer ports for a read run: it asks nothing; anything it would ask leaves the run paused, never answered."""

    async def present(self, request: object) -> None:
        return None

    async def answer(self, request_id: str, *, wait: bool) -> None:
        return None


@dataclass(frozen=True)
class _ModelOpener:
    """Reads a model's state by running `read_model_state` through the engine (host lock, working copy, journal)."""

    services: RunServices
    config: HarnessConfig
    workspace: Workspace
    folder: Path
    confirmed: frozenset[str]

    def read(self, relative: str) -> str:
        path = readers.resolve(self.folder, relative)
        adapter = self._adapter(path)
        request = runs.StartRequest(
            "read_model_state", runs.PermissionMode.WORK_ON_COPY, runs.RunClass.TRIAL,
            input={"model": str(path), "adapter": adapter},
        )  # fmt: skip
        ports = runs.EngineerPorts(approvals=_Silent(), inputs=_Silent())
        try:
            result = runs.start_run(self.services, self.config, self.workspace, request, ports, report=False)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as refused:
            raise ReadRefusedError(f"the model could not be opened: {refused}") from None
        outcome = result.outcome
        if outcome.status is not runs.RunStatus.COMPLETED or outcome.output is None:
            raise ReadRefusedError(f"the read run {outcome.run_id} ended {outcome.status.value}; nothing was read")
        store = runs.open_store(self.services, self.workspace)
        parts = getattr(outcome.output, "parts", {})
        lines = [f"run {outcome.run_id} read {relative} through {adapter} on a working copy"]
        lines += [f"{name}: {_count(store, ref)}" for name, ref in sorted(parts.items())]
        return "\n".join(lines)

    def _adapter(self, path: Path) -> str:
        wanted = _ADAPTER_OF_SUFFIX.get(path.suffix.lower(), ())
        configured = {str(section.get("adapter", "")) for section in self.config.servers.values()}
        found = next((adapter for adapter in wanted if adapter in configured), None)
        if found is None:
            raise ReadRefusedError(f"no server in harness.toml reads {path.suffix} models")
        return found


def _count(store: Any, ref: str) -> str:
    """How many items a stored part holds (its list, or the first list it holds), as the store has it."""
    try:
        value = store.payload(ref.partition("#")[0])
    except KeyError, ValueError, runs.ContractError:
        return "not readable"
    if isinstance(value, dict):
        value = next((v for v in value.values() if isinstance(v, list)), value)
    return f"{len(value)} items" if isinstance(value, list | dict) else str(value)


_ARABIC = re.compile(r"[؀-ۿ]")
_ARABIC_SAID = {
    "No language model is set up (Settings, Model providers), so the run's questions are asked instead.": (
        "لا يوجد نموذج لغوي مُعدّ (الإعدادات، مزوّدو النماذج)، لذلك تُطرح أسئلة التشغيل بدلاً من ذلك."
    ),
    "Only models on this computer may be used (local only), so the run's questions are asked instead.": (
        "لا تُستخدم إلا النماذج الموجودة على هذا الحاسوب (محلي فقط)، لذلك تُطرح أسئلة التشغيل بدلاً من ذلك."
    ),
    "Ask again": "اسأل مرة أخرى",
    "Ask again, or name the file that holds it": "اسأل مرة أخرى، أو سمِّ الملف الذي يحويه",
}


def _said(english: str, *, arabic: bool) -> str:
    """A fixed sentence of the turn in the engineer's language (Arabic when the message is Arabic)."""
    return _ARABIC_SAID.get(english, english) if arabic else english


_LEVELS_AR = {
    "index": "فهرس",
    "summary": "ملخّص",
    "full": "كامل",
    "image": "صورة",
    "model state": "حالة النموذج",
    "journal": "السجل",
    "results": "النتائج",
}
_SOURCE_FORMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"file (?P<path>.+) part (?P<part>.+)"), "الملف {path}، جزء {part}"),
    (re.compile(r"file (?P<path>.+) (?P<level>index|summary|full|image)"), "الملف {path}، {level}"),
    (re.compile(r"model (?P<path>.+) state"), "النموذج {path}، حالة النموذج"),
    (re.compile(r"engineer, turn (?P<turn>\d+)"), "المهندس، الرسالة {turn}"),
    (re.compile(r"run (?P<run>\S+) journal"), "التشغيل {run}، السجل"),
    (re.compile(r"run (?P<run>\S+) result (?P<step>.+)"), "التشغيل {run}، نتيجة {step}"),
    (re.compile(r"run (?P<run>\S+)(?P<rest>.*)"), "التشغيل {run}{rest}"),
)


def _level_said(level: str) -> str:
    if level.startswith("part "):
        return "جزء " + level.removeprefix("part ")
    return _LEVELS_AR.get(level, level)


def _source_said(source: str, *, arabic: bool) -> str:
    """A source as the reply shows it: in Arabic when the message is Arabic; file names, parts and units unchanged.

    The journal and the checks keep the English key; only the shown line changes.
    """
    if not arabic:
        return source
    for pattern, form in _SOURCE_FORMS:
        match = pattern.fullmatch(source)
        if match is not None:
            fields = match.groupdict()
            if "level" in fields:
                fields["level"] = _level_said(fields["level"])
            return form.format(**fields)
    return source


def _read_said(line: str, *, arabic: bool) -> str:
    """A read line `<path>: <level>` in the engineer's language."""
    path, sep, level = line.rpartition(": ")
    return f"{path}: {_level_said(level)}" if arabic and sep else line
