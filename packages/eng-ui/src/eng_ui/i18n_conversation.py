"""Labels of the conversation (the app's main surface), Arabic first."""

from __future__ import annotations

from typing import Literal

Lang = Literal["ar", "en"]


def _l(ar: str, en: str) -> dict[Lang, str]:
    return {"ar": ar, "en": en}


CONVERSATION_LABELS: dict[str, dict[Lang, str]] = {
    "conv.new": _l("محادثة جديدة", "New conversation"),
    "conv.title": _l("المحادثة", "Conversation"),
    "conv.hello": _l("ماذا تريد أن نعمل عليه؟", "What would you like to work on?"),
    "conv.placeholder": _l(
        "اكتب ما تريد بكلماتك، مثلًا: صمّم أعمدة نموذج فيلا الغامدي",
        "Write what you want in your own words, for example: design the columns of the villa model",
    ),
    "conv.send": _l("إرسال", "Send"),
    "conv.no_model": _l(
        "لم يُضبط مزوّد نموذج لغوي بعد، فسأسألك أسئلة ثابتة حتى تضيف المفتاح.",
        "No language-model provider is set yet, so I will ask fixed questions until you add a key.",
    ),
    "conv.add_key": _l("أضف المفتاح", "Add the key"),
    "conv.fixed_intro": _l("قبل أن أبدأ أحتاج إلى ما يلي:", "Before I start I need the following:"),
    "conv.q.workflow": _l("ما العمل المطلوب؟", "Which work should I do?"),
    "conv.q.model_file": _l("على أي ملف نموذج؟", "On which model file?"),
    "conv.q.second_model_file": _l("على أي ملف Revit؟", "Which Revit file?"),
    "conv.q.from_run": _l("أي تصميم أعمدة أحدّثه؟", "Which column design should I update?"),
    "conv.q.basis": _l("ما أساس التصميم؟", "Which design basis?"),
    "conv.q.mode": _l("كيف أكتب على النموذج؟", "How may I write to the model?"),
    "conv.basis.last": _l("نفس آخر مرة", "Same as last time"),
    "conv.basis.template": _l("القيم الافتراضية للقالب", "The template's defaults"),
    "conv.mode.trial": _l("على نسخة من النموذج، والأصل لا يُمس", "On a copy of the model; the original is untouched"),
    "conv.mode.production": _l(
        "على النموذج نفسه بعد موافقتك على كل كتابة", "On the model itself, after your approval of each write"
    ),
    "conv.src.last run": _l("آخر تشغيل", "last run"),
    "conv.src.template": _l("القالب", "template"),
    "conv.src.project folder": _l("مجلد المشروع", "project folder"),
    "conv.src.model": _l("اقتراح النموذج", "the model's suggestion"),
    "conv.src.default": _l("افتراضي", "default"),
    "conv.file_path": _l("أو اكتب مسار ملف النموذج", "Or type the model file's path"),
    "conv.use": _l("استخدم", "Use"),
    "conv.use_all": _l("استخدم كل المقترحات ({n})", "Use all suggestions ({n})"),
    "conv.suggested_last": _l("{v} · من آخر تشغيل", "{v} · from the last run"),
    "conv.no_files": _l(
        "لم أجد ملف نموذج في مجلد المشروع؛ اكتب مساره.", "I found no model file in the project folder; type its path."
    ),
    "conv.summary": _l("جاهز للبدء:", "Ready to start:"),
    "conv.sum.workflow": _l("العمل: {v}", "Work: {v}"),
    "conv.sum.model_file": _l("النموذج: {v}", "Model: {v}"),
    "conv.sum.second_model_file": _l("ملف Revit: {v}", "Revit file: {v}"),
    "conv.sum.from_run": _l("تصميم الأعمدة: {v}", "Column design: {v}"),
    "conv.sum.basis": _l("أساس التصميم: {v}", "Design basis: {v}"),
    "conv.sum.mode": _l("الكتابة: {v}", "Writing: {v}"),
    "conv.start": _l("ابدأ", "Start"),
    "conv.refusal_missing_basis": _l("قيم أساسية ناقصة: {v}", "Missing required basis values: {v}"),
    "conv.change": _l("تغيير", "Change"),
    "conv.no_designs": _l(
        "لا يوجد في هذا المشروع تصميم أعمدة مكتمل بعد: شغّل تصميم الأعمدة أولًا ثم حدّث ملف Revit.",
        "This project has no completed column design yet: run the column design first, then update the Revit file.",
    ),
    "conv.turn_failed": _l(
        "تعذّر عليّ الرد على هذه الرسالة؛ أعد إرسالها.", "I could not answer this message; send it again."
    ),
    "conv.fill_values": _l("أكمل القيم المطلوبة أعلاه، ثم ابدأ.", "Fill in the values asked above, then start."),
    "conv.basis.entered": _l("القيم التي تُدخلها", "the values you enter"),
    "conv.started": _l("بدأت العمل.", "I started the work."),
    "conv.advanced": _l("إعداد متقدم", "Advanced setup"),
    "conv.not_found": _l("لم أجد هذه المحادثة.", "This conversation was not found."),
    "conv.none": _l("لا محادثات بعد", "No conversations yet"),
    "conv.interrupted": _l(
        "توقّف «{title}» أثناء الكتابة، وينتظر أن تؤكد ما وصل إلى النموذج.",
        "«{title}» stopped while writing and waits for you to say what reached the model.",
    ),
    "conv.attach": _l("إرفاق ملف إلى المشروع", "Add a file to the project"),
    "conv.attached": _l("أضفتُ الملف {name} إلى مجلد المشروع.", "I added the file {name} to the project folder."),
    "conv.attached_many": _l(
        "أضفتُ الملفات {name} إلى مجلد المشروع.", "I added the files {name} to the project folder."
    ),
    "conv.no_project": _l("افتح مجلد مشروع أولًا.", "Open a project folder first."),
    "conv.earlier": _l("عرض الرسائل الأقدم ({n})", "Show earlier messages ({n})"),
    "conv.drop": _l("أفلت الملفات لإضافتها إلى المشروع", "Drop the files to add them to the project"),
    "conv.file_refused": _l("لم أُضف {name}: {reason}", "{name} was not added: {reason}"),
    "conv.r.sources": _l("المصادر:", "Sources:"),
    "conv.r.read": _l("ما قرأته:", "What I read:"),
    "conv.r.unread": _l("لم أقرأ كاملًا:", "Not read in full:"),
    "conv.r.needs": _l("يحتاج منك:", "Needs you:"),
    "conv.r.wrote": _l("كتبتُ:", "I wrote:"),
    "conv.r.next": _l("الخطوة التالية:", "Next step:"),
}
