"""Settings: read-only view of the harness configuration in v1. Editing ``harness.toml`` and keys stays in the
harness (``doctor``, keyring) until linking adds safe writers."""

from __future__ import annotations

from nicegui import ui

from eng_ui.context import UiContext
from eng_ui.screens._common import heading, subheading


def settings(ctx: UiContext) -> None:
    s = ctx.gateway.settings()
    heading(ctx.tr("settings.title"))
    with ui.grid(columns=2).classes("gap-x-6 gap-y-1"):
        for key, value in (
            ("settings.workspace", s.workspace),
            ("settings.config", s.config_path),
            ("settings.engine", s.engine_version),
            ("settings.mode", ctx.tr(f"mode.{s.default_mode.value}")),
        ):
            ui.label(ctx.tr(key)).classes("eng-label")
            ui.label(value).classes("eng-mono" if key != "settings.mode" else "")

    subheading(ctx.tr("settings.servers"))
    for server in s.servers:
        reach = ctx.tr("settings.unchecked") if server.reachable is None else ("✓" if server.reachable else "✗")
        pinned = ctx.tr("settings.pinned") if server.pinned else ""
        ui.label(f"{server.name} · {server.version} · {pinned} · {reach}")

    subheading(ctx.tr("settings.providers"))
    for p in s.providers:
        key = ctx.tr("settings.key_stored") if p.key_stored else ctx.tr("settings.key_missing")
        ui.label(f"{p.name} · {p.model} · {p.base_url} · {key}")

    subheading(ctx.tr("settings.policy"))
    for point, tier in s.decision_policy.items():
        ui.label(f"{point}: {ctx.tr(f'tier.{tier.value}')}")
