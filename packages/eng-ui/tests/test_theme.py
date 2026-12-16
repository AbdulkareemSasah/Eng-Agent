import json
from importlib import resources

from eng_ui import theme

# The owner's Penpot library, revision 132 (2026-12-11), as listed in the desktop plan: the test is the oracle.
PENPOT_DARK = {
    "bg": "#1A1918",
    "surface": "#22211F",
    "surface-2": "#2B2A27",
    "raised": "#33312E",
    "border": "#3A3835",
    "text": "#ECEAE4",
    "text-muted": "#A5A199",
    "text-subtle": "#6F6B64",
}
PENPOT_LIGHT = {
    "bg": "#F7F5EF",
    "surface": "#FFFFFF",
    "surface-2": "#F0EDE5",
    "raised": "#FFFFFF",
    "border": "#E2DED4",
    "text": "#1F1E1C",
    "text-muted": "#5E5A52",
    "text-subtle": "#8D887E",
}
PENPOT_ACCENTS = {
    "coral": "#D97757",
    "coral-hover": "#C4643F",
    "blue": "#0696D7",
    "success": "#3FA66B",
    "warning": "#E0A53A",
    "danger": "#D9534F",
}
PENPOT_FONTS = {
    "display": ("Source Serif 4", "32px", 600),
    "h1": ("IBM Plex Sans Arabic", "24px", 700),
    "h2": ("IBM Plex Sans Arabic", "18px", 700),
    "body": ("IBM Plex Sans Arabic", "14px", 400),
    "small": ("IBM Plex Sans Arabic", "12px", 400),
    "label": ("IBM Plex Sans Arabic", "12px", 700),
    "mono": ("IBM Plex Mono", "12px", 400),
}


def test_tokens_match_the_penpot_library() -> None:
    tokens = theme.load_tokens()
    assert tokens.colors["dark"] == PENPOT_DARK
    assert tokens.colors["light"] == PENPOT_LIGHT
    assert tokens.accents == PENPOT_ACCENTS
    assert {k: (v.family, v.size, v.weight) for k, v in tokens.text.items()} == PENPOT_FONTS


def test_tokens_hold_colors_and_fonts_only() -> None:
    raw = json.loads(resources.files("eng_ui").joinpath("tokens.json").read_text(encoding="utf-8"))
    assert set(raw) - {"$description"} == {"color", "font"}


def test_css_has_every_variable_for_both_modes() -> None:
    css = theme.css()
    for role, value in PENPOT_LIGHT.items():
        assert f"--eng-{role}: {value};" in css
    dark_block = next(line for line in css.splitlines() if line.startswith("body.body--dark"))
    for role, value in PENPOT_DARK.items():
        assert f"--eng-{role}: {value};" in dark_block
    for name in PENPOT_FONTS:
        assert f".eng-{name} {{" in css


def test_brand_colors_come_from_the_accents() -> None:
    assert theme.brand_colors()["primary"] == PENPOT_ACCENTS["coral"]
    assert theme.brand_colors()["negative"] == PENPOT_ACCENTS["danger"]
