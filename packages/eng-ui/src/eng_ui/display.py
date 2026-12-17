"""The readable name of a run, workflow, step or project, in the language the interface is shown in.

A run, workflow or step is never listed by its internal name or id (``model_edit_cycle``, a ``run_...`` id): it is
shown by its Arabic title when the interface is Arabic and the title exists, else by its English title, else -- for
a step alone -- by the title it was given. A project is shown by its folder name. A raw id belongs only behind a
Details expander, never in a list, a heading or a menu.
"""

from __future__ import annotations

from eng_ui.context import UiContext
from eng_ui.gateway import Notice, ReconcileQuestion, RunSummary, RunTask, StepView, WorkflowOption
from eng_ui.i18n import Lang
from eng_ui.projects import ProjectView, file_name

# A context, or just its language (the command palette's pure search holds only a translate callable and a language).
LangLike = UiContext | Lang


def _lang(source: LangLike) -> Lang:
    return source.lang if isinstance(source, UiContext) else source


def _run_word(source: LangLike) -> str:
    if isinstance(source, UiContext):
        return source.tr("notices.run")
    return "تشغيل" if source == "ar" else "Run"


def run_title(ctx: LangLike, summary: RunSummary) -> str:
    """The run's readable title: its Arabic workflow title in an Arabic interface, else its English one.

    A title that is only the run's or its workflow's internal id is never shown; the plain word for a run stands in
    its place until the gateway can name the workflow.
    """
    human = summary.title if summary.title and summary.title not in (summary.run_id, summary.workflow_id) else ""
    if _lang(ctx) == "ar":
        return summary.title_ar or summary.title_en or human or _run_word(ctx)
    return summary.title_en or human or summary.title_ar or _run_word(ctx)


def workflow_title(ctx: LangLike, workflow: WorkflowOption) -> str:
    """The workflow's title in the interface's language when the harness gives one, else the title as given."""
    if _lang(ctx) == "ar" and workflow.title_ar:
        return workflow.title_ar
    return workflow.title


def workflow_purpose(ctx: LangLike, workflow: WorkflowOption) -> str:
    """The workflow's one-line purpose in the interface's language when the harness gives one, else as given."""
    if _lang(ctx) == "ar" and workflow.description_ar:
        return workflow.description_ar
    return workflow.description


def step_title(ctx: LangLike, step: StepView) -> str:
    """The workflow's title of the step in the interface's language, else in the other one, else its identifier."""
    first, second = (step.title_ar, step.title_en) if _lang(ctx) == "ar" else (step.title_en, step.title_ar)
    return first or second or step.title


def task_title(ctx: LangLike, task: RunTask) -> str:
    """A plan task's title in the interface's language when the step it follows declares one, else as given."""
    if _lang(ctx) == "ar" and task.title_ar:
        return task.title_ar
    return task.title_en or task.title


def reconcile_title(ctx: LangLike, question: ReconcileQuestion) -> str:
    """The step a reconciliation asks about, named as steps are named; else the question's title as given."""
    if _lang(ctx) == "ar" and question.title_ar:
        return question.title_ar
    return question.title_en or question.title_ar or question.title


def project_title(project: ProjectView) -> str:
    """The project's folder name, else the name it was given."""
    return file_name(project.folder.rstrip("\\/")) or project.name


def notice_run_title(ctx: LangLike, notice: Notice) -> str:
    """The title of the run a notice belongs to, in the interface's language; ``""`` when the notice has no run."""
    if _lang(ctx) == "ar" and notice.run_title_ar:
        return notice.run_title_ar
    return notice.run_title_en or notice.run_title_ar or notice.run_title
