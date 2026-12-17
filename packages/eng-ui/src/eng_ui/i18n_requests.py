"""Arabic beside the harness's English for what a run asks the engineer (lane 22, decided for v1, owner may change).

Purpose: the shipped workflows and the engine word their data requests, approvals and decision cards in English (titles,
questions, field names, option values, state names). The engineer reads them in Arabic: this table, keyed by the exact
English the harness sends, read from the workflows' source, gives the Arabic. Answer values are never changed: only
what is shown. Anything not in the table is shown as the harness sent it.
Units: none.
"""

import re

from eng_ui.i18n_setup import Lang

TEXTS: dict[str, str] = {
    # data requests (`ctx.ask` titles)
    "Column scope": "نطاق الأعمدة",
    "Column layouts": "تسليح الأعمدة",
    "Column proposals": "مقاطع الأعمدة المقترحة",
    "Footing cases and early dimensions": "حالات التحميل للقواعد والأبعاد الأولية",
    "Change set": "مجموعة التغييرات",
    # approvals (`ctx.approve` titles)
    "Revit column update": "تحديث أعمدة Revit",
    "Sign off the Revit column update": "اعتماد تحديث أعمدة Revit",
    "SAFE cross-check: write column loads and combinations, save and analyse": (
        "تحقق SAFE: كتابة أحمال الأعمدة وتراكيبها ثم الحفظ والتحليل"
    ),
    "Sign off the footing design": "اعتماد تصميم القواعد",
    "Promote the accepted revision": "اعتماد النسخة المقبولة نسخةً رئيسية",
    "Sign off the run": "اعتماد التشغيل",
    # the engine's own questions and labels
    "How should the run go on": "كيف يكمل التشغيل؟",
    "What happened to the write": "ماذا حدث للكتابة؟",
    "What to do with the model": "ماذا أفعل بالنموذج؟",
    "Why the run stopped": "لماذا توقف التشغيل",
    "What was found": "ما وُجد",
    "Decision model suggestion, in shadow (not used)": "اقتراح نموذج القرار، في وضع الظل (غير مستخدم)",
    # decision points (the card's question is the point's title)
    "Action for a reviewed column": "الإجراء لعمود رُوجِع",
    "Engineer turn after the column review": "دور المهندس بعد مراجعة الأعمدة",
    "Result of the frame and Revit element map": "نتيجة مطابقة الإطارات مع عناصر Revit",
    "Read-back of the Revit column types": "قراءة أنواع أعمدة Revit بعد الكتابة",
    "Fix strategy of a failing footing": "طريقة معالجة قاعدة غير محققة",
    "Review of the footing schedule": "مراجعة جدول القواعد",
    "Read-back result of the applied change set": "نتيجة القراءة بعد تطبيق مجموعة التغييرات",
    "Analysis messages of the host": "رسائل التحليل من البرنامج",
    "Engineer turn after the cycle": "دور المهندس بعد الدورة",
}

# The design basis fields the shipped workflows declare (FieldSpec labels), as the summary and setup list them.
BASIS_LABELS: dict[str, str] = {
    "Code pack of the checks": "حزمة الكود للفحوص",
    "Seismic design category": "فئة التصميم الزلزالي",
    "Whether a special seismic system is used": "هل يُستخدم نظام زلزالي خاص",
    "Allowable bearing pressure": "إجهاد التحمل المسموح للتربة",
    "Whether the allowable pressure is gross or net": "هل الإجهاد المسموح إجمالي أم صافٍ",
    "Unit weight of the soil above the footing": "وزن وحدة الحجم للتربة فوق القاعدة",
    "Depth of soil above the footing": "عمق التربة فوق القاعدة",
    "Surcharge on the soil above the footing": "الحمل الإضافي على التربة فوق القاعدة",
    "Unit weight of concrete": "وزن وحدة الحجم للخرسانة",
    "Concrete compressive strength": "مقاومة الخرسانة للضغط",
    "Reinforcement yield strength": "إجهاد الخضوع لحديد التسليح",
    "Concrete class": "رتبة الخرسانة",
    "Rebar coating": "طلاء حديد التسليح",
    "Concrete cover of footings": "الغطاء الخرساني للقواعد",
    "Limit of the host design ratio": "حد نسبة التصميم في البرنامج",
    "Smallest accepted plan size": "أصغر بُعد مقبول للمسقط",
    "Largest accepted plan size": "أكبر بُعد مقبول للمسقط",
    "Plan size increment": "خطوة زيادة بُعد المسقط",
    "Footing plan shape": "شكل مسقط القاعدة",
    "Smallest accepted footing depth": "أصغر سماكة مقبولة للقاعدة",
    "Largest accepted footing depth": "أكبر سماكة مقبولة للقاعدة",
    "Footing depth increment": "خطوة زيادة سماكة القاعدة",
    "Reaction point of the footing": "نقطة رد الفعل للقاعدة",
    "Smallest accepted clear distance": "أصغر مسافة صافية مقبولة",
    "Bar diameter": "قطر السيخ",
    "Largest accepted bar spacing": "أكبر تباعد مقبول للأسياخ",
    "Smallest accepted bar spacing": "أصغر تباعد مقبول للأسياخ",
    "Bar spacing increment": "خطوة تغيير تباعد الأسياخ",
    "Bottom reinforcement layer": "طبقة التسليح السفلية",
    "Comparison tolerance of angles": "تفاوت المقارنة للزوايا",
    "Comparison tolerance of lengths": "تفاوت المقارنة للأطوال",
    "Relative tolerance of the equilibrium check": "التفاوت النسبي لفحص الاتزان",
    "Sizing rounds before the run stops": "جولات التحجيم قبل أن يتوقف التشغيل",
    "Attempts to name existing load cases": "محاولات تسمية حالات تحميل موجودة",
    "SAFE cross-check": "التحقق المتقاطع في SAFE",
    "Comparison tolerance of stresses": "تفاوت المقارنة للإجهادات",
    "Comparison tolerance of unit weights": "تفاوت المقارنة لأوزان وحدة الحجم",
    "Comparison tolerance of line loads": "تفاوت المقارنة للأحمال الخطية",
    "Comparison tolerance of area loads": "تفاوت المقارنة للأحمال المساحية",
    "Comparison tolerance of dimensionless values": "تفاوت المقارنة للقيم اللابعدية",
    "Relative tolerance of the host read-back check": "التفاوت النسبي لفحص القراءة من البرنامج",
    "Rows of the design summary": "صفوف ملخص التصميم",
    "Limit of the story drift ratio": "حد نسبة انجراف الطابق",
    "Smallest accepted thickness": "أصغر سماكة مقبولة",
    "Largest accepted thickness": "أكبر سماكة مقبولة",
    "Smallest accepted line load": "أصغر حمل خطي مقبول",
    "Largest accepted line load": "أكبر حمل خطي مقبول",
    "Smallest accepted area load": "أصغر حمل مساحي مقبول",
    "Largest accepted area load": "أكبر حمل مساحي مقبول",
    "Smallest accepted self-weight multiplier or combination scale": "أصغر معامل مقبول للوزن الذاتي أو لمعامل التركيب",
    "Largest accepted self-weight multiplier or combination scale": "أكبر معامل مقبول للوزن الذاتي أو لمعامل التركيب",
    "Designs the host runs": "التصاميم التي يشغّلها البرنامج",
    "Edit cycles before the run stops": "دورات التعديل قبل أن يتوقف التشغيل",
    "Attempts to obtain a valid change set": "محاولات الحصول على مجموعة تغييرات صالحة",
    "Returns to the model read after a voided approval": "مرات العودة إلى قراءة النموذج بعد إلغاء موافقة",
    "Effective length factor of columns": "معامل الطول الفعال للأعمدة",
    "Section size increment": "خطوة زيادة أبعاد المقطع",
    "Section rounding direction": "اتجاه تقريب المقطع",
    "Attempts to obtain valid column scope and layout answers": (
        "محاولات الحصول على إجابات صالحة لنطاق الأعمدة وتسليحها"
    ),
    "ETABS to Revit mapping offset in x": "إزاحة المطابقة من ETABS إلى Revit في x",
    "ETABS to Revit mapping offset in y": "إزاحة المطابقة من ETABS إلى Revit في y",
    "ETABS to Revit mapping offset in z": "إزاحة المطابقة من ETABS إلى Revit في z",
}
TEXTS.update(BASIS_LABELS)

PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Dimensions for footing (.+)"), "أبعاد القاعدة {0}"),
    (re.compile(r"Change set \((.+)\)"), "مجموعة التغييرات ({0})"),
    (
        re.compile(r"Change set: the check (.+) refused the previous one"),
        "مجموعة التغييرات: رفض الفحص {0} المجموعة السابقة",
    ),
    (re.compile(r"The run stopped \((.+)\)"), "توقف التشغيل ({0})"),
    (re.compile(r"(\d+) decisions"), "{0} قرارات"),
    (re.compile(r"missing required basis fields: (.+)"), "حقول أساس التصميم المطلوبة الناقصة: {0}"),
)

WORDS: dict[str, str] = {
    # data-request fields
    "scope": "النطاق",
    "layouts": "التسليح",
    "proposals": "المقترحات",
    "service_cases": "حالات الخدمة",
    "factored_cases": "الحالات المصعّدة",
    "L": "طول القاعدة L",
    "h": "سماكة القاعدة h",
    "s": "تباعد الأسياخ s",
    "change_set": "مجموعة التغييرات",
    "next": "المتابعة",
    "outcome": "النتيجة",
    "state": "حالة النموذج",
    # decision options and the engine's options
    "accept": "قبول",
    "revise": "مراجعة",
    "hand_edit": "تعديل يدوي",
    "keep": "إبقاء",
    "change_section": "تغيير المقطع",
    "refer_to_engineer": "إحالة إلى المهندس",
    "continue_matched": "المتابعة بالمطابق",
    "stop": "إيقاف",
    "abandon": "التخلي عن التشغيل",
    "enlarge_plan": "تكبير المسقط",
    "increase_depth": "زيادة السماكة",
    "reduce_bar_spacing": "تقليل تباعد الأسياخ",
    "combine_with_neighbor": "دمج مع القاعدة المجاورة",
    "ask_engineer": "سؤال المهندس",
    "reject": "رفض",
    "continue": "متابعة",
    "stop_cycle": "إيقاف الدورة",
    "restore_previous": "استعادة السابق",
    "restore": "استعادة آخر حفظ",
    "applied": "طُبّقت",
    "not_applied": "لم تُطبّق",
    "more_edits": "تعديلات أخرى",
    # decision state values
    "none": "لا شيء",
    "matched": "مطابق",
    "no_section_in_model": "لا مقطع في النموذج",
    "ambiguous": "ملتبس",
    "readback": "القراءة بعد الكتابة",
    "model_changed_during_apply": "تغيّر النموذج أثناء التطبيق",
    "check_model_failed": "فشل فحص النموذج",
    # decision states, as the card lists them
    "status": "الحالة",
    "host_status": "حالة البرنامج",
    "code_status": "حالة الكود",
    "has_not_checked": "يوجد ما لم يُفحص",
    "proposal": "المقترح",
    "refs": "المراجع",
    "review_status": "حالة المراجعة",
    "readback_status": "حالة القراءة بعد الكتابة",
    "counts": "الأعداد",
    "has_ambiguous": "يوجد التباس",
    "has_unmatched_frames": "توجد إطارات بلا مقابل",
    "has_conflicts": "يوجد تعارض",
    "complete": "مكتمل",
    "issues": "المشكلات",
    "bearing": "التحمل",
    "one_way_shear": "القص أحادي الاتجاه",
    "punching": "الاختراق",
    "flexure": "الانعطاف",
    "min_steel": "الحد الأدنى للتسليح",
    "development": "طول التثبيت",
    "plan_at_max": "المسقط عند الحد الأقصى",
    "depth_at_max": "السماكة عند الحد الأقصى",
    "spacing_at_min": "التباعد عند الحد الأدنى",
    "hand_sized": "مقاس يدويًا",
    "has_mismatch": "يوجد اختلاف",
    "has_missing": "يوجد نقص",
    "has_unexpected": "يوجد غير متوقع",
    "has_not_read": "يوجد ما لم يُقرأ",
    "reason": "السبب",
    "has_errors": "توجد أخطاء",
    "has_unclassified": "يوجد غير مصنَّف",
    "drift_status": "حالة الانجراف",
    "analysis_status": "حالة التحليل",
    "design_status": "حالة التصميم",
}
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)*")


def shown(text: str, lang: Lang) -> str:
    """What the engineer reads for a harness text: in Arabic when the table has it, else the text as sent."""
    if lang != "ar" or not text:
        return text
    plain = text.strip()
    if plain in TEXTS:
        return TEXTS[plain]
    for pattern, form in PATTERNS:
        match = pattern.fullmatch(plain)
        if match is not None:
            return form.format(*match.groups())
    if _KEY.fullmatch(plain):  # a field, option or state name, dotted for a nested one
        parts = [WORDS.get(part, part) for part in plain.split(".")]
        if any(part in WORDS for part in plain.split(".")):
            return " / ".join(parts)
    return text
