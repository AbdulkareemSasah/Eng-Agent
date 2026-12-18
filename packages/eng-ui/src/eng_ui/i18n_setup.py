"""Labels of the setup screens (servers, programs, providers, decision models, guide, profile, system check) and of
the run additions (basis, reconciliation, sign-off). Kept apart from i18n.py so that each file stays readable."""

from __future__ import annotations

from typing import Literal

Lang = Literal["ar", "en"]


def _l(ar: str, en: str) -> dict[Lang, str]:
    return {"ar": ar, "en": en}


SETUP_LABELS: dict[str, dict[Lang, str]] = {
    # ---- shared words -------------------------------------------------------------------------------------------
    "test": _l("اختبار", "Test"),
    "test_all": _l("اختبار الكل", "Test all"),
    "open": _l("فتح", "Open"),
    "save": _l("حفظ", "Save"),
    "cancel": _l("إلغاء", "Cancel"),
    "details": _l("التفاصيل", "Details"),
    "confirm": _l("تأكيد", "Confirm"),
    "delete": _l("حذف", "Delete"),
    "remove": _l("إزالة", "Remove"),
    "store": _l("حفظ في مخزن المفاتيح", "Store in the keyring"),
    "next": _l("التالي", "Next"),
    "nav.work": _l("العمل", "Work"),
    "nav.setup": _l("التجهيز", "Setup"),
    "nav.recent": _l("الأخيرة", "Recent"),
    "nav.no_runs": _l("لا تشغيلات بعد", "No runs yet"),
    "settings.sections": _l("أقسام الإعدادات", "Settings sections"),
    "settings.group.app": _l("التطبيق", "App"),
    "settings.group.connect": _l("الاتصال", "Connections"),
    "settings.group.work": _l("العمل", "Work"),
    "settings.group.records": _l("السجلات", "Records"),
    "settings.group.care": _l("النظام", "System"),
    "top.status": _l("الخوادم والنماذج", "Servers and models"),
    "top.status_ok": _l("كل شيء متصل", "All connected"),
    "top.status_attention": _l("يحتاج انتباهك: {n}", "Needs attention: {n}"),
    "top.status_none": _l("لا خوادم", "No servers"),
    "top.side": _l("إظهار الشريط الجانبي أو إخفاؤه", "Show or hide the side bar"),
    "top.check": _l("فحص الخوادم", "Check servers"),
    "top.roles": _l("أدوار النماذج: {n} من 2", "Model roles: {n} of 2"),
    "top.search": _l("بحث وأوامر", "Search and commands"),
    "top.project": _l("المشروع المفتوح: {name}", "Open project: {name}"),
    # ---- connection states --------------------------------------------------------------------------------------
    "conn.unchecked": _l("لم يُفحص", "Not checked"),
    "conn.connected": _l("متصل", "Connected"),
    "conn.error": _l("خطأ", "Error"),
    "conn.disabled": _l("معطّل", "Disabled"),
    # ---- MCP servers --------------------------------------------------------------------------------------------
    "connectors.title": _l("خوادم MCP", "MCP servers"),
    "connectors.subtitle": _l(
        "خادم مستقل لكل برنامج، وأي خادم MCP آخر تضيفه بنفسك",
        "One standalone server per program, and any other MCP server you add",
    ),
    "connectors.count": _l("{n} متصل من {total}", "{n} of {total} connected"),
    "connectors.add": _l("إضافة خادم", "Add server"),
    "connectors.add_subtitle": _l(
        "خادم stdio يشغّله المحرك بأمر مطلق، أو خادم HTTP بعنوانه",
        "A stdio server the harness starts by an absolute command, or an HTTP server by its address",
    ),
    "connectors.empty": _l(
        "لا خوادم بعد. أضف خادم البرنامج الذي تعمل عليه", "No servers yet. Add your program's server"
    ),
    "connectors.not_found": _l("لا يوجد خادم بهذا الاسم", "No server by that name"),
    "connectors.remove_q": _l("إزالة الخادم {name} وأسراره؟", "Remove the server {name} and its secret values?"),
    "connectors.rules": _l(
        "كل أداة لا تُعلن قراءةً أو كتابةً تُعامل ككتابة تحتاج موافقتك. أدوات التنفيذ الحر "
        "(تشغيل النصوص البرمجية وتقييم الشيفرة وما يشبههما) مرفوضة. "
        "بصمة قائمة الأدوات تُثبّت، وأي تغيير فيها يوقف التشغيل.",
        "Any tool not declared read or write is treated as a write that needs your approval. Free execution tools "
        "(script, eval and the like) are refused. The tool list's fingerprint is pinned, and any change stops the run.",
    ),
    "server.stdio": _l("stdio (أمر محلي)", "stdio (local command)"),
    "server.http": _l("HTTP (عنوان)", "HTTP (address)"),
    "server.sse": _l("SSE (HTTP الأقدم)", "SSE (older HTTP)"),
    "server.headers": _l(
        "الترويسات Name: value، واحدة في كل سطر. لا تضع مفتاحًا هنا",
        "Headers Name: value, one per line. Do not put a key here",
    ),
    "server.secret_header": _l("اسم الترويسة (مثل Authorization)", "Header name (such as Authorization)"),
    "server.secrets_remote": _l(
        "ترويسات سرية مثل Authorization. تُحفظ في مخزن مفاتيح النظام، ولا تعود تظهر",
        "Secret headers such as Authorization. Kept in the system key store and never shown again",
    ),
    "server.command": _l("الأمر (مسار مطلق)", "Command (absolute path)"),
    "server.args": _l("الوسائط، واحدة في كل سطر", "Arguments, one per line"),
    "server.reviewed_edits": _l(
        "إعلانات أدوات الخادم تعديلات مراجَعة على ملف تعريف الخادم، لا إعدادات؛ لا تغيّرها هذه الصفحة. "
        "القيم السرية وتثبيت البصمة يُغيَّران من بطاقة الخادم في صفحة الخوادم.",
        "A server's tool declarations are reviewed edits to its profile file, not settings; this page does not "
        "change them. Secret values and the fingerprint pin are changed from the server's card on the servers page.",
    ),
    "server.reviewed_hint": _l(
        "لا تكتب مفتاحًا أو كلمة سر هنا: أضف القيمة السرية تحت «القيم السرية» "
        "في بطاقة هذا الخادم، حيث تذهب إلى مخزن المفاتيح.",
        "Do not write a key or password here: add a secret value under Secret values on this server's card, "
        "where it goes to the credential store.",
    ),
    "server.env_hidden": _l(
        "قيم المتغيرات لا تُعرض: المتغير المذكور باسمه فقط يحتفظ بقيمته المحفوظة، واكتب NAME=value لتغييرها",
        "Variable values are not shown: a variable listed by its name alone keeps its stored value; "
        "type NAME=value to change it",
    ),
    "server.args_hidden": _l(
        "قيم الوسائط لا تُعرض لأنها قد تحمل بيانات اعتماد؛ اضغط «عرض الوسائط» لهذا الخادم، وما لا تغيّره يُحفظ كما هو",
        "Argument values are not shown, as they may hold a credential; press Show arguments for this server, and "
        "what you leave unchanged is kept as stored",
    ),
    "server.args_count": _l("{n} وسائط، مخفية", "{n} arguments, hidden"),
    "server.args_show": _l("عرض الوسائط", "Show arguments"),
    "server.env": _l("المتغيرات NAME=value، واحد في كل سطر", "Variables NAME=value, one per line"),
    "server.secrets_hint": _l(
        "لا تكتب مفتاحًا أو كلمة سر هنا. أضفها في القيم السرية بعد الحفظ",
        "Do not write a key or password here. Add it under secret values after saving",
    ),
    "server.url": _l("العنوان (https، أو http على هذا الجهاز فقط)", "Address (https, or http on this computer only)"),
    "server.http_note": _l(
        "الخادم البعيد يُضاف ويُختبر وتُعلن أدواته هنا. المحرك الحالي يشغّل خوادم stdio فقط، فلن يستعمله أي تشغيل "
        "قبل أن يضيف المحرك نقل HTTP وSSE (بند في خطوات الربط)",
        "A remote server is added, tested and declared here. The harness runs stdio servers only today, so no run uses "
        "it until the harness adds the HTTP and SSE transports (a linking step)",
    ),
    "server.toolsets": _l("مجموعات الأدوات المفعّلة، مفصولة بفاصلة", "Enabled toolsets, comma separated"),
    "server.adapter": _l("المحوّل", "Adapter"),
    "server.program": _l("البرنامج الذي يخدمه", "Program it serves"),
    "server.no_program": _l("لا برنامج (أداة عامة)", "No program (general tool)"),
    "server.dedicated": _l("محوّل مخصص", "Dedicated adapter"),
    "server.generic": _l("محوّل عام بملف تعريف", "Generic adapter with a profile"),
    "server.third_party": _l("خادم طرف ثالث", "Third-party server"),
    "server.third_party_note": _l(
        "خادم ليس من خوادم المنظومة: أعلن أثر كل أداة قبل أن يستعملها أي تشغيل",
        "Not one of the platform's servers: declare every tool's effect before any run uses it",
    ),
    "server.settings": _l("الإعدادات", "Settings"),
    "server.secrets": _l("القيم السرية", "Secret values"),
    "server.secrets_store": _l(
        "تُحفظ في مخزن المفاتيح وتُمرَّر للخادم كمتغيرات، ولا تظهر مرة أخرى",
        "Kept in the keyring and passed to the server as variables; never shown again",
    ),
    "server.no_secrets": _l("لا قيم سرية", "No secret values"),
    "server.secret_name": _l("اسم المتغير", "Variable name"),
    "server.secret_value": _l("القيمة", "Value"),
    "server.tools": _l("الأدوات", "Tools"),
    "server.tools_hint": _l(
        "ما تقرؤه كل أداة أو تكتبه، ومتى تحتاج موافقتك", "What each tool reads or writes, and when it needs you"
    ),
    "server.no_tools": _l("اختبر الاتصال لقراءة الأدوات", "Test the connection to read the tools"),
    "server.fingerprint": _l("بصمة الأدوات", "Tool fingerprint"),
    "server.pinned": _l("المثبّتة", "Pinned"),
    "server.pin": _l("تثبيت البصمة الحالية", "Pin the current fingerprint"),
    "server.pin_current": _l("تثبيت الأدوات الحالية", "Pin current tools"),
    "server.pin_q": _l(
        "تثبيت بصمة الأدوات التي يقدّمها {name} الآن في harness.toml؟ سيستعملها فحص البناء وفحص النظام "
        "بدل البصمة المعبّأة.",
        "Pin the fingerprint of the tools {name} serves now in harness.toml? The build check and doctor "
        "will use it instead of the packaged fingerprint.",
    ),
    "server.packaged": _l("المعبّأة", "Packaged"),
    "server.pin_none": _l("لا تثبيت مضبوط؛ تُستعمل البصمة المعبّأة", "No pin is set; the packaged fingerprint is used"),
    "server.pin_matches": _l("التثبيت يطابق البصمة المعبّأة", "The pin matches the packaged fingerprint"),
    "server.pin_differs": _l("التثبيت يختلف عن البصمة المعبّأة", "The pin differs from the packaged fingerprint"),
    "server.pin_no_packaged": _l(
        "تعذّرت قراءة البصمة المعبّأة لهذا المحوّل", "No packaged fingerprint could be read for this adapter"
    ),
    "server.secret_missing": _l("غير محفوظة", "Not stored"),
    "server.not_tested": _l("لم يُختبر", "Not tested"),
    "server.check_ok": _l("فُحص: متصل", "Checked: connected"),
    "server.check_use_test": _l(
        "استخدم زر الاختبار في هذه البطاقة لاختباره.", "Use this card's Test button to test it."
    ),
    "server.declared_title": _l("الأدوات المعلنة", "Declared tools"),
    "server.declared_none": _l("لا أدوات معلنة بعد", "No tools declared yet"),
    "server.declare_tool": _l("اسم الأداة", "Tool name"),
    "server.drifted": _l("تغيّرت الأدوات منذ التثبيت", "Tools changed since pinning"),
    "tool.declare": _l("إعلان", "Declare"),
    "tool.refused": _l("مرفوضة: تنفيذ حر", "Refused: free execution"),
    "tool.undeclared": _l("غير معلنة: تُعامل ككتابة", "Undeclared: treated as a write"),
    "effect.read": _l("قراءة", "Read"),
    "effect.write": _l("كتابة", "Write"),
    "confirm.never": _l("بلا موافقة", "No approval"),
    "confirm.approved": _l("بموافقتك", "With your approval"),
    "confirm.owned": _l("على ما أنشأه التشغيل فقط", "Only on what the run created"),
    "confirm.host_dialog": _l("نافذة البرنامج", "Program dialog"),
    # ---- installed programs -------------------------------------------------------------------------------------
    "programs.title": _l("البرامج المثبتة", "Installed programs"),
    "programs.subtitle": _l(
        "البرامج الهندسية المدعومة على هذا الجهاز وخادم كل منها",
        "Supported engineering programs here and their servers",
    ),
    "programs.count": _l("{n} برنامج", "{n} programs"),
    "programs.scan": _l("إعادة الفحص", "Scan again"),
    "programs.none": _l("لم يُعثر على برنامج مدعوم", "No supported program found"),
    "programs.demo": _l(
        "هذا ليس جهاز ويندوز فيه البرامج، فالقائمة تجريبية",
        "This is not a Windows computer with the programs, so the list is a demo",
    ),
    "programs.real": _l("قُرئت من سجل ويندوز لهذا الجهاز، للقراءة فقط", "Read from this computer's Windows registry"),
    "programs.not_tested": _l("لم يُختبر حيًا", "Not tested live"),
    "programs.no_server": _l("لا خادم مسجّل لهذا البرنامج", "No server registered for this program"),
    "programs.missing": _l("غير موجودة هنا", "Not found here"),
    # ---- model providers ----------------------------------------------------------------------------------------
    "providers.title": _l("مزوّدو النماذج", "Model providers"),
    "providers.subtitle": _l(
        "نموذج القرار ونموذج اللغة، وكل مزوّد بعنوانه ومفتاحه", "The decision model and the LLM, each with its key"
    ),
    "providers.count": _l("{n} مزوّد", "{n} providers"),
    "providers.add": _l("إضافة مزوّد", "Add provider"),
    "providers.add_subtitle": _l(
        "أي مزوّد بأي عنوان: اختر نمط واجهته، متوافق مع OpenAI أو مع Anthropic، أو نموذجًا محليًا على هذا الجهاز",
        "Any provider at any address: pick its API style, OpenAI-compatible or Anthropic-compatible, or a local model "
        "on this computer",
    ),
    "providers.empty": _l("لا مزوّدين بعد", "No providers yet"),
    "providers.not_found": _l("لا يوجد مزوّد بهذا الاسم", "No provider by that name"),
    "providers.remove_q": _l("إزالة المزوّد {name} ومفتاحه؟", "Remove the provider {name} and its key?"),
    "providers.keys_note": _l(
        "المفاتيح في مخزن المفاتيح فقط، لا في ملف ولا في سجل", "Keys live in the keyring only, never in a file or log"
    ),
    "providers.keys_store": _l("مفتاح هذا المزوّد", "This provider's key"),
    "providers.phase_note": _l(
        "في المرحلة الأولى يقرر المحرك بالقواعد والمهندس فقط؛ النماذج تعمل في الظل حتى تُطلقها",
        "In phase 1 the harness decides by rules and the engineer only; models run in shadow until you release them",
    ),
    "provider.kind": _l("نمط الواجهة", "API style"),
    "provider.test_request": _l(
        "الاختبار يرسل طلبًا واحدًا بنمطه: {request}", "The test sends one request in its style: {request}"
    ),
    "provider.local": _l("محلي", "Local"),
    "provider.local_switch": _l("نموذج محلي على هذا الجهاز", "Local model on this computer"),
    "provider.local_no_key": _l("المزوّد المحلي لا يحتاج مفتاحًا", "A local provider needs no key"),
    "provider.model_version": _l("إصدار النموذج", "Model version"),
    "provider.timeout": _l("مهلة الطلب (ms)", "Request timeout (ms)"),
    "provider.timeout_hint": _l("مطلوبة، بلا قيمة افتراضية", "Required, with no default"),
    "provider.tokens": _l("أقصى رموز للرد (لنموذج اللغة)", "Max output tokens (for the LLM)"),
    "provider.anthropic_note": _l(
        "نمط Anthropic يرسل حدًا أقصى للرد مع كل طلب، فهو مطلوب هنا. المزوّد يُضاف ويُختبر ويُعيَّن من هذه الشاشة",
        "The Anthropic style sends an output limit with every request, so it is required here. The provider is "
        "added, tested and assigned from this screen",
    ),
    "provider.new_key": _l("مفتاح جديد", "New key"),
    "provider.ok": _l("متصل", "Connected"),
    "providers.preset": _l("مزود جاهز", "Ready-made provider"),
    "providers.custom": _l("مخصص", "Custom"),
    "provider.preset_hint": _l(
        "اختر مزودًا جاهزًا: الصق المفتاح فقط، ثم اختر النموذج والمستوى",
        "Pick a ready-made provider: paste only the key, then choose the model and level",
    ),
    "provider.effort": _l("مستوى التفكير (اختياري)", "Reasoning effort (optional)"),
    "preset.key": _l("مفتاح المزوّد", "Provider key"),
    "preset.tested": _l("المفتاح يعمل", "The key works"),
    "preset.refresh": _l("تحديث القائمة", "Refresh"),
    "preset.models": _l("نماذج يمكنك استخدامها", "Models you can use"),
    "preset.level": _l("مستوى التفكير", "Reasoning level"),
    "preset.no_level": _l("دون مستوى", "No level"),
    "preset.levels_reported": _l("مُبلَّغ من المزود", "reported by the provider"),
    "preset.levels_documented": _l(
        "مستويات موثقة؛ وقد يرفض المزود بعضها", "documented levels; the provider may refuse some"
    ),
    "preset.pick_model": _l("اختر نموذجًا أولًا", "Choose a model first"),
    "preset.auth_bearer": _l(
        "المصادقة: مفتاح في ترويسة التفويض", "Authenticates with a key in the Authorization header"
    ),
    "preset.auth_x_api_key": _l("المصادقة: مفتاح في x-api-key", "Authenticates with a key in the x-api-key header"),
    "kind.openai-compatible": _l("متوافق مع OpenAI", "OpenAI-compatible"),
    "kind.anthropic-compatible": _l("متوافق مع Anthropic", "Anthropic-compatible"),
    "kind.typesafe": _l("Jev (typesafe)", "Jev (typesafe)"),
    "role.decision": _l("نموذج القرار", "Decision model"),
    "role.llm": _l("نموذج اللغة", "LLM"),
    "role.decision_shadow": _l(
        "يجيب في وضع الظل عبر النمط المتوافق مع OpenAI، وإجابة المهندس هي المعتمدة. آخر فحص: {state}",
        "Answers in shadow over the OpenAI-compatible style; the engineer's answer is the one that counts. "
        "Last check: {state}",
    ),
    "role.decision_not_built": _l(
        "لا يجيب بعد: صيغة نموذج القرار غير مبنية لأسلوب {kind}",
        "Does not answer yet: the decision model's wire format is not built for the {kind} style",
    ),
    "role.decision_hint": _l(
        "يختار بين خيارات معروفة عند نقاط القرار، بمهلة قصيرة", "Picks between known options at decision points, fast"
    ),
    "role.llm_hint": _l(
        "يقرأ رسائل التحليل والحالات غير المألوفة، بمهلة أطول", "Reads analysis messages and unusual cases, slower"
    ),
    "perr.no_key": _l("لا مفتاح محفوظ", "No key stored"),
    "perr.credential_store": _l("تعذّرت قراءة مخزن المفاتيح", "The keyring could not be read"),
    "perr.network": _l("تعذّر الوصول إلى العنوان", "The address could not be reached"),
    "perr.timeout": _l("انتهت المهلة", "Timed out"),
    "perr.auth": _l("رُفض المفتاح", "The key was refused"),
    "perr.rate_limited": _l("تجاوز حد الطلبات", "Rate limited"),
    "perr.http_status": _l("رد الخادم بخطأ", "The server answered with an error"),
    "perr.bad_response": _l("رد غير مفهوم", "The answer could not be read"),
    "perr.invalid_output": _l("المخرجات خارج الخيارات", "The output was outside the options"),
    "perr.redaction_blocked": _l("أوقفه فحص البيانات الخاصة", "Stopped by the private-data check"),
    "perr.not_implemented": _l("غير مدعوم في المحرك بعد", "Not supported by the harness yet"),
    "pfix.no_key": _l("الصق المفتاح ثم اضغط «اختبار»", "Paste the key, then press Test"),
    "pfix.credential_store": _l(
        "تحقق من مخزن المفاتيح على هذا الجهاز ثم اضغط «اختبار»",
        "Check the credential store on this computer, then press Test",
    ),
    "pfix.network": _l(
        "تحقق من اتصال الإنترنت ثم اضغط «تحديث القائمة»", "Check the internet connection, then press Refresh"
    ),
    "pfix.timeout": _l("حاول مرة أخرى بعد قليل بالضغط على «تحديث القائمة»", "Try again shortly by pressing Refresh"),
    "pfix.auth": _l(
        "تحقق من المفتاح والصقه من جديد ثم اضغط «اختبار»",
        "Check the key, paste it again, then press Test",
    ),
    "pfix.rate_limited": _l("انتظر دقيقة ثم اضغط «تحديث القائمة»", "Wait a minute, then press Refresh"),
    "pfix.http_status": _l(
        "المزوّد لم يُرجع قائمة النماذج؛ اضغط «تحديث القائمة»، وإن تكرر فاكتب معرّف النموذج يدويًا عبر «مخصص»",
        "The provider returned no model list; press Refresh, and if it repeats, type the model id by hand "
        "through Custom",
    ),
    "pfix.bad_response": _l(
        "المزوّد لم يُرجع قائمة النماذج؛ اضغط «تحديث القائمة»، وإن تكرر فاكتب معرّف النموذج يدويًا عبر «مخصص»",
        "The provider returned no model list; press Refresh, and if it repeats, type the model id by hand "
        "through Custom",
    ),
    "pfix.invalid_output": _l(
        "اضغط «اختبار» مرة أخرى، وإن تكرر فغيّر المستوى أو اتركه «دون مستوى»",
        "Press Test again, and if it repeats, change the level or leave it at No level",
    ),
    "pfix.redaction_blocked": _l(
        "أزل البيانات الخاصة من النص ثم اضغط «اختبار»", "Remove the private data from the text, then press Test"
    ),
    "pfix.not_implemented": _l("جرّب مزوّدًا آخر، أو أكمل عبر «مخصص»", "Try another provider, or continue through Custom"),
    # ---- decision models ----------------------------------------------------------------------------------------
    "decisions.title": _l("نماذج القرار", "Decision models"),
    "decisions.subtitle": _l(
        "من يقرر عند كل نقطة، ومتى يُسمح للنموذج أن يقرر وحده", "Who decides at each point, and when a model may alone"
    ),
    "decisions.count": _l("{n} نقطة في الظل", "{n} points in shadow"),
    "decisions.roles": _l("الأدوار", "Roles"),
    "decisions.none": _l("لا أحد", "None"),
    "decisions.local_only": _l("نماذج محلية فقط", "Local models only"),
    "decisions.local_only_hint": _l("لا يغادر أي طلب هذا الجهاز", "No request leaves this computer"),
    "decisions.points": _l("نقاط القرار", "Decision points"),
    "decisions.points_hint": _l(
        "حدود السياسة من مواصفة المحرك: الثقة بين 0.85 و1.0",
        "Policy bounds from the harness spec: confidence 0.85 to 1.0",
    ),
    "decisions.phase1": _l(
        "المرحلة الأولى: يقرر المحرك بالقواعد والمهندس فقط. نماذج القرار تعمل في الظل: تُقيَّم ولا يُعمل بقرارها "
        "حتى تُطلق النقطة بسجل منك",
        "Phase 1: the harness decides by rules and the engineer only. Decision models run in shadow: they are "
        "evaluated, and their answers are not used until you release the point with a record",
    ),
    "decisions.wire_not_built": _l(
        (
            "صيغة إرسال نموذج القرار مبنية للنمط المتوافق مع OpenAI وحده، والمزوّد المختار لدور القرار ليس منه. "
            "لذلك يجيب المهندس عن كل نقطة قرار في التشغيل."
        ),
        "The decision model's wire format is built for the OpenAI-compatible style only, and the chosen decision "
        "provider does not speak it. The engineer answers each decision point in the run.",
    ),
    "decisions.shadow": _l("في الظل", "In shadow"),
    "decisions.released": _l("مُطلقة", "Released"),
    "decisions.require_engineer": _l("المهندس يقرر دائمًا", "The engineer always decides"),
    "decisions.min_confidence": _l("أدنى ثقة", "Minimum confidence"),
    "decisions.timeout_model": _l("مهلة نموذج القرار", "Decision model timeout"),
    "decisions.timeout_llm": _l("مهلة نموذج اللغة", "LLM timeout"),
    "decisions.evaluation": _l("التقييم", "Evaluation"),
    "decisions.cases": _l("الحالات: {n} من 50", "Cases: {n} of 50"),
    "decisions.agreement": _l("التوافق: {v} (المطلوب 0.95)", "Agreement: {v} (needs 0.95)"),
    "decisions.eligible": _l("مؤهلة للإطلاق", "Eligible for release"),
    "decisions.not_eligible": _l("غير مؤهلة بعد", "Not eligible yet"),
    "decisions.record": _l("سجل قرار الإطلاق", "Release decision record"),
    "decisions.release": _l("إطلاق", "Release"),
    "decisions.record_shown": _l("أُطلقت بالسجل: {record}", "Released by record: {record}"),
    "decisions.to_shadow": _l("إعادتها إلى الظل", "Return to shadow"),
    "decisions.shadow_suggestion": _l(
        "حتى تُطلق هذه النقطة، تُعرض إجابة النموذج اقتراحًا في الظل فقط ويقرر المهندس",
        "Until this point is released, a model's answer is shown as a shadow suggestion only and the engineer decides",
    ),
    "decisions.stricter_hint": _l(
        "لا يمكن لتغييرات السياسة إلا أن تجعل هذه النقطة أكثر تشددًا: يمكن إيقاف طبقة نموذج، ويمكن اشتراط المهندس، "
        "ولا يمكن إلا رفع أدنى ثقة",
        "Policy changes can only make this point stricter: a model tier can be turned off, the engineer can be "
        "required, and the minimum confidence can only rise",
    ),
    "reason.too_few_cases": _l("حالات أقل من 50", "Fewer than 50 cases"),
    "reason.low_agreement": _l("توافق أقل من 0.95", "Agreement below 0.95"),
    "reason.calibration_not_evaluated": _l("المعايرة لم تُقيَّم بعد", "Calibration not evaluated yet"),
    # ---- guide, profile, system check, workflows ----------------------------------------------------------------
    "home.guide": _l(
        "ثلاث خطوات قبل أول تشغيل: المزوّد، البرنامج، اسمك", "Three steps before the first run: provider, program, you"
    ),
    "home.open_guide": _l("ابدأ", "Start"),
    "welcome.title": _l("دليل البدء", "Getting started"),
    "welcome.subtitle": _l("جهّز المزوّد والبرنامج واسمك", "Set up the provider, the program and your name"),
    "welcome.provider": _l("المزوّد", "Provider"),
    "welcome.programs": _l("البرنامج", "Program"),
    "welcome.profile": _l("أنت", "You"),
    "welcome.provider_text": _l(
        "اختبر مزوّدًا واحدًا على الأقل. يمكنك المتابعة بدونه لأن المرحلة الأولى تعمل بالقواعد والمهندس",
        "Test at least one provider. You can go on without one, since phase 1 runs on rules and the engineer",
    ),
    "welcome.provider_optional": _l("المزوّد اختياري في المرحلة الأولى", "A provider is optional in phase 1"),
    "welcome.programs_text": _l(
        "افحص البرامج المثبتة واختبر خادم البرنامج الذي ستعمل عليه",
        "Scan the installed programs and test the server of the one you will use",
    ),
    "welcome.no_server": _l("لا خادم متصل بعد", "No server connected yet"),
    "welcome.profile_text": _l("اسمك يُكتب في كل موافقة وتوقيع", "Your name goes on every approval and sign-off"),
    "welcome.ready": _l("جاهز: مزوّد وخادم متصلان", "Ready: a provider and a server are connected"),
    "welcome.finish": _l("إنهاء", "Finish"),
    "welcome.skip": _l("تخطٍّ الآن", "Skip for now"),
    "profile.title": _l("الملف الشخصي", "Profile"),
    "profile.subtitle": _l("من يوافق ويوقّع في هذا الجهاز", "Who approves and signs on this computer"),
    "profile.role": _l("الصفة", "Role"),
    "profile.note": _l(
        "الاسم يُسجّل مع كل قرار في سجل التدقيق", "The name is recorded with every decision in the audit journal"
    ),
    "profile.unset": _l("بلا اسم", "No name"),
    "doctor.title": _l("فحص النظام", "System check"),
    "doctor.subtitle": _l(
        "الخوادم والمزوّدون والبرامج ومجلد المشروع في فحص واحد",
        "Servers, providers, programs and the project folder at once",
    ),
    "doctor.run": _l("تشغيل الفحص", "Run the check"),
    "doctor.empty": _l("لم يُشغّل الفحص بعد", "The check has not run yet"),
    "doctor.area": _l("الجزء", "Area"),
    "doctor.detail": _l("التفاصيل", "Detail"),
    "area.workspace": _l("مجلد المشروع", "Project folder"),
    "area.server": _l("خادم", "Server"),
    "area.provider": _l("مزوّد", "Provider"),
    "area.program": _l("البرامج", "Programs"),
    "area.decisions": _l("القرار", "Decisions"),
    "check.ok": _l("سليم", "OK"),
    "check.warn": _l("تنبيه", "Warning"),
    "check.error": _l("خطأ", "Error"),
    "check.idle": _l("معلومة", "Info"),
    "workflows.title": _l("سير العمل", "Workflows"),
    "workflows.subtitle": _l(
        "ما يستطيع المحرك تشغيله، وقوالب أساس التصميم لكل منها", "What the harness can run, with design basis templates"
    ),
    "workflows.start": _l("تشغيل", "Run"),
    "workflows.template": _l("القالب: {t}", "Template: {t}"),
    # ---- settings additions -------------------------------------------------------------------------------------
    "settings.open": _l("فتح", "Open"),
    "settings.workspace_hint": _l(
        "المجلد الذي تحفظ فيه التشغيلات والمشاريع", "The folder that keeps your runs and projects"
    ),
    "settings.workspace_is": _l("مجلد المشروع المفتوح", "The open project folder"),
    "settings.no_workspace": _l("لا مجلد مشروع مفتوح", "No project folder open"),
    "settings.folder": _l("المجلد", "Folder"),
    "settings.open_another": _l("افتح مجلد مشروع آخر", "Open another project folder"),
    "settings.your_name": _l("اسمك", "Your name"),
    "settings.name_missing": _l("لم يُحدَّد بعد", "Not set yet"),
    "settings.your_name_hint": _l(
        "يظهر اسمك على كل موافقة وكل توقيع", "Your name goes on every approval and every sign-off"
    ),
    "settings.open_path": _l("مسار مجلد مشروع آخر", "Another project folder's path"),
    "settings.recent": _l("المفتوحة مؤخرًا", "Recent"),
    "settings.setup": _l("التجهيز", "Setup"),
    # ---- run setup ----------------------------------------------------------------------------------------------
    # Basis value labels by path, in the interface's language; a path with no entry here shows the harness's own
    # label. English is the harness's label for the path, Arabic its translation.
    "basis.design.code_pack": _l("حزمة الكود للفحوص", "Code pack of the checks"),
    "basis.seismic.design_category": _l("فئة التصميم الزلزالي", "Seismic design category"),
    "basis.seismic.special_system": _l("هل يُستخدم نظام زلزالي خاص", "Whether a special seismic system is used"),
    "basis.foundation.allowable_bearing_pressure_kPa": _l("ضغط التحمل المسموح", "Allowable bearing pressure"),
    "basis.foundation.allowable_bearing_kind": _l(
        "هل ضغط التحمل الكلي أم الصافي", "Whether the allowable pressure is gross or net"
    ),
    "basis.foundation.soil_unit_weight_kN_m3": _l(
        "وزن التربة فوق القاعدة", "Unit weight of the soil above the footing"
    ),
    "basis.foundation.soil_depth_above_footing_mm": _l("عمق التربة فوق القاعدة", "Depth of soil above the footing"),
    "basis.foundation.surcharge_kPa": _l("الحمل الإضافي على التربة", "Surcharge on the soil above the footing"),
    "basis.materials.concrete_unit_weight_kN_m3": _l("الوزن النوعي للخرسانة", "Unit weight of concrete"),
    "basis.materials.concrete_fc_MPa": _l("مقاومة الخرسانة للضغط", "Concrete compressive strength"),
    "basis.materials.concrete_class": _l("نوع الخرسانة", "Concrete class"),
    "basis.materials.rebar_fy_MPa": _l("إجهاد خضوع التسليح", "Reinforcement yield strength"),
    "basis.materials.rebar_coating": _l("طلاء التسليح", "Rebar coating"),
    "basis.durability.cover_footing_mm": _l("غطاء خرسانة القواعد", "Concrete cover of footings"),
    "basis.limits.ratio_limit_ratio": _l("حد نسبة تصميم البرنامج", "Limit of the host design ratio"),
    "basis.foundation.min_plan_dimension_mm": _l("أصغر مقاس أفقي مقبول", "Smallest accepted plan size"),
    "basis.foundation.max_plan_dimension_mm": _l("أكبر مقاس أفقي مقبول", "Largest accepted plan size"),
    "basis.foundation.plan_increment_mm": _l("خطوة تغيير المقاس الأفقي", "Plan size increment"),
    "basis.foundation.plan_shape": _l("شكل القاعدة الأفقي", "Footing plan shape"),
    "basis.foundation.min_depth_mm": _l("أصغر عمق مقبول للقاعدة", "Smallest accepted footing depth"),
    "basis.foundation.max_depth_mm": _l("أكبر عمق مقبول للقاعدة", "Largest accepted footing depth"),
    "basis.foundation.depth_increment_mm": _l("خطوة تغيير العمق", "Footing depth increment"),
    "basis.foundation.reaction_point": _l("نقطة رد الفعل للقاعدة", "Reaction point of the footing"),
    "basis.foundation.min_clear_distance_mm": _l("أصغر مسافة خالصة مقبولة", "Smallest accepted clear distance"),
    "basis.reinforcement.bar_diameter_mm": _l("قطر الأسياخ", "Bar diameter"),
    "basis.reinforcement.max_spacing_mm": _l("أكبر تباعد مقبول للأسياخ", "Largest accepted bar spacing"),
    "basis.reinforcement.min_spacing_mm": _l("أصغر تباعد مقبول للأسياخ", "Smallest accepted bar spacing"),
    "basis.reinforcement.spacing_increment_mm": _l("خطوة تغيير التباعد", "Bar spacing increment"),
    "basis.reinforcement.bottom_layer": _l("طبقة التسليح السفلية", "Bottom reinforcement layer"),
    "basis.compare.angle_deg": _l("تفاوت المقارنة في الزوايا", "Comparison tolerance of angles"),
    "basis.compare.length_mm": _l("تفاوت المقارنة في الأطوال", "Comparison tolerance of lengths"),
    "basis.checks.equilibrium_relative_tolerance_ratio": _l(
        "التفاوت النسبي لفحص الاتزان", "Relative tolerance of the equilibrium check"
    ),
    "basis.attempts.footing_rounds": _l("جولات التحجيم قبل توقف التشغيل", "Sizing rounds before the run stops"),
    "basis.attempts.cases": _l("محاولات تسمية حالات التحميل الموجودة", "Attempts to name existing load cases"),
    "basis.safe.cross_check": _l("التحقق المتقاطع في نموذج القواعد المنفصل", "SAFE cross-check"),
    "setup.step_what": _l("1. ما العمل", "1. What to do"),
    "setup.step_what_hint": _l("سير العمل كما يعرّفه المحرك", "The workflows as the harness declares them"),
    "setup.step_model": _l("2. على أي نموذج", "2. On which model"),
    "setup.step_basis": _l("3. أساس التصميم", "3. The design basis"),
    "setup.step_write": _l("4. كيف يكتب", "4. How it may write"),
    "setup.step_start": _l("5. جاهز للبدء", "5. Ready to start"),
    "setup.needs": _l("يحتاج", "Needs"),
    "setup.needs_none": _l("لم يسمِّ المحرك برنامجًا", "The harness names no program"),
    "setup.no_workflows": _l("لا يقدّم المحرك أي سير عمل", "The harness offers no workflow"),
    "setup.no_basis": _l("لا يأخذ سير العمل هذا أساس تصميم", "This workflow takes no design basis"),
    "setup.mode_plain.dry_run": _l("تشغيل دون كتابة", "Dry run, writes nothing"),
    "setup.mode_plain.trial": _l("تجربة على نسخة من الملف", "Trial on a copy of the file"),
    "setup.mode_plain.production": _l(
        "إنتاج: يكتب في الملف بعد موافقتك على كل كتابة", "Production: writes to the file after you approve each write"
    ),
    "setup.not_available": _l("غير متاح", "Not available"),
    "setup.dry_run_why": _l(
        "التشغيل دون كتابة غير متاح: كل أوضاع المحرك تكتب، على نسخة أو في الملف بعد موافقتك؛ "
        "استعمل التشغيل التجريبي على نسخة، فلا يُمسّ ملفك",
        "Dry run is not available: every mode of the harness writes, to a copy or to the file after your approval; "
        "use Trial on a copy, which leaves your file untouched",
    ),
    "setup.template": _l("القالب", "Template"),
    "setup.template_hint": _l("آخر قالب استعملته يأتي أولًا", "The template you used last comes first"),
    "setup.basis_hint": _l(
        "راجع كل قسم وأكّده. القيم المطلوبة في كل تشغيل فارغة وعليك إدخالها",
        "Review and confirm every section. Values asked each run are empty and need you",
    ),
    "setup.detected_note": _l(
        "قُرئت من النموذج؛ تأكد منها كأي قيمة أخرى", "Read from the model; confirm them like any other value"
    ),
    "setup.confirm_section": _l("راجعت هذا القسم", "I reviewed this section"),
    "setup.browse": _l("استعراض", "Browse"),
    "setup.from_project": _l("من المشروع المفتوح", "From the open project"),
    "setup.freeze_note": _l(
        "عند البدء يُجمَّد أساس التصميم ولا يتغير أثناء التشغيل", "Starting freezes the basis for the whole run"
    ),
    "setup.mode_note.dry_run": _l(
        "لا يكتب شيئًا في النموذج: يقرأ ويحسب ويعرض ما كان سيفعله",
        "Writes nothing to the model: reads, computes and shows what it would do",
    ),
    "setup.mode_note.trial": _l(
        "يكتب على نسخة من الملف، والأصل لا يُلمس", "Writes to a copy of the file; the original is untouched"
    ),
    "setup.mode_note.production": _l(
        "يكتب في الملف نفسه بعد موافقتك على كل تغيير. احفظ نسخة قبل البدء",
        "Writes to the file itself after you approve each change. Keep a copy before starting",
    ),
    "source.template": _l("القالب", "Template"),
    "source.project": _l("المشروع", "Project"),
    "source.detected": _l("من النموذج", "From the model"),
    "source.asked each run": _l("يُطلب كل تشغيل", "Asked each run"),
    # ---- run view, reconciliation, sign-off ---------------------------------------------------------------------
    "run.details": _l("التفاصيل", "Details"),
    "run.inputs": _l("المدخلات", "Inputs"),
    "run.step_id": _l("معرّف الخطوة", "Step id"),
    "run.result": _l("النتيجة", "Result"),
    "run.draft": _l("مسودة: غير موقّعة", "Draft: not signed"),
    "run.signed": _l("موقّعة", "Signed"),
    "run.signed_by": _l("وقّعها {name} في {at}", "Signed by {name} at {at}"),
    "run.report": _l("التقرير", "Report"),
    "run.reconcile_q": _l(
        "توقف التشغيل أثناء الكتابة في «{step}» ({status}). هل وصلت التغييرات إلى النموذج؟",
        "The run stopped while writing in “{step}” ({status}). Did the changes reach the model?",
    ),
    "run.applied": _l("نعم، وصلت", "Yes, they did"),
    "run.not_applied": _l("لا، لم تصل", "No, they did not"),
    "write.partial": _l("جزئيًا", "partly"),
    "write.unknown": _l("غير معروف", "unknown"),
    "col.check": _l("الفحص", "Check"),
    "col.verdict": _l("النتيجة", "Verdict"),
    "col.ratio": _l("النسبة", "Ratio"),
    "col.clause": _l("البند", "Clause"),
    "verdict.pass": _l("يحقق", "Pass"),
    "verdict.fail": _l("لا يحقق", "Fail"),
    "verdict.needs_engineer": _l("يحتاج المهندس", "Needs the engineer"),
    "signoff.summary": _l("اجتاز {passed} من {total} تحققات", "{passed} of {total} checks pass"),
    "signoff.checks": _l("التحققات", "Checks"),
    "signoff.exceptions_note": _l(
        "كل تحقق لم ينجح يحتاج سببًا مكتوبًا قبل التوقيع", "Every check that does not pass needs a written reason"
    ),
    "signoff.reason": _l("سبب قبول «{title}»", "Reason to accept “{title}”"),
    "signoff.draft_note": _l(
        "حتى توقّع تبقى النتائج والتقرير مسودة", "Until you sign, the results and the report stay a draft"
    ),
    "audit.search": _l("بحث في السجل", "Search the journal"),
    "audit.all_sources": _l("كل المصادر", "All sources"),
    # notifications
    "top.notices": _l("الإشعارات", "Notifications"),
    "notices.title": _l("الإشعارات", "Notifications"),
    "notices.subtitle": _l(
        "ما ينتظرك، والتشغيلات التي فشلت أو اكتملت، والخوادم التي فشل اختبارها",
        "What waits on you, runs that failed or finished, and servers whose test failed",
    ),
    "notices.empty": _l("لا إشعارات", "No notifications"),
    "notices.new": _l("جديد", "New"),
    "thread.open_run": _l("افتح التشغيل", "Open the run"),
    "thread.open_approval": _l("افتح صفحة الموافقة", "Open the approval page"),
    "thread.open_sign_off": _l("افتح صفحة التوقيع", "Open the sign-off page"),
    "thread.open_checks": _l("افتح التحققات", "Open the checks"),
    "thread.download": _l("تنزيل", "Download"),
    "reply.intro": _l("أشغّل «{title}» على {model}.", "I am running “{title}” on {model}."),
    "reply.intro_no_model": _l("أشغّل «{title}».", "I am running “{title}”."),
    "reply.steps": _l("{counted}", "{counted}"),
    "reply.steps_of": _l("{done} من {counted}", "{done} of {counted}"),
    "reply.now.running": _l("الآن: {step}", "Now: {step}"),
    "reply.now.waiting": _l("متوقف عند: {step}، بانتظارك", "Stopped at {step}, waiting for you"),
    "reply.needs_approval": _l(
        "أحتاج موافقتك قبل أن أكتب في النموذج:", "I need your approval before I write to the model:"
    ),
    "reply.needs_input": _l("أحتاج منك قيمة لأكمل:", "I need a value from you to go on:"),
    "reply.needs_reconcile": _l(
        "توقف التشغيل أثناء الكتابة؛ أخبرني هل وصلت التغييرات إلى النموذج:",
        "The run stopped while writing; tell me whether the changes reached the model:",
    ),
    "reply.needs_sign_off": _l(
        "انتهت التحققات؛ وقّع لتصبح النتائج نهائية:", "The checks are done; sign off to make the results final:"
    ),
    "reply.checks": _l("{counted} كما عدّها المحرك: {parts}.", "{counted}, as the harness counted them: {parts}."),
    "reply.attention": _l("ما يحتاج نظرك أولًا:", "What needs your attention first:"),
    "reply.failed_at": _l("توقف التشغيل عند «{step}».", "The run stopped at “{step}”."),
    "reply.failed": _l("توقف التشغيل قبل أن يكمل.", "The run stopped before it finished."),
    "reply.signed": _l("وقّعها {name}.", "Signed off by {name}."),
    "reply.draft": _l("النتائج مسودة حتى توقّعها.", "The results stay a draft until you sign them off."),
    "reply.full_details": _l("افتح التفاصيل كاملة", "Open full details"),
    "reply.rows": _l("{counted}", "{counted}"),
    "reply.seconds": _l("{n} ث", "{n} s"),
    "reply.paused": _l("توقف التشغيل قبل أن يكتمل", "The run stopped before it finished"),
    "reply.paused_hint": _l(
        "أكمله من حيث توقف؛ ما ينتظرك يظهر هنا من جديد بعد أن يعمل",
        "Continue it from where it stopped; what waits on you shows here again once it runs",
    ),
    "reply.resume": _l("استأنف", "Resume"),
    "reply.reading": _l("أقرأ حالة التشغيل…", "Reading the run…"),
    "reply.slow": _l(
        "لم يرد المحرك في الوقت؛ سأعيد المحاولة عند التحديث التالي",
        "The harness did not answer in time; it is asked again at the next refresh",
    ),
    "reply.kind.page": _l("صفحة للعرض والطباعة", "Page to read and print"),
    "ask.attach": _l("إرفاق ملف", "Attach a file"),
    "agent.sources_line": _l("المصادر ({sources}) · ما قرأته ({read})", "Sources ({sources}) · What I read ({read})"),
    "agent.to_open": _l("لأجيب أحتاج أن أقرأ:", "To answer, I need to read:"),
    "agent.open_to_read": _l("افتحه للقراءة", "Open it to read"),
    "agent.open_to_read_said": _l("افتح {name} للقراءة", "Open {name} to read"),
    "agent.compacted": _l(
        "اختُصرت {n} من الأدوار الأقدم في سطر لكل منها؛ الحقائق والقرارات التي ذكرتها محفوظة كما هي.",
        "{n} older turns are kept as one line each; the facts and decisions you stated are kept exactly.",
    ),
    "agent.deliver": _l("ضعه في مجلد المشروع", "Put in project folder"),
    "agent.deliver_to": _l("سأكتبه في:", "I will write it to:"),
    "agent.deliver_confirm": _l("ضعه هناك", "Put it there"),
    "agent.delivered": _l("وُضع في {target}", "Put in {target}"),
    "approval.reason_first": _l("اكتب سبب الرفض ثم اضغط رفض", "Write why you reject, then press Reject"),
    "notices.run": _l("تشغيل", "Run"),
    "notices.other": _l("الخوادم والإنفاق", "Servers and spending"),
    "notices.all": _l("كل الإشعارات", "All notifications"),
    "notices.unread": _l("{n} غير مقروء", "{n} unread"),
    "notices.read_all": _l("تعليم الكل كمقروء", "Mark all read"),
    "notices.prefs": _l("التنبيهات", "Alerts"),
    "notices.prefs_hint": _l(
        "كل إشعار جديد يظهر داخل التطبيق. اختر ما يظهر أيضًا كتنبيه على سطح المكتب",
        "Every new notification shows inside the app. Choose what also shows as a desktop alert",
    ),
    "notices.desktop": _l("تنبيهات سطح المكتب", "Desktop alerts"),
    "notices.kinds": _l("نبّهني عند", "Alert me for"),
    "notices.test": _l("أرسل تنبيهًا تجريبيًا", "Send a test alert"),
    "notices.test_body": _l("تنبيه تجريبي من Eng-Agent", "A test alert from Eng-Agent"),
    "notices.permission": _l("إذن النافذة: {state}", "Window permission: {state}"),
    "notices.perm.granted": _l("مسموح", "allowed"),
    "notices.perm.denied": _l(
        "مرفوض؛ اسمح بالإشعارات لهذا التطبيق من إعدادات النظام",
        "refused; allow notifications for this app in the system settings",
    ),
    "notices.perm.default": _l("لم يُطلب بعد", "not asked yet"),
    "notices.perm.unsupported": _l(
        "هذه النافذة لا تدعم تنبيهات سطح المكتب", "this window does not support desktop alerts"
    ),
    "notices.perm.unknown": _l("لم تُعرف بعد", "not known yet"),
    "notices.native_note": _l(
        "تنبيه سطح المكتب يمر عبر خدمة الإشعارات في النافذة. تجربته في نافذة ويندوز الأصلية بند في خطوات الربط",
        "A desktop alert goes through the window's notification service. Trying it in the native Windows window is a "
        "linking step",
    ),
    "notice.approval": _l("موافقة تنتظرك: {subject}", "Approval waiting: {subject}"),
    "notice.input": _l("طلب بيانات ينتظرك: {subject}", "Input waiting: {subject}"),
    "notice.sign_off": _l("توقيع ينتظرك: {subject}", "Sign-off waiting: {subject}"),
    "notice.reconcile": _l("سؤال بعد توقف أثناء الكتابة: {subject}", "Question after a stop while writing: {subject}"),
    "notice.run_failed": _l("فشل التشغيل: {subject}", "Run failed: {subject}"),
    "notice.run_done": _l("اكتمل التشغيل: {subject}", "Run finished: {subject}"),
    "notice.server_error": _l("فشل اختبار الخادم: {subject}", "Server test failed: {subject}"),
    "notify.approval": _l("طلب موافقة", "An approval"),
    "notify.input": _l("طلب بيانات", "An input request"),
    "notify.sign_off": _l("طلب توقيع", "A sign-off"),
    "notify.reconcile": _l("سؤال بعد توقف", "A question after a stop"),
    "notify.run_failed": _l("فشل تشغيل", "A failed run"),
    "notify.run_done": _l("اكتمال تشغيل", "A finished run"),
    "notify.server_error": _l("فشل خادم", "A failed server"),
    # ---- the ask card ------------------------------------------------------------------------------------------
    "ask.optional": _l("اختياري", "optional"),
    "ask.suggested": _l("اقتراح الوكيل", "Agent's suggestion"),
    "ask.shadow_suggestion": _l(
        "اقتراح نموذج القرار في وضع الظل (غير مستخدم، الاختيار لك)",
        "Decision model suggestion, in shadow (not used; the choice is yours)",
    ),
    "ask.number": _l("اكتب رقمًا", "Type a number"),
    # The footing walk's ask strings, keyed by field name / choice value / card title (lane 18): the harness
    # gives them in English, the card shows the interface's words for the ones it knows.
    "ask.field.service_cases": _l("حالات الخدمة", "Service Cases"),
    "ask.field.factored_cases": _l("حالات الأحمال المضاعفة", "Factored Cases"),
    "ask.choice.accept": _l("قبول", "accept"),
    "ask.choice.reject": _l("رفض", "reject"),
    "ask.title.footing_cases": _l("حالات القواعد والأبعاد الأولية", "Footing cases and early dimensions"),
    "ask.title.review_schedule": _l("مراجعة جدول القواعد", "Review of the footing schedule"),
    "ask.text": _l("اكتب إجابتك", "Type your answer"),
    "ask.no_file": _l("لم يُرفق ملف", "No file attached"),
    "ask.file_attached": _l("أُرفق: {name}", "Attached: {name}"),
    "ask.pick_file": _l("اختر ملفًا أو اسحبه هنا", "Choose a file or drop it here"),
    "ask.accepts": _l("الأنواع المقبولة: {types}", "Accepted types: {types}"),
    "ask.signed": _l("تُسجّل الإجابة باسمك في سجل التشغيل", "The answer is recorded under your name in the run log"),
    # ---- goal, tasks and thinking -------------------------------------------------------------------------------
    "run.goal": _l("الهدف", "Goal"),
    "run.tasks": _l("المهام", "Tasks"),
    "run.tasks_progress": _l("{done} من {total} منجزة", "{done} of {total} done"),
    "task.done": _l("منجزة", "done"),
    "task.running": _l("يعمل عليها الآن", "working on it"),
    "task.next": _l("التالية", "next"),
    "task.failed": _l("فشلت", "failed"),
    "run.thoughts": _l("كيف فكّر الوكيل ({n})", "How the agent worked ({n})"),
    "thought.rule": _l("قاعدة", "Rule"),
    "thought.thought": _l("تفكير النموذج", "Model's reasoning"),
    "thought.tool_call": _l("استدعاء أداة", "Tool call"),
    "thought.tool_result": _l("نتيجة الأداة", "Tool result"),
    "thought.decision": _l("القرار", "Decision"),
    "run.previews": _l("المعاينات", "Previews"),
    # ---- previews and results -----------------------------------------------------------------------------------
    "preview.title": _l("معاينة", "Preview"),
    "preview.not_found": _l("لم تُعثر على هذه المعاينة", "This preview was not found"),
    "preview.kind.drawing": _l("رسم", "Drawing"),
    "preview.kind.model": _l("نموذج", "Model"),
    "preview.download": _l("تنزيل الملف", "Download the file"),
    "preview.zoom_in": _l("تكبير", "Zoom in"),
    "preview.zoom_out": _l("تصغير", "Zoom out"),
    "preview.zoom_fit": _l("ملاءمة النافذة", "Fit to the window"),
    "preview.pan_hint": _l("اسحب للتحريك، وعجلة الفأرة للتكبير", "Drag to pan, scroll to zoom"),
    "preview.model_hint": _l(
        "اسحب للتدوير، وزر الفأرة الأيمن للتحريك، والعجلة للتكبير",
        "Drag to orbit, right-drag to pan, scroll to zoom",
    ),
    "preview.changed": _l("عناصر غيّرها التشغيل: {members}", "Members this run changed: {members}"),
    "preview.unchanged": _l("لم يغيّر التشغيل عناصر في هذا النموذج", "This run changed no members in this model"),
    "preview.unsupported": _l("لا يمكن عرض هذا النوع هنا: {media}", "This type cannot be shown here: {media}"),
    "results.title": _l("النتائج", "Results"),
    "results.subtitle": _l(
        "ما أعطاه كل تشغيل، الأحدث أولاً: التقرير ومذكرة الحساب والجداول والرسومات",
        "What each run gave, newest first: report, calculation note, schedules and drawings",
    ),
    "results.all_runs": _l("كل التشغيلات", "All runs"),
    "results.empty_how": _l(
        "تظهر النتائج هنا حين يعطيها تشغيل: تقريره ومذكرة الحساب والجداول والرسومات المصدّرة.",
        "Results appear here when a run gives them: its report, calculation note, schedules and exported drawings.",
    ),
    "results.none_match": _l("لا تشغيل له نتائج تطابق البحث", "No run with results matches the search"),
    "results.schedule": _l("جدول القواعد: {counted}", "Footing schedule: {counted}"),
    "results.quantities": _l("الكميات: {counted}", "Quantities: {counted}"),
    "results.download_report": _l("تنزيل التقرير", "Download the report"),
    "results.open_run": _l("فتح التشغيل", "Open the run"),
    "results.all_kinds": _l("كل الأنواع", "All kinds"),
    "results.search": _l("ابحث في النتائج", "Search the results"),
    "results.previews": _l("الرسومات والنماذج", "Drawings and models"),
    "results.steps": _l("نتائج الخطوات", "Step results"),
    "results.count": _l("{n}", "{n}"),
    "results.checks": _l("التحققات", "Checks"),
    "results.no_previews": _l("لا معاينات تطابق الاختيار", "No previews match"),
    "results.no_results": _l("لا نتائج تطابق الاختيار", "No results match"),
}
