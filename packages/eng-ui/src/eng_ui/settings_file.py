"""The settings file: what one computer's setup holds, written as JSON for another computer or a backup.

It holds software settings only: servers (without their secret values), providers (without keys), model roles,
prices, the spend limit, notification choices, the default permission mode, the profile and skill links. Secret values
and keys never leave the key store, so after an import each server and provider asks for its own again.

Import adds what is missing and changes what differs; it removes nothing. Every change goes through the gateway, so
the same refusals apply as when the engineer types it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from eng_ui.engineering import Budget, BudgetPeriod, Price
from eng_ui.gateway import (
    GatewayError,
    HarnessGateway,
    NoticeKind,
    NotifyPrefs,
    PermissionMode,
    ProviderDraft,
    ProviderKind,
    ProviderRole,
    ServerDraft,
    Transport,
)
from eng_ui.skills import SkillRole, SkillView

SCHEMA = "eng-ui/settings"
VERSION = 1


def _gateway_skills(gw: HarnessGateway) -> Sequence[SkillView]:
    """The gateway's skills, or none when the gateway does not serve them (the linked one, lane 7): an export then
    holds no skill links and an import finds no library, instead of stopping at the unlinked skills methods."""
    try:
        return gw.skills()
    except GatewayError:
        return ()


def export(gw: HarnessGateway) -> dict[str, object]:
    settings = gw.settings()
    roles = gw.decisions()
    budget = gw.budget()
    prefs = gw.notify_prefs()
    profile = gw.profile()
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "default_mode": settings.default_mode.value,
        "profile": {"name": profile.name, "role": profile.role},
        "notifications": {"desktop": prefs.desktop, "kinds": sorted(k.value for k in prefs.kinds)},
        "servers": [
            {
                "name": e.name,
                "transport": e.transport.value,
                "command": e.command,
                "args": list(e.args),
                "env": dict(e.env),
                "url": e.url,
                "headers": dict(e.headers),
                "toolsets": list(e.toolsets),
                "program": e.program,
                "enabled": e.enabled,
                "secret_names": list(e.secret_env),  # names only: the values stay in the key store
            }
            for e in gw.servers()
        ],
        "providers": [
            {
                "name": p.name,
                "kind": p.kind.value,
                "base_url": p.base_url,
                "model": p.model,
                "model_version": p.model_version,
                "request_timeout_ms": p.request_timeout_ms,
                "max_output_tokens": p.max_output_tokens,
                "local": p.local,
            }
            for p in gw.providers()
        ],
        "roles": {"decision": roles.decision_provider, "llm": roles.llm_provider, "local_only": roles.local_only},
        "prices": [
            {
                "provider": p.provider,
                "model": p.model,
                "input_per_mtok": p.input_per_mtok,
                "output_per_mtok": p.output_per_mtok,
                "currency": p.currency,
            }
            for p in gw.prices()
        ],
        "budget": {
            "limit": budget.limit,
            "period": budget.period.value,
            "warn_ratio": budget.warn_ratio,
            "currency": budget.currency,
        },
        "skills": [
            {"name": s.name, "workflows": list(s.workflows), "roles": [r.value for r in s.roles]}
            for s in _gateway_skills(gw)
        ],
    }


def _items(data: dict[str, object], key: str) -> list[dict[str, Any]]:
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(i, dict) for i in raw):
        raise GatewayError(f"settings file: {key} must be a list of objects")
    return cast("list[dict[str, Any]]", raw)


def _section(data: dict[str, object], key: str) -> dict[str, Any]:
    raw = data.get(key, {})
    if not isinstance(raw, dict):
        raise GatewayError(f"settings file: {key} must be an object")
    return cast("dict[str, Any]", raw)


def check(data: object) -> dict[str, object]:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise GatewayError("this is not an Eng-Agent settings file")
    if data.get("version") != VERSION:
        raise GatewayError(f"settings file version {data.get('version')} is not supported (this copy reads {VERSION})")
    return cast("dict[str, object]", data)


def apply(gw: HarnessGateway, raw: object) -> Sequence[str]:
    """Apply a settings file; returns one line per change. A refused part stops the import where it is."""
    data = check(raw)
    changes: list[str] = []
    mode = data.get("default_mode")
    if isinstance(mode, str) and mode != gw.settings().default_mode.value:
        gw.set_default_mode(PermissionMode(mode))
        changes.append(f"default mode: {mode}")
    profile = _section(data, "profile")
    if profile.get("name") and (profile.get("name"), profile.get("role", "")) != (gw.profile().name, gw.profile().role):
        gw.save_profile(str(profile["name"]), str(profile.get("role", "")))
        changes.append(f"profile: {profile['name']}")
    notes = _section(data, "notifications")
    if notes:
        prefs = NotifyPrefs(bool(notes.get("desktop")), frozenset(NoticeKind(k) for k in notes.get("kinds", [])))
        if prefs != gw.notify_prefs():
            gw.set_notify_prefs(prefs)
            changes.append("notifications")
    known = {e.name: e for e in gw.servers()}
    for item in _items(data, "servers"):
        draft = ServerDraft(
            name=str(item.get("name", "")),
            transport=Transport(str(item.get("transport", "stdio"))),
            command=str(item.get("command", "")),
            args=tuple(str(a) for a in item.get("args", [])),
            env={str(k): str(v) for k, v in dict(item.get("env", {})).items()},
            url=str(item.get("url", "")),
            headers={str(k): str(v) for k, v in dict(item.get("headers", {})).items()},
            toolsets=tuple(str(t) for t in item.get("toolsets", [])),
            program=str(item.get("program", "")),
        )
        old = known.get(draft.name)
        same = old is not None and (
            old.transport,
            old.command,
            old.args,
            old.env,
            old.url,
            old.headers,
            old.toolsets,
            old.program,
        ) == (
            draft.transport,
            draft.command,
            draft.args,
            draft.env,
            draft.url,
            draft.headers,
            draft.toolsets,
            draft.program,
        )
        if not same:
            gw.save_server(draft, new=old is None)
            changes.append(f"server {'added' if old is None else 'changed'}: {draft.name}")
        enabled = bool(item.get("enabled", True))
        current = gw.server(draft.name)
        if current is not None and current.enabled != enabled:
            gw.set_server_enabled(draft.name, enabled)
            changes.append(f"server {'enabled' if enabled else 'disabled'}: {draft.name}")
        missing = [n for n in item.get("secret_names", []) if current is not None and n not in current.secret_env]
        if missing:
            changes.append(f"server {draft.name}: enter its secret values again: {', '.join(map(str, missing))}")
    providers = {p.name: p for p in gw.providers()}
    for item in _items(data, "providers"):
        pdraft = ProviderDraft(
            name=str(item.get("name", "")),
            kind=ProviderKind(str(item.get("kind", ProviderKind.OPENAI_COMPATIBLE.value))),
            base_url=str(item.get("base_url", "")),
            model=str(item.get("model", "")),
            model_version=str(item.get("model_version", "")),
            request_timeout_ms=item.get("request_timeout_ms"),
            max_output_tokens=item.get("max_output_tokens"),
            local=bool(item.get("local", False)),
        )
        had = providers.get(pdraft.name)
        same_provider = had is not None and (
            had.kind,
            had.base_url,
            had.model,
            had.model_version,
            had.request_timeout_ms,
            had.max_output_tokens,
            had.local,
        ) == (
            pdraft.kind,
            pdraft.base_url,
            pdraft.model,
            pdraft.model_version,
            pdraft.request_timeout_ms,
            pdraft.max_output_tokens,
            pdraft.local,
        )
        if not same_provider:
            gw.save_provider(pdraft, new=had is None)
            changes.append(f"provider {'added' if had is None else 'changed'}: {pdraft.name}")
            if had is None or not had.key_stored:
                changes.append(f"provider {pdraft.name}: enter its key again")
    roles = _section(data, "roles")
    current_roles = gw.decisions()
    for role, key, now in (
        (ProviderRole.DECISION, "decision", current_roles.decision_provider),
        (ProviderRole.LLM, "llm", current_roles.llm_provider),
    ):
        wanted = roles.get(key)
        if isinstance(wanted, str) and wanted != now:
            gw.assign_role(role, wanted)
            changes.append(f"role {key}: {wanted or 'none'}")
    if "local_only" in roles and bool(roles["local_only"]) != current_roles.local_only:
        gw.set_local_only(bool(roles["local_only"]))
        changes.append(f"local only: {bool(roles['local_only'])}")
    prices = {p.provider: p for p in gw.prices()}
    for item in _items(data, "prices"):
        price = Price(
            str(item.get("provider", "")),
            str(item.get("model", "")),
            float(item.get("input_per_mtok", 0)),
            float(item.get("output_per_mtok", 0)),
            str(item.get("currency", "USD")),
        )
        if prices.get(price.provider) != price:
            gw.set_price(price)
            changes.append(f"price: {price.provider}")
    budget = _section(data, "budget")
    if budget:
        limit = budget.get("limit")
        wanted_budget = Budget(
            None if limit is None else float(limit),
            BudgetPeriod(str(budget.get("period", BudgetPeriod.MONTH.value))),
            float(budget.get("warn_ratio", 0.8)),
            str(budget.get("currency", "USD")),
        )
        if wanted_budget != gw.budget():
            gw.set_budget(wanted_budget)
            changes.append("spend limit")
    have = {s.name: s for s in _gateway_skills(gw)}
    for item in _items(data, "skills"):
        skill = have.get(str(item.get("name", "")))
        if skill is None:
            changes.append(f"skill {item.get('name')}: not in this library, add it first")
            continue
        workflows = tuple(str(w) for w in item.get("workflows", []))
        skill_roles = tuple(SkillRole(str(r)) for r in item.get("roles", []))
        if (workflows, skill_roles) != (skill.workflows, skill.roles):
            gw.set_skill_links(skill.name, workflows, skill_roles)
            changes.append(f"skill links: {skill.name}")
    return changes
