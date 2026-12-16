"""Design tokens: colors and fonts from the owner's Penpot library, turned into CSS variables and Quasar brand colors.

``tokens.json`` (DTCG format) is the single source. Only colors and fonts are taken from it, as the owner decided on
2026-12-16; spacing, radii and shadows stay with the UI library defaults. The fonts are not bundled yet: the CSS names
them first and falls back to fonts that Windows ships.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Literal, cast

Mode = Literal["dark", "light"]

COLOR_ROLES = ("bg", "surface", "surface-2", "raised", "border", "text", "text-muted", "text-subtle")
ACCENTS = ("coral", "coral-hover", "blue", "success", "warning", "danger")
TEXT_STYLES = ("display", "h1", "h2", "body", "small", "label", "mono")

_FALLBACKS = {
    "IBM Plex Sans Arabic": '"Segoe UI", Tahoma, sans-serif',
    "Source Serif 4": 'Georgia, "Times New Roman", serif',
    "IBM Plex Mono": 'Consolas, "Courier New", monospace',
}


@dataclass(frozen=True)
class TextStyle:
    family: str
    size: str
    weight: int
    line_height: float

    def css(self) -> str:
        fallback = _FALLBACKS.get(self.family, "sans-serif")
        return (
            f'font-family: "{self.family}", {fallback}; font-size: {self.size}; '
            f"font-weight: {self.weight}; line-height: {self.line_height};"
        )


@dataclass(frozen=True)
class Tokens:
    colors: dict[Mode, dict[str, str]]
    accents: dict[str, str]
    text: dict[str, TextStyle]


def _value(node: object) -> object:
    if not isinstance(node, dict) or "$value" not in node:
        raise ValueError(f"not a DTCG token: {node!r}")
    return cast(dict[str, object], node)["$value"]


@cache
def load_tokens() -> Tokens:
    raw = json.loads(resources.files("eng_ui").joinpath("tokens.json").read_text(encoding="utf-8"))
    color = raw["color"]
    colors: dict[Mode, dict[str, str]] = {
        mode: {role: str(_value(color[mode][role])) for role in COLOR_ROLES} for mode in ("dark", "light")
    }
    accents = {name: str(_value(color["accent"][name])) for name in ACCENTS}
    text: dict[str, TextStyle] = {}
    for name in TEXT_STYLES:
        spec = cast(dict[str, object], _value(raw["font"][name]))
        text[name] = TextStyle(
            family=str(spec["fontFamily"]),
            size=str(spec["fontSize"]),
            weight=int(cast(int, spec["fontWeight"])),
            line_height=float(cast(float, spec["lineHeight"])),
        )
    return Tokens(colors=colors, accents=accents, text=text)


def css(tokens: Tokens | None = None) -> str:
    """Return the stylesheet: color variables per mode, accent variables and one class per text style."""
    t = tokens or load_tokens()

    def block(selector: str, values: dict[str, str]) -> str:
        body = " ".join(f"--eng-{name}: {value};" for name, value in values.items())
        return f"{selector} {{ {body} }}"

    rules = [
        block(":root", {**t.colors["light"], **t.accents}),
        block("body.body--dark", t.colors["dark"]),
        f"body {{ background: var(--eng-bg); color: var(--eng-text); {t.text['body'].css()} }}",
        *(f".eng-{name} {{ {style.css()} }}" for name, style in t.text.items()),
        ".eng-muted { color: var(--eng-text-muted); }",
        ".eng-subtle { color: var(--eng-text-subtle); }",
        ".eng-surface { background: var(--eng-surface); border: 1px solid var(--eng-border); }",
        ".q-drawer, .q-header { background: var(--eng-surface) !important; color: var(--eng-text); }",
        ".q-header { border-bottom: 1px solid var(--eng-border); }",
    ]
    return "\n".join(rules)


def brand_colors(tokens: Tokens | None = None) -> dict[str, str]:
    """Quasar brand colors mapped from the accent tokens."""
    a = (tokens or load_tokens()).accents
    return {
        "primary": a["coral"],
        "secondary": a["blue"],
        "accent": a["coral-hover"],
        "positive": a["success"],
        "warning": a["warning"],
        "negative": a["danger"],
    }
