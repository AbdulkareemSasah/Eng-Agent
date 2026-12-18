"""Each shipped workflow's title and one-line purpose, in English and Arabic, for the New run screen.

Purpose: written here beside the workflows (not in their modules: a block's identity is the hash of its module) and
copied by `runs.list_workflows`, never generated. The Arabic follows the glossary in packages/eng-ui/HANDOFF.md
(تشغيل, موافقة, توقيع, تحقق, أساس التصميم, ملف النموذج, النموذج). A workflow not listed here has empty titles and the
screen shows its name. Decided for v1 (lane 22), owner may change.
Units: none. Errors: none.
"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowTitle:
    """A workflow's title and one-line purpose in English and in Arabic."""

    title_en: str
    title_ar: str
    purpose_en: str
    purpose_ar: str


_TITLES: Mapping[str, WorkflowTitle] = {
    "model_edit_cycle": WorkflowTitle(
        "Edit a model",
        "تعديل النموذج",
        "Change an existing ETABS model on a working copy, with your approval before each write, then read it back "
        "and analyse it.",
        "تعديل نموذج ETABS قائم على نسخة عمل، بموافقتك قبل كل كتابة، ثم القراءة الراجعة والتحليل.",
    ),
    "column_design": WorkflowTitle(
        "Column design",
        "تصميم الأعمدة",
        "Review and design the selected ETABS columns: their forces, the design checks and your decision.",
        "مراجعة الأعمدة المختارة في ETABS وتصميمها: القوى وتحققات التصميم وقرارك.",
    ),
    "column_revit_update": WorkflowTitle(
        "Update Revit columns",
        "تحديث أعمدة Revit",
        "Bring the Revit column types in line with an accepted column design, then read them back.",
        "مطابقة أنواع الأعمدة في Revit مع تصميم أعمدة مقبول، ثم القراءة الراجعة.",
    ),
    "isolated_footing_design": WorkflowTitle(
        "Isolated footing design",
        "تصميم القواعد المنفصلة",
        "Size and check the isolated footings under the columns of an analysed ETABS model, and make the footing "
        "schedule.",
        "تحديد أبعاد القواعد المنفصلة تحت أعمدة نموذج ETABS محلَّل والتحقق منها، وإعداد جدول القواعد.",
    ),
    "read_model_state": WorkflowTitle(
        "Read a model",
        "قراءة النموذج",
        "Read a model's state through its program on a working copy; nothing is written.",
        "قراءة حالة النموذج عبر برنامجه على نسخة عمل؛ دون أي كتابة.",
    ),
    "testing_kit": WorkflowTitle(
        "Test kit",
        "عدة الاختبار",
        "A test run with no program: an approval, a data request and a sign-off; never an engineering result.",
        "تشغيل اختباري بلا برنامج: موافقة وطلب بيانات وتوقيع؛ وليس نتيجة هندسية أبدًا.",
    ),
}

_NONE = WorkflowTitle("", "", "", "")


def workflow_title(name: str) -> WorkflowTitle:
    """The declared title and purpose of workflow `name`, or empty strings when none is declared."""
    return _TITLES.get(name, _NONE)


__all__ = ["WorkflowTitle", "workflow_title"]
