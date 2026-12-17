"""Demo implementation of the setup half of ``HarnessGateway``: servers, programs, providers, decision models,
profile, workspace and the system check.

The rules it applies are the harness's (ADR-0038 for servers, spec 0009 section 4.2 and AC2 for providers, spec 0005
section 4.3 for decision policies, ADR-0019 for program support), so a refusal on a screen is the refusal the linked
harness will give. Every name, path and version it invents reads ``demo``. The program scan is real when a registry
is given (``eng_ui.hosts``): it only reads.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from eng_ui.catalog import catalog
from eng_ui.engineering import (
    Budget,
    BudgetPeriod,
    Price,
    TeamPreset,
    TeamView,
    UsageRecord,
    grand_total,
)
from eng_ui.gateway import (
    ROLE_KINDS,
    TEST_REQUESTS,
    AuditEntry,
    Capabilities,
    Confirm,
    ConnState,
    DecisionsView,
    DoctorRow,
    Evaluation,
    GatewayError,
    InstalledProgram,
    ModelOption,
    Notice,
    NoticeKind,
    NotifyPrefs,
    PermissionMode,
    PointPolicy,
    Profile,
    ProviderDraft,
    ProviderKind,
    ProviderPreset,
    ProviderRefusedError,
    ProviderRole,
    ProviderView,
    ServerDraft,
    ServerEntry,
    ServerStatus,
    ServerTool,
    SettingsView,
    SetupState,
    ToolEffect,
    Transport,
)
from eng_ui.hosts import Found

OWNER_SERVERS = ("etabs-mcp", "safe-mcp", "sap2000-mcp", "revit-mcp", "idea-statica-mcp", "dxf-mcp")
CSI_ADAPTERS = ("etabs-mcp", "safe-mcp", "sap2000-mcp")  # ADR-0038 item 1: the only dedicated adapters
PROGRAM_NAMES = ("ETABS", "SAFE", "SAP2000", "Revit", "AutoCAD", "IDEA StatiCa")
ESCAPE_MARKERS = ("script", "invoke", "eval", "tables_apply")  # eng_harness servers/_config.py, adapters/_allowlist.py
_SERVER_NAME = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_TOOLSET = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")  # spec 0009 section 4.2
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOOLSET = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# Lane 18 P1: the ready-made providers, mirrored for the demo (the linked gateway reads the harness catalog);
# the demo model list names only demo models.
_DEMO_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset("anthropic", "Anthropic", "anthropic", "https://api.anthropic.com", 20000, True),
    ProviderPreset("openai", "OpenAI", "openai", "https://api.openai.com/v1", 20000, False),
    ProviderPreset("openrouter", "OpenRouter", "openai", "https://openrouter.ai/api/v1", 20000, True),
    ProviderPreset("deepseek", "DeepSeek", "openai", "https://api.deepseek.com", 20000, True),
    ProviderPreset(
        "gemini", "Google Gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai/", 20000, False
    ),
    ProviderPreset("xai", "xAI", "openai", "https://api.x.ai/v1", 20000, False),
    ProviderPreset("mistral", "Mistral", "openai", "https://api.mistral.ai/v1", 20000, False),
    ProviderPreset("groq", "Groq", "openai", "https://api.groq.com/openai/v1", 20000, False),
)
_DEMO_LEVELS: dict[str, tuple[str, ...]] = {
    "anthropic": ("low", "medium", "high"),
    "openai": ("none", "minimal", "low", "medium", "high"),
    "openrouter": ("low", "medium", "high"),
    "deepseek": ("low", "high", "max"),
    "gemini": ("minimal", "low", "medium", "high"),
    "xai": ("none", "low", "medium", "high"),
    "mistral": ("none", "low", "medium", "high"),
    "groq": ("none", "minimal", "low", "medium", "high"),
}
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|AUTH|CREDENTIAL|COOKIE|SESSION", re.IGNORECASE)
_HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")  # an HTTP header field name (token), kept simple
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}

Scanner = Callable[[], Sequence[Found]]

_DEMO_PROGRAMS = (
    Found("AutoCAD", "demo-2025", r"C:\demo\AutoCAD", ""),
    Found("ETABS", "demo-22", r"C:\demo\ETABS", "etabs-mcp"),
    Found("Revit", "demo-2025", r"C:\demo\Revit", "revit-mcp"),
    Found("SAFE", "demo-22", r"C:\demo\SAFE", "safe-mcp"),
)

PERIOD_DAYS = {BudgetPeriod.DAY: 1, BudgetPeriod.WEEK: 7, BudgetPeriod.MONTH: 30}
_DEMO_PRICES = (  # demo prices typed by the demo engineer, per million tokens; demo-local is left without one
    Price("demo-messages", "demo-messages-model", 3.0, 15.0),
    Price("demo-openrouter", "demo-decision-model", 0.5, 1.5),
)

_POINTS = (  # the decision points the three workflows declare (eng_harness workflows/*/_points.py)
    ("edit_cycle_readback_result", "Read-back result of the applied change set", "model_edit_cycle"),
    ("edit_cycle_analysis_messages", "Analysis messages of the host", "model_edit_cycle"),
    ("edit_cycle_engineer_turn", "Engineer turn after the cycle", "model_edit_cycle"),
    ("footing_fix_strategy", "Fix strategy for a failing footing", "isolated_footing_design"),
    ("footing_review", "Review of the footing results", "isolated_footing_design"),
    ("column_design_member_action", "Action for a column member", "column_design"),
    ("column_design_engineer_turn", "Engineer turn after column design", "column_design"),
)


def fingerprint(tools: Sequence[ServerTool]) -> str:
    """A stand-in for ``tool_list_fingerprint``: SHA-256 over the sorted tool names."""
    return hashlib.sha256("\n".join(sorted(t.name for t in tools)).encode()).hexdigest()


def is_escape(tool: str) -> bool:
    return any(marker in tool.lower() for marker in ESCAPE_MARKERS)  # stricter than the harness: any letter case


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def check_url(url: str, *, local: bool = False) -> None:
    """The endpoint rules of spec 0009 AC2, used for providers and HTTP servers alike."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise GatewayError("the address is not a valid URL") from exc
    if not host or parts.scheme not in ("https", "http"):
        raise GatewayError("use an https address, or http on this computer only")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise GatewayError("no user name, key, query or fragment in the address: the key goes to the key store")
    if parts.scheme == "http" and host not in _LOOPBACK:
        raise GatewayError("use https, or http on this computer only (127.0.0.1, ::1 or localhost)")
    if local and host not in _LOOPBACK:
        raise GatewayError("a local provider must be on this computer (127.0.0.1, ::1 or localhost)")


def _check_headers(headers: dict[str, str]) -> None:
    """Plain headers of a remote server: valid names, one-line values, and nothing that carries a credential."""
    for key, value in headers.items():
        if not _HEADER_NAME.match(key):
            raise GatewayError(f"{key or '(empty)'}: not a valid header name; write one header per line as Name: value")
        if not value.strip():
            raise GatewayError(f"{key}: write each header as Name: value")
        if _SECRET_NAME.search(key):
            raise GatewayError(f"{key} carries a credential: add it under secret values, which go to the key store")
        if "\r" in value or "\n" in value:
            raise GatewayError(f"{key}: the value must be on one line")


def _tool(name: str, effect: ToolEffect, confirm: Confirm, *, declared: bool = True) -> ServerTool:
    return ServerTool(name, f"demo: {name}", effect, confirm, declared=declared, refused=is_escape(name))


def catalog_tools(server: str, toolsets: Sequence[str]) -> tuple[ServerTool, ...]:
    """The tools one of the platform's servers lists with these toolsets on, declared from its own annotations."""
    found = catalog(server)
    if found is None:
        return ()
    return tuple(
        ServerTool(
            t.name,
            t.description,
            ToolEffect.READ if t.read else ToolEffect.WRITE,
            Confirm.NEVER if t.read else Confirm.APPROVED,
            declared=True,
            refused=is_escape(t.name),
            toolset=t.toolset,
            destructive=t.destructive,
        )
        for t in found.in_toolsets(tuple(toolsets))
    )


class DemoSystem:
    """Servers, programs, providers, decision models, profile and workspace, in memory."""

    def __init__(self, now: datetime | None = None, scanner: Scanner | None = None) -> None:
        self._now = now or datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
        self._audit: list[AuditEntry] = []
        self._scanner = scanner
        self._workspace = r"C:\demo\workspace"
        self._recent: list[str] = [self._workspace, r"C:\demo\workspace-old"]
        self._default_mode = PermissionMode.TRIAL
        self._profile = Profile()
        self._setup_done = False
        self._programs: tuple[InstalledProgram, ...] | None = None
        self._secrets: dict[str, set[str]] = {}
        self._servers: dict[str, ServerEntry] = {}
        self._providers: dict[str, ProviderView] = {}
        self._keys: set[str] = set()
        self._roles: dict[ProviderRole, str] = {ProviderRole.DECISION: "", ProviderRole.LLM: ""}
        self._prefs = NotifyPrefs()
        self._read: set[str] = set()
        self._local_only = False
        self._offline = False
        self._points: dict[str, PointPolicy] = {
            name: PointPolicy(
                name,
                title,
                workflow,
                evaluation=Evaluation(0, None, False, ("too_few_cases", "calibration_not_evaluated")),
            )
            for name, title, workflow in _POINTS
        }
        self._usage: list[UsageRecord] = []
        self._prices: dict[str, Price] = {p.provider: p for p in _DEMO_PRICES}
        self._budget = Budget()
        self._team_preset = TeamPreset.SINGLE
        self._executors: tuple[str, ...] = ()
        self._review = True
        self._seed_servers()
        self._seed_providers()

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _seed_servers(self) -> None:
        third = (
            _tool("demo_search", ToolEffect.WRITE, Confirm.APPROVED, declared=False),
            _tool("demo_update_record", ToolEffect.WRITE, Confirm.APPROVED, declared=False),
            _tool("demo_run_script", ToolEffect.WRITE, Confirm.APPROVED, declared=False),
        )
        entries = []
        for name, program in (("etabs-mcp", "ETABS"), ("safe-mcp", "SAFE"), ("dxf-mcp", ""), ("idea-statica-mcp", "")):
            found = catalog(name)
            toolsets = found.default_toolsets if found else ()
            tools = catalog_tools(name, toolsets)
            # demo: dxf-mcp was pinned before its latest tool was added, so testing it shows the drift state
            pinned = tools[:-1] if name == "dxf-mcp" else tools
            entries.append(
                ServerEntry(
                    name,
                    Transport.STDIO,
                    name if name in CSI_ADAPTERS else "generic-mcp",
                    command=rf"C:\demo\servers\{name}\{name}.exe",
                    toolsets=toolsets,
                    program=program,
                    version="demo",
                    tools=tools,
                    pinned_fingerprint=fingerprint(pinned),
                )
            )
        entries.append(
            ServerEntry(
                "demo-third-party",
                Transport.HTTP,
                "generic-mcp",
                url="https://example.invalid/mcp",
                headers={"Accept-Language": "en"},
                third_party=True,
                enabled=False,
                state=ConnState.DISABLED,
                tools=third,
            )
        )
        self._servers = {e.name: e for e in entries}
        self._secrets = {e.name: set() for e in entries}
        self._secrets["demo-third-party"] = {"Authorization"}

    def _seed_providers(self) -> None:
        self._providers = {
            "demo-openrouter": ProviderView(
                "demo-openrouter",
                "https://example.invalid/api/v1",
                "demo-decision-model",
                key_stored=False,
                model_version="demo-1",
                request_timeout_ms=1500,
            ),
            "demo-local": ProviderView(
                "demo-local",
                "http://127.0.0.1:8080/v1",
                "demo-local-model",
                key_stored=False,
                model_version="demo-1",
                request_timeout_ms=20000,
                max_output_tokens=512,
                local=True,
            ),
            "demo-messages": ProviderView(
                "demo-messages",
                "https://example.invalid/messages/v1",
                "demo-messages-model",
                key_stored=False,
                kind=ProviderKind.ANTHROPIC_COMPATIBLE,
                model_version="demo-1",
                request_timeout_ms=20000,
                max_output_tokens=1024,
            ),
        }

    # ---- shared -----------------------------------------------------------------------------------------------------
    def _log(self, run_id: str, source: str, kind: str, text: str, at: datetime | None = None) -> None:
        self._audit.append(AuditEntry(at or self._now, run_id, source, kind, text))

    def capabilities(self) -> Capabilities:
        return Capabilities(check_all_servers=True, enable_servers=True, remote_servers=True)

    def workspace(self) -> str:
        return self._workspace

    def workspace_fallback_reason(self) -> str:
        return ""

    def settings(self) -> SettingsView:
        return SettingsView(
            workspace=self._workspace,
            config_path=self._workspace + r"\harness.toml",
            engine_version="demo",
            default_mode=self._default_mode,
            language="ar",
            servers=tuple(self._status(e) for e in self._servers.values()),
            providers=tuple(self._providers.values()),
            recent_workspaces=tuple(self._recent),
        )

    def set_default_mode(self, mode: PermissionMode) -> None:
        self._default_mode = mode
        self._log("", "settings", "event", f"default mode: {mode.value}")

    def open_workspace(self, path: str) -> None:
        path = path.strip()
        if not path or not _absolute(path):
            raise GatewayError("give the full path of the workspace folder")
        self._workspace = path
        self._recent = [path, *(p for p in self._recent if p != path)][:5]
        self._log("", "settings", "event", f"workspace opened: {path}")

    def profile(self) -> Profile:
        return self._profile

    def save_profile(self, name: str, role: str) -> None:
        if not name.strip():
            raise GatewayError("enter your name")
        self._profile = Profile(name.strip(), role.strip())
        self._log("", "settings", "event", "profile saved")

    def setup_state(self) -> SetupState:
        return SetupState(
            provider_ok=any(p.state is ConnState.CONNECTED for p in self._providers.values()),
            programs_found=bool(self.programs()),
            server_ok=any(e.state is ConnState.CONNECTED for e in self._servers.values()),
            done=self._setup_done,
        )

    def finish_setup(self) -> None:
        self._setup_done = True
        self._log("", "settings", "event", "first-run guide finished")

    # ---- servers ----------------------------------------------------------------------------------------------------
    @staticmethod
    def _status(entry: ServerEntry) -> ServerStatus:
        reachable = (
            None if entry.state in (ConnState.UNCHECKED, ConnState.DISABLED) else entry.state is ConnState.CONNECTED
        )
        detail = ""
        if entry.state is ConnState.DISABLED or not entry.enabled:
            detail = "not tested: this server is switched off"
        elif entry.state is ConnState.ERROR:
            detail = entry.error
        return ServerStatus(entry.name, entry.version, bool(entry.pinned_fingerprint), reachable, detail)

    def _entry(self, name: str) -> ServerEntry:
        entry = self._servers.get(name)
        if entry is None:
            raise GatewayError(f"no server {name}")
        return entry

    def _view(self, entry: ServerEntry) -> ServerEntry:
        found = catalog(entry.name) if entry.name in OWNER_SERVERS else None
        names = tuple(sorted(self._secrets.get(entry.name, set())))
        return replace(
            entry,
            secret_env=names,
            secrets_stored=names,  # the demo keeps each name only in memory; a listed name is a stored value
            packaged_fingerprint=fingerprint(catalog_tools(entry.name, entry.toolsets)) if found else "",
            toolset_counts=tuple((t, found.count(t)) for t in found.toolsets) if found else (),
            catalog_commit=found.commit if found else "",
        )

    def servers(self) -> Sequence[ServerEntry]:
        return tuple(self._view(e) for e in self._servers.values())

    def server(self, name: str) -> ServerEntry | None:
        entry = self._servers.get(name)
        return None if entry is None else self._view(entry)

    def set_server_toolsets(self, name: str, toolsets: Sequence[str]) -> None:
        entry = self._entry(name)
        chosen = tuple(dict.fromkeys(t.strip() for t in toolsets if t.strip()))
        found = catalog(name) if name in OWNER_SERVERS else None
        if found is not None:
            unknown = [t for t in chosen if t not in found.toolsets]
            if unknown:
                raise GatewayError(f"{name} has no toolset " + ", ".join(unknown))
            chosen = tuple(t for t in found.toolsets if t in chosen and t != "core")
        elif any(not _TOOLSET.match(t) for t in chosen):
            raise GatewayError("a toolset name is lower-case letters, digits and _ only")
        updated = replace(entry, toolsets=chosen)
        if found is not None and entry.state is ConnState.CONNECTED:
            # what the next test reads: the listed tools follow the toolsets, so the fingerprint moves off the pin
            tools = self._keep_declarations(entry, catalog_tools(name, chosen))
            updated = replace(updated, tools=tools, fingerprint=fingerprint(tools))
        elif found is not None:
            updated = replace(updated, tools=self._keep_declarations(entry, catalog_tools(name, chosen)))
        self._servers[name] = updated
        self._log("", "settings", "event", f"{name}: toolsets " + (", ".join(chosen) or "core only"))

    @staticmethod
    def _keep_declarations(entry: ServerEntry, tools: tuple[ServerTool, ...]) -> tuple[ServerTool, ...]:
        """A declaration the engineer changed stays with its tool when the tool list is read again."""
        old = {t.name: t for t in entry.tools}
        return tuple(
            replace(t, effect=old[t.name].effect, confirm=old[t.name].confirm) if t.name in old else t for t in tools
        )

    def save_server(self, draft: ServerDraft, *, new: bool) -> None:
        name = draft.name.strip()
        if not _SERVER_NAME.match(name):
            raise GatewayError("server name: lower-case letters, digits and hyphens, starting with a letter")
        if new and name in self._servers:
            raise GatewayError(f"a server named {name} already exists")
        if not new and name not in self._servers:
            raise GatewayError(f"no server {name}")
        if draft.transport is Transport.STDIO:
            if not draft.command.strip() or not _absolute(draft.command.strip()):
                raise GatewayError("command: the full path of the server program")
        else:
            check_url(draft.url)
            _check_headers(draft.headers)
        for key in draft.env:
            if not _ENV_NAME.match(key):
                raise GatewayError(f"{key}: not a valid variable name")
            if _SECRET_NAME.search(key):
                raise GatewayError(f"{key} looks like a secret: add it under secret values, which go to the key store")
        for toolset in draft.toolsets:
            if not _TOOLSET.match(toolset):
                raise GatewayError(f"{toolset}: not a valid toolset name")
        if draft.program and draft.program not in PROGRAM_NAMES:
            raise GatewayError(f"{draft.program}: not a supported program")
        old = self._servers.get(name)
        remote = draft.transport.remote
        headers = dict(draft.headers) if remote else {}
        changed = old is None or (old.command, old.url, old.transport, old.headers) != (
            draft.command,
            draft.url,
            draft.transport,
            headers,
        )
        if old is not None and old.transport.remote != remote and self._secrets.get(name):
            raise GatewayError(
                "delete the stored secret values first: a stdio server keeps variables, a remote one keeps headers"
            )
        entry = ServerEntry(
            name,
            draft.transport,
            draft.adapter or (name if name in CSI_ADAPTERS else "generic-mcp"),
            command=draft.command.strip() if draft.transport is Transport.STDIO else "",
            args=tuple(a for a in draft.args if a),
            env=dict(draft.env),
            url=draft.url.strip() if remote else "",
            headers=headers,
            toolsets=draft.toolsets,
            program=draft.program,
            enabled=True if old is None else old.enabled,
            third_party=name not in OWNER_SERVERS,
            state=ConnState.UNCHECKED if changed or old is None else old.state,
            version="" if old is None else old.version,
            checked_at=None if changed or old is None else old.checked_at,
            tools=() if old is None else old.tools,
            fingerprint="" if changed or old is None else old.fingerprint,
            pinned_fingerprint="" if old is None else old.pinned_fingerprint,
        )
        self._servers[name] = entry
        self._secrets.setdefault(name, set())
        self._log("", "settings", "event", f"server {'added' if new else 'changed'}: {name}")

    def reveal_server_args(self, name: str) -> tuple[str, ...]:
        """The demo's arguments are shown with the entry already (demo values, nothing kept elsewhere)."""
        entry = self.server(name)
        if entry is None:
            raise GatewayError(f"no server {name}")
        return entry.args

    def remove_server(self, name: str) -> None:
        self._entry(name)
        del self._servers[name]
        self._secrets.pop(name, None)
        self._log("", "settings", "event", f"server removed: {name} (its secret values deleted)")

    def set_server_enabled(self, name: str, enabled: bool) -> None:
        entry = self._entry(name)
        state = ConnState.UNCHECKED if enabled else ConnState.DISABLED
        self._servers[name] = replace(entry, enabled=enabled, state=state)
        self._log("", "settings", "event", f"server {'enabled' if enabled else 'disabled'}: {name}")

    def set_server_secret(self, name: str, variable: str, value: str) -> None:
        entry = self._entry(name)
        if entry.transport.remote:
            if not _HEADER_NAME.match(variable.strip()):
                raise GatewayError(f"{variable}: not a valid header name")
            if variable.strip().lower() in (h.lower() for h in entry.headers):
                raise GatewayError(f"{variable} is already a plain header: remove it there first")
        elif not _ENV_NAME.match(variable.strip()):
            raise GatewayError(f"{variable}: not a valid variable name")
        if not value.strip():
            raise GatewayError("enter the value")
        if "\r" in value or "\n" in value:
            raise GatewayError("the value must be on one line")
        # the harness keeps it in the system key store; the demo keeps only its name, never the value
        self._secrets.setdefault(name, set()).add(variable.strip())
        self._log("", "settings", "event", f"secret value stored for {name}: {variable.strip()}")

    def delete_server_secret(self, name: str, variable: str) -> None:
        self._entry(name)
        self._secrets.setdefault(name, set()).discard(variable)
        self._log("", "settings", "event", f"secret value deleted for {name}: {variable}")

    def set_offline(self, offline: bool) -> None:
        self._offline = offline
        self._log("", "settings", "event", "working offline" if offline else "working online")

    def test_server(self, name: str) -> ServerEntry:
        entry = self._entry(name)
        if not entry.enabled:
            raise GatewayError("enable the server before testing it")
        if self._offline and entry.transport.remote:
            raise GatewayError("working offline: a remote server is not reached until you go back online")
        if name == "safe-mcp":  # demo: one server fails, so the error state shows
            updated = replace(
                entry, state=ConnState.ERROR, checked_at=self._now, error="demo: the server did not answer in time"
            )
        else:
            listed = catalog_tools(name, entry.toolsets) if name in OWNER_SERVERS else ()
            if listed:
                tools = self._keep_declarations(entry, listed)
            else:
                tools = entry.tools or (
                    _tool("demo_tool_read", ToolEffect.WRITE, Confirm.APPROVED, declared=False),
                    _tool("demo_tool_write", ToolEffect.WRITE, Confirm.APPROVED, declared=False),
                )
            updated = replace(
                entry,
                state=ConnState.CONNECTED,
                checked_at=self._now,
                error="",
                version=entry.version or "demo",
                tools=tools,
                fingerprint=fingerprint(tools),
            )
        self._servers[name] = updated
        self._log("", "doctor", "event", f"server tested: {name}: {updated.state.value}")
        return self.server(name) or updated

    def declare_tool(self, name: str, tool: str, effect: ToolEffect, confirm: Confirm) -> None:
        entry = self._entry(name)
        found = next((t for t in entry.tools if t.name == tool), None)
        if found is not None and found.refused:
            raise GatewayError(f"{tool} is an escape hatch and is never allowed (ADR-0038)")
        if found is None and entry.adapter != "generic-mcp":
            raise GatewayError(f"{name} lists no tool {tool}")
        if found is None:
            # A generic-mcp server declares a tool the profile does not know, as the linked gateway does (lane 18 D5).
            tools = (*entry.tools, ServerTool(name=tool.strip(), effect=effect, confirm=confirm, declared=True))
        else:
            tools = tuple(
                replace(t, effect=effect, confirm=confirm, declared=True) if t.name == tool else t for t in entry.tools
            )
        declared = tuple(t for t in tools if t.declared)
        self._servers[name] = replace(entry, tools=tools, declared_tools=declared)
        self._log("", "settings", "event", f"{name}: {tool} declared {effect.value}, approval {confirm.value}")

    def pin_fingerprint(self, name: str) -> None:
        entry = self._entry(name)
        if entry.state is not ConnState.CONNECTED or not entry.fingerprint:
            raise GatewayError("test the server first: the fingerprint comes from its tool list")
        undeclared = [t.name for t in entry.tools if not t.declared and not t.refused]
        if undeclared:
            raise GatewayError("declare every tool before pinning: " + ", ".join(undeclared))
        self._servers[name] = replace(entry, pinned_fingerprint=entry.fingerprint)
        self._log("", "settings", "event", f"{name}: tool-list fingerprint pinned")

    def check_servers(self) -> Sequence[ServerStatus]:
        for name, entry in list(self._servers.items()):
            if entry.enabled and not (self._offline and entry.transport.remote):
                self.test_server(name)
        return tuple(self._status(e) for e in self._servers.values())

    # ---- programs ---------------------------------------------------------------------------------------------------
    def programs(self) -> Sequence[InstalledProgram]:
        if self._programs is None:
            return self.scan_programs()
        return tuple(self._with_server_state(p) for p in self._programs)

    def _with_server_state(self, program: InstalledProgram) -> InstalledProgram:
        entry = self._servers.get(program.server)
        return replace(program, server_state=entry.state if entry else ConnState.UNCHECKED)

    def scan_programs(self) -> Sequence[InstalledProgram]:
        real = tuple(self._scanner()) if self._scanner is not None else ()
        source, found = ("this computer", real) if real else ("demo", _DEMO_PROGRAMS)
        self._programs = tuple(InstalledProgram(f.program, f.version, f.path, source, f.server) for f in found)
        self._log("", "doctor", "event", f"programs scanned: {len(self._programs)} found ({source})")
        return self.programs()

    # ---- notifications ----------------------------------------------------------------------------------------------
    def _server_notices(self) -> list[Notice]:
        return [
            Notice(
                f"server:{e.name}:{e.checked_at:%Y%m%d%H%M%S}",
                NoticeKind.SERVER_ERROR,
                e.checked_at,
                e.name,
                f"/connectors/{e.name}",
            )
            for e in self._servers.values()
            if e.state is ConnState.ERROR and e.checked_at is not None
        ]

    def _budget_notices(self) -> list[Notice]:
        budget = self._budget
        if budget.limit is None:
            return []
        spent = self.spent()
        if spent < budget.warn_ratio * budget.limit:
            return []
        level = "over" if spent >= budget.limit else "near"
        since = self._now - timedelta(days=PERIOD_DAYS[budget.period])
        return [
            Notice(
                f"budget:{budget.period.value}:{since:%Y%m%d}:{level}",
                NoticeKind.BUDGET,
                self._now,
                f"{spent:.2f} / {budget.limit:.2f} {budget.currency}",
                "/usage",
            )
        ]

    def notices(self) -> Sequence[Notice]:
        found = sorted(self._server_notices() + self._budget_notices(), key=lambda n: n.at, reverse=True)
        return tuple(replace(n, read=n.notice_id in self._read) for n in found)

    def mark_read(self, notice_id: str | None = None) -> None:
        if notice_id is None:
            self._read.update(n.notice_id for n in self.notices())
        else:
            self._read.add(notice_id)

    def notify_prefs(self) -> NotifyPrefs:
        return self._prefs

    def set_notify_prefs(self, prefs: NotifyPrefs) -> None:
        self._prefs = prefs
        kinds = ", ".join(sorted(k.value for k in prefs.kinds)) or "none"
        self._log("", "settings", "event", f"notifications: desktop {'on' if prefs.desktop else 'off'}; {kinds}")

    # ---- providers --------------------------------------------------------------------------------------------------
    def providers(self) -> Sequence[ProviderView]:
        return tuple(self._providers.values())

    def provider_presets(self) -> Sequence[ProviderPreset]:
        return _DEMO_PRESETS

    def list_provider_models(self, name: str, refresh: bool = False) -> Sequence[ModelOption]:
        preset = next((p for p in _DEMO_PRESETS if p.name == name), None)
        if preset is None:
            raise GatewayError(f"no ready-made provider {name}: open a saved provider to list its models")
        if name not in self._keys:
            raise ProviderRefusedError("no_key", f"no key stored for {preset.display_name}: paste the key first")
        return (
            ModelOption(
                id=f"demo-{name}-model",
                display_name="Demo model (demo data)",
                created="demo-1",
                levels=_DEMO_LEVELS.get(name, ()),
                levels_reported=preset.levels_reported,
                max_output_tokens=4096,
            ),
        )

    def _provider(self, name: str) -> ProviderView:
        provider = self._providers.get(name)
        if provider is None:
            raise GatewayError(f"no provider {name}")
        return provider

    def save_provider(self, draft: ProviderDraft, *, new: bool) -> None:
        name = draft.name.strip()
        if not _PROVIDER_NAME.match(name):
            raise GatewayError("provider name: lower-case letters, digits, _ and -, starting with a letter")
        if new and name in self._providers:
            raise GatewayError(f"a provider named {name} already exists")
        if not new and name not in self._providers:
            raise GatewayError(f"no provider {name}")
        if draft.kind is ProviderKind.ANTHROPIC_COMPATIBLE and draft.max_output_tokens is None:
            raise GatewayError("the Anthropic style sends an output limit with every request: set max output tokens")
        check_url(draft.base_url, local=draft.local)
        if not 1 <= len(draft.model.strip()) <= 100:
            raise GatewayError("model: 1 to 100 characters")
        if not 1 <= len(draft.model_version.strip()) <= 40:
            raise GatewayError("model version: 1 to 40 characters")
        if draft.request_timeout_ms is None or draft.request_timeout_ms < 1:
            raise GatewayError("request timeout: a whole number of milliseconds, 1 or more")
        if draft.max_output_tokens is not None and draft.max_output_tokens < 1:
            raise GatewayError("output limit: 1 token or more")
        if name in self._executors:
            if draft.kind not in ROLE_KINDS[ProviderRole.LLM] or draft.max_output_tokens is None:
                raise GatewayError(f"{name} is an executor of the agent team: it must stay a language model")
            if self._local_only and not draft.local:
                raise GatewayError(f"{name} is an executor and local models only is on: it must stay local")
        for role, holder in self._roles.items():
            if holder != name:
                continue
            if draft.kind not in ROLE_KINDS[role]:
                raise GatewayError(f"{name} serves the {role.value} role, which this kind cannot serve")
            if role is ProviderRole.LLM and draft.max_output_tokens is None:
                raise GatewayError(f"{name} serves the language model role, which needs an output limit")
            if self._local_only and not draft.local:
                raise GatewayError(f"{name} serves a role and local models only is on: it must stay local")
        old = self._providers.get(name)
        self._providers[name] = ProviderView(
            name,
            draft.base_url.strip(),
            draft.model.strip(),
            key_stored=name in self._keys,
            kind=draft.kind,
            model_version=draft.model_version.strip(),
            request_timeout_ms=draft.request_timeout_ms,
            max_output_tokens=draft.max_output_tokens,
            local=draft.local,
            reasoning_effort=(draft.reasoning_effort or "").strip() or None,
            state=ConnState.UNCHECKED if old is None or old.base_url != draft.base_url.strip() else old.state,
        )
        self._log("", "settings", "event", f"provider {'added' if new else 'changed'}: {name}")

    def remove_provider(self, name: str) -> None:
        self._provider(name)
        if name in self._roles.values():
            raise GatewayError(f"{name} serves a decision role: assign another provider first")
        if name in self._executors:
            raise GatewayError(f"{name} is an executor of the agent team: take it off the team first")
        del self._providers[name]
        self._keys.discard(name)
        self._prices.pop(name, None)
        self._log("", "settings", "event", f"provider removed: {name} (its key deleted)")

    def set_key(self, provider: str, key: str) -> None:
        if provider not in self._providers and any(p.name == provider for p in _DEMO_PRESETS):
            if not key.strip():
                raise GatewayError("enter the key")
            self._keys.add(provider)
            self._log("", "settings", "event", f"key stored for {provider}")
            return
        self._provider(provider)
        if not key.strip():
            raise GatewayError("enter the key")
        # the harness keeps it in the system key store (spec 0009 section 4.4); the demo keeps only that one exists
        self._keys.add(provider)
        self._providers[provider] = replace(self._providers[provider], key_stored=True, state=ConnState.UNCHECKED)
        self._log("", "settings", "event", f"key stored for {provider}")

    def delete_key(self, provider: str) -> None:
        self._provider(provider)
        self._keys.discard(provider)
        self._providers[provider] = replace(self._providers[provider], key_stored=False, state=ConnState.UNCHECKED)
        self._log("", "settings", "event", f"key deleted for {provider}")

    def test_provider(self, name: str) -> ProviderView:
        preset = next((p for p in _DEMO_PRESETS if p.name == name), None)
        if preset is not None and name not in self._providers:
            if self._offline:
                raise GatewayError("working offline: only a provider on this computer is reached")
            kind = ProviderKind.ANTHROPIC_COMPATIBLE if preset.style == "anthropic" else ProviderKind.OPENAI_COMPATIBLE
            stored = name in self._keys
            return ProviderView(
                name,
                preset.base_url,
                "",
                key_stored=stored,
                kind=kind,
                request_timeout_ms=preset.request_timeout_ms,
                state=ConnState.CONNECTED if stored else ConnState.ERROR,
                error="" if stored else "no_key",
                checked_at=self._now,
            )
        provider = self._provider(name)
        if self._offline and not provider.local:
            raise GatewayError("working offline: only a provider on this computer is reached")
        if not provider.local and not provider.key_stored:
            updated = replace(provider, state=ConnState.ERROR, error="no_key", latency_ms=None, checked_at=self._now)
        else:  # demo: the synthetic request of spec 0009 AC47 is not sent
            updated = replace(provider, state=ConnState.CONNECTED, error="", latency_ms=None, checked_at=self._now)
        self._providers[name] = updated
        style = TEST_REQUESTS[provider.kind]
        self._log("", "doctor", "event", f"provider tested: {name} ({style}): {updated.error or 'ok'}")
        return updated

    # ---- decision models --------------------------------------------------------------------------------------------
    def decisions(self) -> DecisionsView:
        return DecisionsView(
            self._roles[ProviderRole.DECISION],
            self._roles[ProviderRole.LLM],
            self._local_only,
            1,
            tuple(self._points.values()),
        )

    def assign_role(self, role: ProviderRole, provider: str) -> None:
        if provider:
            view = self._provider(provider)
            if view.kind not in ROLE_KINDS[role]:
                raise GatewayError(f"a {view.kind.value} provider cannot serve the {role.value} role")
            if role is ProviderRole.LLM and view.max_output_tokens is None:
                raise GatewayError("a language model needs an output limit: set it on the provider first")
            if self._local_only and not view.local:
                raise GatewayError(f"local models only is on, and {provider} is not on this computer")
        elif role is ProviderRole.LLM and self._team_preset is TeamPreset.LEADER_EXECUTOR:
            raise GatewayError("the agent team needs a leader: switch the team to one model first")
        self._roles[role] = provider
        self._log("", "settings", "event", f"{role.value} role: {provider or 'none'}")

    def set_local_only(self, local_only: bool) -> None:
        holders = [*self._roles.values(), *self._executors]
        remote = sorted({p for p in holders if p and not self._providers[p].local})
        if local_only and remote:
            raise GatewayError("not on this computer; assign local providers first: " + ", ".join(remote))
        self._local_only = local_only
        self._log("", "settings", "event", f"local only: {local_only}")

    def set_point_policy(self, policy: PointPolicy) -> None:
        old = self._points.get(policy.point)
        if old is None:
            raise GatewayError(f"no decision point {policy.point}")
        if not 0.85 <= policy.min_confidence <= 1.0:
            raise GatewayError("minimum confidence: from 0.85 to 1.0; it can be raised, never lowered (12 section 6)")
        if policy.timeout_ms_model < 1 or policy.timeout_ms_llm < 1:
            raise GatewayError("timeouts: 1 millisecond or more")
        # Stricter only (lane 18 D3), as the linked gateway refuses through the harness writer: a tier may be
        # turned off, never on; the engineer may be required, never un-required; confidence may only rise.
        if policy.model and not old.model:
            raise GatewayError("a policy override can only make the point stricter: the decision model tier is off")
        if policy.llm and not old.llm:
            raise GatewayError("a policy override can only make the point stricter: the LLM tier is off")
        if not policy.require_engineer and old.require_engineer:
            raise GatewayError("a policy override can only make the point stricter: the engineer always decides")
        if policy.min_confidence < old.min_confidence:
            raise GatewayError("minimum confidence: from 0.85 to 1.0; it can be raised, never lowered (12 section 6)")
        self._points[policy.point] = replace(
            policy, title=old.title, workflow=old.workflow, released=old.released, evaluation=old.evaluation
        )
        self._log("", "settings", "event", f"decision policy changed: {policy.point}")

    def release_point(self, point: str, record: str) -> None:
        old = self._points.get(point)
        if old is None:
            raise GatewayError(f"no decision point {point}")
        if not record.strip():
            raise GatewayError("write why this point may leave shadow mode: the record is kept with the release")
        self._points[point] = replace(old, released=record.strip())
        self._log("", "settings", "event", f"decision point released by the owner: {point}")

    def return_to_shadow(self, point: str) -> None:
        old = self._points.get(point)
        if old is None:
            raise GatewayError(f"no decision point {point}")
        self._points[point] = replace(old, released="")
        self._log("", "settings", "event", f"decision point back in shadow mode: {point}")

    # ---- usage, prices and budget ------------------------------------------------------------------------------------
    def usage(self, since: datetime | None = None, run_id: str | None = None) -> Sequence[UsageRecord]:
        found = [r for r in self._usage if (since is None or r.at >= since) and (run_id is None or r.run_id == run_id)]
        return tuple(sorted(found, key=lambda r: r.at))

    def period_start(self, period: BudgetPeriod) -> datetime:
        return self._now - timedelta(days=PERIOD_DAYS[period])

    def spent(self) -> float:
        """Priced spend in the budget period, ending now."""
        since = self.period_start(self._budget.period)
        return grand_total(list(self.usage(since)), self._prices).cost

    def prices(self) -> Sequence[Price]:
        return tuple(sorted(self._prices.values(), key=lambda p: p.provider))

    def set_price(self, price: Price) -> None:
        provider = self._provider(price.provider)
        if price.input_per_mtok < 0 or price.output_per_mtok < 0:
            raise GatewayError("prices: 0 or more per million tokens")
        currency = price.currency.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise GatewayError("currency: a three-letter code such as USD or SAR")
        if self._budget.limit is not None and currency != self._budget.currency:
            raise GatewayError(f"the budget is in {self._budget.currency}: price in the same currency")
        others = {p.currency for p in self._prices.values() if p.provider != price.provider}
        if others and currency not in others:
            raise GatewayError(f"the other prices are in {', '.join(sorted(others))}: use one currency")
        self._prices[price.provider] = replace(price, model=provider.model, currency=currency)
        self._log(
            "",
            "settings",
            "event",
            f"price for {price.provider}: {price.input_per_mtok:g} in, {price.output_per_mtok:g} out per million "
            f"tokens ({currency})",
        )

    def clear_price(self, provider: str) -> None:
        self._provider(provider)
        self._prices.pop(provider, None)
        self._log("", "settings", "event", f"price cleared for {provider}: its usage shows as not priced")

    def budget(self) -> Budget:
        return self._budget

    def set_budget(self, budget: Budget) -> None:
        if budget.limit is not None and budget.limit <= 0:
            raise GatewayError("spend limit: more than 0, or none")
        if not 0 < budget.warn_ratio <= 1:
            raise GatewayError("warn at: a share above 0 and up to 1 (100 %)")
        currencies = {p.currency for p in self._prices.values()}
        if budget.limit is not None and currencies and budget.currency not in currencies:
            raise GatewayError(f"the prices are in {', '.join(sorted(currencies))}: set the limit in the same currency")
        self._budget = budget
        shown = "none" if budget.limit is None else f"{budget.limit:g} {budget.currency} per {budget.period.value}"
        self._log("", "settings", "event", f"spend limit: {shown}")

    # ---- agent team -------------------------------------------------------------------------------------------------
    def team(self) -> TeamView:
        return TeamView(self._team_preset, self._roles[ProviderRole.LLM], self._executors, self._review)

    def set_team(self, preset: TeamPreset, executors: Sequence[str], *, review: bool) -> None:
        chosen = tuple(dict.fromkeys(e for e in executors if e))
        if preset is TeamPreset.SINGLE:
            chosen = ()
        else:
            if not self._roles[ProviderRole.LLM]:
                raise GatewayError("assign the language model role first: its provider leads the team")
            if not chosen:
                raise GatewayError("choose at least one executor")
            for name in chosen:
                view = self._provider(name)
                if view.kind not in ROLE_KINDS[ProviderRole.LLM]:
                    raise GatewayError(f"{name} is a {view.kind.value} provider: an executor must be a language model")
                if view.max_output_tokens is None:
                    raise GatewayError(f"{name} has no output limit: set it on the provider first")
                if self._local_only and not view.local:
                    raise GatewayError(f"local models only is on, and {name} is not on this computer")
        self._team_preset, self._executors, self._review = preset, chosen, review
        shown = ", ".join(chosen) or "none"
        self._log("", "settings", "event", f"agent team: {preset.value}; executors {shown}; review {review}")

    # ---- system check -----------------------------------------------------------------------------------------------
    def doctor(self) -> Sequence[DoctorRow]:
        rows = [DoctorRow("workspace", self._workspace, "ok", "demo")]
        for status in self.check_servers():
            entry = self._servers[status.name]
            state = {ConnState.CONNECTED: "ok", ConnState.ERROR: "error"}.get(entry.state, "idle")
            if entry.drifted:
                state = "error"
            rows.append(DoctorRow("server", entry.name, state, entry.error or entry.state.value))
        for name in list(self._providers):
            p = self.test_provider(name)
            rows.append(DoctorRow("provider", name, "ok" if p.state is ConnState.CONNECTED else "error", p.error))
        programs = self.scan_programs()
        rows.append(
            DoctorRow(
                "program", str(len(programs)), "ok" if programs else "warn", programs[0].source if programs else ""
            )
        )
        roles = self.decisions()
        assigned = sum(1 for p in (roles.decision_provider, roles.llm_provider) if p)
        rows.append(DoctorRow("decisions", f"phase {roles.phase}", "idle", f"{assigned} of 2 roles assigned"))
        return tuple(rows)
