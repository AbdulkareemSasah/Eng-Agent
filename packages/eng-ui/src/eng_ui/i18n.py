"""Interface labels in Arabic (default, right to left) and English. Data shown from the harness is not translated."""

from __future__ import annotations

from typing import Literal

Lang = Literal["ar", "en"]
LANGS: tuple[Lang, ...] = ("ar", "en")

LABELS: dict[str, dict[Lang, str]] = {
    "app.title": {"ar": "منصة الوكيل الهندسي", "en": "Eng-Agent"},
    "demo.banner": {
        "ar": "بيانات تجريبية: الواجهة غير مربوطة بالمحرك بعد",
        "en": "Demo data: not linked to the harness yet",
    },
    "nav.home": {"ar": "الرئيسية", "en": "Home"},
    "nav.new_run": {"ar": "تشغيل جديد", "en": "New run"},
    "nav.audit": {"ar": "سجل التدقيق", "en": "Audit"},
    "nav.settings": {"ar": "الإعدادات", "en": "Settings"},
    "home.runs": {"ar": "التشغيلات", "en": "Runs"},
    "home.pending": {"ar": "تنتظرك", "en": "Waiting on you"},
    "home.none": {"ar": "لا تشغيلات بعد", "en": "No runs yet"},
    "home.nothing_pending": {"ar": "لا شيء ينتظرك", "en": "Nothing waits on you"},
    "col.run": {"ar": "التشغيل", "en": "Run"},
    "col.state": {"ar": "الحالة", "en": "State"},
    "col.started": {"ar": "البدء", "en": "Started"},
    "col.model": {"ar": "الملف", "en": "Model file"},
    "col.step": {"ar": "الخطوة", "en": "Step"},
    "col.tier": {"ar": "القرار", "en": "Decision"},
    "col.seconds": {"ar": "المدة (ث)", "en": "Time (s)"},
    "col.element": {"ar": "العنصر", "en": "Element"},
    "col.kind": {"ar": "النوع", "en": "Kind"},
    "col.field": {"ar": "الخاصية", "en": "Field"},
    "col.before": {"ar": "قبل", "en": "Before"},
    "col.after": {"ar": "بعد", "en": "After"},
    "col.at": {"ar": "الوقت", "en": "At"},
    "col.source": {"ar": "المصدر", "en": "Source"},
    "col.text": {"ar": "الحدث", "en": "Event"},
    "setup.title": {"ar": "تجهيز التشغيل", "en": "Run setup"},
    "setup.workflow": {"ar": "سير العمل", "en": "Workflow"},
    "setup.model": {"ar": "ملف النموذج", "en": "Model file"},
    "setup.mode": {"ar": "وضع الإذن", "en": "Permission mode"},
    "setup.start": {"ar": "ابدأ", "en": "Start"},
    "run.title": {"ar": "عرض التشغيل", "en": "Run"},
    "run.pause": {"ar": "إيقاف عند نقطة آمنة", "en": "Pause at a safe point"},
    "run.resume": {"ar": "استئناف", "en": "Resume"},
    "run.cancel": {"ar": "إلغاء", "en": "Cancel"},
    "run.retry": {"ar": "إعادة الخطوة", "en": "Retry step"},
    "run.take_over": {"ar": "تولَّ القرار", "en": "Take over"},
    "run.open_approval": {"ar": "افتح الموافقة", "en": "Open approval"},
    "run.open_input": {"ar": "افتح طلب المدخل", "en": "Open input request"},
    "run.sign_off": {"ar": "التوقيع", "en": "Sign off"},
    "run.not_found": {"ar": "لا يوجد تشغيل بهذا المعرّف", "en": "No such run"},
    "approval.title": {"ar": "الموافقة", "en": "Approval"},
    "approval.host": {"ar": "نموذج البرنامج", "en": "Host model"},
    "approval.counts": {"ar": "العدد حسب النوع", "en": "Count by kind"},
    "approval.sheets": {"ar": "الطوابق المتأثرة", "en": "Affected sheets"},
    "approval.approve": {"ar": "موافق", "en": "Approve"},
    "approval.reject": {"ar": "رفض", "en": "Reject"},
    "approval.reason": {"ar": "السبب (مطلوب للرفض)", "en": "Reason (required to reject)"},
    "approval.not_found": {"ar": "لا توجد موافقة مفتوحة بهذا المعرّف", "en": "No open approval with this id"},
    "engineer": {"ar": "اسم المهندس", "en": "Engineer"},
    "input.title": {"ar": "طلب مدخل", "en": "Input request"},
    "input.submit": {"ar": "أرسل", "en": "Submit"},
    "input.not_found": {"ar": "لا يوجد طلب مدخل مفتوح بهذا المعرّف", "en": "No open input request with this id"},
    "audit.title": {"ar": "سجل التدقيق", "en": "Audit log"},
    "audit.filter": {"ar": "تصفية بالتشغيل", "en": "Filter by run"},
    "audit.all": {"ar": "كل التشغيلات", "en": "All runs"},
    "settings.title": {"ar": "الإعدادات", "en": "Settings"},
    "settings.workspace": {"ar": "مساحة العمل", "en": "Workspace"},
    "settings.config": {"ar": "ملف الإعدادات", "en": "Config file"},
    "settings.engine": {"ar": "إصدار المحرك", "en": "Engine version"},
    "settings.mode": {"ar": "وضع الإذن الافتراضي", "en": "Default permission mode"},
    "settings.servers": {"ar": "الخوادم", "en": "Servers"},
    "settings.providers": {"ar": "مزوّدو النماذج", "en": "Model providers"},
    "settings.policy": {"ar": "سياسة القرار", "en": "Decision policy"},
    "settings.language": {"ar": "اللغة", "en": "Language"},
    "settings.dark": {"ar": "الوضع الداكن", "en": "Dark mode"},
    "settings.key_stored": {"ar": "المفتاح محفوظ", "en": "Key stored"},
    "settings.key_missing": {"ar": "لا مفتاح", "en": "No key"},
    "settings.pinned": {"ar": "مثبّت", "en": "Pinned"},
    "settings.unchecked": {"ar": "لم يُفحص", "en": "Not checked"},
    "done": {"ar": "تم", "en": "Done"},
    "state.running": {"ar": "يعمل", "en": "Running"},
    "state.waiting": {"ar": "ينتظرك", "en": "Waiting"},
    "state.paused": {"ar": "متوقف مؤقتًا", "en": "Paused"},
    "state.failed": {"ar": "فشل", "en": "Failed"},
    "state.cancelled": {"ar": "أُلغي", "en": "Cancelled"},
    "state.done": {"ar": "انتهى", "en": "Done"},
    "state.pending": {"ar": "لم تبدأ", "en": "Pending"},
    "state.skipped": {"ar": "تُخطّيت", "en": "Skipped"},
    "tier.rule": {"ar": "قاعدة", "en": "Rule"},
    "tier.model": {"ar": "نموذج قرار", "en": "Decision model"},
    "tier.llm": {"ar": "LLM", "en": "LLM"},
    "tier.engineer": {"ar": "المهندس", "en": "Engineer"},
    "mode.dry_run": {"ar": "تجربة جافة", "en": "Dry run"},
    "mode.trial": {"ar": "تشغيل تجريبي", "en": "Trial"},
    "mode.production": {"ar": "إنتاجي", "en": "Production"},
}


def t(key: str, lang: Lang) -> str:
    """Return the label; a missing key shows itself so it is visible, never an empty space."""
    entry = LABELS.get(key)
    return entry[lang] if entry else key


def direction(lang: Lang) -> str:
    return "rtl" if lang == "ar" else "ltr"
