"""Labels of the skills screens: the library, adding a skill, a skill's page, its checks, and the run's skills tab."""

from __future__ import annotations

from typing import Literal

Lang = Literal["ar", "en"]


def _l(ar: str, en: str) -> dict[Lang, str]:
    return {"ar": ar, "en": en}


SKILL_LABELS: dict[str, dict[Lang, str]] = {
    "skills.title": _l("المهارات", "Skills"),
    "skills.subtitle": _l(
        "تعليمات يحمّلها النموذج عند الحاجة: المصدر والإصدار وما تحتاجه ومن يحمّلها",
        "Instructions the model loads when a job needs them: source, version, what each needs and who loads it",
    ),
    "skills.add": _l("إضافة مهارة", "Add a skill"),
    "skills.add_subtitle": _l(
        "من مجلد على هذا الجهاز أو ملف SKILL.md أو مستودع",
        "From a folder on this computer, a SKILL.md file or a repository",
    ),
    "skills.add_button": _l("أضف", "Add"),
    "skills.add_note": _l(
        "تبدأ المهارة الجديدة معطلة: اقرأها ثم فعّلها. المجلد يُقرأ في مكانه ولا يُنسخ، ولا يكتب التطبيق في مجلد "
        "مهارات أي برنامج.",
        "A new skill starts disabled: read it, then enable it. A folder is read in place, never copied, and the app "
        "writes into no program's skills folder.",
    ),
    "skills.add_server": _l("أضف الخادم", "Add the server"),
    "skills.added": _l("أضيفت", "Added"),
    "skills.any_workflow": _l(
        "و{n} مهارة مفعلة يمكن أن يحمّلها أي سير عمل عند تطابق عبارة",
        "and {n} enabled skills any workflow may load on a trigger",
    ),
    "skills.category": _l("الفئة", "Category"),
    "skills.check": _l("تحقق", "Check"),
    "skills.check_all": _l("تحقق من الكل", "Check all"),
    "skills.checks": _l("التحقق", "Checks"),
    "skills.checks_hint": _l(
        "الأخطاء تمنع التفعيل؛ التنبيهات تعني أن شيئاً تحتاجه غير موجود هنا",
        "Errors stop it from being enabled; warnings mean something it needs is missing here",
    ),
    "skills.content": _l("المحتوى", "Content"),
    "skills.content_hint": _l(
        "نص المهارة يُعرض نصاً كما هو: هو تعليمات للنموذج وليس أوامر للتطبيق",
        "The skill's text is shown as text: it is instructions to the model, not commands to the app",
    ),
    "skills.count": _l("{n} مفعلة من {total}", "{n} enabled of {total}"),
    "skills.description": _l("الوصف (متى تُستخدم)", "Description (when to use it)"),
    "skills.disabled": _l("معطلة", "Disabled"),
    "skills.distinct": _l("مهارات مختلفة", "Distinct skills"),
    "skills.empty": _l(
        "لا مهارات بعد. أضف مجلداً أو ملفاً أو مستودعاً.", "No skills yet. Add a folder, a file or a repository."
    ),
    "skills.enable": _l("مفعلة", "Enabled"),
    "skills.enabled": _l("مفعلة", "Enabled"),
    "skills.errors": _l("{n} أخطاء", "{n} errors"),
    "skills.errors_block": _l(
        "في المهارة أخطاء، فلا يمكن تفعيلها. صحّح الملف ثم اضغط تحقق.",
        "The skill has errors, so it cannot be enabled. Fix the file, then press Check.",
    ),
    "skills.file": _l("مسار ملف SKILL.md", "Path of a SKILL.md file"),
    "skills.file_hint": _l(
        "ملف واحد بلا ملفات مرجعية؛ إن أشار إلى ملفات references فأضف المجلد كله",
        "One file without reference files; if it points to references, add the whole folder",
    ),
    "skills.files": _l("الملفات", "Files"),
    "skills.filter.all": _l("الكل", "All"),
    "skills.filter.enabled": _l("المفعلة", "Enabled"),
    "skills.filter.disabled": _l("المعطلة", "Disabled"),
    "skills.filter.problems": _l("فيها ملاحظات", "With issues"),
    "skills.folder": _l("مسار المجلد", "Folder path"),
    "skills.folder_hint": _l(
        "مجلد مهارة واحدة (فيه SKILL.md) أو مجلد مجموعة مثل نسخة eng-skills: تُقرأ كل المهارات تحته",
        "One skill's folder (holding SKILL.md) or a set such as a clone of eng-skills: every skill under it is read",
    ),
    "skills.for_workflow": _l("المهارات المرتبطة:", "Linked skills:"),
    "skills.frontmatter": _l("الترويسة", "Front matter"),
    "skills.level.error": _l("خطأ", "Error"),
    "skills.level.warning": _l("تنبيه", "Warning"),
    "skills.lines": _l("الأسطر", "Lines"),
    "skills.links": _l("الربط", "Links"),
    "skills.links_hint": _l(
        "بأي سير عمل ترتبط، ومن يحمّلها: القائد أو المنفذون",
        "Which workflows it belongs to, and who loads it: the leader or the executors",
    ),
    "skills.loaded": _l("حُمّلت", "Loaded"),
    "skills.loads": _l("التشغيلات التي حمّلتها", "Runs that loaded it"),
    "skills.loads_hint": _l("الأحدث أولاً", "Newest first"),
    "skills.needs": _l("ما تحتاجه", "What it needs"),
    "skills.needs_hint": _l(
        "الخوادم والبرامج التي يذكرها نصها، وحالتها على هذا الجهاز",
        "The servers and programs its text names, and their state on this computer",
    ),
    "skills.needs_nothing": _l("لا يذكر خوادم ولا برامج", "It names no server and no program"),
    "skills.no_loads": _l("لم يحمّلها أي تشغيل بعد", "No run has loaded it yet"),
    "skills.none_linked": _l("لا شيء", "none"),
    "skills.none_match": _l("لا مهارة تطابق التصفية", "No skill matches the filters"),
    "skills.not_found": _l("لا توجد مهارة بهذا الاسم", "No skill with this name"),
    "skills.open_library": _l("مكتبة المهارات", "Skills library"),
    "skills.outline_note": _l(
        "تجريبي: هذه مهارة من مستودع eng-skills ومعروض هنا مخططها فقط. أضف مجلد eng-skills من جهازك لقراءة نصها كاملاً.",
        "Demo: this skill comes from the eng-skills repository and only its outline is shown. "
        "Add the eng-skills folder from your computer to read its full text.",
    ),
    "skills.program_found": _l("مثبت", "Installed"),
    "skills.program_missing": _l("غير موجود", "Not found"),
    "skills.related": _l("مهارات يذكرها النص", "Skills its text names"),
    "skills.remove_q": _l(
        "إزالة {name} من القائمة؟ مجلدها على الجهاز يبقى كما هو.",
        "Remove {name} from the list? Its folder on this computer stays as it is.",
    ),
    "skills.repo": _l("المستودع", "Repository"),
    "skills.repo_hint": _l(
        "يجلب المحرك المستودع عند تثبيت محدد ويسجله إصداراً للمهارة",
        "The harness fetches the repository at a fixed commit and records it as the skill's version",
    ),
    "skills.roles": _l("من يحمّلها", "Loaded by"),
    "skills.roles_hint": _l(
        "القائد يخطط ويوزع ويراجع؛ المنفذون ينفذون الخطوات. مهارات القواعد العامة تناسب الاثنين.",
        "The leader plans, hands out work and reviews; the executors do the steps. Ground-rule skills suit both.",
    ),
    "skills.rules": _l(
        "المهارة تعليمات للنموذج: لا تفعّل مهارة لم تقرأها. لا تمنح المهارة أي صلاحية: الأدوات وحدود الكتابة والموافقات "
        "تبقى كما هي في إعداد الخوادم وسير العمل.",
        "A skill is instructions to the model: don't enable one you haven't read. A skill grants no permission: tools, "
        "write limits and approvals stay as the servers and workflows set them.",
    ),
    "skills.run_hint": _l(
        "كل سطر مهارة حمّلها التشغيل أو تخطاها: من حمّلها، وفي أي خطوة، ولماذا",
        "Each line is a skill the run loaded or skipped: who loaded it, at which step, and why",
    ),
    "skills.search": _l("بحث بالاسم أو العبارة", "Search by name or trigger"),
    "skills.sections": _l("الأقسام", "Sections"),
    "skills.server_missing": _l("غير مضاف", "Not added"),
    "skills.size": _l("الحجم", "Size"),
    "skills.skipped": _l("تُخطّيت", "Skipped"),
    "skills.source": _l("المصدر", "Source"),
    "skills.team_line": _l(
        "مهارات مفعلة يحمّلها القائد: {leader} · المنفذون: {executor}",
        "Enabled skills the leader may load: {leader} · the executors: {executor}",
    ),
    "skills.team_single": _l(
        "الفريق الآن نموذج واحد، فهو القائد والمنفذ معاً ويحمّل مهارات الدورين.",
        "The team is one model now, so it is both leader and executor and loads the skills of both roles.",
    ),
    "skills.triggers": _l("العبارات التي تستدعيها", "Phrases that call it"),
    "skills.upload": _l("أو ارفع SKILL.md", "Or upload a SKILL.md"),
    "skills.valid": _l(
        "لا ملاحظات: المهارة سليمة وكل ما تحتاجه موجود", "No issues: the skill is sound and all it needs is here"
    ),
    "skills.version": _l("الإصدار", "Version"),
    "skills.warnings": _l("{n} تنبيهات", "{n} warnings"),
    "skills.who": _l("من يحمّلها", "Who loads it"),
    "skills.workflows": _l("سير العمل", "Workflows"),
    "skills.workflows_hint": _l(
        "المرتبطة بسير عمل تُحمّل فيه دائماً؛ بلا ربط يحمّلها أي سير عمل عند تطابق عبارة من وصفها",
        "Linked: always loaded in that workflow. Not linked: any workflow loads it when a phrase of its description "
        "matches",
    ),
    "skills.col.at": _l("الوقت", "Time"),
    "skills.col.run": _l("التشغيل", "Run"),
    "skills.col.role": _l("الدور", "Role"),
    "skills.col.skill": _l("المهارة", "Skill"),
    "skills.col.reason": _l("السبب", "Why"),
    "skills.col.detail": _l("التفصيل", "Detail"),
    "skills.col.outcome": _l("النتيجة", "Outcome"),
    "eng.tab.skills": _l("المهارات", "Skills"),
    "area.skills": _l("المهارات", "Skills"),
    "skillsrc.folder": _l("مجلد", "Folder"),
    "skillsrc.file": _l("ملف", "File"),
    "skillsrc.repo": _l("مستودع", "Repository"),
    "skillcat.none": _l("بلا فئة", "No category"),
    "skillcat.general": _l("عام", "General"),
    "skillcat.modeling": _l("النمذجة", "Modeling"),
    "skillcat.drawing": _l("الرسم", "Drawing"),
    "skillcat.documents": _l("المستندات", "Documents"),
    "skillrole.leader": _l("القائد", "Leader"),
    "skillrole.executor": _l("المنفذ", "Executor"),
    "loadreason.linked": _l("مرتبطة بسير العمل", "Linked to the workflow"),
    "loadreason.trigger": _l("تطابقت عبارة", "A phrase matched"),
    "loadreason.mentioned": _l("ذكرتها مهارة أخرى", "Another skill points to it"),
    "loadreason.engineer": _l("طلبها المهندس", "The engineer asked"),
    "loadout.loaded": _l("حُمّلت", "Loaded"),
    "loadout.skipped": _l("تُخطّيت", "Skipped"),
    "skillissue.no_frontmatter": _l(
        "لا ترويسة: يبدأ SKILL.md بسطر --- ثم name و description ثم ---",
        "No front matter: SKILL.md starts with a --- line, then name and description, then ---",
    ),
    "skillissue.no_name": _l("لا اسم في الترويسة", "No name in the front matter"),
    "skillissue.bad_name": _l(
        "الاسم {detail} غير صالح: حروف لاتينية صغيرة وأرقام وشرطات فقط",
        "The name {detail} is not valid: lowercase letters, digits and hyphens only",
    ),
    "skillissue.name_folder": _l("الاسم لا يطابق اسم المجلد {detail}", "The name does not match the folder {detail}"),
    "skillissue.no_description": _l(
        "لا وصف: الوصف هو ما يقرر به النموذج متى يحمّلها",
        "No description: the model decides when to load it from the description",
    ),
    "skillissue.long_description": _l(
        "الوصف طويل ({detail} حرفاً): قد يُقتطع من قائمة المهارات",
        "The description is long ({detail} characters): the list of skills may cut it",
    ),
    "skillissue.no_when": _l(
        "الوصف لا يقول متى تُستخدم ولا يذكر عبارات تستدعيها",
        "The description says neither when to use it nor which phrases call it",
    ),
    "skillissue.empty_body": _l("لا تعليمات بعد الترويسة", "No instructions after the front matter"),
    "skillissue.long_body": _l(
        "الملف طويل ({detail} سطراً): انقل التفاصيل إلى ملفات references",
        "The file is long ({detail} lines): move detail into reference files",
    ),
    "skillissue.reference_missing": _l("يشير إلى {detail} وهو غير موجود", "It points to {detail}, which is missing"),
    "skillissue.server_missing": _l(
        "يذكر الخادم {detail} وهو غير مضاف في الخوادم",
        "It names the server {detail}, which is not added under servers",
    ),
    "skillissue.program_missing": _l(
        "يذكر {detail} ولم يُعثر عليه على هذا الجهاز",
        "It names {detail}, which was not found on this computer",
    ),
    "skillissue.unreadable": _l("تعذرت قراءته من مصدره: {detail}", "It could not be read from its source: {detail}"),
}
