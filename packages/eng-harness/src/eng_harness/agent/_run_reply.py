"""The run's reply in the thread (lane 22, decided for v1, owner may change): `run_reply`.

Purpose: say what one run did and found, the items that wait for the engineer by name, and the next thing it needs
from him, in the engineer's language. The facts are the run's own records only: its journal (status, steps, open
requests, escalation) and the stored results of its steps, with the counts the harness takes from them. With a
language-model provider the model words the reply from those facts and the harness checks it exactly as `converse`
checks a turn (every value found in the source it names, every quantity in the answer stated as a value, every run id
recorded); a reply that fails the check, or no model at all, gives the same parts in fixed sentences. A worded reply is
kept per run state in `.eng/run_replies`, so a screen that redraws does not call the model again until the run moves.
Units: none of its own. Errors: `RunRefusedError` (no such run) and `JournalIntegrityError` from the run layer.
"""

import asyncio
import hashlib
import json
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from eng_contract.errors import ContractError
from eng_contract.store import StoreIntegrityError, Workspace

from eng_harness import runs
from eng_harness._workflow_titles import workflow_title
from eng_harness.agent._count_words import count_line
from eng_harness.agent._memory import load_memory
from eng_harness.agent._readers import ENG_DIR
from eng_harness.agent._turn import (
    _ARABIC,
    AgentTurn,
    TurnModel,
    _checked,
    _default_model,
    _read_said,
    _Reads,
    _Reply,
    _source_said,
)
from eng_harness.agent._usage import record_usage
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._proposal import _effort_of
from eng_harness.cli._runlayer import RunServices
from eng_harness.decisions.interfaces import ProviderError
from eng_harness.journal import _events as journal_events
from eng_harness.providers._words import refusal_note

RESULT_CHARS = 4_000  # characters of one step's stored result given to the model
FACT_CHARS = 40_000  # characters of all the run's facts given to the model
_REPLY_VERSION = 1

_INSTRUCTIONS = """You tell a structural engineer what one engineering run did and found, in the language asked for.
You are given the run's records as named sources: its journal and the stored results of its steps.
Rules you must keep:
- Use only these sources. Put every number you state in `values`, written exactly as it appears in a source, with that
  source's name; a number that is not in its source makes the whole reply refused.
- understood: what the run is and where it stands. result: what it did and found, with the counts as the records give
  them. needs: each item that waits for the engineer, by its title. next_step: the next thing needed from the engineer,
  or empty.
- Never give an engineering verdict the records do not state, and never say something was done that the records do not
  show. File names, step names and units stay as written.
- Leave facts and decisions empty, propose false, workflow and model_file empty."""

_STATUS = {
    "COMPLETED": ("the run completed.", "اكتمل التشغيل."),
    "FAILED": ("the run failed.", "فشل التشغيل."),
    "PAUSED": ("the run is paused and waits for you.", "التشغيل متوقف وينتظرك."),
    "NEEDS_ENGINEER": ("the run needs you.", "التشغيل يحتاجك."),
    "RUNNING": ("the run is running.", "التشغيل جارٍ."),
    "INTERRUPTED": ("the run was interrupted.", "انقطع التشغيل."),
}
_KIND = {"approval": ("Approve", "موافقة"), "input": ("Give data", "بيانات")}
_DRAFT = (
    "Review the results below. They are drafts until you approve the calcs they used (calcs/approvals.yaml).",
    "راجع النتائج أدناه. هي مسودة حتى توافق على الحسابات التي استعملتها (calcs/approvals.yaml).",
)
_UNAPPROVED = (
    "This run needs calcs you have approved; until you approve them (calcs/approvals.yaml) it cannot go on.",
    "يحتاج هذا التشغيل إلى حسابات وافقتَ عليها؛ ولن يكمل حتى توافق عليها (calcs/approvals.yaml).",
)
_SKIPPED_ERRORS = (KeyError, ValueError, ContractError, StoreIntegrityError, OSError)


def run_reply(
    services: RunServices,
    config: HarnessConfig,
    workspace: Workspace,
    project_folder: Path,
    run_id: str,
    *,
    model: Callable[[], TurnModel | str] | None = None,
    arabic: bool | None = None,
) -> AgentTurn:
    """The reply of run `run_id` for the thread of the project in `project_folder`.

    `arabic` is the engineer's language; by default it follows his last message in the project memory. `model` builds
    the language-model role or returns why there is none; by default it is built from `[providers]`.

    Raises:
        RunRefusedError: no such run.
        JournalIntegrityError: the run's journal fails verification.
    """
    if arabic is None:
        turns = load_memory(project_folder).turns
        arabic = bool(turns) and bool(_ARABIC.search(turns[-1].text))
    facts, plain = _facts(services, workspace, run_id, arabic=arabic)
    key = hashlib.sha256(json.dumps([_REPLY_VERSION, arabic, facts], ensure_ascii=False).encode()).hexdigest()
    kept = _kept(project_folder, run_id, key)
    if kept is not None:
        return kept
    built = model() if model is not None else _default_model(services, config)
    if isinstance(built, str):
        return plain
    user = ("Write in Arabic.\n\n" if arabic else "Write in English.\n\n") + "\n\n".join(
        f"[source: {name}]\n{content}" for name, content in facts.items()
    )
    try:
        draft = _ask(built, user)
        record_usage(project_folder, "run_reply", run_id, dict(getattr(built, "last_usage", {}) or {}))
    except ProviderError as error:
        note = refusal_note(error.code, arabic=arabic, effort=_effort_of(services, config, built))
        return _with(plain, note=note)
    reads = _Reads(project_folder, FACT_CHARS)
    reads.contents.update(facts)
    reads.read.extend(plain.read)
    draft = draft.model_copy(update={"propose": False, "facts": [], "decisions": []})
    memory = load_memory(project_folder)
    checked = _checked(
        draft, reads, memory, 0, "", workspace, services, config, project_folder, plain.turn_id, arabic=arabic
    )
    if checked.note:  # refused: the fixed sentences, saying why the model's wording was not used
        return _with(plain, note=checked.note)
    turn = AgentTurn(
        turn_id=plain.turn_id, understood=checked.understood, result=checked.result,
        sources=tuple(_source_said(s, arabic=arabic) for s in checked.sources), needs=checked.needs, wrote=(),
        next_step=checked.next_step, read=plain.read, unread=(), proposal=None, by_model=True,
    )  # fmt: skip
    _keep(project_folder, run_id, key, turn, draft.model_dump())
    return turn


def _facts(
    services: RunServices, workspace: Workspace, run_id: str, *, arabic: bool
) -> tuple[dict[str, str], AgentTurn]:
    """The run's facts by source name, and the reply in fixed sentences built from the same facts."""
    with closing(runs.open_journal(workspace, run_id)) as journal:
        view = journal.run()
        steps = journal.steps()
        requests = journal.requests()
        approvals = {
            e.payload.request_id for e in journal.events() if isinstance(e.payload, journal_events.ApprovalRequested)
        }
    store = runs.open_store(services, workspace)
    titles = workflow_title(view.workflow)
    title = (titles.title_ar if arabic else titles.title_en) or view.workflow
    latest = {step.path: step for step in steps if not step.path.startswith("@")}  # the last attempt of each step
    done = [s for s in latest.values() if s.status in ("completed", "reconciled")]
    failed = [s for s in latest.values() if s.status == "failed"]
    # open now: listed open by the journal and not answered in it (an answered card is never asked for again)
    waiting = [r for r in requests if r.request_id in view.pending and r.resolution is None]
    running = next((s for s in reversed(list(latest.values())) if s.status == "running"), None)
    doing = _step(view.workflow, running.kind, running.name, arabic=arabic) if running is not None else ""
    journal_key = f"run {run_id} journal"
    lines = [
        f"workflow: {view.workflow} ({titles.title_en or view.workflow})",
        f"status: {view.status}",
        f"steps: {len(done)} completed, {len(failed)} failed, {len(latest)} in all",
    ]
    lines += [f"step {_step(view.workflow, s.kind, s.name, arabic=False)}: {s.status}" for s in latest.values()]
    lines += [f"waiting for the engineer ({_kind(r.request_id, approvals)}): {r.title}" for r in waiting]
    if view.escalation is not None:
        lines.append(f"escalated: {view.escalation.reason}: {view.escalation.detail}")
    facts = {journal_key: "\n".join(lines)}
    counted: list[str] = []
    for step in done:
        if step.result_ref is None:
            continue
        try:
            payload = store.payload(step.result_ref.partition("#")[0])
        except _SKIPPED_ERRORS:
            continue
        counts = _counts(payload)
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)[:RESULT_CHARS]
        name = _step(view.workflow, step.kind, step.name, arabic=False)
        key = f"run {run_id} result {step.path}"
        if sum(len(v) for v in facts.values()) + len(text) > FACT_CHARS:
            break
        facts[key] = f"step: {name}\ncounts: {'; '.join(counts) or 'none'}\nstored: {text}"
        title = _step(view.workflow, step.kind, step.name, arabic=arabic)
        worded = (
            count_line(k, len(v), arabic=arabic) for k, v in sorted(payload.items()) if isinstance(v, list | dict)
        )
        counted += [
            f"{title}: {line}" for line in worded if line is not None
        ]  # each count by its kind, in his language
    status_en, status_ar = _STATUS.get(view.status, (view.status, view.status))
    result = ""  # a run with no steps yet says nothing of steps: never "0 of 0"
    if latest and arabic:
        result = f"اكتملت {len(done)} من {len(latest)} خطوات" + (f"، وفشلت {len(failed)}" if failed else "") + "."
    elif latest:
        result = f"{len(done)} of {len(latest)} steps completed" + (f"; {len(failed)} failed" if failed else "") + "."
    if counted:
        result = "\n".join([result, *counted[:10]]) if result else "\n".join(counted[:10])
    needs = tuple(f"{_KIND[_kind(r.request_id, approvals)][1 if arabic else 0]}: {r.title}" for r in waiting)
    plain = AgentTurn(
        turn_id=f"run:{run_id}",
        understood=f"{title}: {status_ar if arabic else status_en}",
        result=result,
        sources=tuple(_source_said(k, arabic=arabic) for k in facts),
        needs=needs,
        wrote=(),
        next_step=_next(view.status, waiting, view.escalation, doing, arabic=arabic, draft=bool(view.draft)),
        read=tuple(_read_said(line, arabic=arabic) for line in _read_lines(run_id, facts)),
        unread=(),
        proposal=None,
        by_model=False,
    )
    return facts, plain


def _kind(request_id: str, approvals: set[str]) -> str:
    return "approval" if request_id in approvals else "input"


def _step(workflow: str, kind: str, name: str, *, arabic: bool) -> str:
    title = runs.step_title(workflow, kind, name)
    return name if title is None else (title.ar if arabic else title.en)


def _counts(payload: Mapping[str, Any]) -> list[str]:
    """The harness's counts of a stored result: how many items each list (or table) at its top level holds."""
    return [f"{key}: {len(value)}" for key, value in sorted(payload.items()) if isinstance(value, list | dict)]


def _read_lines(run_id: str, facts: Mapping[str, str]) -> list[str]:
    return [f"run {run_id}: journal"] + (
        [f"run {run_id}: results"] if any(k.startswith(f"run {run_id} result ") for k in facts) else []
    )


def _next(
    status: str, waiting: list[Any], escalation: Any, doing: str = "", *, arabic: bool, draft: bool = False
) -> str:
    """The next thing from the journal as it stands now: an open request, else what the run is doing or its end. A
    result that counts only once he approves the calcs it used is said so, in his words (his governance, lane 22)."""
    if waiting:
        return f"أجب عن «{waiting[0].title}» أدناه." if arabic else f"Answer “{waiting[0].title}” below."
    if escalation is not None and "CALC_NOT_APPROVED" in f"{escalation.reason} {escalation.detail}":
        return _UNAPPROVED[1 if arabic else 0]
    if status == "COMPLETED" and draft:
        return _DRAFT[1 if arabic else 0]
    if escalation is not None:
        return "راجع سبب التصعيد أدناه." if arabic else "Look at why the run was escalated, below."
    if status == "FAILED":
        return "راجع الخطوة التي فشلت أدناه." if arabic else "Look at the step that failed, below."
    if status == "COMPLETED":
        return "راجع النتائج أدناه." if arabic else "Review the results below."
    if status == "RUNNING":
        if doing:
            return f"التشغيل يعمل الآن على: {doing}." if arabic else f"The run is now on: {doing}."
        return "التشغيل جارٍ؛ لا شيء ينتظرك الآن." if arabic else "The run goes on; nothing waits for you now."
    return ""


def _with(turn: AgentTurn, *, note: str) -> AgentTurn:
    fields = asdict(turn) | {"note": note, "proposal": turn.proposal}
    return AgentTurn(**fields)


def _ask(built: TurnModel, user: str) -> _Reply:
    async def call() -> _Reply:
        try:
            return await built.agent_turn(_INSTRUCTIONS, user, _Reply, [], max_requests=2)
        finally:
            await built.aclose()

    with ThreadPoolExecutor(max_workers=1) as pool:  # its own event loop, whatever thread the screen calls from
        return pool.submit(asyncio.run, call()).result()


def _kept_file(folder: Path, run_id: str) -> Path:
    return folder / ENG_DIR / "run_replies" / f"{run_id}.json"


def _kept(folder: Path, run_id: str, key: str) -> AgentTurn | None:
    """The worded reply kept for this run state, or None."""
    path = _kept_file(folder, run_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(data, dict) or data.get("key") != key:
        return None
    turn: dict[str, Any] = data["turn"]
    tuples = ("sources", "needs", "wrote", "read", "unread", "to_open")
    fields: dict[str, Any] = {k: tuple(v) if k in tuples else v for k, v in turn.items()}
    return AgentTurn(**fields)


def _keep(folder: Path, run_id: str, key: str, turn: AgentTurn, raw: Mapping[str, Any]) -> None:
    """Keep the worded reply for this run state, and journal it with the model's raw answer."""
    path = _kept_file(folder, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    shown = asdict(turn) | {"proposal": None}
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"key": key, "turn": shown}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
    with path.with_suffix(".jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"key": key, "raw": dict(raw), "reply": shown}, ensure_ascii=False) + "\n")
