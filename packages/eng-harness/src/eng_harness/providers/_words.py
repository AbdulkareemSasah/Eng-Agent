"""A provider refusal in words for the conversation note: what went wrong and what to do (lane 18 P2).

The provider's own text is never shown, so a refusal is reported by its fixed code only, worded here: no raw code in
the note. An `http_status` with a chosen reasoning level names that level as the likely cause, because the provider
refuses an unsupported level with a 400; the app cannot be sure it was the level. The settings names are the app's
(الإعدادات > مزوّدو النماذج, and «دون مستوى» for no level).
"""

from eng_harness.decisions.interfaces import ProviderErrorCode

_SETTINGS_AR = "الإعدادات > مزوّدو النماذج"
_SETTINGS_EN = "Settings > Model providers"

_ARABIC: dict[str, str] = {
    "no_key": f"لا مفتاح محفوظ. الصق المفتاح في {_SETTINGS_AR} ثم حاول مرة أخرى.",
    "credential_store": "تعذّرت قراءة مخزن المفاتيح. حاول مرة أخرى، وإن تكرر فأعد تشغيل التطبيق.",
    "network": "تعذّر الوصول إلى المزوّد. تحقق من اتصال الإنترنت ثم حاول مرة أخرى بعد قليل.",
    "timeout": "انتهت مهلة الطلب. حاول مرة أخرى بعد قليل.",
    "auth": f"رُفض المفتاح. الصق المفتاح من جديد في {_SETTINGS_AR} ثم حاول مرة أخرى.",
    "rate_limited": "تجاوز المزوّد حد الطلبات. انتظر قليلًا ثم حاول مرة أخرى.",
    "http_status": "رفض المزوّد الطلب. حاول مرة أخرى، وإن تكرر فغيّر النموذج أو راجع المزوّد.",
    "bad_response": "تعذّر قراءة إجابة المزوّد. حاول مرة أخرى.",
    "invalid_output": "تعذّر استخدام إجابة النموذج اللغوي. حاول مرة أخرى.",
    "redaction_blocked": "أوقفه فحص البيانات الخاصة. أزل البيانات الخاصة من النص ثم حاول مرة أخرى.",
    "not_implemented": "هذا النوع غير مدعوم بعد. حاول مرة أخرى بمزوّد آخر.",
}
_ARABIC_EFFORT = (
    f"رفض المزوّد الطلب؛ مستوى التفكير المختار قد لا يدعمه هذا النموذج. اختر مستوى آخر أو «دون مستوى» في {_SETTINGS_AR}."
)

_ENGLISH: dict[str, str] = {
    "no_key": f"No key is stored. Paste the key in {_SETTINGS_EN}, then try again.",
    "credential_store": "The credential store could not be read. Try again; if it repeats, restart the app.",
    "network": "The provider could not be reached. Check the internet connection, then try again shortly.",
    "timeout": "The request timed out. Try again shortly.",
    "auth": f"The key was refused. Paste the key again in {_SETTINGS_EN}, then try again.",
    "rate_limited": "The provider rate limited the request. Wait a little, then try again.",
    "http_status": (
        "The provider refused the request. Try again; if it repeats, change the model or check the provider."
    ),
    "bad_response": "The provider's answer could not be read. Try again.",
    "invalid_output": "The language model's answer could not be used. Try again.",
    "redaction_blocked": "Stopped by the private-data check. Remove the private data, then try again.",
    "not_implemented": "That kind is not supported yet. Try again with another provider.",
}
_ENGLISH_EFFORT = (
    "The provider refused the request; the chosen thinking level may not be supported by this model. "
    f"Choose another level or no level in {_SETTINGS_EN}."
)
_DEFAULT_ARABIC = "تعذّر استخدام إجابة النموذج اللغوي. حاول مرة أخرى."
_DEFAULT_ENGLISH = "The language model's answer could not be used. Try again."


def refusal_note(code: ProviderErrorCode | str, *, arabic: bool, effort: str | None = None) -> str:
    """What went wrong and what to do, in the engineer's language; no Latin code in the Arabic text.

    `effort` is the language-model role's chosen reasoning level, when one is set: an `http_status` then names the
    level as the likely cause. The level's own value is never written into the note.
    """
    value = code.value if isinstance(code, ProviderErrorCode) else str(code)
    if value == ProviderErrorCode.HTTP_STATUS.value and effort:
        return _ARABIC_EFFORT if arabic else _ENGLISH_EFFORT
    if arabic:
        return _ARABIC.get(value, _DEFAULT_ARABIC)
    return _ENGLISH.get(value, _DEFAULT_ENGLISH)
