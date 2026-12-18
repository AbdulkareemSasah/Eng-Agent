"""The conversation's run setup: what the engineer wrote becomes a workflow and the few questions left to ask.

Purpose (lane 22, decided for v1, owner may change): `propose_run_setup` asks the language-model role, through a
strict output schema, which shipped workflow the engineer's words mean, which of the project folder's model files
they name, and which of the four setup questions (workflow, model file, design basis, mode) it cannot answer. Every
suggested answer comes from the harness, never from the model: the project folder's model files (newest first), the
last run of this project, the template's defaults, and a trial on a copy. The model may only pick from what it is
shown; anything else is dropped. With no language model, local-only settings that exclude it, or an answer that does
not fit the schema, the proposal says why in words and returns every question with its suggestions, so the screen
asks them all. `last_run_settings` reads the last run's settings from its journal.

Units: none. Errors: `RunRefusedError` from `list_workflows`; a provider failure is reported in `note`, never raised.
"""

import asyncio
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from eng_contract.errors import ContractError
from eng_contract.store import Workspace
from pydantic import BaseModel, ConfigDict, Field

from eng_harness.block import WorkflowDef
from eng_harness.cli._config import HarnessConfig
from eng_harness.cli._ref_files import DESIGN_WORKFLOW, REF_SETUP_KEYS, AcceptedDesign, accepted_column_designs
from eng_harness.cli._runlayer import (
    RunServices,
    WorkflowListing,
    list_runs,
    list_workflows,
    load_providers,
    model_file_fields,
    open_journal,
    open_store,
)
from eng_harness.decisions.interfaces import ProviderError
from eng_harness.journal import EventType
from eng_harness.providers._words import refusal_note

type QuestionKey = Literal["workflow", "model_file", "second_model_file", "from_run", "basis", "mode"]
type SuggestionSource = Literal["last run", "template", "project folder", "model", "default"]

KEYS: tuple[QuestionKey, ...] = ("workflow", "model_file", "basis", "mode")
"""The questions every run asks; a workflow in `REF_SETUP_KEYS` also asks its own after `model_file`."""
MODEL_SUFFIXES = (".edb", ".fdb", ".sdb", ".rvt", ".ideacon")
"""The model files a project folder may hold: ETABS, SAFE, SAP2000, Revit and IDEA StatiCa."""
_SKIP_DIRS = frozenset({"runs", ".eng", ".eng-ui", ".git", "__pycache__"})
_MAX_FILES = 20
_MAX_DEPTH = 3
_ARABIC = re.compile(r"[؀-ۿ]")
_TRIAL, _PRODUCTION = "trial", "production"
_MODE_OF_RUN = {"work_on_copy": _TRIAL, "approve_each_write": _PRODUCTION}


@dataclass(frozen=True)
class ProposedSuggestion:
    """One suggested answer and where it comes from; the value is what the answer takes."""

    value: str
    label: str
    source: SuggestionSource


@dataclass(frozen=True)
class ProposedQuestion:
    """One setup question; `answer` is set when the engineer's words, an earlier answer or the model settled it."""

    key: QuestionKey
    prompt: str
    suggestions: tuple[ProposedSuggestion, ...]
    answer: str = ""


@dataclass(frozen=True)
class RunSetupProposal:
    """What the harness proposes: the understood request, the workflow and template, and the four questions."""

    understood: str
    workflow: str
    template: str
    questions: tuple[ProposedQuestion, ...]
    by_model: bool
    note: str = ""


@dataclass(frozen=True)
class LastRunSettings:
    """The settings of the last run of a workflow (or of any workflow), read from its journal."""

    run_id: str
    workflow: str
    template: str
    model_file: str
    mode: str  # the interface's mode: trial or production
    basis: Mapping[str, str] = field(default_factory=dict)
    ended_at: str = ""


class StructuredModel(Protocol):
    """The language-model role's structured call (`providers.LlmProvider.structured`)."""

    async def structured[M: BaseModel](self, system: str, user: str, output: type[M]) -> M: ...

    async def aclose(self) -> None: ...


class _Asked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Literal["workflow", "model_file", "basis", "mode"]
    prompt: str = Field(max_length=300)


class _Proposed(BaseModel):
    """The model's answer: only names it was shown, and the questions it cannot answer from the engineer's words."""

    model_config = ConfigDict(extra="forbid")

    understood: str = Field(max_length=500)
    workflow: str = Field(max_length=100)
    model_file: str = Field(max_length=300)
    questions: list[_Asked] = Field(max_length=4)


_SYSTEM = (
    "You set up an engineering run for a structural engineer. Read what the engineer wrote (Arabic or English), "
    "pick the workflow it means from the list given (its name exactly, or an empty string if none fits), pick the "
    "model file it names from the list given (its path exactly, or an empty string), and list only the setup "
    "questions you cannot answer from the words: workflow, model_file, basis, mode. Write each question's prompt and "
    "'understood' in the engineer's language. Never invent a workflow, a file, a value or an engineering number."
)


def last_run_settings(services: RunServices, workspace: Workspace, workflow: str = "") -> LastRunSettings | None:
    """The settings of the newest readable run of `workflow` (any workflow when empty), or None when there is none."""
    store = open_store(services, workspace)
    for listing in list_runs(workspace):
        view = listing.view
        if view is None or (workflow and view.workflow != workflow):
            continue
        with closing(open_journal(workspace, listing.run_id)) as journal:
            started = next((e.payload for e in journal.events() if e.type is EventType.RUN_STARTED), None)
        if started is None:
            continue
        template, basis = _basis(store, str(getattr(started, "basis_ref", "") or ""))
        return LastRunSettings(
            run_id=listing.run_id,
            workflow=view.workflow,
            template=template,
            model_file=_model_file(services, store, view.workflow, str(getattr(started, "input_ref", "") or "")),
            mode=_MODE_OF_RUN.get(view.mode, _TRIAL),
            basis=basis,
            ended_at=view.ended_at or "",
        )
    return None


def _basis(store: Any, ref: str) -> tuple[str, dict[str, str]]:
    """The template (`name@version`) and the field values of a stored design basis; nothing for no basis."""
    try:
        payload = store.payload(ref)
    except ContractError, KeyError, ValueError:  # an interim or missing basis reference (spec Q23): no basis
        return "", {}
    if not isinstance(payload, dict):
        return "", {}
    template = payload.get("template")
    name = f"{template['name']}@{template['version']}" if isinstance(template, dict) else ""
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    values = {
        path: (row["value"] if isinstance(row["value"], str) else json.dumps(row["value"]))
        for path, row in (fields or {}).items()
        if isinstance(row, dict) and "value" in row
    }
    return name, values


def _model_file(services: RunServices, store: Any, workflow: str, input_ref: str) -> str:
    """The run input's first model-file field, as given."""
    registry = services.workflow_registry
    flow = (
        next((b for b in registry.blocks if isinstance(b, WorkflowDef) and b.name == workflow), None)
        if registry
        else None
    )
    if flow is None:
        return ""
    try:
        given = store.payload(input_ref)
    except ContractError, KeyError, ValueError:
        return ""
    if not isinstance(given, dict):
        return ""
    return next((str(given[name]) for name in model_file_fields(flow) if isinstance(given.get(name), str)), "")


def project_model_files(folder: Path) -> list[str]:
    """The model files under the project folder (three levels deep, run folders left out), newest first."""
    found: list[tuple[float, str]] = []
    base_depth = len(folder.parts)
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and len(Path(root).parts) - base_depth < _MAX_DEPTH]
        for name in files:
            if name.lower().endswith(MODEL_SUFFIXES):
                path = Path(root) / name
                found.append((path.stat().st_mtime, str(path)))
    return [path for _, path in sorted(found, reverse=True)[:_MAX_FILES]]


def propose_run_setup(
    services: RunServices,
    config: HarnessConfig,
    workspace: Workspace,
    text: str,
    answers: Mapping[str, str],
    *,
    model: Callable[[], StructuredModel | str] | None = None,
    project_folder: Path | None = None,
) -> RunSetupProposal:
    """The run setup the engineer's `text` asks for, with `answers` already given kept as they are.

    `model` builds the language-model role or returns why there is none; by default it is built from `[providers]`.
    `project_folder` is where the model files are looked for (the workspace folder when None). A question's `prompt`
    is the model's own words, or "" for the screen's fixed wording of its key.
    """
    arabic = bool(_ARABIC.search(text))
    flows = list_workflows(services)
    files = project_model_files(project_folder or workspace.root)
    built = model() if model is not None else _default_model(services, config)
    if isinstance(built, str):
        return _proposal(flows, files, answers, None, arabic, services, workspace, note=built)
    try:
        said = _ask(built, text, flows, files, answers)
        _record(project_folder, built)
    except ProviderError as error:
        # The note reaches the engineer in the app (the proposal's model_note), so it is worded like the turn's.
        note = refusal_note(error.code, arabic=arabic, effort=_effort_of(services, config, built))
        return _proposal(flows, files, answers, None, arabic, services, workspace, note=note)
    return _proposal(flows, files, answers, said, arabic, services, workspace)


def _effort_of(services: RunServices, config: HarnessConfig, built: object) -> str | None:
    """The configured language-model role's reasoning level: the built provider's, else the config's."""
    effort = getattr(built, "reasoning_effort", None)
    if isinstance(effort, str) and effort:
        return effort
    try:
        llm = load_providers(services, config).llm
    except Exception:  # an unreadable config names no level; the note then stays plain
        return None
    return llm.reasoning_effort if llm is not None else None


def _default_model(services: RunServices, config: HarnessConfig) -> StructuredModel | str:
    from eng_harness.providers import KeyringCredentialStore  # only when a model is asked
    from eng_harness.providers._llm import build_llm_provider

    providers = load_providers(services, config)
    if providers.llm is None:
        return "no language model is set up (Settings, Model providers): the questions are asked in full"
    if config.decisions.local_only and not providers.llm.local:
        return "only models on this computer may be used (local only): the questions are asked in full"
    return build_llm_provider(providers.llm, KeyringCredentialStore())


def _ask(
    built: StructuredModel,
    text: str,
    flows: Sequence[WorkflowListing],
    files: Sequence[str],
    answers: Mapping[str, str],
) -> _Proposed:
    user = json.dumps(
        {
            "engineer_wrote": text,
            "workflows": [
                {"name": f.name, "title": f.title_en, "title_ar": f.title_ar, "purpose": f.purpose_en} for f in flows
            ],
            "model_files": list(files),
            "already_answered": dict(answers),
        },
        ensure_ascii=False,
    )

    async def call() -> _Proposed:
        try:
            return await built.structured(_SYSTEM, user, _Proposed)
        finally:
            await built.aclose()

    with ThreadPoolExecutor(max_workers=1) as pool:  # its own event loop, whatever thread the screen calls from
        return pool.submit(asyncio.run, call()).result()


def _proposal(
    flows: Sequence[WorkflowListing],
    files: Sequence[str],
    answers: Mapping[str, str],
    said: _Proposed | None,
    arabic: bool,
    services: RunServices,
    workspace: Workspace,
    *,
    note: str = "",
) -> RunSetupProposal:
    names = {f.name for f in flows}
    workflow = answers.get("workflow") or (said.workflow if said is not None and said.workflow in names else "")
    last = last_run_settings(services, workspace, workflow) if workflow else last_run_settings(services, workspace)
    extra = REF_SETUP_KEYS.get(workflow, ())
    designs = accepted_column_designs(workspace, open_store(services, workspace)) if "from_run" in extra else []
    model_file = answers.get("model_file") or (said.model_file if said is not None and said.model_file in files else "")
    prompts: dict[str, str] = {q.key: q.prompt for q in said.questions} if said is not None else {}
    asked = {q.key for q in said.questions} if said is not None else set(KEYS)
    settled: dict[QuestionKey, str] = {
        "workflow": workflow,
        "model_file": model_file,
        "second_model_file": answers.get("second_model_file", ""),
        "from_run": answers.get("from_run", ""),
        "basis": answers.get("basis", ""),
        "mode": answers.get("mode", "" if "mode" in asked or not _copy_allowed(flows, workflow) else _TRIAL),
    }
    questions = tuple(
        ProposedQuestion(
            key=key,
            prompt=prompts.get(key, ""),
            suggestions=_suggestions(key, flows, files, last, said, arabic, designs, workflow),
            answer=settled[key],
        )
        for key in (*KEYS[:2], *extra, *KEYS[2:])
    )
    return RunSetupProposal(
        understood=said.understood if said is not None else "",
        workflow=workflow,
        template=answers.get("template") or (last.template if last is not None and last.workflow == workflow else ""),
        questions=questions,
        by_model=said is not None,
        note=note,
    )


def _suggestions(
    key: QuestionKey,
    flows: Sequence[WorkflowListing],
    files: Sequence[str],
    last: LastRunSettings | None,
    said: _Proposed | None,
    arabic: bool,
    designs: Sequence[AcceptedDesign] = (),
    workflow: str = "",
) -> tuple[ProposedSuggestion, ...]:
    found: list[ProposedSuggestion] = []
    if key == "workflow":
        if said is not None and said.workflow in {f.name for f in flows}:
            found.append(ProposedSuggestion(said.workflow, _title(flows, said.workflow, arabic), "model"))
        if last is not None:
            found.append(ProposedSuggestion(last.workflow, _title(flows, last.workflow, arabic), "last run"))
        found += [ProposedSuggestion(f.name, _title(flows, f.name, arabic), "default") for f in flows]
    elif key == "model_file":
        if said is not None and said.model_file in files:
            found.append(ProposedSuggestion(said.model_file, Path(said.model_file).name, "model"))
        if last is not None and last.model_file:
            found.append(ProposedSuggestion(last.model_file, Path(last.model_file).name, "last run"))
        found += [ProposedSuggestion(path, Path(path).name, "project folder") for path in files]
    elif key == "second_model_file":  # the Revit file of a Revit update: the project's Revit files, newest first
        found += [ProposedSuggestion(path, Path(path).name, "project folder") for path in files if _is_revit(path)]
    elif key == "from_run":  # the accepted column designs, newest first, each with its title and date
        title = _title(flows, DESIGN_WORKFLOW, arabic)
        found += [
            ProposedSuggestion(d.run_id, f"{title} · {d.ended_at[:10]}" if d.ended_at else title, "last run")
            for d in designs
        ]
    elif key == "basis":
        if last is not None and last.basis:
            found.append(ProposedSuggestion("last", "قيم آخر تشغيل" if arabic else "The last run's values", "last run"))
        found.append(ProposedSuggestion("template", "قيم القالب" if arabic else "The template's defaults", "template"))
    else:  # only the modes the workflow allows: a workflow that writes only after approval offers no copy
        production = ProposedSuggestion(_PRODUCTION, "تشغيل فعلي" if arabic else "Production", "default")
        if not _copy_allowed(flows, workflow):
            found.append(production)
        else:
            found.append(ProposedSuggestion(_TRIAL, "تجريبي على نسخة" if arabic else "Trial on a copy", "default"))
            if last is not None and last.mode == _PRODUCTION:
                found.append(ProposedSuggestion(_PRODUCTION, production.label, "last run"))
    unique: dict[str, ProposedSuggestion] = {}
    for suggestion in found:
        unique.setdefault(suggestion.value, suggestion)
    return tuple(unique.values())


def _copy_allowed(flows: Sequence[WorkflowListing], name: str) -> bool:
    """Whether the workflow may run on a copy (`work_on_copy`); an unknown workflow or one with no limit may."""
    flow = next((f for f in flows if f.name == name), None)
    return flow is None or not flow.allowed_modes or "work_on_copy" in flow.allowed_modes


def _is_revit(path: str) -> bool:
    return path.lower().endswith(".rvt")


def _title(flows: Sequence[WorkflowListing], name: str, arabic: bool) -> str:
    flow = next((f for f in flows if f.name == name), None)
    if flow is None:
        return name
    return (flow.title_ar if arabic else flow.title_en) or name


__all__ = [
    "KEYS",
    "LastRunSettings",
    "ProposedQuestion",
    "ProposedSuggestion",
    "RunSetupProposal",
    "last_run_settings",
    "project_model_files",
    "propose_run_setup",
]


def _record(project_folder: Path | None, built: object) -> None:
    """The proposal call's own figures in the project's usage ledger (lane 22); a lazy import keeps the cycle out."""
    from eng_harness.agent._usage import record_usage

    record_usage(project_folder, "proposal", "", dict(getattr(built, "last_usage", {}) or {}))
