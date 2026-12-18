"""The app's own questions for a run, asked in the conversation when no language model reads the message.

Purpose: from the answers given so far, list what a run still needs (workflow, model file, design basis, write mode),
each with suggested answers taken only from what exists: the shipped workflows, this project's last run, the model
files in the project folder (newest first), the template's defaults, and the run modes the gateway accepts. Nothing
is guessed from the message's words; a language model does that in the harness (`propose_run` by_model True).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from eng_ui.gateway import (
    SETUP_KEYS,
    WORKFLOW_SETUP_KEYS,
    LastRun,
    PermissionMode,
    RunProposal,
    SetupQuestion,
    Suggestion,
    WorkflowOption,
)

MODEL_SUFFIXES = (".edb", ".fdb", ".sdb", ".rvt", ".dxf")
MAX_FILES = 8


def model_files_in(folder: str, limit: int = MAX_FILES) -> list[str]:
    """Model files in the folder and its direct subfolders, newest first; an unreadable folder gives none."""
    root = Path(folder) if folder else None
    if root is None or not root.is_dir():
        return []
    found: list[tuple[float, str]] = []
    try:
        candidates = [*root.iterdir()]
        for sub in [p for p in candidates if p.is_dir()]:
            try:
                candidates.extend(sub.iterdir())
            except OSError:
                continue
    except OSError:
        return []
    for path in candidates:
        if path.is_file() and path.suffix.lower() in MODEL_SUFFIXES:
            try:
                found.append((path.stat().st_mtime, str(path)))
            except OSError:
                continue
    found.sort(reverse=True)
    return [p for _, p in found[:limit]]


def fixed_proposal(
    answers: Mapping[str, str],
    *,
    workflows: Sequence[WorkflowOption],
    model_files: Sequence[str],
    last: LastRun | None,
    modes: Sequence[PermissionMode],
    model_note: str = "",
    designs: Sequence[Suggestion] = (),
) -> RunProposal:
    """What is still unknown after these answers, with the suggestions the app can name without a model."""
    workflow_id = answers.get("workflow", "")
    known = {w.workflow_id: w for w in workflows}
    questions: list[SetupQuestion] = []
    if workflow_id not in known:
        workflow_id = ""
        offered: list[Suggestion] = []
        if last is not None and last.workflow_id in known:
            offered.append(Suggestion(last.workflow_id, known[last.workflow_id].title, "last run"))
        offered += [
            Suggestion(w.workflow_id, w.title, "default") for w in workflows if not _has(offered, w.workflow_id)
        ]
        questions.append(SetupQuestion("workflow", "", tuple(offered)))
    if not answers.get("model_file"):
        files: list[Suggestion] = []
        if last is not None and last.model_file:
            files.append(Suggestion(last.model_file, _name(last.model_file), "last run"))
        files += [Suggestion(f, _name(f), "project folder") for f in model_files if not _has(files, f)]
        questions.append(SetupQuestion("model_file", "", tuple(files)))
    for key in WORKFLOW_SETUP_KEYS.get(workflow_id, ()):  # the Revit update's Revit file and column design
        if answers.get(key):
            continue
        if key == "second_model_file":
            offered_files = [
                Suggestion(f, _name(f), "project folder") for f in model_files if f.lower().endswith(".rvt")
            ]
            questions.append(SetupQuestion(key, "", tuple(offered_files)))
        else:
            questions.append(SetupQuestion(key, "", tuple(designs)))
    if not answers.get("basis"):
        bases: list[Suggestion] = []
        if last is not None and last.basis and (not workflow_id or last.workflow_id == workflow_id):
            bases.append(Suggestion("last", "same as last time", "last run"))
        bases.append(Suggestion("template", "the template's defaults", "template"))
        questions.append(SetupQuestion("basis", "", tuple(bases)))
    if not answers.get("mode"):
        ordered = sorted(modes, key=lambda m: m is not PermissionMode.TRIAL)  # a copy of the file first
        questions.append(SetupQuestion("mode", "", tuple(Suggestion(m.value, m.value, "default") for m in ordered)))
    template_id = known[workflow_id].template_id if workflow_id else ""
    if workflow_id and last is not None and last.workflow_id == workflow_id and last.template_id:
        template_id = last.template_id
    settled = {key: answers[key] for key in SETUP_KEYS if answers.get(key) and (key != "workflow" or workflow_id)}
    return RunProposal(
        "", workflow_id, template_id, tuple(questions), by_model=False, model_note=model_note, settled=settled
    )


def _has(offered: Sequence[Suggestion], value: str) -> bool:
    return any(s.value == value for s in offered)


def _name(path: str) -> str:
    return Path(path).name or path
