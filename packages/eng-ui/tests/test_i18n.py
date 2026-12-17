from eng_ui.gateway import DecisionTier, PermissionMode, RunState, StepState
from eng_ui.i18n import LABELS, LANGS, direction, t


def test_every_label_has_both_languages() -> None:
    missing = [key for key, entry in LABELS.items() if set(entry) != set(LANGS) or not all(entry.values())]
    assert missing == []


def test_every_enum_value_has_a_label() -> None:
    keys = {f"state.{s.value}" for s in (*RunState, *StepState)}
    keys |= {f"tier.{d.value}" for d in DecisionTier} | {f"mode.{m.value}" for m in PermissionMode}
    assert keys - set(LABELS) == set()


def test_missing_key_shows_itself_and_arabic_is_rtl() -> None:
    assert t("no.such.key", "ar") == "no.such.key"
    assert direction("ar") == "rtl"
    assert direction("en") == "ltr"
