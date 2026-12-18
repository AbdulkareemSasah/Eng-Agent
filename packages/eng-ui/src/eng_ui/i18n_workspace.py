"""Labels of the projects, the platform page, the command palette, the logs, the about page, the settings file, the
link to the harness, the tool catalog of each server and the error card."""

from __future__ import annotations

from typing import Literal

Lang = Literal["ar", "en"]


def _l(ar: str, en: str) -> dict[Lang, str]:
    return {"ar": ar, "en": en}


WORKSPACE_LABELS: dict[str, dict[Lang, str]] = {
    "memory.title": _l("ما يتذكّره المشروع", "What the project remembers"),
    "memory.hint": _l(
        "ما ذكرتَه في المحادثة يُحفظ هنا كما قلته. صحّح ما تغيّر أو انسَه؛ لا يُحذف شيء، ويستعمل الوكيل ما هو قائم فقط.",
        "What you said in the conversation is kept here as you said it. Correct what changed or forget it; nothing is "
        "deleted, and the agent uses only what stands.",
    ),
    "memory.facts": _l("ما ذكرتَه من حقائق", "Facts you stated"),
    "memory.decisions": _l("قراراتك", "Your decisions"),
    "memory.files": _l("الملفات وما هي", "The files and what each is"),
    "memory.done": _l("ما أُنجز", "What was done"),
    "memory.none": _l("لا شيء بعد", "Nothing yet"),
    "memory.turn": _l("رسالتك {n}", "Your message {n}"),
    "memory.correction": _l("تصحيحك {n}", "Your correction {n}"),
    "memory.superseded": _l("صُحِّح", "Corrected"),
    "memory.forgotten": _l("منسيّ", "Forgotten"),
    "memory.new_words": _l("الصيغة الصحيحة", "The corrected words"),
    "memory.correct": _l("احفظ التصحيح", "Save the correction"),
    "memory.forget": _l("انسَ هذا", "Forget this"),
    "memory.forget_q": _l(
        "يُعلَّم هذا الحقيقة كمنسيّة ولا يستعملها الوكيل بعد الآن، ويبقى مسجلًا. أتابع؟",
        "This marks the fact forgotten: the agent no longer uses it, and it stays on record. Go on?",
    ),
    "memory.open_run": _l("افتح التشغيل", "Open the run"),
    "memory.link": _l("ما يتذكّره المشروع", "What the project remembers"),
    # navigation
    "nav.system": _l("المنظومة والصيانة", "Platform and care"),
    "close": _l("إغلاق", "Close"),
    # projects
    "projects.title": _l("المشاريع", "Projects"),
    "projects.subtitle": _l(
        "كل مشروع مجلد عمل للوكيل: ملفات النماذج والرسومات وتشغيلاته ومخرجاته",
        "Each project is a folder the agent works in: its model and drawing files, runs and outputs",
    ),
    "projects.new": _l("مشروع جديد", "New project"),
    "projects.new_subtitle": _l(
        "اختر اسماً ومجلداً؛ تُحفظ بيانات المشروع في مجلد العمل .eng داخله",
        "Pick a name and a folder; the project's data is kept in its .eng working folder",
    ),
    "projects.name": _l("اسم المشروع", "Project name"),
    "projects.folder": _l("مجلد المشروع", "Project folder"),
    "projects.folder_hint": _l(
        "مسار كامل على هذا الجهاز. لا يُنقل شيء من ملفاتك؛ تربطها بعد الإنشاء",
        "A full path on this computer. None of your files move; you link them after creating it",
    ),
    "projects.create": _l("أنشئ وافتح", "Create and open"),
    "projects.empty": _l("لا مشاريع بعد. أنشئ مشروعاً لتبدأ", "No projects yet. Create one to start"),
    "projects.open_now": _l("مفتوح الآن", "Open now"),
    "projects.open": _l("افتح", "Open"),
    "projects.counts": _l(
        "{files} نموذج · {runs} تشغيل · {outputs} مخرج", "{files} models · {runs} runs · {outputs} outputs"
    ),
    "projects.opened": _l("آخر فتح {at}", "Last opened {at}"),
    "projects.none_open": _l("لا مشروع مفتوح", "No project open"),
    "projects.all": _l("كل المشاريع", "All projects"),
    "projects.not_found": _l("لا يوجد مشروع بهذا المعرّف", "No such project"),
    "projects.forget": _l("أزله من القائمة", "Remove from the list"),
    "projects.forget_q": _l(
        "إزالة «{name}» من القائمة؟ المجلد وملفاته تبقى كما هي على القرص.",
        "Remove “{name}” from the list? The folder and its files stay on disk.",
    ),
    "projects.files": _l("ملفات المشروع", "Project files"),
    "projects.files_hint": _l(
        "النماذج والرسومات وملفات الوصلات والمستندات التي يعمل عليها الوكيل",
        "Models, drawings, connection files and documents the agent works on",
    ),
    "projects.no_files": _l(
        "لا ملفات مربوطة بعد. اربط ملف نموذج من مكانه أو أفلته هنا لنسخه إلى مجلد المشروع",
        "No files linked yet. Link a model file where it is, or drop one here to copy it into the project folder",
    ),
    "projects.missing": _l("غير موجود", "Missing"),
    "projects.missing_note": _l(
        "{n} ملف مربوط لم يعد في مكانه. أعد ربطه من مكانه الجديد أو افصله",
        "{n} linked file is no longer where it was. Link it from its new place or unlink it",
    ),
    "projects.copied": _l("نسخة في المجلد", "Copied in"),
    "projects.unlink": _l("افصل", "Unlink"),
    "projects.unlink_q": _l(
        "فصل «{name}» عن المشروع؟ الملف يبقى على القرص.", "Unlink “{name}” from the project? The file stays on disk."
    ),
    "projects.link_path": _l("مسار ملف لربطه في مكانه", "Path of a file to link where it is"),
    "projects.link": _l("اربط", "Link"),
    "projects.drop": _l("اسحب الملفات هنا أو اضغط لاختيارها", "Drop files here or click to choose them"),
    "projects.copy_into": _l("{name} سيُنسخ إلى {folder}", "{name} will be copied into {folder}"),
    "projects.drop_hint": _l(
        "الملف المسحوب يُنسخ إلى مجلد المشروع. النماذج الكبيرة اربطها بمسارها بدل نسخها",
        "A dropped file is copied into the project folder. Link large models by path instead of copying them",
    ),
    "projects.no_runs": _l(
        "لا تشغيلات في هذا المشروع بعد. ابدأ تشغيلاً جديداً على أحد نماذجه ليظهر هنا",
        "No runs in this project yet. Start a new run on one of its models and it appears here",
    ),
    "projects.last_run": _l("آخر تشغيل: {title}", "Last run: {title}"),
    "projects.new_run": _l("تشغيل جديد في هذا المشروع", "New run in this project"),
    "projects.results": _l("النتائج", "Results"),
    "projects.no_results": _l(
        "تظهر هنا نتائج تشغيلات هذا المشروع حين تعطيها: التقرير ومذكرة الحساب والجداول والرسومات.",
        "This project's run results appear here when the runs give them: report, calc note, schedules and drawings.",
    ),
    "projects.outputs": _l("المخرجات", "Outputs"),
    "projects.outputs_hint": _l(
        "مذكرات الحساب والتقارير والمعاينات وما يُنتَج في المجلد",
        "Calc notes, reports, previews and files made in the folder",
    ),
    "projects.no_outputs": _l("لا مخرجات بعد", "No outputs yet"),
    "projects.col.output": _l("المخرج", "Output"),
    "projects.output_outside": _l(
        "هذا الملف في مجلد المشروع؛ افتحه من مستكشف الملفات",
        "This file is in the project folder; open it from the file explorer",
    ),
    "projects.calcnote_note": _l(
        "مخرجات sasaah-calc-note تظهر هنا عند وجودها في مجلد calcnote-out؛ الواجهة لا تشغّل calcnote بنفسها بعد",
        "sasaah-calc-note outputs show here when they are in the calcnote-out folder; the interface does not run "
        "calcnote itself yet",
    ),
    "filekind.model": _l("نموذج", "Model"),
    "filekind.drawing": _l("رسم", "Drawing"),
    "filekind.connection": _l("وصلة", "Connection"),
    "filekind.document": _l("مستند", "Document"),
    "filekind.data": _l("بيانات", "Data"),
    "filekind.other": _l("آخر", "Other"),
    "outkind.calc_note": _l("مذكرة حسابية", "Calc note"),
    "outkind.report": _l("تقرير", "Report"),
    "outkind.drawing": _l("رسم", "Drawing"),
    "outkind.model_view": _l("معاينة نموذج", "Model view"),
    "outkind.data": _l("بيانات", "Data"),
    "home.no_project": _l(
        "لا مشروع مفتوح. التشغيل يحتاج مجلد مشروع يحفظ فيه سجله ومخرجاته",
        "No project is open. A run needs a project folder for its journal and outputs",
    ),
    "home.in_project": _l("المشروع المفتوح: {name}", "Open project: {name}"),
    "home.interrupted": _l("{n} تشغيل توقف أثناء الكتابة", "{n} run stopped during a write"),
    "home.interrupted_hint": _l(
        "توقف البرنامج أو الجهاز قبل أن تكتمل الكتابة. افتح التشغيل وأجب عن سؤال ما طُبّق، ثم استأنفه",
        "The program or computer stopped before the write finished. Open the run, answer what was applied, then resume",
    ),
    "home.recover": _l("راجع واستأنف", "Review and resume"),
    "home.continue": _l("متابعة", "Continue"),
    "home.workspace_fallback": _l(
        "تُحفظ تشغيلات هذا المشروع في مجلد بيانات التطبيق لأن المحرك لا يقبل هذا المجلد: {reason}",
        "Runs of this project are kept in the app's data folder because the harness does not accept "
        "that folder: {reason}",
    ),
    "home.import_title": _l("ملف إعدادات موجود في {folder}", "A configuration file exists in {folder}"),
    "home.import_body": _l(
        "استورد {source} إلى إعدادات التطبيق؟ يبقى ملفك كما هو، ويُحفظ نسخة من ملف التطبيق الحالي.",
        "Import {source} into the app's settings? Your file stays as it is, and a copy of the app's "
        "current file is kept first.",
    ),
    "home.import": _l("استيراد", "Import"),
    "home.import_quiet": _l(
        "وجدتُ ملف إعدادات في هذا المجلد. أستورده إلى إعدادات التطبيق؟",
        "I found a settings file in this folder. Import it into the app's settings?",
    ),
    "home.import_not_now": _l("ليس الآن", "Not now"),
    # the platform page
    "eco.title": _l("المنظومة", "Platform"),
    "eco.subtitle": _l(
        "كل أجزاء المنظومة، وإلى أي حد تصلها هذه الواجهة اليوم",
        "Every part of the platform, and how far this interface reaches it today",
    ),
    "eco.link.linked": _l("تديره الواجهة", "Managed here"),
    "eco.link.shown": _l("تُعرض مخرجاته", "Outputs shown"),
    "eco.link.outside": _l("يعمل داخل برنامجه", "Runs in its program"),
    "eco.group.engine": _l("المحرك", "Engine"),
    "eco.group.server": _l("خوادم البرامج (MCP)", "Program servers (MCP)"),
    "eco.group.library": _l("أدوات سطر الأوامر", "Command-line tools"),
    "eco.group.addin": _l("إضافات داخل البرامج", "Add-ins inside programs"),
    "eco.group.content": _l("المحتوى", "Content"),
    "eco.kind.engine": _l("محرك", "Engine"),
    "eco.kind.server": _l("خادم MCP", "MCP server"),
    "eco.kind.library": _l("أداة أوامر", "Command tool"),
    "eco.kind.addin": _l("إضافة", "Add-in"),
    "eco.kind.content": _l("محتوى", "Content"),
    "eco.not_added": _l("غير مضاف", "Not added"),
    "eco.tools_on": _l("{n} أداة مفعلة", "{n} tools on"),
    "eco.tools_all": _l("من {n} أداة في {sets} مجموعة", "of {n} tools in {sets} toolsets"),
    "eco.add_server": _l("أضف الخادم", "Add the server"),
    "eco.open": _l("افتح", "Open"),
    "eco.part.eng-harness": _l(
        "المحرك الذي تقوده الواجهة: سير العمل والقرارات والسجل والموافقات",
        "The engine this interface drives: workflows, decisions, the journal and approvals",
    ),
    "eco.part.structural-codes": _l(
        "بنود الكود وقواعد التحقق التي يعتمد عليها سير العمل", "Code clauses and check rules the workflows rely on"
    ),
    "eco.part.etabs-mcp": _l(
        "يقود ETABS: النموذج والأحمال والتحليل والنتائج", "Drives ETABS: model, loads, analysis, results"
    ),
    "eco.part.safe-mcp": _l(
        "يقود SAFE: البلاطات والأساسات ونتائجها", "Drives SAFE: slabs, foundations and their results"
    ),
    "eco.part.sap2000-mcp": _l("يقود SAP2000: النموذج والتحليل والنتائج", "Drives SAP2000: model, analysis, results"),
    "eco.part.revit-mcp": _l(
        "يقود Revit: العناصر الإنشائية والمخططات والجداول", "Drives Revit: structural elements, views and schedules"
    ),
    "eco.part.idea-statica-mcp": _l(
        "يقود IDEA StatiCa: الوصلات والتحقق منها", "Drives IDEA StatiCa: connections and their checks"
    ),
    "eco.part.dxf-mcp": _l(
        "يقرأ ملفات DXF ويكتبها: الطبقات والعناصر والمخططات", "Reads and writes DXF files: layers, entities and plans"
    ),
    "eco.part.eng-skills": _l("مكتبة المهارات التي يحمّلها النموذج", "The skills library the model loads"),
    "eco.part.sasaah-calc-note": _l(
        "يبني المذكرة الحسابية من نماذج ETABS وSAFE دون نموذج لغوي. مخرجاته تظهر في صفحة المشروع",
        "Builds the calculation note from ETABS and SAFE models without a language model. Its outputs show on the "
        "project page",
    ),
    "eco.part.sasaah-design-core": _l(
        "أداة sasaah-design: تصمم العناصر من عقود JSON (العناصر والقوى والقواعد). لا تربطها الواجهة بعد",
        "The sasaah-design tool: designs elements from JSON contracts (elements, forces, rules). Not linked here yet",
    ),
    "eco.part.sasaah-studio-revit": _l(
        "إضافة Revit يشغّلها المهندس داخل Revit، خارج الوكيل",
        "A Revit add-in the engineer runs inside Revit, outside the agent",
    ),
    "eco.part.sasaah-studio-autocad": _l(
        "إضافة AutoCAD يشغّلها المهندس داخل AutoCAD، خارج الوكيل",
        "An AutoCAD add-in the engineer runs inside AutoCAD, outside the agent",
    ),
    "eco.part.synapse": _l(
        "مزامنة Revit مع ETABS من داخل Revit. الوكيل لا يقودها؛ تبقى أداة المهندس",
        "Syncs Revit with ETABS from inside Revit. The agent does not drive it; it stays the engineer's tool",
    ),
    "eco.part.sasaah": _l(
        "المستودع الجامع لإضافات Sasaah وأدواتها في البرامج الهندسية",
        "The monorepo of the Sasaah add-ins and tools for the engineering programs",
    ),
    # command palette
    "palette.open": _l("بحث وأوامر", "Search and commands"),
    "palette.placeholder": _l(
        "ابحث في الشاشات والمشاريع والتشغيلات والأدوات والمهارات…",
        "Search screens, projects, runs, tools, skills…",
    ),
    "palette.none": _l("لا نتائج", "Nothing found"),
    "palette.shortcuts": _l("اختصارات لوحة المفاتيح", "Keyboard shortcuts"),
    "palette.pick_first": _l("افتح أول نتيجة", "Open the first result"),
    "palette.close": _l("أغلق البحث", "Close the search"),
    "palette.kind.action": _l("أمر", "Command"),
    "palette.kind.screen": _l("شاشة", "Screen"),
    "palette.kind.project": _l("مشروع", "Project"),
    "palette.kind.run": _l("تشغيل", "Run"),
    "palette.kind.server": _l("خادم", "Server"),
    "palette.kind.tool": _l("أداة", "Tool"),
    "palette.kind.skill": _l("مهارة", "Skill"),
    "palette.kind.workflow": _l("سير عمل", "Workflow"),
    "palette.kind.provider": _l("مزوّد", "Provider"),
    # logs and diagnostics
    "logs.title": _l("السجلات", "Logs"),
    "logs.subtitle": _l(
        "ما فعلته الواجهة وما فشل فيها. سجل المحرك وسجل التدقيق في مجلد المشروع",
        "What the interface did and what failed in it. The harness's journal and audit are in the project folder",
    ),
    "logs.note": _l(
        "لا يُكتب في السجل أي مفتاح أو قيمة سرية. ملف التشخيص يُحفظ على جهازك ولا يُرسل لأي جهة",
        "No key or secret value is written to the log. The diagnostics file is saved on your computer and sent nowhere",
    ),
    "logs.count": _l("{n} من {total} سطر", "{n} of {total} lines"),
    "logs.empty": _l("لا أسطر مطابقة", "No matching lines"),
    "logs.level": _l("المستوى", "Level"),
    "logs.level.all": _l("الكل", "All"),
    "logs.level.info": _l("معلومة فأعلى", "Info and up"),
    "logs.level.warning": _l("تحذير فأعلى", "Warning and up"),
    "logs.level.error": _l("أخطاء", "Errors"),
    "logs.search": _l("ابحث في السجل", "Search the log"),
    "logs.save": _l("احفظ السجل", "Save the log"),
    "diag.save": _l("احفظ ملف التشخيص", "Save a diagnostics file"),
    # about
    "about.title": _l("حول", "About"),
    "about.subtitle": _l(
        "إصدار هذه النسخة وأجزاء المنظومة التي تعمل معها", "This copy's version and the parts it works with"
    ),
    "about.app": _l("إصدار الواجهة", "Interface version"),
    "about.data": _l("مجلد البيانات", "Data folder"),
    "about.logs": _l("مجلد السجلات", "Log folder"),
    "about.updates": _l(
        "لا تتصل هذه النسخة بالإنترنت لتبحث عن تحديث. التحديث بتثبيت إصدار جديد (uv) من المستودع بقرار المالك",
        "This copy does not go online to look for updates. An update is a new version installed (uv) from the "
        "repository when the owner decides",
    ),
    "about.components": _l("أجزاء المنظومة", "Platform parts"),
    "about.components_hint": _l(
        "الإصدار الذي يبلّغ عنه المحرك بعد الربط، والإيداع الذي فُحصت عليه الواجهة",
        "The version the harness reports once linked, and the commit the interface was checked against",
    ),
    "about.version": _l("الإصدار", "Version"),
    "about.commit": _l("الإيداع", "Commit"),
    # the settings file and offline
    "settings.files": _l("ملف الإعدادات", "Settings file"),
    "settings.files_hint": _l(
        "انقل إعداداتك إلى جهاز آخر. لا يحمل الملف أي مفتاح أو قيمة سرية",
        "Move your settings to another computer. The file holds no key or secret value",
    ),
    "settings.export": _l("احفظ الإعدادات في ملف", "Save settings to a file"),
    "settings.import": _l("حمّل الإعدادات من ملف JSON", "Load settings from a JSON file"),
    "settings.import_hint": _l(
        "تُضاف الخوادم والمزوّدون غير الموجودين وتُحدَّث الموجودة. المفاتيح والقيم السرية تُدخلها بنفسك بعد ذلك",
        "Missing servers and providers are added and existing ones updated. You enter keys and secret values "
        "yourself afterwards",
    ),
    "settings.import_bad": _l("الملف ليس ملف إعدادات صالحاً", "This is not a valid settings file"),
    "settings.import_done": _l("{counted}:", "{counted}:"),
    "settings.offline": _l("العمل دون إنترنت", "Working offline"),
    "settings.offline_switch": _l("دون إنترنت", "Offline"),
    "settings.offline_hint": _l(
        "تستعمل التشغيلات المزوّدين والخوادم المحلية فقط، ولا يُتصل بأي عنوان خارج الجهاز",
        "Runs use local providers and servers only, and nothing outside this computer is reached",
    ),
    # the link to the harness
    "link.lost": _l("لا يصل المحرك: {detail}", "The harness cannot be reached: {detail}"),
    "link.retry": _l("أعد الاتصال", "Reconnect"),
    "link.back": _l("عاد الاتصال بالمحرك", "The harness is reachable again"),
    "link.still_lost": _l("ما زال المحرك لا يصل", "The harness is still not reachable"),
    "link.offline": _l(
        "تعمل دون إنترنت: المزوّدون والخوادم البعيدة متوقفة", "Working offline: remote providers and servers are off"
    ),
    "link.go_online": _l("عُد للاتصال", "Go online"),
    "link.simulate": _l("جرّب انقطاع المحرك", "Try a lost harness"),
    # each server's tool catalog
    "server.toolsets_title": _l("مجموعات الأدوات", "Toolsets"),
    "server.toolsets_count": _l("{n} من {total} أداة مفعلة", "{n} of {total} tools on"),
    "server.toolsets_note": _l(
        "core تبقى مفعلة. كل مجموعة تفعّلها تغيّر بصمة قائمة الأدوات، فيلزم تثبيت البصمة الجديدة قبل التشغيل",
        "core stays on. Each toolset you turn on changes the tool list's fingerprint, so pin the new one before a run",
    ),
    "server.catalog_source": _l(
        "قائمة الأدوات مأخوذة من مستودع الخادم عند الإيداع {commit}",
        "The tool list comes from the server repository at commit {commit}",
    ),
    "tools.search": _l("ابحث عن أداة", "Search tools"),
    "tools.filter.all": _l("الكل", "All"),
    "tools.filter.read": _l("قراءة", "Read"),
    "tools.filter.write": _l("كتابة", "Write"),
    "tools.filter.destructive": _l("حذف", "Destructive"),
    "tools.filter.attention": _l("تحتاج قراراً", "Needs a decision"),
    "tools.all_toolsets": _l("كل المجموعات", "All toolsets"),
    "tools.col.name": _l("الأداة", "Tool"),
    "tools.col.toolset": _l("المجموعة", "Toolset"),
    "tools.col.effect": _l("الأثر", "Effect"),
    "tools.col.confirm": _l("التأكيد", "Confirmation"),
    "tools.shown": _l("{n} من {total} أداة", "{n} of {total} tools"),
    "tool.destructive": _l("تحذف", "Deletes"),
    "tool.declared": _l("معلنة", "Declared"),
    "tool.refused_note": _l(
        "أداة هروب (سكربت أو تنفيذ أو تمرير عام): لا يستدعيها الوكيل أبداً",
        "An escape tool (script, eval or generic forwarding): the agent never calls it",
    ),
    "tool.destructive_note": _l(
        "هذه الأداة تحذف من النموذج؛ كل استدعاء لها يحتاج موافقتك",
        "This tool deletes from the model; every call needs your approval",
    ),
    # the first screen (route /start, lane 15): choose any folder as the project folder
    "start.title": _l("افتح مجلد المشروع", "Open the project folder"),
    "start.subtitle": _l(
        "أي مجلد يصلح مجلد مشروع؛ لا يحتاج شيئاً قبله",
        "Any folder can be a project folder; nothing is needed in it beforehand",
    ),
    "start.folder": _l("مجلد المشروع", "Project folder"),
    "start.browse": _l("استعراض", "Browse"),
    "start.open": _l("افتح", "Open"),
    "start.no_folder": _l(
        "أدخل مسار مجلد المشروع أولاً",
        "Enter the project folder path first",
    ),
    "start.missing": _l(
        "المجلد «{folder}» غير موجود. اختر مجلد مشروع موجوداً",
        "The folder “{folder}” does not exist. Choose an existing project folder",
    ),
    "start.harness_unavailable": _l(
        "المحرك غير متاح هنا: {detail}",
        "The harness is not available here: {detail}",
    ),
    "start.failed": _l(
        "تعذر فتح «{folder}»: {detail} اختر مجلدًا آخر",
        "“{folder}” could not be opened: {detail} Choose another folder",
    ),
    # the error card
    "error.action": _l("تعذر تنفيذ الأمر. التفاصيل في السجلات", "The action failed. The details are in the logs"),
    "error.screen": _l("تعذر فتح هذه الشاشة", "This screen could not open"),
    "error.screen_body": _l(
        "حدث خطأ في الواجهة. بقية النافذة تعمل؛ أعد المحاولة أو افتح السجلات",
        "The interface hit an error. The rest of the window works; try again or open the logs",
    ),
    "error.retry": _l("أعد المحاولة", "Try again"),
    "error.logs": _l("افتح السجلات", "Open the logs"),
}
