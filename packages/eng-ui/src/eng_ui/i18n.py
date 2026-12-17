"""Interface labels in Arabic (default, right to left) and English. Data shown from the harness is not translated."""

from __future__ import annotations

from eng_ui.i18n_conversation import CONVERSATION_LABELS
from eng_ui.i18n_engineering import ENGINEERING_LABELS
from eng_ui.i18n_setup import SETUP_LABELS
from eng_ui.i18n_setup import Lang as Lang
from eng_ui.i18n_skills import SKILL_LABELS
from eng_ui.i18n_workspace import WORKSPACE_LABELS

LANGS: tuple[Lang, ...] = ("ar", "en")

LABELS: dict[str, dict[Lang, str]] = {
    "app.title": {"ar": "منصة الوكيل الهندسي", "en": "Structural design agent platform"},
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
    "col.model": {"ar": "ملف النموذج", "en": "Model file"},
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
    "setup.title": {"ar": "تشغيل جديد", "en": "New run"},
    "setup.workflow": {"ar": "سير العمل", "en": "Workflow"},
    "setup.model": {"ar": "ملف النموذج", "en": "Model file"},
    "setup.mode": {"ar": "وضع الإذن", "en": "Permission mode"},
    "setup.start": {"ar": "ابدأ", "en": "Start"},
    "run.title": {"ar": "عرض التشغيل", "en": "Run"},
    "run.pause": {"ar": "إيقاف عند نقطة آمنة", "en": "Pause at a safe point"},
    "run.pause_hint": {
        "ar": (
            "إيقاف التشغيل يوقف التشغيل عند أقرب نقطة آمنة: الخطوة التي تعمل تنتهي، "
            "ولا يُلغى شيء، ويكمل الاستئناف من هناك."
        ),
        "en": (
            "Pause stops the run at its next safe point: the step that is running finishes, "
            "nothing is undone, and Resume continues from there."
        ),
    },
    "run.step_elapsed": {"ar": "{seconds} ث", "en": "{seconds} s"},
    "run.resume": {"ar": "استئناف", "en": "Resume"},
    "run.cancel": {"ar": "إلغاء", "en": "Cancel"},
    "run.retry": {"ar": "إعادة الخطوة", "en": "Retry step"},
    "run.take_over": {"ar": "تولَّ القرار", "en": "Take over"},
    "run.open_approval": {"ar": "افتح الموافقة", "en": "Open approval"},
    "run.open_input": {"ar": "افتح طلب البيانات", "en": "Open input request"},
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
    "input.title": {"ar": "طلب بيانات", "en": "Input request"},
    "input.submit": {"ar": "أرسل", "en": "Submit"},
    "input.not_found": {"ar": "لا يوجد طلب بيانات مفتوح بهذا المعرّف", "en": "No open input request with this id"},
    "audit.title": {"ar": "سجل التدقيق", "en": "Audit log"},
    "audit.filter": {"ar": "تصفية بالتشغيل", "en": "Filter by run"},
    "audit.all": {"ar": "كل التشغيلات", "en": "All runs"},
    "settings.title": {"ar": "الإعدادات", "en": "Settings"},
    "settings.workspace": {"ar": "مجلد المشروع", "en": "Project folder"},
    "settings.config": {"ar": "ملف الإعدادات", "en": "Config file"},
    "settings.engine": {"ar": "إصدار المحرك", "en": "Engine version"},
    "settings.mode": {"ar": "وضع الإذن الافتراضي", "en": "Default permission mode"},
    "approval.count.items": {"ar": "العناصر في الطلب: {n}", "en": "Items in the request: {n}"},
    "approval.changes_not_linked": {
        "ar": "قائمة التغييرات غير مربوطة بالمحرك بعد؛ ما يغطيه هذا الطلب هو العناصر المعروضة أعلاه.",
        "en": "The list of changes is not linked to the harness yet; the items above are what this request covers.",
    },
    "not_linked.part": {
        "ar": "هذا الجزء غير مربوط بالمحرك بعد.",
        "en": "This part is not linked to the harness yet.",
    },
    "not_linked.screen": {
        "ar": "{what} غير مربوط بالمحرك بعد.",
        "en": "{what} is not linked to the harness yet.",
    },
    "signoff.empty_preview": {
        "ar": "لم يقدّم المحرك شيئًا للمراجعة في هذا التوقيع: لا يحمل عناصر أو نماذج أو اختلافًا.",
        "en": "The harness gave nothing to review for this sign-off: it holds no items, models or diff.",
    },
    "settings.mode.scope": {
        "ar": (
            "يغيّر هذا وضع الإذن الافتراضي للتشغيلات التي تبدأ دون وضع (من سطر الأوامر)، ولا يغيّر فئة التشغيل. "
            "التشغيلات التي تبدأ من الواجهة تذكر دائمًا وضعها وفئتها معًا."
        ),
        "en": (
            "This changes the default permission mode of runs started without one (from the command line), not their "
            "run class. Runs started from the interface always state both their mode and their run class."
        ),
    },
    "settings.mode.autonomous_note": {
        "ar": "الوضع الافتراضي في harness.toml هو autonomous_logged، ولا يمكن اختياره من هنا؛ أي اختيار هنا يستبدله.",
        "en": (
            "The default in harness.toml is autonomous_logged, which cannot be chosen here; "
            "choosing a mode here replaces it."
        ),
    },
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
    "app.brand": {"ar": "Eng-Agent", "en": "Eng-Agent"},
    "back": {"ar": "رجوع", "en": "Back"},
    "demo.pill": {"ar": "بيانات تجريبية", "en": "Demo data"},
    "side.none_waiting": {"ar": "لا شيء ينتظرك", "en": "Nothing waits on you"},
    "server.ok": {"ar": "متصل", "en": "Connected"},
    "server.error": {"ar": "لا يرد", "en": "Unreachable"},
    "home.subtitle": {"ar": "التشغيلات وما ينتظر قرارك", "en": "Runs and what waits on your decision"},
    "home.pending_count": {"ar": "طلبات مفتوحة: {n}", "en": "Open requests: {n}"},
    "col.pending": {"ar": "ينتظرك", "en": "Waiting"},
    "setup.subtitle": {
        "ar": "ماذا تعمل، وعلى أي نموذج، وكيف يكتب",
        "en": "What to do, on which model, and how it may write",
    },
    "setup.model_hint": {"ar": "مسار ملف النموذج على هذا الجهاز", "en": "Path to the model file on this machine"},
    "run.progress": {"ar": "{done} من {counted}", "en": "{done} of {counted}"},
    "ready.title": {"ar": "ما يحتاجه التشغيل", "en": "What the run needs"},
    "ready.decision": {"ar": "نموذج القرار", "en": "Decision model"},
    "ready.llm": {"ar": "النموذج اللغوي", "en": "Language model"},
    "ready.server": {"ar": "الخادم {name}", "en": "Server {name}"},
    "ready.engineer": {"ar": "اسم المهندس", "en": "Engineer's name"},
    "ready.workspace": {"ar": "مجلد المشروع", "en": "Project folder"},
    "ready.set": {"ar": "موجود", "en": "set"},
    "ready.missing": {"ar": "غير موجود", "en": "missing"},
    "ready.connected": {"ar": "متصل عند آخر اختبار", "en": "connected at its last test"},
    "ready.failed": {"ar": "فشل آخر اختبار", "en": "its last test failed"},
    "ready.untested": {"ar": "لم يُختبر بعد", "en": "not tested yet"},
    "ready.open": {"ar": "فتح", "en": "open"},
    "ready.accepts": {"ar": "يقبل المحرك هذا التشغيل.", "en": "The harness accepts this run."},
    "ready.refused": {
        "ar": "لن يبدأ المحرك هذا التشغيل: {reason}",
        "en": "The harness would not start this run: {reason}",
    },
    "run.doing.running": {
        "ar": "التشغيل يبدأ؛ تظهر خطواته هنا حين تبدأ.",
        "en": "The run is starting; its steps appear here as they begin.",
    },
    "run.doing.waiting": {
        "ar": "التشغيل ينتظرك قبل أن يبدأ خطواته.",
        "en": "The run is waiting for you before its first step.",
    },
    "run.doing.paused": {
        "ar": "التشغيل متوقف مؤقتاً قبل أن يبدأ أي خطوة.",
        "en": "The run is paused before any step began.",
    },
    "run.doing.failed": {"ar": "توقف التشغيل قبل أن يبدأ أي خطوة.", "en": "The run stopped before any step began."},
    "run.doing.cancelled": {
        "ar": "أُلغي التشغيل قبل أن يبدأ أي خطوة.",
        "en": "The run was cancelled before any step began.",
    },
    "run.doing.done": {"ar": "انتهى التشغيل دون خطوات تُعرض.", "en": "The run ended with no steps to show."},
    "approval.summary": {"ar": "ما الذي تغيّره هذه الموافقة", "en": "What this approval changes"},
    "approval.summary_empty": {
        "ar": "لم يذكر المحرك عناصر لهذا الطلب.",
        "en": "The harness listed no item for this request.",
    },
    "approval.on_models": {"ar": "على: {models}", "en": "On: {models}"},
    "answer.as": {"ar": "تجيب باسم {name}", "en": "Answering as {name}"},
    "answer.change": {"ar": "تغيير", "en": "change"},
    "answer.who": {"ar": "باسم من أجيب؟", "en": "Who should I answer as?"},
    "answer.name_required": {"ar": "اكتب الاسم أولًا", "en": "Enter your name first"},
    "run.started": {"ar": "البدء", "en": "Started"},
    "run.waiting_note": {"ar": "التشغيل ينتظر قرارك ليكمل", "en": "The run waits on your decision to go on"},
    "run.sign_off_note": {"ar": "التشغيل ينتظر توقيعك", "en": "The run waits on your sign-off"},
    "run.failed_note": {
        "ar": "توقفت خطوة بخطأ: يمكنك إعادتها أو تولّي قرارها",
        "en": "A step stopped with an error: retry it or take its decision over",
    },
    "run.paused_note": {"ar": "التشغيل متوقف عند نقطة آمنة", "en": "The run is paused at a safe point"},
    "run.controls": {"ar": "التحكم", "en": "Controls"},
    "run.servers": {"ar": "الخوادم", "en": "Servers"},
    "approval.subtitle": {
        "ar": "راجع التغييرات قبل أن تصل إلى النموذج",
        "en": "Review the changes before they reach the model",
    },
    "approval.changes": {"ar": "التغييرات", "en": "Changes"},
    "approval.total": {"ar": "{counted}", "en": "{counted}"},
    "approval.shown": {"ar": "بصمة ما تراه", "en": "Fingerprint of what you see"},
    "approval.answer": {"ar": "قرارك", "en": "Your decision"},
    "signoff.subtitle": {"ar": "وقّع على نتيجة التشغيل باسمك", "en": "Sign the run's result in your name"},
    "input.limits": {"ar": "الحدود", "en": "Limits"},
    "input.min": {"ar": "الحد الأدنى {v}", "en": "Minimum {v}"},
    "input.max": {"ar": "الحد الأعلى {v}", "en": "Maximum {v}"},
    "input.unit": {"ar": "الوحدة", "en": "Unit"},
    "audit.subtitle": {
        "ar": "كل حدث وكل استدعاء أداة، بترتيب وقوعه",
        "en": "Every event and tool call, in the order it happened",
    },
    "audit.export": {"ar": "تصدير CSV", "en": "Export CSV"},
    "audit.empty": {"ar": "لا أحداث لهذا الاختيار", "en": "No events for this choice"},
    "col.kind_event": {"ar": "النوع", "en": "Type"},
    "settings.subtitle": {
        "ar": "مجلد المشروع ووضع الكتابة واللغة؛ بقية التجهيز في أقسامها",
        "en": "The workspace, the permission mode and the language; the rest of the setup is in its own pages",
    },
    "settings.general": {"ar": "عام", "en": "General"},
    "settings.version": {"ar": "الإصدار", "en": "Version"},
    "settings.status": {"ar": "الحالة", "en": "Status"},
    "settings.name": {"ar": "الاسم", "en": "Name"},
    "settings.model": {"ar": "النموذج", "en": "Model"},
    "settings.base_url": {"ar": "العنوان", "en": "Base URL"},
    "settings.key": {"ar": "المفتاح", "en": "Key"},
    "settings.point": {"ar": "نقطة القرار", "en": "Decision point"},
    "settings.tier": {"ar": "من يقرر", "en": "Decided by"},
    "state.running": {"ar": "يعمل", "en": "Running"},
    "state.waiting": {"ar": "ينتظرك", "en": "Waiting"},
    "state.paused": {"ar": "متوقف مؤقتًا", "en": "Paused"},
    "state.failed": {"ar": "فشل", "en": "Failed"},
    "state.cancelled": {"ar": "أُلغي", "en": "Cancelled"},
    "state.done": {"ar": "انتهى", "en": "Done"},
    "state.pending": {"ar": "لم يبدأ", "en": "Pending"},
    "state.skipped": {"ar": "تُخطّي", "en": "Skipped"},
    "tier.rule": {"ar": "قاعدة", "en": "Rule"},
    "tier.model": {"ar": "نموذج قرار", "en": "Decision model"},
    "tier.llm": {"ar": "النموذج اللغوي", "en": "LLM"},
    "tier.engineer": {"ar": "المهندس", "en": "Engineer"},
    "mode.dry_run": {"ar": "تشغيل دون كتابة", "en": "Dry run"},
    "mode.trial": {"ar": "تشغيل تجريبي", "en": "Trial"},
    "mode.production": {"ar": "إنتاجي", "en": "Production"},
    "mode.autonomous_logged": {"ar": "تلقائي مع السجل (دون موافقات)", "en": "Autonomous, logged (no approvals)"},
}
LABELS.update(SETUP_LABELS)
LABELS.update(ENGINEERING_LABELS)
LABELS.update(SKILL_LABELS)
LABELS.update(WORKSPACE_LABELS)
LABELS.update(CONVERSATION_LABELS)


# The journal's event kinds and its own source, as the audit rows show them (lane 22, Arabic-only pass).
EVENT_LABELS: dict[str, dict[Lang, str]] = {
    "event.run_started": {"ar": "بدأ التشغيل", "en": "Run started"},
    "event.step_started": {"ar": "بدأت خطوة", "en": "Step started"},
    "event.step_completed": {"ar": "اكتملت خطوة", "en": "Step completed"},
    "event.step_failed": {"ar": "فشلت خطوة", "en": "Step failed"},
    "event.step_reconciled": {"ar": "سُوّيت خطوة", "en": "Step reconciled"},
    "event.step_rerun": {"ar": "أُعيدت خطوة", "en": "Step rerun"},
    "event.decision_made": {"ar": "اتُّخذ قرار", "en": "Decision made"},
    "event.input_requested": {"ar": "طُلبت بيانات", "en": "Data requested"},
    "event.input_provided": {"ar": "أُعطيت بيانات", "en": "Data given"},
    "event.approval_requested": {"ar": "طُلبت موافقة", "en": "Approval requested"},
    "event.approval_resolved": {"ar": "أُجيب عن موافقة", "en": "Approval answered"},
    "event.host_started": {"ar": "بدأ البرنامج", "en": "Program started"},
    "event.model_bound": {"ar": "رُبط النموذج", "en": "Model bound"},
    "event.check_enforced": {"ar": "طُبّق فحص", "en": "Check enforced"},
    "event.model_saved": {"ar": "حُفظ النموذج", "en": "Model saved"},
    "event.run_paused": {"ar": "توقف التشغيل مؤقتًا", "en": "Run paused"},
    "event.run_resumed": {"ar": "استُؤنف التشغيل", "en": "Run resumed"},
    "event.run_escalated": {"ar": "صُعّد التشغيل إليك", "en": "Run escalated"},
    "event.run_completed": {"ar": "اكتمل التشغيل", "en": "Run completed"},
    "event.run_failed": {"ar": "انتهى التشغيل دون إكمال", "en": "Run failed"},
    "event.signed_off": {"ar": "وُقّع التشغيل", "en": "Signed off"},
    "source.journal": {"ar": "السجل", "en": "Journal"},
}
LABELS.update(EVENT_LABELS)


# Counted nouns (lane 22, Arabic-only pass): Arabic has four forms by count; English two.
PLURALS: dict[str, tuple[tuple[str, str, str, str], tuple[str, str]]] = {
    "row": (("صف واحد", "صفّان", "صفوف", "صفًا"), ("row", "rows")),
    "step": (("خطوة واحدة", "خطوتان", "خطوات", "خطوة"), ("step", "steps")),
    "check": (("فحص واحد", "فحصان", "فحوص", "فحصًا"), ("check", "checks")),
    "request": (("طلب واحد", "طلبان", "طلبات", "طلبًا"), ("request", "requests")),
    "change": (("تغيير واحد", "تغييران", "تغييرات", "تغييرًا"), ("change", "changes")),
    "file": (("ملف واحد", "ملفان", "ملفات", "ملفًا"), ("file", "files")),
}
# The labels whose `{counted}` slot is the count named by their `n` (or `total`) value, and the noun it counts.
PLURAL_KEYS: dict[str, str] = {
    "run.progress": "step",
    "approval.total": "change",
    "eng.revisions.changes": "change",
    "reply.steps": "step",
    "reply.steps_of": "step",
    "reply.rows": "row",
    "results.schedule": "row",
    "results.quantities": "row",
    "settings.import_done": "change",
}


def counted(n: int, noun: str, lang: Lang) -> str:
    """`n` of `noun` in words: Arabic 'صف واحد', 'صفّان', '3 صفوف' (3 to 10), '11 صفًا' (11 and more, and 100 and
    more alike), '0 صفوف'; English '1 row', '2 rows'."""
    arabic, english = PLURALS[noun]
    if lang != "ar":
        return f"{n} {english[0] if n == 1 else english[1]}"
    one, two, few, many = arabic
    if n == 1:
        return one
    if n == 2:  # the Arabic dual
        return two
    rest = n % 100
    return f"{n} {few if n == 0 or 3 <= rest <= 10 else many}"  # Arabic number agreement


def t(key: str, lang: Lang, **values: object) -> str:
    """Return the label, with ``{name}`` slots filled; a missing key shows itself, never an empty space. A counted
    label (`PLURAL_KEYS`) also gets `{counted}`: its `n` (or `total`) in words, in the Arabic form for that count."""
    entry = LABELS.get(key)
    text = entry[lang] if entry else key
    if key in PLURAL_KEYS:
        amount = values.get("n", values.get("total", 0))
        values = {**values, "counted": counted(int(str(amount)), PLURAL_KEYS[key], lang)}
    return text.format(**values) if values else text


def event_word(kind: str, lang: Lang) -> str:
    """A journal event kind in words, or the kind itself when it has none (a server's own entry kind)."""
    return t(f"event.{kind}", lang) if f"event.{kind}" in LABELS else kind


def source_word(source: str, lang: Lang) -> str:
    """An audit entry's source: the journal in words; a server keeps its name."""
    return t("source.journal", lang) if source == "journal" else source


def direction(lang: Lang) -> str:
    return "rtl" if lang == "ar" else "ltr"
