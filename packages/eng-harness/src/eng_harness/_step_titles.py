"""Readable step titles, English and Arabic, declared per step of the shipped workflows and the test kit.

Purpose: a step is journaled by its kind and name (a tool name, a calc id, an approval kind, an `ask` model, a decision
point, a block name). This table gives each a title in both languages, written here and copied by `runs.step_title`,
never generated. A step with no title here is shown by its name. Kept out of the workflow modules on purpose: a block's
identity is the hash of its module, so titles live beside the steps, not in the block code.

Decided for v1 (lane 22, owner may change): one table for the steps the workflows share, and a table per workflow
that overrides it where a workflow names a step differently.
Units: none. Errors: none.
"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class StepTitle:
    """A step's readable title in English and in Arabic."""

    en: str
    ar: str


def _t(en: str, ar: str) -> StepTitle:
    return StepTitle(en, ar)


_COMMON: Mapping[tuple[str, str], StepTitle] = {
    # approvals
    ("approve", "change_set"): _t("Approve the change set", "الموافقة على مجموعة التعديلات"),
    ("approve", "promotion"): _t("Approve the promotion over the original", "الموافقة على ترقية النسخة فوق الأصل"),
    ("approve", "sign_off"): _t("Sign off the run", "توقيع التشغيل"),
    ("approve", "info"): _t("Acknowledge", "إقرار"),
    ("promote", "file_copy"): _t("Promote the accepted revision", "ترقية النسخة المقبولة"),
    # engine reads and inserted steps
    ("read", "read"): _t("Read a stored result", "قراءة نتيجة محفوظة"),
    ("read", "units"): _t("Read the model units", "قراءة وحدات النموذج"),
    ("read", "model_state"): _t("Read the model state", "قراءة حالة النموذج"),
    ("read", "check_model"): _t("Check the model", "فحص النموذج"),
    ("read", "save"): _t("Save the model", "حفظ النموذج"),
    ("read", "working_copy"): _t("Open a working copy", "فتح نسخة عمل"),
    ("decide_many", "decide_many"): _t("Decide several points", "اتخاذ عدة قرارات"),
    # blocks
    ("block", "read_state"): _t("Read the model", "قراءة النموذج"),
    ("block", "obtain_change_set"): _t("Prepare the change set", "إعداد مجموعة التعديلات"),
    ("block", "apply_change_set"): _t("Apply the change set", "تطبيق مجموعة التعديلات"),
    ("block", "edit_cycle_once"): _t("One edit cycle", "دورة تعديل واحدة"),
    ("block", "run_and_summarize"): _t("Analyse, design and summarise", "التحليل والتصميم والتلخيص"),
    ("block", "engineer_turn_only"): _t("Engineer's turn", "دور المهندس"),
    ("block", "promote_revision"): _t("Promote the accepted revision", "ترقية النسخة المقبولة"),
    ("block", "sign_off_run"): _t("Sign off", "التوقيع"),
    ("block", "finish"): _t("Promote and sign off", "الترقية والتوقيع"),
    ("block", "design_isolated_footing"): _t("Design the isolated footings", "تصميم القواعد المنفصلة"),
    ("block", "footing_safe_cross_check"): _t("SAFE cross-check", "التحقق المقابل في SAFE"),
    ("block", "column_cycle_once"): _t("One column design cycle", "دورة تصميم أعمدة واحدة"),
    ("block", "propose_and_apply"): _t("Propose and apply sections", "اقتراح المقاطع وتطبيقها"),
    # questions to the engineer
    ("ask", "ChangeSetRequest"): _t("Describe the change", "وصف التعديل المطلوب"),
    ("ask", "FootingCases"): _t("Choose the load cases", "اختيار حالات التحميل"),
    ("ask", "ScopeAnswer"): _t("Choose the columns", "اختيار الأعمدة"),
    ("ask", "LayoutsAnswer"): _t("Give the column layouts", "إدخال تسليح الأعمدة"),
    ("ask", "ProposalsAnswer"): _t("Choose the proposed sections", "اختيار المقاطع المقترحة"),
    # decision points
    ("decide", "edit_cycle_readback_result"): _t("Review the read-back", "مراجعة القراءة الراجعة"),
    ("decide", "edit_cycle_analysis_messages"): _t("Review the analysis messages", "مراجعة رسائل التحليل"),
    ("decide", "edit_cycle_engineer_turn"): _t("Engineer's turn", "دور المهندس"),
    ("decide", "footing_review"): _t("Review the footing design", "مراجعة تصميم القواعد"),
    ("decide", "column_design_engineer_turn"): _t("Engineer's turn", "دور المهندس"),
    ("decide", "column_design_member_action"): _t("Choose an action per column", "اختيار إجراء لكل عمود"),
    ("decide", "column_revit_map_result"): _t("Review the ETABS to Revit map", "مراجعة المطابقة بين ETABS وRevit"),
    ("decide", "column_revit_readback_result"): _t("Review the Revit read-back", "مراجعة القراءة الراجعة من Revit"),
    # calcs
    ("calc", "harness.model_diff"): _t("Compare model states", "مقارنة حالات النموذج"),
    ("calc", "harness.model_fingerprint"): _t("Fingerprint the model", "بصمة النموذج"),
    ("calc", "harness.change_set_check"): _t("Check the change set", "فحص مجموعة التعديلات"),
    ("calc", "harness.expected_effects"): _t("Expected effects of the change", "الآثار المتوقعة للتعديل"),
    ("calc", "harness.readback_check"): _t("Check the read-back", "فحص القراءة الراجعة"),
    ("calc", "harness.analysis_summary"): _t("Summarise the analysis", "تلخيص التحليل"),
    ("calc", "harness.host_design_verdicts"): _t("Collect the design checks", "جمع تحققات التصميم"),
    ("calc", "harness.design_summary"): _t("Summarise the design", "تلخيص التصميم"),
    ("calc", "harness.footing_subjects"): _t("List the footings", "حصر القواعد"),
    ("calc", "harness.footing_plan_size"): _t("Size the footings in plan", "تحديد أبعاد القواعد"),
    ("calc", "harness.footing_layout"): _t("Lay out the reinforcement", "توزيع التسليح"),
    ("calc", "harness.footing_resize"): _t("Resize the footings", "إعادة تحديد أبعاد القواعد"),
    ("calc", "harness.footing_status"): _t("Footing status", "حالة القواعد"),
    ("calc", "harness.footing_schedule"): _t("Footing schedule", "جدول القواعد"),
    ("calc", "harness.footing_rows_subjects"): _t("Schedule rows: footings", "صفوف الجدول: القواعد"),
    ("calc", "harness.footing_rows_dims"): _t("Schedule rows: dimensions", "صفوف الجدول: الأبعاد"),
    ("calc", "harness.footing_rows_design"): _t("Schedule rows: design", "صفوف الجدول: التصميم"),
    ("calc", "harness.footing_rows_status"): _t("Schedule rows: status", "صفوف الجدول: الحالة"),
    ("calc", "harness.reactions_to_joint_loads"): _t("Reactions to joint loads", "تحويل ردود الأفعال إلى أحمال نقاط"),
    ("calc", "harness.safe_equilibrium"): _t("Check the SAFE equilibrium", "التحقق من الاتزان في SAFE"),
    ("calc", "harness.column_select"): _t("Select the columns", "اختيار الأعمدة"),
    ("calc", "harness.column_demands"): _t("Column demands", "القوى المؤثرة على الأعمدة"),
    ("calc", "harness.column_review"): _t("Review the columns", "مراجعة الأعمدة"),
    ("calc", "harness.column_section_match"): _t("Match the column sections", "مطابقة مقاطع الأعمدة"),
    ("calc", "harness.column_change_set"): _t("Column change set", "مجموعة تعديلات الأعمدة"),
    ("calc", "harness.column_design_record"): _t("Record the column design", "تسجيل تصميم الأعمدة"),
    ("calc", "harness.section_round"): _t("Round the section sizes", "تقريب أبعاد المقاطع"),
    ("calc", "harness.frame_element_map"): _t("Map ETABS frames to Revit elements", "مطابقة عناصر ETABS مع Revit"),
    ("calc", "harness.revit_column_update"): _t("Plan the Revit column update", "خطة تحديث أعمدة Revit"),
    ("calc", "harness.revit_column_readback"): _t("Check the Revit read-back", "فحص القراءة الراجعة من Revit"),
    ("calc", "aci318_14:aci318_14.13_3_1_1.bearing_pressure_service"): _t(
        "Bearing pressure under service loads (ACI 318-14 13.3.1.1)",
        "إجهاد التربة تحت أحمال التشغيل (ACI 318-14 13.3.1.1)",
    ),
    ("calc", "aci318_14:aci318_14.13_2_7_1.flexure_at_column_face"): _t(
        "Flexure at the column face (ACI 318-14 13.2.7.1)", "الانحناء عند وجه العمود (ACI 318-14 13.2.7.1)"
    ),
    ("calc", "aci318_14:aci318_14.22_5_5_1.one_way_shear"): _t(
        "One-way shear (ACI 318-14 22.5.5.1)", "القص في اتجاه واحد (ACI 318-14 22.5.5.1)"
    ),
    ("calc", "aci318_14:aci318_14.22_6_5_2.punching_shear"): _t(
        "Punching shear (ACI 318-14 22.6.5.2)", "قص الاختراق (ACI 318-14 22.6.5.2)"
    ),
    ("calc", "aci318_14:aci318_14.25_4_2_3.development_length_bottom_bars"): _t(
        "Development length of the bottom bars (ACI 318-14 25.4.2.3)", "طول التثبيت للحديد السفلي (ACI 318-14 25.4.2.3)"
    ),
    ("calc", "aci318_14:aci318_14.8_6_1_1.min_flexural_reinforcement"): _t(
        "Minimum flexural reinforcement (ACI 318-14 8.6.1.1)", "أقل تسليح للانحناء (ACI 318-14 8.6.1.1)"
    ),
    # host tools
    ("tool", "csi_open_model"): _t("Open the model", "فتح النموذج"),
    ("tool", "csi_read_model_state"): _t("Read the model", "قراءة النموذج"),
    ("tool", "csi_assign_frame_section"): _t("Assign frame sections", "تعيين مقاطع العناصر الإطارية"),
    ("tool", "csi_assign_area_section"): _t("Assign area sections", "تعيين مقاطع العناصر المساحية"),
    ("tool", "csi_save_model"): _t("Save the model", "حفظ النموذج"),
    ("tool", "csi_run_analysis"): _t("Run the analysis", "تشغيل التحليل"),
    ("tool", "csi_design_run"): _t("Run the design", "تشغيل التصميم"),
    ("tool", "csi_read_analysis_messages"): _t("Read the analysis messages", "قراءة رسائل التحليل"),
    ("tool", "csi_results_story_drifts"): _t("Read the story drifts", "قراءة انحرافات الأدوار"),
    ("tool", "csi_design_results"): _t("Read the design results", "قراءة نتائج التصميم"),
    ("tool", "etabs_read_model_state"): _t("Read the ETABS model", "قراءة نموذج ETABS"),
    ("tool", "etabs_get_analysis_status"): _t("Check the ETABS analysis", "فحص حالة تحليل ETABS"),
    ("tool", "etabs_get_joint_reactions"): _t("Read the joint reactions", "قراءة ردود أفعال الركائز"),
    ("tool", "etabs_get_frame_forces"): _t("Read the column forces", "قراءة قوى الأعمدة"),
    ("tool", "etabs_delete_analysis_results"): _t("Clear the analysis results", "حذف نتائج التحليل"),
    ("tool", "etabs_save_model"): _t("Save the ETABS model", "حفظ نموذج ETABS"),
    ("tool", "safe_read_model_state"): _t("Read the SAFE model", "قراءة نموذج SAFE"),
    ("tool", "safe_assign_joint_loads"): _t("Assign the joint loads in SAFE", "تعيين أحمال النقاط في SAFE"),
    ("tool", "safe_define_load_combinations"): _t("Define the SAFE load combinations", "تعريف تراكيب الأحمال في SAFE"),
    ("tool", "safe_save_model"): _t("Save the SAFE model", "حفظ نموذج SAFE"),
    ("tool", "safe_run_analysis"): _t("Run the SAFE analysis", "تشغيل تحليل SAFE"),
    ("tool", "safe_get_analysis_status"): _t("Check the SAFE analysis", "فحص حالة تحليل SAFE"),
    ("tool", "safe_get_soil_pressures"): _t("Read the soil pressures", "قراءة إجهادات التربة"),
    ("tool", "safe_get_base_reactions"): _t("Read the base reactions", "قراءة ردود الأفعال عند القاعدة"),
    ("tool", "revit_open_model"): _t("Open the Revit model", "فتح نموذج Revit"),
    ("tool", "revit_read_model_state"): _t("Read the Revit model", "قراءة نموذج Revit"),
    ("tool", "revit_duplicate_family_type"): _t("Create the new column types", "إنشاء أنواع الأعمدة الجديدة"),
    ("tool", "revit_change_element_type"): _t("Change the column types", "تغيير أنواع الأعمدة"),
    ("tool", "revit_set_type_parameter_values"): _t("Set the type dimensions", "ضبط أبعاد الأنواع"),
}

_BY_WORKFLOW: Mapping[str, Mapping[tuple[str, str], StepTitle]] = {
    "testing_kit": {
        ("approve", "change_set"): _t("Test kit: approve", "عدة الاختبار: موافقة"),
        ("ask", "KitValues"): _t("Test kit: give a label", "عدة الاختبار: إدخال تسمية"),
        ("approve", "sign_off"): _t("Test kit: sign off", "عدة الاختبار: التوقيع"),
    },
}


def step_title(workflow: str, kind: str, name: str) -> StepTitle | None:
    """The title declared for a step of `workflow` by its journaled kind and name, or `None` when none is declared."""
    key = (kind, name)
    return _BY_WORKFLOW.get(workflow, {}).get(key) or _COMMON.get(key)


__all__ = ["StepTitle", "step_title"]
