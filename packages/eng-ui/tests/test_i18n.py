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


def test_arabic_counts_take_the_form_for_their_number() -> None:
    from eng_ui.i18n import counted, t

    assert [counted(n, "row", "ar") for n in (1, 2, 3, 10, 11, 25)] == [
        "صف واحد", "صفّان", "3 صفوف", "10 صفوف", "11 صفًا", "25 صفًا",
    ]  # fmt: skip
    assert (counted(1, "step", "en"), counted(7, "step", "en")) == ("1 step", "7 steps")
    assert t("reply.steps_of", "ar", done=3, n=7) == "3 من 7 خطوات"
    assert t("reply.rows", "ar", n=1) == "صف واحد"  # never '1 صفوف'
    assert t("approval.total", "ar", n=12) == "12 تغييرًا"
