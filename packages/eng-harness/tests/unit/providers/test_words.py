"""`refusal_note` (lane 18 P2): a provider refusal worded with what to do; no Latin code in the Arabic text."""

import re

import pytest

from eng_harness.decisions.interfaces import ProviderErrorCode
from eng_harness.providers import refusal_note

_LATIN = re.compile(r"[A-Za-z]")


def test_http_status_with_an_effort_names_the_level_as_the_likely_cause_in_arabic() -> None:
    note = refusal_note(ProviderErrorCode.HTTP_STATUS, arabic=True, effort="high")
    assert "رفض المزوّد الطلب" in note
    assert "مستوى التفكير المختار قد لا يدعمه هذا النموذج" in note
    assert "اختر مستوى آخر أو «دون مستوى» في الإعدادات > مزوّدو النماذج" in note
    assert not _LATIN.search(note)


def test_http_status_without_an_effort_is_a_plain_sentence_in_arabic() -> None:
    note = refusal_note(ProviderErrorCode.HTTP_STATUS, arabic=True)
    assert "رفض المزوّد الطلب" in note
    assert "حاول مرة أخرى" in note
    assert "دون مستوى" not in note
    assert not _LATIN.search(note)


@pytest.mark.parametrize(
    ("code", "words"),
    [
        (ProviderErrorCode.AUTH, "الصق المفتاح من جديد في الإعدادات > مزوّدو النماذج"),
        (ProviderErrorCode.NO_KEY, "الصق المفتاح في الإعدادات > مزوّدو النماذج"),
        (ProviderErrorCode.NETWORK, "تحقق من اتصال الإنترنت ثم حاول مرة أخرى"),
        (ProviderErrorCode.TIMEOUT, "حاول مرة أخرى بعد قليل"),
        (ProviderErrorCode.RATE_LIMITED, "انتظر قليلًا ثم حاول مرة أخرى"),
    ],
)
def test_each_refusal_says_what_to_do_in_arabic(code: ProviderErrorCode, words: str) -> None:
    note = refusal_note(code, arabic=True, effort="high")
    assert words in note
    assert not _LATIN.search(note)


@pytest.mark.parametrize("code", list(ProviderErrorCode))
def test_no_arabic_note_carries_a_latin_letter(code: ProviderErrorCode) -> None:
    assert not _LATIN.search(refusal_note(code, arabic=True, effort="high"))
    assert not _LATIN.search(refusal_note(code, arabic=True))


def test_the_english_note_names_the_level_fix_without_the_code() -> None:
    note = refusal_note(ProviderErrorCode.HTTP_STATUS, arabic=False, effort="high")
    assert "chosen thinking level may not be supported" in note
    assert "Settings > Model providers" in note
    assert "http_status" not in note
    assert refusal_note("auth", arabic=False).startswith("The key was refused")
