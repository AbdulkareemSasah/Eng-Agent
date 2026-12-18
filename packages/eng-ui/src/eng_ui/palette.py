"""What the command palette finds: screens, actions, projects, runs, servers and their tools, skills, workflows and
providers. Pure: it reads the gateway and returns hits; the dialog in ``screens/palette.py`` draws them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from eng_ui.catalog import catalog
from eng_ui.display import project_title, run_title, workflow_title
from eng_ui.gateway import HarnessGateway
from eng_ui.i18n import Lang

# (label key, path, icon); every screen the sidebar reaches, and the ones it does not
SCREENS: tuple[tuple[str, str, str], ...] = (
    ("nav.home", "/", "home"),
    ("projects.title", "/projects", "folder_special"),
    ("results.title", "/results", "photo_library"),
    ("workflows.title", "/workflows", "account_tree"),
    ("nav.audit", "/audit", "history"),
    ("usage.title", "/usage", "payments"),
    ("notices.title", "/notifications", "notifications"),
    ("connectors.title", "/connectors", "dns"),
    ("programs.title", "/programs", "apps"),
    ("providers.title", "/providers", "hub"),
    ("decisions.title", "/decisions", "alt_route"),
    ("skills.title", "/skills", "school"),
    ("eco.title", "/ecosystem", "lan"),
    ("nav.settings", "/settings", "tune"),
    ("profile.title", "/profile", "badge"),
    ("doctor.title", "/doctor", "health_and_safety"),
    ("logs.title", "/logs", "receipt_long"),
    ("about.title", "/about", "info"),
    ("welcome.title", "/welcome", "waving_hand"),
)

# (label key, path or action name, icon, shortcut)
ACTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("nav.new_run", "/runs/new", "add", "Ctrl+N"),
    ("projects.new", "/projects/new", "create_new_folder", ""),
    ("connectors.add", "/connectors/new", "add_link", ""),
    ("providers.add", "/providers/new", "add_link", ""),
    ("skills.add", "/skills/new", "add", ""),
    ("top.check", "action:check", "network_check", ""),
    ("palette.shortcuts", "action:shortcuts", "keyboard", "F1"),
)

KINDS = ("action", "screen", "project", "run", "server", "tool", "skill", "workflow", "provider")
TOOL_MIN_CHARS = 2  # 891 tools: search them only once the engineer has typed something


@dataclass(frozen=True)
class Hit:
    kind: str  # one of KINDS
    title: str
    detail: str
    target: str  # a path, or ``action:<name>``
    icon: str
    shortcut: str = ""


def _words(query: str) -> list[str]:
    return query.casefold().split()


def _score(words: list[str], title: str, detail: str) -> int:
    """0 when a word is missing; higher when the title starts with or holds the words."""
    if not words:
        return 1
    t, d = title.casefold(), detail.casefold()
    score = 0
    for w in words:
        if t.startswith(w):
            score += 4
        elif w in t:
            score += 3
        elif w in d:
            score += 1
        else:
            return 0
    return score


def search(gw: HarnessGateway, tr: Callable[[str], str], query: str, limit: int = 40, lang: Lang = "en") -> list[Hit]:
    """Hits for ``query`` in a stable order: best score first, then kind order, then title.

    ``lang`` names a run, workflow or project in that language (``en`` by default, as the translate callable in the
    tests is English); the other language's title stays searchable in the hit's detail, never shown as its title.
    """
    words = _words(query)
    found: list[tuple[int, Hit]] = []

    def add(hit: Hit) -> None:
        s = _score(words, hit.title, hit.detail)
        if s:
            found.append((s, hit))

    for key, target, icon, keys in ACTIONS:
        add(Hit("action", tr(key), "", target, icon, keys))
    for key, path, icon in SCREENS:
        add(Hit("screen", tr(key), path, path, icon))
    for p in gw.projects():
        add(Hit("project", project_title(p), f"{p.name} · {p.folder}", f"/projects/{p.project_id}", "folder"))
    for r in gw.runs():
        shown = run_title(lang, r)
        extras = tuple(dict.fromkeys(x for x in (r.title, r.title_en, r.title_ar, r.model_file) if x and x != shown))
        add(Hit("run", shown, " · ".join(extras), f"/runs/{r.run_id}", "play_circle"))
    for s in gw.servers():
        add(Hit("server", s.name, s.program, f"/connectors/{s.name}", "dns"))
        if len("".join(words)) >= TOOL_MIN_CHARS:
            known = catalog(s.name)
            if known is not None:
                for tool in known.tools:
                    add(Hit("tool", tool.name, f"{s.name} · {tool.toolset}", f"/connectors/{s.name}", "build"))
            else:
                for st in s.tools:
                    add(Hit("tool", st.name, s.name, f"/connectors/{s.name}", "build"))
    for k in gw.skills():
        add(Hit("skill", k.name, k.description, f"/skills/{k.name}", "school"))
    for w in gw.workflows():
        shown = workflow_title(lang, w)
        extras = tuple(
            dict.fromkeys(x for x in (w.title, w.title_ar, w.description, w.description_ar) if x and x != shown)
        )
        add(Hit("workflow", shown, " · ".join(extras), f"action:workflow:{w.workflow_id}", "account_tree"))
    for pv in gw.providers():
        add(Hit("provider", pv.name, pv.model, f"/providers/{pv.name}", "hub"))
    order = {k: i for i, k in enumerate(KINDS)}
    found.sort(key=lambda sh: (-sh[0], order[sh[1].kind], sh[1].title.casefold()))
    return [h for _, h in found[:limit]]
