"""Readable titles of the shipped decision points, in English and Arabic (lane 22, decided for v1, owner may change).

Purpose: a decision point declares its title in English in its workflow's `_points` module, which is block code whose
identity is the hash of its module; its Arabic title lives here, beside it, and `runs.point_title` copies both. A point
with no entry here is shown by its declared title.
Units: none. Errors: none.
"""

from eng_harness._step_titles import StepTitle

POINT_TITLES: dict[str, StepTitle] = {
    "column_design_member_action": StepTitle("Action for a reviewed column", "الإجراء لعمود رُوجِع"),
    "column_design_engineer_turn": StepTitle("Engineer turn after the column review", "دور المهندس بعد مراجعة الأعمدة"),
    "column_revit_map_result": StepTitle(
        "Result of the frame and Revit element map", "نتيجة مطابقة الإطارات مع عناصر Revit"
    ),
    "column_revit_readback_result": StepTitle(
        "Read-back of the Revit column types", "قراءة أنواع أعمدة Revit بعد الكتابة"
    ),
    "footing_fix_strategy": StepTitle("Fix strategy of a failing footing", "طريقة معالجة قاعدة غير محققة"),
    "footing_review": StepTitle("Review of the footing schedule", "مراجعة جدول القواعد"),
    "edit_cycle_readback_result": StepTitle(
        "Read-back result of the applied change set", "نتيجة القراءة بعد تطبيق مجموعة التغييرات"
    ),
    "edit_cycle_analysis_messages": StepTitle("Analysis messages of the host", "رسائل التحليل من البرنامج"),
    "edit_cycle_engineer_turn": StepTitle("Engineer turn after the cycle", "دور المهندس بعد الدورة"),
}


def point_title(name: str) -> StepTitle | None:
    """The title of decision point `name` in both languages, or None when none is written here."""
    return POINT_TITLES.get(name)


__all__ = ["POINT_TITLES", "point_title"]
