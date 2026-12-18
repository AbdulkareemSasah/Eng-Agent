"""Choosing how the app starts, without starting anything: pure, so it is tested with folders on disk only.

Any folder is a valid project folder; nothing is needed in it beforehand and the app never requires or creates
``harness.toml`` there (its one configuration lives in the app's own data folder). Automatic (``--gateway`` left
out, None): ``ENG_WORKSPACE`` when set, else the most recently opened known project whose folder still exists —
either way the harness starts on that folder. With neither, the plan is ``ask`` and the first screen is the
folder picker. An explicit ``--gateway demo`` (the developer flag) always starts the demo; an explicit
``--gateway harness`` with no usable workspace also asks, rather than failing. No case leads to the demo by
itself. This module never reads the owner's real app data folder by itself: callers pass the environ mapping
(tests pass ``ENG_UI_HOME`` under ``tmp_path``); automatic workspace selection ignores ``ENG_UI_HOME`` itself,
which only locates ``projects.json``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from eng_ui.project_folders import load_known_projects

HARNESS_FILE = "harness.toml"

GatewayChoice = Literal["demo", "harness", "ask"]


@dataclass(frozen=True)
class StartPlan:
    """How `main` starts: which gateway, in which project folder (None when none is chosen yet), and why."""

    gateway: GatewayChoice
    workspace: str | None = None
    reason: str = ""

    @property
    def why(self) -> str:
        """The same reason, under the other natural name."""
        return self.reason

    @property
    def workspace_folder(self) -> str | None:
        """The same project folder, under the other natural name."""
        return self.workspace


def has_harness_toml(folder: str) -> bool:
    """True when `folder` holds a ``harness.toml`` file (kept for the import offer's source check)."""
    return folder.strip() != "" and (Path(folder.strip()) / HARNESS_FILE).is_file()


def _automatic_workspace(environ: Mapping[str, str]) -> str | None:
    """``ENG_WORKSPACE`` when set, else the most recently opened known project whose folder still exists."""
    env_workspace = environ.get("ENG_WORKSPACE", "").strip()
    if env_workspace:
        return env_workspace
    for entry in sorted(load_known_projects(environ), key=lambda known: known.opened_at, reverse=True):
        if Path(entry.folder).is_dir():
            return entry.folder
    return None


def choose_start(gateway_arg: str | None, environ: Mapping[str, str]) -> StartPlan:
    """The start plan for `--gateway <gateway_arg>` in `environ` (None means automatic, the double-click way).

    The workspace in the plan is the project folder; the gateway turns it into its ``.eng`` working folder.
    """
    if gateway_arg == "demo":
        return StartPlan("demo", None, "explicit --gateway demo")
    if gateway_arg not in (None, "harness"):
        raise ValueError(f"unknown gateway {gateway_arg!r}: choose demo, harness, or leave it automatic")
    workspace = _automatic_workspace(environ)
    if workspace is None:
        why = (
            "explicit --gateway harness but no project folder is set or remembered"
            if gateway_arg == "harness"
            else "no project folder is set or remembered"
        )
        return StartPlan("ask", None, why)
    why = (
        "explicit --gateway harness on the project folder"
        if gateway_arg == "harness"
        else "the project folder is set or remembered"
    )
    return StartPlan("harness", workspace, why)
