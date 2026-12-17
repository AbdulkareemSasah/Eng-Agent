import json
import re
from importlib import resources
from pathlib import Path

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
    "text-subtle": "#9B9891",  # lightness raised for 4.5:1 small text (decided for v1, 2026-12-18)
}
PENPOT_LIGHT = {
    "bg": "#F7F5EF",
    "surface": "#FFFFFF",
    "surface-2": "#F0EDE5",
    "raised": "#FFFFFF",
    "border": "#E2DED4",
    "text": "#1F1E1C",
    "text-muted": "#5E5A52",
    "text-subtle": "#6F6A62",  # lightness lowered for 4.5:1 small text (decided for v1, 2026-12-18)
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
    assert theme.brand_colors()["dark_page"] == PENPOT_DARK["bg"]
    assert theme.brand_colors()["info"] == PENPOT_ACCENTS["blue"]


def test_bundled_fonts_cover_every_family_and_weight_the_tokens_use() -> None:
    fonts = Path(theme.__file__).parent / "static" / "fonts"
    sheet = (fonts / "fonts.css").read_text(encoding="utf-8")
    for url in re.findall(r"url\(\./([^)]+)\)", sheet):
        assert (fonts / url).is_file(), url
    faces = set(re.findall(r"font-family: '([^']+)';[^}]*font-weight: (\d+);", sheet))
    for style in theme.load_tokens().text.values():
        assert (style.family, str(style.weight)) in faces, style
    for family in ("IBM-Plex-Sans-Arabic", "IBM-Plex-Mono", "Source-Serif-4"):
        assert (fonts / f"OFL-{family}.txt").is_file()
    assert theme.FONTS_URL.endswith("/fonts/fonts.css")


def test_identity_rules_in_the_stylesheet() -> None:
    sheet = theme.css()
    # coral acts: the primary button is coral with the dark background color as its text
    assert ".eng-btn-primary { background: var(--eng-coral) !important; color: var(--eng-on-accent)" in sheet
    # a rejection beside the primary is a danger outline: transparent, danger border and text
    assert ".eng-btn-danger-outline { background: transparent !important; color: var(--eng-danger-ink)" in sheet
    assert "--eng-on-accent: #1A1918;" in sheet
    # focus is a 2px blue ring; disabled is 40% opacity
    assert ":focus-visible { outline: 2px solid var(--eng-blue)" in sheet
    assert "opacity: 0.4" in sheet
    # every state color is one of the token colors, never a new value
    roles = set(theme.ACCENTS) | set(theme.COLOR_ROLES)
    assert set(theme.STATE_COLORS.values()) <= roles
    # a state's word is its accent's ink: the same hue at 4.5:1 on the page and the cards
    assert ".is-failed { color: var(--eng-danger-ink); }" in sheet
    assert ".is-running { color: var(--eng-blue-ink); }" in sheet
    # no hard-coded color outside the token variables, apart from shadows
    hexes = set(re.findall(r"#[0-9A-Fa-f]{6}\b", sheet))
    token_hexes = {v for mode in theme.load_tokens().colors.values() for v in mode.values()}
    token_hexes |= set(theme.load_tokens().accents.values()) | {theme.load_tokens().light_blue}
    token_hexes |= {v for mode in (theme.load_tokens().inks or {}).values() for v in mode.values()}
    assert hexes <= token_hexes


def test_a_buttons_keyboard_focus_is_drawn_where_quasar_cannot_remove_it() -> None:
    """Quasar's .no-outline (outline: 0 !important) sits in a layer that outranks the app's outline, so the 2px blue
    focus ring of a button is drawn with box-shadow (found by a keyboard-only pass of the conversation)."""
    from eng_ui.theme import css

    sheet = css()
    rule = sheet[sheet.index(".q-btn:focus-visible") :].split("}", 1)[0]
    assert "box-shadow" in rule
    assert "var(--eng-blue)" in rule


def _contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        def ch(v: float) -> float:
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        r, g, b_ = (int(h.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4))
        return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b_)

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_small_text_tones_reach_aa_on_the_page_and_the_cards_in_both_themes() -> None:
    """WCAG AA for small text (4.5:1): the subtle tone in both themes and the light theme's blue, on the page, the
    card and the inset fill (decided for v1: lightness changed, hues kept)."""
    tokens = theme.load_tokens()
    for mode in ("light", "dark"):
        c = tokens.colors[mode]
        for fill in ("bg", "surface", "surface-2", "raised"):
            assert _contrast(c["text-subtle"], c[fill]) >= 4.5, (mode, fill)
            assert _contrast(c["text-muted"], c[fill]) >= 4.5, (mode, fill)
            blue = tokens.light_blue if mode == "light" else tokens.accents["blue"]
            if mode == "light":
                assert _contrast(blue, c[fill]) >= 4.5, ("blue", fill)
    sheet = theme.css()
    assert f"--eng-blue: {tokens.light_blue};" in sheet  # the light theme's blue at the root
    assert f"--eng-blue: {tokens.accents['blue']};" in sheet  # the brand blue in the dark theme


def test_every_accent_as_text_reaches_aa_in_both_themes() -> None:
    """Found by the contrast pass over every route: the accents as text (amber 1.9:1, green 2.6:1, coral 2.9:1 on the
    light page; blue 4.3:1 and red on dark cards) failed AA. Each accent has a per-theme ink at 4.5:1 or more on the
    page and every card fill, and the stylesheet uses the ink wherever an accent is a text color."""
    import re

    tokens = theme.load_tokens()
    assert tokens.inks is not None
    for mode in ("light", "dark"):
        fills = [tokens.colors[mode][k] for k in ("bg", "surface", "surface-2", "raised")]
        for name, ink in tokens.inks[mode].items():
            for fill in fills:
                assert _contrast(ink, fill) >= 4.5, (mode, name, fill)
    sheet = theme.css()
    assert not re.findall(r"(?<![-\w])color: var\(--eng-(?:coral|blue|success|warning|danger)\)", sheet)
    on_accent = tokens.colors["dark"]["bg"]
    assert _contrast(on_accent, tokens.accents["coral"]) >= 4.5  # the unread pill and accent fills carry this text
