"""Design tokens: colors and fonts from the owner's Penpot library, turned into CSS variables and Quasar brand colors.

``tokens.json`` (DTCG format) is the single source of every color and text style, as the owner decided on 2026-12-16
(colors and fonts only from the Penpot library). The usage rules written on the library's boards are applied here too:
coral acts, blue informs, a state carries a dot or icon plus text and never color alone, focus rings are 2px blue,
disabled is 40% opacity, mono is for identifiers, code and data. The fonts are bundled in ``static/fonts`` (OFL 1.1).
"""

from __future__ import annotations

import json
import re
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
    light_blue: str = ""  # the blue on the light theme, darker for 4.5:1 text contrast; "" means the accent's
    # Per theme, each accent as text ("ink"): same hue, lightness set for 4.5:1 on the page and the card fills. The
    # accents stay the fills; wherever an accent is a text color the stylesheet uses its ink.
    inks: dict[Mode, dict[str, str]] | None = None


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
    light = cast(dict[str, object], color["light"])
    light_blue = str(_value(light["blue"])) if "blue" in light else ""
    inks: dict[Mode, dict[str, str]] = {
        mode: {k: str(_value(v)) for k, v in cast(dict[str, object], color[mode].get("ink", {})).items()}
        for mode in ("dark", "light")
    }
    return Tokens(colors=colors, accents=accents, text=text, light_blue=light_blue, inks=inks)


FONTS_URL = "/eng-static/fonts/fonts.css"
STATE_COLORS = {  # state -> accent role; the badge also carries a dot and the state's word
    "running": "blue",
    "waiting": "warning",
    "paused": "text-muted",
    "failed": "danger",
    "cancelled": "text-subtle",
    "done": "success",
    "pending": "text-subtle",
    "skipped": "text-subtle",
    "ok": "success",
    "warn": "warning",
    "error": "danger",
    "info": "blue",
    "idle": "text-subtle",
}

# Component rules. Every color is a token variable; sizes are the UI's own (radius 10px, 1px edges, 40px controls).
# Quasar's color classes (text-primary, text-white, bg-negative, …) are !important in its last layer, which outranks any
# unlayered rule; for !important the first layer wins, so these overrides sit in the theme layer. Found by the contrast
# pass over every route: coral text on the light page (2.9:1), white on coral (3.1:1) and on danger (4.0:1), white on
# white in a segment toggle's chosen option.
_LAYERED_OVERRIDES = """@layer theme {
.text-primary { color: var(--eng-coral-ink) !important; }
.q-badge, .bg-negative.q-badge { background: var(--eng-coral) !important; color: var(--eng-on-accent) !important; }
.bg-primary, .bg-primary.text-white, .q-uploader__header { color: var(--eng-on-accent) !important; }
.eng-seg .q-btn.text-white { background: var(--eng-raised) !important; color: var(--eng-text) !important; }
}"""

_ENGINEERING_RULES = """.eng-dc { display: flex; align-items: center; gap: 8px; min-width: 130px; }
.eng-dc-track { position: relative; flex: 1; height: 6px; border-radius: 3px; background: var(--eng-surface-2);
  border: 1px solid var(--eng-border); overflow: visible; }
.eng-dc-bar { height: 100%; border-radius: 3px; }
.eng-dc-limit { position: absolute; top: -3px; bottom: -3px; inset-inline-start: 80%; width: 2px;
  background: var(--eng-text-muted); }
.eng-dc-mark { position: absolute; top: -3px; bottom: -3px; width: 2px; background: var(--eng-warning); }
.eng-budget-track { height: 10px; flex: none; }
.eng-figure { min-width: 110px; }
.eng-calc-row { border-bottom: 1px dashed var(--eng-border); padding: 4px 0; }
.eng-calc-symbol { min-width: 72px; }
.eng-time-track { width: 160px; height: 6px; border-radius: 3px; background: var(--eng-surface-2); }
.eng-time-bar { height: 100%; border-radius: 3px; background: var(--eng-blue); }
.eng-time-bar.is-waiting-bar { background: var(--eng-warning); opacity: .6; }
.eng-handoff { border-inline-start: 3px solid var(--eng-border); padding-inline-start: 12px; }
.eng-handoff.is-leader { border-inline-start-color: var(--eng-coral); }
.eng-handoff.is-executor { border-inline-start-color: var(--eng-blue); }
.eng-tabs { border-bottom: 1px solid var(--eng-border); }
.eng-skill-text { max-height: 480px; overflow: auto; direction: ltr; unicode-bidi: plaintext; }
.eng-skill-text pre { white-space: pre-wrap; }
.eng-tabs .q-tab { color: var(--eng-text-muted); font-weight: 700; }
.eng-tabs .q-tab--active { color: var(--eng-text); }
.eng-tab-panels { background: transparent; }
[dir=rtl] .q-icon.eng-flip { transform: scaleX(-1); }
"""

_RULES = """.eng-viewer { position: relative; overflow: hidden; height: 62vh; border-radius: 12px; cursor: grab;
  background: var(--eng-surface-2); border: 1px solid var(--eng-border); touch-action: none; }
.eng-viewer.is-dragging { cursor: grabbing; }
.eng-viewer-stage { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center;
  transform-origin: center center; }
.eng-viewer-stage img { max-width: 100%; max-height: 100%; user-select: none; -webkit-user-drag: none; }
.eng-pdf { width: 100%; height: 72vh; border: 1px solid var(--eng-border); border-radius: 12px;
  background: var(--eng-surface); }
.eng-ltr { direction: ltr; unicode-bidi: isolate; text-align: start; }
.eng-verdict .q-item { padding: 6px 8px; }
@media print {
  .q-header, .q-drawer, .q-footer, .eng-no-print, .q-btn { display: none !important; }
  .q-page-container { padding: 0 !important; }
  body, .q-page, .eng-card { background: #fff !important; }
  .eng-print-page { border: none !important; box-shadow: none !important; }
  .eng-print-keep { break-inside: avoid; }
}
.eng-row.is-unread { background: var(--eng-surface-2); border-radius: 8px; padding-inline: 8px; }
.eng-bell-item { border-radius: 8px; }
.eng-bell-item:hover { background: var(--eng-surface-2); }
.eng-scroll-card { min-width: 0; max-width: 100%; overflow: hidden; }
.eng-pin-first .q-table__middle { overflow-x: auto; max-width: 100%; }
.eng-pin-first thead th { white-space: normal; min-width: 72px; vertical-align: bottom; }
.eng-pin-first thead th:first-child, .eng-pin-first tbody td:first-child { position: sticky; inset-inline-start: 0;
  z-index: 1; }
.eng-pin-first tbody td:first-child { background: var(--eng-surface); }
.eng-pin-first thead th:first-child { background: var(--eng-surface-2); }
.eng-reply { max-width: 760px; font-size: 15px; line-height: 1.65; }
.eng-reply .eng-reply-text, .eng-reply .eng-body, .eng-reply .q-field__native { font-size: 15px; line-height: 1.65; }
.eng-reply .eng-h2, .eng-reply .eng-reply-title { font-size: 15px; line-height: 1.5; font-weight: 600; }
.eng-reply .eng-small, .eng-reply .eng-label { font-size: 13px; line-height: 1.5; }
.eng-reply .eng-card, .eng-reply .eng-raised { padding: 12px 14px; border-radius: 12px; box-shadow: none; gap: 8px; }
.eng-reply .q-btn { min-height: 30px; font-size: 13px; }
.eng-reply-card { border: 1px solid var(--eng-border); border-radius: 12px; padding: 12px 14px;
  background: var(--eng-surface); }
.eng-reply-prompt { background: var(--eng-surface-2); border-radius: 12px; padding: 12px 14px; }
.eng-reply .eng-option { padding: 6px 10px; border-radius: 10px; }
.eng-prewrap { white-space: pre-line; }
.eng-quiet-list { padding-inline-start: 2px; }
.eng-reply-icon { font-size: 16px; color: var(--eng-text-muted); }
.eng-reply-link { font-size: 13px; }
.eng-reply-indent { padding-inline-start: 14px; }
.eng-activity { font-size: 14px; line-height: 1.5; color: var(--eng-text-muted); border-radius: 8px; padding: 2px 4px;
  max-width: 100%; }
.eng-activity.cursor-pointer:hover { color: var(--eng-text); }
.eng-nowrap { white-space: nowrap; }
.eng-step-lines { align-self: stretch; max-width: 560px; border-inline-start: 1px solid var(--eng-border);
  margin-inline-start: 11px;
  padding-inline-start: 10px; }
.eng-step-line { font-size: 13.5px; line-height: 1.5; padding: 3px 0; }
.eng-step-more { font-size: 13px; line-height: 1.5; padding: 0 0 6px 24px; }
[dir=rtl] .eng-step-more { padding: 0 24px 6px 0; }
.eng-file-chip { border: 1px solid var(--eng-border); border-radius: 10px; padding: 6px 10px;
  background: var(--eng-surface); max-width: 280px; }
.eng-file-chip:hover { background: var(--eng-surface-2); }
.eng-file-name { font-size: 13px; line-height: 1.3; }
.eng-file-kind { font-size: 11px; line-height: 1.3; color: var(--eng-text-muted); }
.eng-drop-overlay { position: fixed; inset: 0; display: none; align-items: center; justify-content: center;
  background: color-mix(in srgb, var(--eng-bg) 82%, transparent); z-index: 3000; pointer-events: none; }
.eng-drop-overlay.is-on { display: flex; }
.eng-drop-card { border: 2px dashed var(--eng-border); border-radius: 16px; padding: 28px 40px;
  background: var(--eng-surface); color: var(--eng-text-muted); }
.eng-option { border: 1px solid var(--eng-border); border-radius: 12px; padding: 10px 14px; }
.eng-choice-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 10px; }
.eng-option.is-active { border-color: var(--eng-coral); background: var(--eng-surface-2); }
.eng-option.is-active .eng-option-mark { color: var(--eng-coral); }
.eng-legend { display: inline-block; width: 22px; height: 4px; border-radius: 2px; }
.eng-preview-card:hover { border-color: var(--eng-coral); }
.eng-thought { border-inline-start: 2px solid var(--eng-border); padding-inline-start: 10px; }
.eng-accent { color: var(--eng-coral); }

html, body, .q-layout, .q-page-container, .q-page { background: var(--eng-bg); color: var(--eng-text); }
body { -webkit-font-smoothing: antialiased; }
a { color: var(--eng-blue); text-decoration: none; }
:focus-visible { outline: 2px solid var(--eng-blue) !important; outline-offset: 2px; }
/* Quasar gives its buttons .no-outline (outline: 0 !important, in a layer that outranks ours), so a button's keyboard
   focus is drawn as a 2px blue ring with box-shadow, which Quasar does not force */
.q-btn:focus-visible, .no-outline:focus-visible {
  box-shadow: 0 0 0 2px var(--eng-bg), 0 0 0 4px var(--eng-blue) !important; }
.q-focus-helper { display: none !important; }
::selection { background: color-mix(in srgb, var(--eng-blue) 35%, transparent); }

/* shell */
.eng-side { background: var(--eng-surface) !important; color: var(--eng-text); }
.eng-side.q-drawer--right { border-left: 1px solid var(--eng-border) !important; }
.eng-side.q-drawer--left { border-right: 1px solid var(--eng-border) !important; }
.eng-brand-mark { width: 28px; height: 28px; border-radius: 8px; background: var(--eng-coral);
  color: var(--eng-on-accent); display: inline-flex; align-items: center; justify-content: center; }
.eng-section { color: var(--eng-text-muted); margin-top: 18px; margin-bottom: 6px; }
.eng-nav { display: flex; align-items: center; gap: 10px; padding: 9px 12px; border-radius: 10px; cursor: pointer;
  color: var(--eng-text-muted); }
.eng-nav:hover { background: var(--eng-surface-2); color: var(--eng-text); }
.eng-nav.is-active { background: var(--eng-surface-2); color: var(--eng-text); font-weight: 700; }
.eng-nav .q-icon { font-size: 20px; }
.eng-session { min-width: 0; overflow: hidden; padding: 8px 12px; border-radius: 10px; cursor: pointer;
  border-inline-end: 2px solid transparent; }
.eng-session:hover, .eng-session.is-active { background: var(--eng-surface-2); }
.eng-session.is-active { border-inline-end-color: var(--eng-coral); }
.eng-side-runs { min-height: 0; overflow-y: auto; flex: 1 1 auto; }
/* the conversation: one reading column of normal width, as the desktop agent apps */
.eng-thread { max-width: 760px; margin-inline: auto; min-height: calc(100vh - 150px); display: flex;
  flex-direction: column; }
.eng-thread-body { flex: 1 1 auto; padding-bottom: 12px; }
.eng-thread.is-empty { justify-content: center; }
.eng-thread.is-empty .eng-thread-body { flex: 0 0 auto; align-items: center; text-align: center; }
.eng-greeting { font-family: var(--eng-font-serif, inherit); font-size: 28px; font-weight: 600; line-height: 1.3;
  margin-bottom: 4px; }
.eng-bubble { background: var(--eng-surface-2); border-radius: 16px; padding: 8px 14px; max-width: 85%;
  white-space: pre-wrap; }
.eng-question { border: 1px solid var(--eng-border); border-radius: 12px; padding: 12px 14px; }
.eng-questions { border: 1px solid var(--eng-border); border-radius: 14px; padding: 2px 14px; }
.eng-questions > .eng-question { border: 0; border-radius: 0; padding: 12px 0;
  border-bottom: 1px solid var(--eng-border); }
.eng-questions > .eng-question:last-child { border-bottom: 0; }
.q-btn.eng-suggestion { background: var(--eng-surface-2); border: 1px solid var(--eng-border); border-radius: 10px;
  padding: 6px 12px; text-align: start; color: var(--eng-text); }
.q-btn.eng-suggestion:hover { border-color: var(--eng-coral); }
.eng-composer { position: sticky; bottom: 0; padding: 8px 0 16px; background: var(--eng-bg); }
.eng-composer-box { border: 1px solid var(--eng-border); border-radius: 18px; background: var(--eng-surface);
  padding: 10px 12px 8px; box-shadow: 0 1px 2px rgba(0,0,0,.12); }
.eng-composer-box:focus-within { border-color: var(--eng-coral); box-shadow: 0 0 0 1px var(--eng-coral); }
.eng-composer-input .q-field__native { font-size: 15px; line-height: 1.6; padding: 0; }
.q-btn.eng-send { background: var(--eng-coral) !important; color: var(--eng-on-accent) !important; width: 34px;
  height: 34px; min-height: 34px; min-width: 34px; padding: 0; border-radius: 50%; }
.eng-session > .q-label, .eng-session .ellipsis { max-width: 100%; }
.eng-side-runs { overflow-x: hidden; }
.eng-settings-nav { width: 232px; flex: none; position: sticky; top: 0; padding-inline-end: 12px;
  border-inline-end: 1px solid var(--eng-border); }
.eng-settings-body { min-width: 0; }
.eng-status-chip { padding: 0; min-height: 0; }
.eng-rule { border-top: 1px solid var(--eng-border); margin: 14px 0; }
.eng-kbd { padding: 1px 6px; border: 1px solid var(--eng-border); border-radius: 6px;
  background: var(--eng-surface-2); font-size: 12px; white-space: nowrap; }
.eng-palette { max-width: 720px; margin-top: 8vh; }
.eng-palette-results { max-height: 60vh; overflow-y: auto; }
.eng-palette-hit { padding: 8px 10px; border-radius: 10px; }
.eng-palette-hit:hover { background: var(--eng-surface-2); }
.eng-drop { border: 1px dashed var(--eng-border); border-radius: 10px; }
.eng-project-switch, .eng-search-btn { max-width: 460px; border: 1px solid var(--eng-border); border-radius: 10px; }
.eng-project-card.eng-raised { border-inline-start: 3px solid var(--eng-coral); }
[dir=rtl] .eng-mono-input input { direction: ltr; text-align: right; }
[dir=rtl] .eng-back .q-icon, [dir=rtl] .eng-flip .q-icon { transform: scaleX(-1); }
.eng-main { max-width: 1180px; margin-inline: auto; padding: 32px 40px 48px; }

/* surfaces */
.eng-card { background: var(--eng-surface); border: 1px solid var(--eng-border); border-radius: 14px;
  padding: 20px 24px; }
.eng-raised { background: var(--eng-raised); border: 1px solid var(--eng-border); border-radius: 14px;
  padding: 24px 28px; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.18); }
.eng-inset { background: var(--eng-surface-2); border: 1px solid var(--eng-border); border-radius: 10px;
  padding: 12px 14px; }
.eng-row { display: flex; align-items: center; gap: 12px; padding: 12px 0; border-bottom: 1px solid var(--eng-border); }
.eng-row:last-child { border-bottom: 0; }
.eng-step-current { background: var(--eng-surface-2); border-inline-start: 3px solid var(--eng-coral); }
.eng-progress { height: 3px; background: var(--eng-surface-2); border-radius: 2px; overflow: hidden; }
.eng-progress > div { height: 100%; background: var(--eng-coral); }

/* buttons: primary coral acts, secondary neutral, ghost blue, danger outlined */
.q-btn { text-transform: none; letter-spacing: 0; border-radius: 10px; font-weight: 700; min-height: 40px;
  padding: 0 18px; }
.q-btn:before { box-shadow: none !important; }
.q-btn.disabled, .q-btn[disabled] { opacity: 0.4 !important; }
.eng-btn-primary { background: var(--eng-coral) !important; color: var(--eng-on-accent) !important; }
.eng-btn-primary:hover { background: var(--eng-coral-hover) !important; }
.eng-btn-secondary { background: var(--eng-surface-2) !important; color: var(--eng-text) !important;
  border: 1px solid var(--eng-border); }
.eng-btn-secondary:hover { background: var(--eng-raised) !important; }
.eng-btn-ghost { background: transparent !important; color: var(--eng-blue) !important; padding: 0 10px; }
.eng-btn-danger { background: transparent !important; color: var(--eng-danger) !important;
  border: 1px solid var(--eng-danger); }
.eng-btn-danger-outline { background: transparent !important; color: var(--eng-danger) !important;
  border: 1px solid var(--eng-danger); }
.eng-btn-small { min-height: 32px; padding: 0 12px; }
.eng-btn-small.eng-btn-ghost { padding: 0 6px; }

/* status: dot plus word, never color alone */
.eng-badge { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px;
  background: var(--eng-surface-2); border: 1px solid var(--eng-border); white-space: nowrap; }
.eng-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: currentColor; flex: none; }

/* fields */
.q-field__native, .q-field__input, .q-field__prefix, .q-field__suffix, .q-select__dropdown-icon
  { color: var(--eng-text) !important; }
.q-field__suffix { color: var(--eng-text-muted) !important; font-family: var(--eng-font-mono); }
.q-field__label { color: var(--eng-text-muted) !important; }
.q-field--outlined .q-field__control { background: var(--eng-surface); border-radius: 10px; }
.q-field--outlined .q-field__control:before { border: 1px solid var(--eng-border) !important; }
.q-field--outlined.q-field--focused .q-field__control:after { border: 2px solid var(--eng-blue) !important; }
.q-field--outlined .q-field__control:hover:before { border-color: var(--eng-text-subtle) !important; }
.eng-mono-input input { font-family: var(--eng-font-mono); }
.q-field--error .q-field__control:after { border: 1px solid var(--eng-danger) !important; }
.q-field__bottom, .q-field__messages { color: var(--eng-text-subtle); }
.q-field--error .q-field__bottom { color: var(--eng-danger); }
.q-field--disabled { opacity: 0.4; }
.q-menu { background: var(--eng-raised) !important; color: var(--eng-text) !important;
  border: 1px solid var(--eng-border); border-radius: 10px; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.18) !important; }
.q-item { color: var(--eng-text); }
.q-item.q-manual-focusable--focused > .q-focus-helper, .q-item:hover { background: var(--eng-surface-2); }
.q-item--active, .q-item.text-primary { color: var(--eng-blue) !important; }

/* toggle and segmented choice */
.q-toggle__track { background: var(--eng-surface-2) !important; opacity: 1 !important;
  border: 1px solid var(--eng-border); }
.q-toggle__inner--truthy .q-toggle__track { background: var(--eng-coral) !important; border-color: var(--eng-coral); }
.q-toggle__thumb:after { background: var(--eng-text-muted) !important; }
.q-toggle__inner--truthy .q-toggle__thumb:after { background: var(--eng-bg) !important; }
.q-toggle__label { color: var(--eng-text-muted); }
.eng-seg { background: var(--eng-surface-2); border: 1px solid var(--eng-border); border-radius: 10px; }
.eng-seg .q-btn { min-height: 30px; padding: 0 12px; color: var(--eng-text-muted); font-weight: 700; }
.eng-seg .q-btn.bg-primary, .eng-seg .q-btn[aria-pressed="true"] { background: var(--eng-raised) !important;
  color: var(--eng-text) !important; }

/* filter pills */
.q-btn.eng-pill { border-radius: 999px; min-height: 32px; padding: 0 16px; background: var(--eng-surface-2) !important;
  color: var(--eng-text) !important; border: 1px solid var(--eng-border); }
.q-btn.eng-pill.is-active { background: var(--eng-coral) !important; color: var(--eng-on-accent) !important;
  border-color: var(--eng-coral); }

/* tables: header on surface-2, rows split by 1px edges */
.q-table__container, .q-table__card { background: transparent !important; color: var(--eng-text) !important;
  box-shadow: none !important; }
.q-table__container.q-table--bordered, .q-table--bordered { border: 0 !important; }
.q-table thead tr { background: var(--eng-surface-2); }
.q-table thead th { color: var(--eng-text-muted); font-size: 12px; font-weight: 700; border: 0 !important; }
.q-table thead th:first-child { border-start-start-radius: 10px; border-end-start-radius: 10px; }
.q-table thead th:last-child { border-start-end-radius: 10px; border-end-end-radius: 10px; }
.q-table tbody td { border-bottom: 1px solid var(--eng-border) !important; border-top: 0 !important;
  font-size: 14px; height: 52px; }
.q-table tbody tr:hover > td { background: var(--eng-surface); }
.q-table--dense .q-table th, .q-table--dense .q-table td { padding: 8px 12px; }
.q-table__bottom { display: none; }
.eng-clickable tbody tr { cursor: pointer; }
.q-table th, .q-table td { text-align: start !important; }
.q-table td { unicode-bidi: plaintext; }
[dir=rtl] .q-table td { text-align: right !important; }
[dir=rtl] .q-table th { text-align: right !important; }
.eng-audit td:first-child { white-space: nowrap; }
.eng-audit td:last-child { overflow-wrap: anywhere; }
.q-table td.eng-wrap { white-space: normal; min-width: 220px; }
.eng-data { unicode-bidi: plaintext; }
.eng-topbar .q-btn__content { flex-wrap: nowrap; white-space: nowrap; }

/* notifications */
.q-notification { background: var(--eng-raised) !important; color: var(--eng-text) !important;
  border: 1px solid var(--eng-border); border-radius: 10px; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.18) !important; }
.q-notification .q-icon { font-size: 22px; }
.q-notification.eng-ok .q-icon { color: var(--eng-success); }
.q-notification.eng-err .q-icon { color: var(--eng-danger); }

.q-tooltip { background: var(--eng-raised); color: var(--eng-text); border: 1px solid var(--eng-border); }
"""


def css(tokens: Tokens | None = None) -> str:
    """Return the stylesheet: color variables per mode, accent variables, one class per text style, component rules."""
    t = tokens or load_tokens()

    def block(selector: str, values: dict[str, str]) -> str:
        body = " ".join(f"--eng-{name}: {value};" for name, value in values.items())
        return f"{selector} {{ {body} }}"

    mono = t.text["mono"]
    rules = [
        block(
            ":root",
            {
                **t.colors["light"],
                **t.accents,
                "blue": t.light_blue or t.accents["blue"],  # the light theme's own blue, 4.5:1 for text
                "on-accent": t.colors["dark"]["bg"],
            },
        ),
        block("body.body--dark", {**t.colors["dark"], "blue": t.accents["blue"]}),
        block(":root", {f"{name}-ink": value for name, value in (t.inks or {}).get("light", {}).items()}),
        block("body.body--dark", {f"{name}-ink": value for name, value in (t.inks or {}).get("dark", {}).items()}),
        "@media print { " + block("body, body.body--dark", t.colors["light"]) + " }",  # paper is always light
        f':root {{ --eng-font-mono: "{mono.family}", {_FALLBACKS[mono.family]}; }}',
        f"body {{ background: var(--eng-bg); color: var(--eng-text); {t.text['body'].css()} }}",
        *(f".eng-{name} {{ {style.css()} }}" for name, style in t.text.items()),
        ".eng-muted { color: var(--eng-text-muted); }",
        ".eng-subtle { color: var(--eng-text-subtle); }",
        *(f".is-{state} {{ color: var(--eng-{role}); }}" for state, role in STATE_COLORS.items()),
        *(f".is-bg-{state} {{ background: var(--eng-{role}); }}" for state, role in STATE_COLORS.items()),
        _RULES,
        _ENGINEERING_RULES,
        _LAYERED_OVERRIDES,
    ]
    sheet = "\n".join(rules)
    if t.inks:  # an accent as a text color (not a fill or a border) is its ink: 4.5:1 on the page and the cards
        accent_text = r"(?<![-\w])color: var\(--eng-(coral|blue|success|warning|danger)\)"
        sheet = re.sub(accent_text, r"color: var(--eng-\1-ink)", sheet)
        sheet = re.sub(r"(?<![-\w])color: var\(--eng-coral-hover\)", "color: var(--eng-coral-ink)", sheet)
    return sheet


def brand_colors(tokens: Tokens | None = None) -> dict[str, str]:
    """Quasar brand colors mapped from the tokens, so no Quasar default color shows anywhere."""
    t = tokens or load_tokens()
    a = t.accents
    return {
        "dark": t.colors["dark"]["surface"],
        "dark_page": t.colors["dark"]["bg"],
        "info": a["blue"],
        "primary": a["coral"],
        "secondary": a["blue"],
        "accent": a["coral-hover"],
        "positive": a["success"],
        "warning": a["warning"],
        "negative": a["danger"],
    }
