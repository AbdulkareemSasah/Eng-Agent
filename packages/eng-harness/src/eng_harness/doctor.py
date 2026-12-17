"""`eng-harness doctor` (plan 0002 T18; plan 0011 T14; spec 0002 section 4.9, AC37, AC39; spec 0011 AC32)."""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol, TextIO

import anyio
from eng_contract.errors import ContractError
from eng_contract.store import LocationProbe, default_location_probe, resolve_workspace
from mcp import types
from pydantic import BaseModel, ConfigDict

from eng_harness.adapters import Allowlist
from eng_harness.adapters._allowlist import load_allowlist
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.generic_mcp._profile import GenericProfile, load_profile, merge_declared_tools
from eng_harness.adapters.idea import idea_allowlist
from eng_harness.adapters.idea._replies import parse_status as parse_idea_status
from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._server_info import ServerInfo, parse_server_info_reply
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.decisions.interfaces import ProviderError
from eng_harness.errors import ToolFailed
from eng_harness.providers._credentials import CredentialStore, KeyringCredentialStore, server_secret_key_ref
from eng_harness.servers import CallEffect, ServerManager, ServersConfig, load_servers_config
from eng_harness.servers._buildcheck import (
    CHECKOUT_NOT_FOUND_REASON,
    INTERPRETER_CHECKOUT_DETAIL,
    CheckoutObserved,
    checkout_pin_reason,
    is_interpreter_command,
    observe_checkout,
    requires_standalone_checkout,
    safe_checkout_path,
    sap2000_checkout_path,
    standalone_checkout,
    tool_list_fingerprint,
)
from eng_harness.servers._config import ServerConfig, _flag_value
from eng_harness.servers._hostlock import default_lock_dir
from eng_harness.servers._launcher import ProcessLauncher
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector

# ADR-0028 §5; spec 0002 §4.2 (CsiServerConfig.cs:18); uv bound of cli/_opener.py; medium RID (winnt.h).
_PY, _SASAAH_S, _UV_S, _MEDIUM = (3, 14), 120, 30, 0x2000
# Spec 0011 §4.2 rule 1: add-in queue deadline (E/Runtime/MainThreadRequestQueue.cs:25).
_ADDIN_QUEUE_DEADLINE_S = 60
_REVIT_ADAPTER = "sasaah-revit-mcp"  # spec 0011 section 4.2
_REVIT_STATUS_TOOL = "revit_connection_status"  # S-12 inventory; build check (plan 0011 T4)
_IDEA_ADAPTER = "sasaah-idea-mcp"  # spec 0014 §4.2
_IDEA_STATUS_TOOL = "idea_status"
_IDEA_STATICA_ADAPTER = "idea-statica-mcp"  # spec 0020 section 4.2
_IDEA_STATICA_STATUS_TOOL = "idea_get_server_info"  # spec 0020 section 4.3: the build-check status tool
_ETABS_ADAPTER = "etabs-mcp"  # spec 0016 section 4.2
_ETABS_STATUS_TOOL = "etabs_get_server_info"  # the build check status tool (plan 0016 T3)
_SAFE_ADAPTER = "safe-mcp"  # spec 0017 section 4.1
_SAFE_STATUS_TOOL = "safe_get_server_info"  # the session-start status tool (spec 0017 section 4.3)
_SAP2000_ADAPTER = "sap2000-mcp"  # spec 0018 section 4.1
_SAP2000_STATUS_TOOL = "sap_get_server_info"  # the session-start status tool (spec 0018 section 4.3)
_REVIT_MCP_ADAPTER = "revit-mcp"  # spec 0019 section 4.2
_REVIT_MCP_STATUS_TOOL = "revit_get_server_info"  # the session-start status tool (spec 0019 section 4.3)
_REVIT_MCP_MODEL_STATUS_TOOL = "revit_get_model_status"  # the open-document read (spec 0019 section 4.4)
_GENERIC_ADAPTER = "generic-mcp"  # spec 0022 section 4.1: one adapter for every non-CSI server
# Spec 0011 section 4.4: bridge-destructive MCP names (kind destructive).
_REVIT_DESTRUCTIVE = frozenset(
    {
        "revit_set_type_parameter_values",
        "revit_set_element_parameter_values",
        "revit_set_parameter_value_by_guid",
        "revit_change_element_type",
    }
)
# Spec 0011 section 4.3 item 4 / build check reason when those tools are missing.
_DESTRUCTIVE_REASON = "destructive toolset disabled in Revit (`bridgeToolsets`)"
_LEVELS = {  # winnt.h SECURITY_MANDATORY_*_RID
    0x0000: "untrusted", 0x1000: "low", 0x2000: "medium", 0x2100: "medium plus",
    0x3000: "high", 0x4000: "system", 0x5000: "protected",
}  # fmt: skip
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")  # file-name rule of servers/_hostlock.py (spec 0002 §4.4.1)
_FLAGS = ("read_only", "script_enabled")
_IDEA_STATUS_FIELDS = ("installed", "service", *_FLAGS)
_STATUS = frozenset({*_FLAGS, "instances", "current_target"})
_CSI_STATUS_TOOL = "csi_status"
_NO_SERVERS_DETAIL = "not started (--no-servers)"  # lane 8 concern 3: live rows under `doctor --no-servers`


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    status: str
    detail: str


class DoctorReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    checks: tuple[Check, ...]


class CheckProvider(Protocol):
    name: str

    def checks(self) -> Sequence[Check]: ...


class RevitChecks:
    """Revit doctor rows (plan 0011 T14; spec 0011 AC32): pipe/bridge, hashes, toolset, version, document, timeout."""

    name: str

    def __init__(
        self,
        name: str,
        server: ServerConfig,
        facts: Mapping[tuple[str, str], RoleFacts],
        show_paths: bool,
        no_servers: bool = False,
    ) -> None:
        self.name = name
        self._server = server
        self._facts = facts
        self._show_paths = show_paths
        self._no_servers = no_servers

    def checks(self) -> Sequence[Check]:
        write = self._facts.get((self.name, "write")) or RoleFacts({}, None, "the role was not inspected")
        status = write.status if write.error is None else None
        if status is None and write.error is None:
            read = self._facts.get((self.name, "read"))
            if read is not None and read.error is None:
                status = read.status
        return [
            self._pipe_and_bridge(status, write.error),
            self._addin_hashes(),
            self._destructive_toolset(write),
            self._revit_version(status, write.error),
            self._open_document(status, write.error),
            self._write_timeout(),
        ]

    def _pipe_and_bridge(self, status: Mapping[str, Any] | None, error: str | None) -> Check:
        title = f"pipe and bridge {self.name}"
        if self._no_servers:
            return _row(title, "skip", _NO_SERVERS_DETAIL)
        pipe = self._server.pipe_name or ""
        if error:
            return _row(title, "fail", error)
        if status is None:
            return _row(title, "fail", f"{_REVIT_STATUS_TOOL} gave no JSON object")
        ping = status.get("ping_status")
        detail = f"pipe_name={pipe}; ping_status={ping}"
        return _row(title, "ok" if ping == "ok" else "fail", detail)

    def _addin_hashes(self) -> Check:
        title = f"add-in hashes {self.name}"
        pin = self._server.build
        try:
            digests = tuple(hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in pin.addin_paths)
        except OSError:
            digests = ()
        if digests == pin.addin_sha256 and digests:
            listed = "; ".join(
                f"{_shown(path, self._show_paths)} SHA-256 {digest} matches {expected}"
                for path, digest, expected in zip(pin.addin_paths, digests, pin.addin_sha256, strict=True)
            )
            return _row(title, "ok", listed)
        return _row(title, "fail", "add-in SHA-256 differs from the pinned build or cannot be read")

    def _destructive_toolset(self, write: RoleFacts) -> Check:
        title = f"destructive toolset {self.name}"
        if self._no_servers:
            return _row(title, "skip", _NO_SERVERS_DETAIL)
        if write.error:
            return _row(title, "fail", write.error)
        missing = sorted(_REVIT_DESTRUCTIVE - write.tools.keys())
        if not missing:
            return _row(title, "ok", "on; " + ", ".join(sorted(_REVIT_DESTRUCTIVE)))
        if frozenset(missing) == _REVIT_DESTRUCTIVE:
            return _row(title, "fail", _DESTRUCTIVE_REASON)
        return _row(title, "fail", f"allowlisted tool {', '.join(missing)} is not listed")

    def _revit_version(self, status: Mapping[str, Any] | None, error: str | None) -> Check:
        title = f"Revit version {self.name}"
        if self._no_servers:
            return _row(title, "skip", _NO_SERVERS_DETAIL)
        if error:
            return _row(title, "fail", error)
        if status is None:
            return _row(title, "fail", f"{_REVIT_STATUS_TOOL} gave no JSON object")
        version = status.get("revit_version")
        if isinstance(version, str) and version:
            return _row(title, "ok", f"revit_version={version}")
        return _row(title, "fail", "revit_version is missing")

    def _open_document(self, status: Mapping[str, Any] | None, error: str | None) -> Check:
        title = f"open document {self.name}"
        if self._no_servers:
            return _row(title, "skip", _NO_SERVERS_DETAIL)
        if error:
            return _row(title, "fail", error)
        if status is None:
            return _row(title, "fail", f"{_REVIT_STATUS_TOOL} gave no JSON object")
        path = status.get("path")
        if isinstance(path, str) and path:
            base = PureWindowsPath(path).name if "\\" in path else Path(path).name
            return _row(title, "ok", f"base name {base}")
        title_text = status.get("title")
        if isinstance(title_text, str) and title_text:
            return _row(title, "ok", f"base name {title_text}")
        return _row(title, "ok", "no open document")

    def _write_timeout(self) -> Check:
        title = f"write call_timeout_s {self.name}"
        role = self._server.roles.get("write")
        if role is None:
            return _row(title, "fail", "write role is missing")
        value = role.call_timeout_s
        detail = f"write call_timeout_s={value}; add-in queue deadline {_ADDIN_QUEUE_DEADLINE_S} s"
        # Spec 0011 §4.2 rule 1 / AC32: warn when not greater than the deadline.
        return _row(title, "ok" if value > _ADDIN_QUEUE_DEADLINE_S else "warn", detail)


@dataclass(frozen=True)
class RoleFacts:
    tools: Mapping[str, Any]
    status: Mapping[str, Any] | None
    error: str | None
    # The second status reply of a revit-mcp role (`revit_get_model_status`); None for every other adapter.
    model_status: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class DoctorDeps:
    env: Mapping[str, str]
    which: Callable[[str], str | None]
    uv_version: Callable[[], str | None]
    implementation: str
    version: tuple[int, int]
    location: LocationProbe
    programs: Any
    roles: Any
    allowlist_for: Callable[[str], Allowlist | GenericProfile | None]
    inspector: ProcessInspector
    tokens: Any | None
    home: Path
    windows: bool
    credentials: CredentialStore | None = None


class LiveRoles:
    def __init__(self, inspector: ProcessInspector | None = None) -> None:
        self._inspector = inspector or platform_inspector()

    def inspect(self, config: ServersConfig, run_dir: Path) -> Mapping[tuple[str, str], RoleFacts]:
        return anyio.run(_gather, config, run_dir, platform_launcher(self._inspector))


def _uv() -> str | None:
    uv = shutil.which("uv")
    if uv is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603  # B-137: absolute path from shutil.which, fixed arguments
            [uv, "--version"], check=False, capture_output=True, text=True, timeout=_UV_S
        )
    except OSError, subprocess.SubprocessError:
        return None
    line = done.stdout.strip().splitlines()
    return line[0] if done.returncode == 0 and line else None


def default_deps() -> DoctorDeps:
    inspector = platform_inspector()
    return DoctorDeps(
        env=os.environ, which=shutil.which, uv_version=_uv, implementation=platform.python_implementation(),
        version=(sys.version_info[0], sys.version_info[1]), location=default_location_probe(),
        programs=type("_Dir", (), {"exists": staticmethod(lambda d: Path(d).is_dir())})(),
        roles=LiveRoles(inspector),
        allowlist_for=_doctor_allowlist,
        inspector=inspector, tokens=WindowsTokens() if os.name == "nt" else None,
        home=Path.home(), windows=os.name == "nt", credentials=KeyringCredentialStore(),
    )  # fmt: skip


def _doctor_allowlist(adapter: str) -> Allowlist | None:
    load = {
        "sasaah-csi-mcp": csi_allowlist,
        _IDEA_ADAPTER: idea_allowlist,
        _IDEA_STATICA_ADAPTER: idea_statica_mcp_allowlist,
        _ETABS_ADAPTER: etabs_mcp_allowlist,
        _SAFE_ADAPTER: safe_mcp_allowlist,
        _SAP2000_ADAPTER: sap2000_mcp_allowlist,
        _REVIT_MCP_ADAPTER: _revit_mcp_allowlist,
    }.get(adapter)
    return load() if load is not None else None


def _revit_mcp_allowlist() -> Allowlist:
    """Load the packaged revit-mcp allowlist (spec 0019 section 4.4); no loader ships in the adapter yet."""
    text = resources.files("eng_harness.adapters.revit").joinpath("_allowlist_mcp.toml").read_text(encoding="utf-8")
    return load_allowlist(text, "revit/_allowlist_mcp.toml")


def _shown(path: str, show: bool) -> str:
    return path if show else PureWindowsPath(path).name if "\\" in path else Path(path).name


def _prod(status: Mapping[str, Any]) -> str:
    rest = {k: status[k] for k in sorted(status) if k not in _STATUS}
    return "installed products " + json.dumps(rest, sort_keys=True, default=str)


def _row(name: str, status: str, detail: str) -> Check:
    return Check(name=name, status=status, detail=detail)


def _pinned_checkout(
    owner_pinned: bool, commit: str | None, lock: str | None, server: ServerConfig
) -> tuple[tuple[str, ...], bool]:
    """The checkout-versus-pin problems of an owner-pinned section, and whether it runs an interpreter.

    Lane 20: a section launching through `--project` or naming a server entry point in a `.venv`
    folder must name a checkout whose HEAD and `uv.lock` match the pin (fail closed when none is
    found); an interpreter section (`python*`/`uv` without `--project`) is only warned about, and
    a plain installed-package command keeps today's row.
    """
    if not owner_pinned:
        return (), False
    if is_interpreter_command(server.command, server.args):
        return (), True
    if not requires_standalone_checkout(server.command, server.args):
        return (), False
    path = standalone_checkout(server.command, server.args)
    if path is None:
        return (CHECKOUT_NOT_FOUND_REASON,), False
    reason = checkout_pin_reason(commit, lock, observe_checkout(path))
    return ((reason,) if reason is not None else ()), False


def _standalone_command(title: str, shown: str, path: Path, which: Callable[[str], str | None]) -> Check:
    """The command row of a standalone server: an existing file or a name on `PATH` is `ok`."""
    if path.is_file():
        return _row(title, "ok", f"{shown} exists")
    if which(str(path)) is not None:
        return _row(title, "ok", f"{shown} is on PATH")
    return _row(title, "fail", f"{shown} is missing")


def _collect(
    config: ServersConfig, deps: DoctorDeps, show: bool, extra: Sequence[CheckProvider], no_servers: bool = False
) -> DoctorReport:
    # A switched-off section is left out as if absent: it is not inspected (nothing starts) and gets one skip row.
    active = (
        config
        if all(server.enabled for server in config.servers.values())
        else config.model_copy(update={"servers": {n: s for n, s in config.servers.items() if s.enabled}})
    )
    with tempfile.TemporaryDirectory(prefix="eng-doctor-") as folder:
        facts = deps.roles.inspect(active, Path(folder)) if active.servers and not no_servers else {}
    version = deps.uv_version() if deps.which("uv") else None
    right = deps.implementation == "CPython" and deps.version == _PY
    base = f"{version or 'uv is not on PATH'}; {deps.implementation} {deps.version[0]}.{deps.version[1]}"
    rows: list[Check] = [
        _row("uv and Python", "ok" if version and right else "fail", base if right else base + "; need CPython 3.14")
    ]
    missed, statuses = RoleFacts({}, None, "the role was not inspected"), []
    revit_providers: list[CheckProvider] = []
    for name, server in config.servers.items():
        if not server.enabled:
            rows.append(
                _row(f"server {name}", "skip", "switched off (enabled = false): not started, routed or checked")
            )
            continue
        looked_up = deps.allowlist_for(server.adapter)
        # A profile is only meaningful on its own adapter; anywhere else the section has no allowlist.
        allow = None if isinstance(looked_up, GenericProfile) else looked_up
        shown, path, title = _shown(server.command, show), Path(server.command), f"server executable {name}"
        if server.adapter in (_SAP2000_ADAPTER, _SAFE_ADAPTER, _REVIT_MCP_ADAPTER, _IDEA_STATICA_ADAPTER):
            # Spec 0018 section 4.10 / spec 0017 section 4.1: the command exists (a file or a name
            # on PATH, such as `uv`); there is no exe hash, so no digest is compared (the build row
            # pins the commit instead).
            rows.append(_standalone_command(title, shown, path, deps.which))
        elif not path.is_file():
            rows.append(_row(title, "fail", f"{shown} is missing"))
        elif server.build.exe_sha256 is None:
            # A standalone server pins no executable hash (ADR-0037): the entry point only has
            # to exist; the adapter's own rows check the pinned version instead (spec 0016 AC19).
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            rows.append(_row(title, "ok", f"{shown} SHA-256 {digest}; no executable hash pinned"))
        else:
            digest, pin = hashlib.sha256(path.read_bytes()).hexdigest(), server.build.exe_sha256
            state = "matches" if digest == pin else "differs from"
            rows.append(_row(title, "ok" if digest == pin else "fail", f"{shown} SHA-256 {digest} {state} {pin}"))
        if server.secret_env:
            rows.append(_secret_row(name, server, deps.credentials))
        if server.adapter == _REVIT_ADAPTER:
            # AC32: Revit checks are a CheckProvider; CSI fingerprint/flags do not apply.
            revit_providers.append(RevitChecks(name, server, facts, show, no_servers))
            continue
        if server.adapter == _IDEA_ADAPTER:
            rows.extend(_idea_checks(name, server, facts.get((name, "main")) or missed, allow, no_servers))
            continue
        if server.adapter == _ETABS_ADAPTER:
            # AC19: the etabs-mcp rows replace the CSI fingerprint and flags (the single topology
            # serves every class on its one role).
            role = next(iter(server.roles))
            rows.extend(_etabs_checks(name, role, server, facts.get((name, role)) or missed, allow, no_servers))
            continue
        if server.adapter == _SAP2000_ADAPTER:
            # AC20: the standalone pin, server-info and fingerprint rows on the single role.
            role_name = next(iter(server.roles))
            rows.extend(
                _sap2000_checks(name, role_name, server, facts.get((name, role_name)) or missed, allow, no_servers)
            )
            continue
        if server.adapter == _SAFE_ADAPTER:
            # Spec 0017 section 4.9: the standalone pin, server-info and fingerprint rows on the single role.
            role_name = next(iter(server.roles))
            rows.extend(
                _safe_checks(name, role_name, server, facts.get((name, role_name)) or missed, allow, no_servers)
            )
            continue
        if server.adapter == _IDEA_STATICA_ADAPTER:
            # AC19: the idea-statica-mcp rows replace the CSI fingerprint and flags (the single topology
            # serves every class on its one role); the fingerprint covers the connected route's served set.
            if isinstance(allow, Allowlist) and server.route is not None and allow.route != server.route:
                allow = idea_statica_mcp_allowlist(server.route)
            role_name = next(iter(server.roles))
            rows.extend(
                _idea_statica_checks(name, role_name, server, facts.get((name, role_name)) or missed, allow, no_servers)
            )
            continue
        if server.adapter == _REVIT_MCP_ADAPTER:
            # AC27: the checkout, pin, server-info, fingerprint, bound-instance, approval-mode,
            # allowed-dirs, open-document and backstop rows on the single main role.
            role_name = next(iter(server.roles))
            rows.extend(
                _revit_mcp_checks(
                    name, role_name, server, facts.get((name, role_name)) or missed, allow, show, no_servers
                )
            )
            continue
        if server.adapter == _GENERIC_ADAPTER:
            # AC11: the profiled-server rows replace the CSI fingerprint and flags (the single topology
            # serves every class on its one role); the profile comes from the injected lookup in tests
            # and from the packaged profiles in production.
            role_name = next(iter(server.roles))
            profile = looked_up if isinstance(looked_up, GenericProfile) else _doctor_profile(server.profile)
            if profile is not None:
                # Lane 18 D5: the section's declared tools join the fingerprint check's tool set.
                profile = merge_declared_tools(profile, server.declared_tools)
            rows.extend(
                _generic_checks(name, role_name, server, facts.get((name, role_name)) or missed, profile, no_servers)
            )
            continue
        for role in server.roles:
            hit = facts.get((name, role)) or missed
            rows.append(_fingerprint(name, role, hit, allow, no_servers, pin=server.tool_fingerprint_pin))
            if hit.status is not None:
                statuses.append(hit.status)
    if len(active.servers) > 1:
        sections = "; ".join(
            f"{name} (adapter {server.adapter}, host_key {server.host_key})" for name, server in active.servers.items()
        )
        routing = (
            "models routed by [model_servers] override, else by the one section claiming the model file "
            "extension; unrouted or ambiguous models are refused"
        )
        if config.model_servers:
            overrides = ", ".join(f"{key} -> {section}" for key, section in sorted(config.model_servers.items()))
            routing += f"; [model_servers] {overrides}"
        by_adapter: dict[str, list[str]] = {}
        for name, server in active.servers.items():
            by_adapter.setdefault(server.adapter, []).append(name)
        dupes = [adapter for adapter, names in by_adapter.items() if len(names) > 1]
        if dupes:
            detail = "; ".join(
                f"adapter {adapter} is used by sections {', '.join(by_adapter[adapter])}" for adapter in dupes
            )
            rows.append(
                _row(
                    "multi-section run",
                    "fail",
                    f"{len(active.servers)} server sections: {sections}; duplicate adapter: {detail}; "
                    "sections sharing an adapter have overlapping tool names, so the run is refused at "
                    "start by build_ports (RoutedToolPort); use distinct adapters such as etabs-mcp and safe-mcp",
                )
            )
        else:
            rows.append(
                _row("multi-section run", "ok", f"{len(active.servers)} server sections: {sections}; {routing}")
            )
    parts, failed = [], False
    for name, program in config.host_programs.items():
        parts += [f"{name} no install_dirs"] if not program.install_dirs else []
        for directory in program.install_dirs:
            present = deps.programs.exists(directory)
            failed = failed or not present
            parts.append(f"{name} {_shown(directory, show)} {'present' if present else 'missing'}")
    parts += ["none declared"] if not config.host_programs else []
    parts += [_prod(s) for s in statuses]
    rows.append(_row("installed host programs", "fail" if failed else "ok", "; ".join(parts)))
    if not deps.windows or deps.tokens is None:
        rows.append(_row("integrity level", "skip", "Windows only (architecture 16 section 6)"))
    else:
        names = [exe for program in config.host_programs.values() for exe in program.executables]
        rows.append(_level("integrity level", deps.tokens.current(), host=False))
        for item in deps.inspector.snapshot(names):
            rows.append(_level(f"integrity level {item.exe_name}", deps.tokens.of_pid(item.pid), host=True))
    try:
        rows.append(_row("workspace", "ok", resolve_workspace(deps.env, deps.location).classification.value))
    except ContractError as error:
        rows.append(_row("workspace", "fail", str(error)))
    single_names = [n for n, s in config.servers.items() if len(s.roles) == 1]
    single = bool(single_names)
    bits = [f"{n}/{k} call_timeout_s={v.call_timeout_s}" for n, s in config.servers.items() for k, v in s.roles.items()]
    bits += [f"{n} client_grace_s={s.client_grace_s}" for n, s in config.servers.items()]
    bits += [f"{n} timeout_s={t.timeout_s}" for n, t in config.cli_tools.items()]
    listed = "; ".join(bits)
    if single and len(config.servers) == 1:
        listed = "single topology: a hung read waits as long as an analysis; " + listed
    elif single:
        others = "" if len(single_names) == len(config.servers) else "other sections keep their own timeouts; "
        listed = (
            f"single-role topology on {', '.join(single_names)}: "
            f"on each of these servers a hung read waits as long as an analysis; {others}"
        ) + listed
    suffix = f"Sasaah default {_SASAAH_S} s"
    rows.append(_row("timeouts", "warn" if single else "ok", f"{listed}; {suffix}" if listed else suffix))
    rows.append(_locks(config, deps))
    found: dict[str, str] = {}
    for server in config.servers.values():
        # A reviewed profile serves every tool it declares, so only an allowlist names unreleased tools.
        if isinstance(packaged := deps.allowlist_for(server.adapter), Allowlist):
            found.update(packaged.unreleased_tools())
    found.update(config.unreleased_tools())
    released = ", ".join(f"{name} ({record})" for name, record in sorted(found.items()))
    rows.append(_row("unreleased tools", "warn" if found else "ok", released or "none"))
    for index, provider in enumerate([*revit_providers, *extra]):
        label = f"extra[{index}]"
        try:
            label = provider.name
            rows.extend(provider.checks())
        except Exception as error:  # AC39: one fail naming the provider and the exception type
            rows.append(_row(label, "fail", type(error).__name__))
    return DoctorReport(checks=tuple(rows))


def _secret_row(name: str, server: ServerConfig, credentials: CredentialStore | None) -> Check:
    """One row per section with `secret_env`: each name present or missing in the credential store, never a value."""
    store = credentials or KeyringCredentialStore()
    parts: list[str] = []
    complete = True
    for variable in server.secret_env:
        try:
            secret = store.get(server_secret_key_ref(name, variable))
        except ProviderError, ValueError:
            parts.append(f"{variable} cannot be read from the credential store")
            complete = False
            continue
        present = secret is not None and bool(secret.get_secret_value())
        complete = complete and present
        parts.append(f"{variable} {'present' if present else 'missing'} in the credential store")
    return _row(f"server secrets {name}", "ok" if complete else "fail", "; ".join(parts))


def _fingerprint(
    server: str,
    role: str,
    facts: RoleFacts,
    allowlist: Allowlist | None,
    no_servers: bool = False,
    pin: str | None = None,
) -> Check:
    name, status = f"tool-list fingerprint {server}/{role}", facts.status
    if no_servers:
        return _row(name, "skip", _NO_SERVERS_DETAIL)
    if facts.error:
        return _row(name, "fail", facts.error)
    if status is None:
        return _row(name, "fail", "csi_status gave no JSON object")
    if allowlist is None:
        return _row(name, "fail", "no allowlist is packaged for this adapter")
    body = f"read_only={status.get('read_only')} script_enabled={status.get('script_enabled')}; {_prod(status)}"
    missing = sorted(allowlist.tool_names - facts.tools.keys())
    seen = {tool: schema for tool, schema in facts.tools.items() if tool in allowlist.tool_names}
    bad = [flag for flag in _FLAGS if status.get(flag) is not False]
    if missing:
        return _row(name, "fail", f"allowlisted tool {', '.join(missing)} is not listed; {body}")
    expected = pin or allowlist.tool_fingerprint
    if tool_list_fingerprint(seen) != expected:
        what = (
            "differs from the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "differs from the allowlist"
        )
        return _row(name, "fail", f"{what}; {body}")
    if bad:
        return _row(name, "fail", f"{' and '.join(bad)} is not false; {body}")
    what = "matches the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "matches the allowlist"
    return _row(name, "ok", f"{what}; {body}")


def _idea_checks(
    name: str, server: ServerConfig, facts: RoleFacts, allowlist: Allowlist | None, no_servers: bool = False
) -> list[Check]:
    """IDEA build, status, route and timeout diagnostics (spec 0014 AC22, §4.2 and §4.3)."""
    commit = server.build.sasaah_commit
    expected = allowlist.sasaah_commit if allowlist is not None else None
    build = f"Sasaah commit {commit}"
    if commit != expected:
        build += f", expected {expected}" if expected else ", no allowlist is packaged for this adapter"
    timeout = server.roles["main"].call_timeout_s
    rows = [
        _row(f"IDEA pinned build {name}", "ok" if commit == expected else "fail", build),
        _row(
            f"IDEA read timeout {name}",
            "warn",
            f"the single role's call_timeout_s={timeout} bounds every read, Sasaah default {_SASAAH_S} s",
        ),
    ]
    status_name = f"{_IDEA_STATUS_TOOL} {name}"
    if no_servers:
        return [
            *rows,
            _row(status_name, "skip", _NO_SERVERS_DETAIL),
            _row(f"tool-list fingerprint {name}/main", "skip", _NO_SERVERS_DETAIL),
            _row(f"IDEA route {name}", "skip", _NO_SERVERS_DETAIL),
        ]
    if facts.error is not None or facts.status is None:
        return [*rows, _row(status_name, "fail", facts.error or f"{_IDEA_STATUS_TOOL} gave no JSON object")]
    try:
        status = parse_idea_status(
            {field: facts.status[field] for field in _IDEA_STATUS_FIELDS if field in facts.status}
        )
    except ContractError:
        return [*rows, _row(status_name, "fail", f"{_IDEA_STATUS_TOOL} gave invalid status fields")]
    flags_ok = not (status.read_only or status.script_enabled)
    rows.append(_row(status_name, "ok" if flags_ok else "fail", status.model_dump_json()))
    if "idea_run_script" in facts.tools:
        rows.append(
            _row(f"tool-list fingerprint {name}/main", "fail", "idea_run_script is listed, check --disable-script")
        )
    else:
        rows.append(
            _fingerprint(
                name,
                "main",
                replace(facts, status=status.model_dump(mode="json")),
                allowlist,
                pin=server.tool_fingerprint_pin,
            )
        )
    if server.route == "native":
        ready = any(version.hidden_calculator for version in status.installed)
        requirement = "an installed hidden calculator and a .ideaCon working copy"
    else:
        ready = status.service.reachable
        requirement = "a reachable IDEA Connection REST service started by the engineer"
    detail = f"{server.route} requires {requirement}"
    return [*rows, _row(f"IDEA route {name}", "ok" if ready else "fail", detail)]


def _idea_statica_checks(
    name: str, role: str, server: ServerConfig, facts: RoleFacts, allowlist: Allowlist | None, no_servers: bool = False
) -> list[Check]:
    """idea-statica-mcp doctor rows (plan 0020 T10b; spec 0020 AC19, section 4.3).

    The rows print the pinned commit and lock hash, the parsed `idea_get_server_info` facts (backend,
    selected version, verified flags, discovered versions), the route prerequisites and the single-role
    timeout bounds; any failure exits 1 through the report. The doctor never starts IDEA itself: the
    server process the configuration names is the one the live roles inspect.
    """
    commit = server.build.server_commit or server.build.sasaah_commit
    expected = allowlist.sasaah_commit if allowlist is not None else None
    lock = server.build.uv_lock_sha256
    version = server.build.version or server.build.server_info_version
    build = f"commit {commit}, version {version}, uv_lock_sha256 {lock}"
    problems: list[str] = []
    if commit != expected:
        problems.append(f"expected {expected}" if expected else "no allowlist is packaged for this adapter")
    if not lock:
        problems.append("uv_lock_sha256 is not recorded in the pin")
    # Lane 20: the pinned-build row also compares the `--project`/entry-point checkout with the pin.
    checkout_problems, interpreter = _pinned_checkout(commit is not None and lock is not None, commit, lock, server)
    problems.extend(checkout_problems)
    if problems:
        build = f"{build}; {'; '.join(problems)}"
        pinned_status = "fail"
    elif interpreter:
        build = f"{build}; {INTERPRETER_CHECKOUT_DETAIL}"
        pinned_status = "warn"
    else:
        pinned_status = "ok"
    rows = [_row(f"idea-statica-mcp pinned build {name}", pinned_status, build)]
    status_row, info = _idea_statica_status(name, server, facts, no_servers)
    rows.append(status_row)
    rows.append(_standalone_fingerprint(name, role, facts, allowlist, no_servers, pin=server.tool_fingerprint_pin))
    rows.append(_idea_statica_route(name, server, info))
    rows.append(_idea_statica_timeout(name, role, server))
    return rows


def _idea_statica_status(
    name: str, server: ServerConfig, facts: RoleFacts, no_servers: bool = False
) -> tuple[Check, ServerInfo | None]:
    """The `idea_get_server_info` row: parsed backend facts against the pin and the configured route."""
    title = f"{_IDEA_STATICA_STATUS_TOOL} {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL), None
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{_IDEA_STATICA_STATUS_TOOL} gave no JSON object"), None
    if isinstance(facts.status.get("data"), dict) and facts.status.get("ok") is not True:
        return _row(title, "fail", "the reply is not a success envelope"), None
    try:
        info = parse_server_info_reply(facts.status)
    except ContractError:
        return _row(title, "fail", f"{_IDEA_STATICA_STATUS_TOOL} gave an invalid server-info reply"), None
    want_version = server.build.version or server.build.server_info_version
    problems = [
        detail
        for seen, detail in (
            (info.server_name == _IDEA_STATICA_ADAPTER, f"server_name={info.server_name}"),
            (info.server_version == want_version, f"server_version={info.server_version}"),
            (server.route is None or info.backend == server.route, f"backend={info.backend}"),
        )
        if not seen
    ]
    discovered = (
        ", ".join(f"{item.version} ({item.backend}, verified={item.verified})" for item in info.discovered_versions)
        or "none"
    )
    facts_text = (
        f"server_version={info.server_version} backend={info.backend} host_mode={info.host_mode} "
        f"selected_version={info.selected_version} verified={info.verified} "
        f"discovered_versions: {discovered}; license={info.license}"
    )
    if problems:
        return _row(title, "fail", f"{facts_text}; {'; '.join(problems)}"), info
    return _row(title, "ok", facts_text), info


def _idea_statica_route(name: str, server: ServerConfig, info: ServerInfo | None) -> Check:
    """The route prerequisite row (spec 0020 section 4.2): `legacy21` host instance, `rest` service."""
    title = f"idea-statica-mcp route {name}"
    discovered = [item.version for item in info.discovered_versions] if info is not None else []
    if server.route == "legacy21":
        via_instance = server.host_instance is not None
        found = [version for version in discovered if version.startswith("21")]
        ready = via_instance or bool(found)
        detail = (
            "legacy21 requires an IDEA 21.x install directory or version via host_instance "
            f"(host_instance={'set' if via_instance else 'not set'}; discovered 21.x: {', '.join(found) or 'none'})"
        )
        return _row(title, "ok" if ready else "fail", detail)
    if server.route == "rest":
        via_url = server.service_url is not None
        found = [version for version in discovered if version.startswith(("24", "26"))]
        ready = via_url or bool(found)
        detail = (
            "rest requires a loopback service_url or an installed service (configured 24.x/26.x service) "
            f"(service_url={'set' if via_url else 'not set'}; discovered 24.x/26.x: {', '.join(found) or 'none'})"
        )
        return _row(title, "ok" if ready else "fail", detail)
    return _row(title, "fail", f"route {server.route} is not legacy21 or rest")


def _idea_statica_timeout(name: str, role: str, server: ServerConfig) -> Check:
    """The single-role timeout bounds: harness role and grace bounds beside the server `--timeout-*` values."""
    title = f"idea-statica-mcp timeout {name}"
    role_config = server.roles.get(role)
    if role_config is None:
        return _row(title, "fail", f"role {role} is missing")
    bounds = {flag: _flag_value(server.args, flag) for flag in ("--timeout-fast", "--timeout-normal", "--timeout-long")}
    listed = ", ".join(
        f"{flag}={value} s" if value is not None else f"{flag} missing" for flag, value in bounds.items()
    )
    detail = (
        f"single role call_timeout_s={role_config.call_timeout_s}; client_grace_s={server.client_grace_s}; "
        f"server timeouts {listed}; Sasaah default {_SASAAH_S} s"
    )
    return _row(title, "fail" if any(value is None for value in bounds.values()) else "warn", detail)


def _etabs_checks(
    name: str, role: str, server: ServerConfig, facts: RoleFacts, allowlist: Allowlist | None, no_servers: bool = False
) -> list[Check]:
    """ETABS doctor rows (plan 0016 T7; spec 0016 AC19): pin, live version, tool-list fingerprint.

    The CSI `read_only`/`script_enabled` flags have no twin on etabs-mcp, so the generic fingerprint
    row cannot apply: these rows check the pinned server commit, the live server version against the
    pin, and the live tool list against the allowlist instead.
    """
    commit, expected = server.build.sasaah_commit, allowlist.sasaah_commit if allowlist is not None else None
    lock = server.build.uv_lock_sha256
    build = f"server commit {commit}"
    problems: list[str] = []
    if commit != expected:
        problems.append(f"expected {expected}" if expected else "no allowlist is packaged for this adapter")
    # Lane 20: the pinned-build row also compares the `--project`/entry-point checkout with the pin.
    checkout_problems, interpreter = _pinned_checkout(commit is not None and lock is not None, commit, lock, server)
    problems.extend(checkout_problems)
    if problems:
        build = f"{build}, {'; '.join(problems)}"
        pinned_status = "fail"
    elif interpreter:
        build = f"{build}; {INTERPRETER_CHECKOUT_DETAIL}"
        pinned_status = "warn"
    else:
        pinned_status = "ok"
    rows = [_row(f"ETABS pinned build {name}", pinned_status, build)]
    status_name = f"{_ETABS_STATUS_TOOL} {name}"
    if no_servers:
        return [
            *rows,
            _row(status_name, "skip", _NO_SERVERS_DETAIL),
            _row(f"tool-list fingerprint {name}/{role}", "skip", _NO_SERVERS_DETAIL),
        ]
    if facts.error is not None or facts.status is None:
        return [*rows, _row(status_name, "fail", facts.error or f"{_ETABS_STATUS_TOOL} gave no JSON object")]
    # The server-info reply is a success envelope: version and host live in `data`
    # (the real server's `etabs_get_server_info` shape, `tools/core.py`).
    data = facts.status.get("data")
    data = data if isinstance(data, dict) else {}
    version = data.get("version")
    want = server.build.server_info_version
    if not isinstance(version, str) or not version:
        return [*rows, _row(status_name, "fail", f"{_ETABS_STATUS_TOOL} version is missing")]
    if version != want:
        return [*rows, _row(status_name, "fail", f"version {version} is not the pinned {want}")]
    host = data.get("host")
    fields = host if isinstance(host, dict) else {}
    program, running, mode = (str(fields.get(key, "?")) for key in ("program", "version", "mode"))
    rows.append(_row(status_name, "ok", f"version {version}; host {program} {running} (mode {mode})"))
    if allowlist is None:
        return [*rows, _row(f"tool-list fingerprint {name}/{role}", "fail", "no allowlist is packaged")]
    missing = sorted(allowlist.tool_names - facts.tools.keys())
    if missing:
        return [
            *rows,
            _row(
                f"tool-list fingerprint {name}/{role}", "fail", f"allowlisted tool {', '.join(missing)} is not listed"
            ),
        ]
    seen = {tool: schema for tool, schema in facts.tools.items() if tool in allowlist.tool_names}
    pin = server.tool_fingerprint_pin
    if tool_list_fingerprint(seen) != (pin or allowlist.tool_fingerprint):
        what = (
            "differs from the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "differs from the allowlist"
        )
        return [*rows, _row(f"tool-list fingerprint {name}/{role}", "fail", what)]
    what = "matches the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "matches the allowlist"
    return [*rows, _row(f"tool-list fingerprint {name}/{role}", "ok", what)]


def _sap2000_checks(
    name: str, role: str, server: ServerConfig, facts: RoleFacts, allowlist: Allowlist | None, no_servers: bool = False
) -> list[Check]:
    """sap2000-mcp build, status and fingerprint diagnostics (spec 0018 section 4.10).

    Lane 9b: when the section launches through `uv run --project <checkout>` or names the installed
    entry point inside a checkout's `.venv`, the pinned-build row also compares that checkout's HEAD
    and `uv.lock` hash with the pin (spec 0018 section 4.1, Q8), as the revit-mcp rows do; an
    installed-package form outside a checkout has no checkout to compare.
    """
    commit = server.build.server_commit
    expected = allowlist.sasaah_commit if allowlist is not None else None
    lock = server.build.uv_lock_sha256
    build = f"commit {commit}, version {server.build.version}, uv_lock {lock[:12] if lock else lock}"
    pinned_ok = commit == expected
    if commit != expected:
        build += f", expected {expected}" if expected else ", no allowlist is packaged for this adapter"
    checkout_path = sap2000_checkout_path(server.args, server.command)
    if checkout_path is not None:
        observed = observe_checkout(checkout_path)
        if observed.head is None:
            pinned_ok = False
            build += ", checkout HEAD cannot be read (no .git)"
        elif observed.head != commit:
            pinned_ok = False
            build += f", checkout HEAD {observed.head} is not the pinned {commit}"
        if observed.lock_sha256 != lock:
            pinned_ok = False
            build += (
                ", checkout uv.lock differs from the pinned hash"
                if observed.lock_sha256
                else (", checkout uv.lock cannot be read")
            )
    rows = [_row(f"sap2000-mcp pinned build {name}", "ok" if pinned_ok else "fail", build)]
    rows.append(_sap2000_status(name, server, facts, no_servers))
    rows.append(_sap2000_fingerprint(name, role, facts, allowlist, no_servers, pin=server.tool_fingerprint_pin))
    return rows


def _sap2000_status(name: str, server: ServerConfig, facts: RoleFacts, no_servers: bool = False) -> Check:
    """The `sap_get_server_info` row: connected, launch mode, pinned version, no plans or view toolset."""
    title = f"{_SAP2000_STATUS_TOOL} {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{_SAP2000_STATUS_TOOL} gave no JSON object")
    status = facts.status
    data = status.get("data")
    if not isinstance(data, dict) or status.get("ok") is not True:
        return _row(title, "fail", "the reply is not a success envelope")
    toolsets = data.get("enabled_toolsets")
    forbidden = sorted({"plans", "view"} & set(toolsets)) if isinstance(toolsets, list) else []
    problems = [
        detail
        for seen, detail in (
            (data.get("server_name") == "sap2000-mcp", f"server_name={data.get('server_name')}"),
            (data.get("connected") is True, f"connected={data.get('connected')}"),
            (data.get("host_mode") == "launch", f"host_mode={data.get('host_mode')}"),
            (data.get("server_version") == server.build.version, f"server_version={data.get('server_version')}"),
            (not forbidden, f"forbidden toolsets enabled: {', '.join(forbidden)}"),
        )
        if not seen
    ]
    if problems:
        return _row(title, "fail", "; ".join(problems))
    return _row(
        title,
        "ok",
        f"server_version={data.get('server_version')} host_mode=launch connected; "
        f"toolsets {', '.join(sorted(toolsets)) if isinstance(toolsets, list) else toolsets}",
    )


def _safe_checks(
    name: str, role: str, server: ServerConfig, facts: RoleFacts, allowlist: Allowlist | None, no_servers: bool = False
) -> list[Check]:
    """safe-mcp build, status and fingerprint diagnostics (spec 0017 section 4.9).

    Lane 12: when the section launches through `uv run --project <checkout>` or names the installed
    entry point inside a checkout's `.venv`, the pinned-build row also compares that checkout's HEAD
    and `uv.lock` hash with the pin (spec 0017 section 4.1, AC4), as the revit-mcp and sap2000-mcp
    rows do; an installed-package form outside a checkout has no checkout to compare.
    """
    commit = server.build.sasaah_commit
    expected = allowlist.sasaah_commit if allowlist is not None else None
    lock = server.build.uv_lock_sha256
    build = f"commit {commit}, version {server.build.version}, uv_lock {lock[:12] if lock else lock}"
    pinned_ok = commit == expected
    if commit != expected:
        build += f", expected {expected}" if expected else ", no allowlist is packaged for this adapter"
    checkout_path = safe_checkout_path(server.args, server.command)
    if checkout_path is not None:
        observed = observe_checkout(checkout_path)
        if observed.head is None:
            pinned_ok = False
            build += ", checkout HEAD cannot be read (no .git)"
        elif observed.head != commit:
            pinned_ok = False
            build += f", checkout HEAD {observed.head} is not the pinned {commit}"
        if observed.lock_sha256 != lock:
            pinned_ok = False
            build += (
                ", checkout uv.lock differs from the pinned hash"
                if observed.lock_sha256
                else (", checkout uv.lock cannot be read")
            )
    rows = [_row(f"safe-mcp pinned build {name}", "ok" if pinned_ok else "fail", build)]
    rows.append(_safe_status(name, server, facts, no_servers))
    rows.append(_standalone_fingerprint(name, role, facts, allowlist, no_servers, pin=server.tool_fingerprint_pin))
    return rows


def _safe_status(name: str, server: ServerConfig, facts: RoleFacts, no_servers: bool = False) -> Check:
    """The `safe_get_server_info` row: connected, pinned version, no plans/view/host_design toolset."""
    title = f"{_SAFE_STATUS_TOOL} {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{_SAFE_STATUS_TOOL} gave no JSON object")
    status = facts.status
    data = status.get("data")
    if not isinstance(data, dict) or status.get("ok") is not True:
        return _row(title, "fail", "the reply is not a success envelope")
    toolsets = data.get("enabled_toolsets")
    forbidden = sorted({"plans", "view", "host_design"} & set(toolsets)) if isinstance(toolsets, list) else []
    problems = [
        detail
        for seen, detail in (
            (data.get("server_name") == "safe-mcp", f"server_name={data.get('server_name')}"),
            (data.get("connected") is True, f"connected={data.get('connected')}"),
            (data.get("server_version") == server.build.version, f"server_version={data.get('server_version')}"),
            (not forbidden, f"forbidden toolsets enabled: {', '.join(forbidden)}"),
        )
        if not seen
    ]
    if problems:
        return _row(title, "fail", "; ".join(problems))
    return _row(
        title,
        "ok",
        f"server_version={data.get('server_version')} connected; "
        f"toolsets {', '.join(sorted(toolsets)) if isinstance(toolsets, list) else toolsets}",
    )


def _revit_mcp_checks(
    name: str,
    role: str,
    server: ServerConfig,
    facts: RoleFacts,
    allowlist: Allowlist | None,
    show: bool,
    no_servers: bool = False,
) -> list[Check]:
    """revit-mcp doctor rows (plan 0019 T13; spec 0019 AC27, sections 4.2 and 4.3)."""
    observed = observe_checkout(Path(server.checkout)) if server.checkout else None
    return [
        _revit_mcp_checkout(name, server, show),
        _revit_mcp_pinned(name, server, allowlist, observed),
        _revit_mcp_status(name, server, facts, no_servers),
        _standalone_fingerprint(name, role, facts, allowlist, no_servers, pin=server.tool_fingerprint_pin),
        _revit_mcp_instance(name, server, facts, observed, no_servers),
        _row(f"approval mode {name}", "ok", "not reported by the server; it lives in the add-in settings in Revit"),
        _revit_mcp_allowed_dirs(name, server, show),
        _revit_mcp_open_document(name, facts, no_servers),
        _revit_mcp_timeout(name, server),
    ]


def _revit_mcp_checkout(name: str, server: ServerConfig, show: bool) -> Check:
    """The checkout row: the configured checkout exists and carries `.git` (spec 0019 section 4.2 rule 5)."""
    title = f"revit-mcp checkout {name}"
    if not server.checkout:
        return _row(title, "fail", "no checkout is configured")
    path, shown = Path(server.checkout), _shown(server.checkout, show)
    if not path.is_dir():
        return _row(title, "fail", f"{shown} is missing")
    if not (path / ".git").exists():
        return _row(title, "fail", f"{shown} has no .git")
    return _row(title, "ok", f"{shown} present with .git")


def _revit_mcp_pinned(
    name: str, server: ServerConfig, allowlist: Allowlist | None, observed: CheckoutObserved | None
) -> Check:
    """The pinned build row: checkout HEAD, the uv.lock hash and the allowlist commit against the section pin."""
    title = f"revit-mcp pinned build {name}"
    commit = server.build.server_commit or server.build.sasaah_commit
    lock = server.build.uv_lock_sha256
    build = f"commit {commit}, version {server.build.version}, uv_lock {lock[:12] if lock else lock}"
    problems: list[str] = []
    if observed is None or observed.head is None:
        problems.append("checkout HEAD cannot be read (no .git)")
    elif commit and observed.head != commit:
        problems.append(f"checkout HEAD {observed.head} is not the pinned {commit}")
    if lock and (observed is None or observed.lock_sha256 != lock):
        seen = observed.lock_sha256 if observed is not None else None
        problems.append(f"uv.lock SHA-256 {seen} is not the pinned {lock}")
    expected = allowlist.sasaah_commit if allowlist is not None else None
    if commit != expected:
        problems.append(
            f"allowlist commit {expected} is not the pinned {commit}"
            if expected
            else "no allowlist is packaged for this adapter"
        )
    detail = build if not problems else f"{build}; {'; '.join(problems)}"
    return _row(title, "ok" if not problems else "fail", detail)


def _revit_mcp_status(name: str, server: ServerConfig, facts: RoleFacts, no_servers: bool = False) -> Check:
    """The `revit_get_server_info` row: a success envelope whose `server_version` is the pinned version."""
    title = f"{_REVIT_MCP_STATUS_TOOL} {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{_REVIT_MCP_STATUS_TOOL} gave no JSON object")
    data = facts.status.get("data")
    if not isinstance(data, dict) or facts.status.get("ok") is not True:
        return _row(title, "fail", "the reply is not a success envelope")
    want = server.build.version or server.build.server_info_version
    if data.get("server_version") != want:
        return _row(title, "fail", f"server_version={data.get('server_version')}")
    return _row(title, "ok", f"server_version={want}")


def _revit_mcp_instance(
    name: str, server: ServerConfig, facts: RoleFacts, observed: CheckoutObserved | None, no_servers: bool = False
) -> Check:
    """The bound instance row: the pid (`host_instance` when set) and a Revit year the checkout supports."""
    title = f"bound instance {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{_REVIT_MCP_STATUS_TOOL} gave no JSON object")
    data = facts.status.get("data")
    if not isinstance(data, dict) or facts.status.get("ok") is not True:
        return _row(title, "fail", "the reply is not a success envelope")
    provenance = facts.status.get("provenance")
    host_block = provenance.get("host") if isinstance(provenance, dict) else None
    host = host_block if isinstance(host_block, dict) else {}
    listed = data.get("instances")
    instances = [item for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []
    host_pid = host.get("pid")
    bound = next((item for item in instances if host_pid is not None and item.get("pid") == host_pid), None)
    if bound is None and server.host_instance:
        bound = next((item for item in instances if str(item.get("pid")) == server.host_instance), None)
    if bound is None and len(instances) == 1:
        bound = instances[0]
    chosen = bound if bound is not None else {}
    pid = chosen.get("pid", host_pid)
    year = chosen.get("revit_year", host.get("version"))
    problems = [
        detail
        for seen, detail in (
            (pid is not None, "no bound instance is reported by the server"),
            (
                not server.host_instance or str(pid) == server.host_instance,
                f"pid {pid} is not the configured host_instance {server.host_instance}",
            ),
            (year is not None, "the Revit year is missing"),
        )
        if not seen
    ]
    if year is not None and pid is not None:
        years = observed.years if observed is not None else frozenset()
        if str(year) not in years:
            supported = ", ".join(sorted(years)) or "none"
            problems.append(
                f"no src/revit_mcp/versions/{year}.toml in the checkout (supported Revit years: {supported})"
            )
    if problems:
        return _row(title, "fail", "; ".join(problems))
    return _row(title, "ok", f"pid {pid}; Revit year {year}")


def _revit_mcp_allowed_dirs(name: str, server: ServerConfig, show: bool) -> Check:
    """The allowed-dirs row (informational): the `--allow-dir` values in `args`, or none configured."""
    title = f"allowed dirs {name}"
    values: list[str] = []
    for index, arg in enumerate(server.args):
        if arg == "--allow-dir" and index + 1 < len(server.args):
            values.append(server.args[index + 1])
        elif arg.startswith("--allow-dir="):
            values.append(arg.partition("=")[2])
    if not values:
        return _row(title, "ok", "none configured: any absolute path is accepted")
    return _row(title, "ok", ", ".join(f"--allow-dir {_shown(value, show)}" for value in values))


def _revit_mcp_open_document(name: str, facts: RoleFacts, no_servers: bool = False) -> Check:
    """The open-document row: the base name from `revit_get_model_status`, never the full path."""
    title = f"open document {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None:
        return _row(title, "fail", facts.error)
    document: Any = None
    if facts.model_status is not None:
        data = facts.model_status.get("data")
        if isinstance(data, dict):
            document = data.get("document")
    if not (isinstance(document, str) and document) and facts.status is not None:
        # Fallback when no model-status reply was gathered: the provenance host names the document.
        provenance = facts.status.get("provenance")
        host_block = provenance.get("host") if isinstance(provenance, dict) else None
        if isinstance(host_block, dict):
            document = host_block.get("document")
    if isinstance(document, str) and document:
        base = PureWindowsPath(document).name if "\\" in document else Path(document).name
        return _row(title, "ok", f"base name {base or document}")
    if facts.status is None:
        return _row(title, "fail", f"{_REVIT_MCP_STATUS_TOOL} gave no JSON object")
    return _row(title, "ok", "no open document")


def _revit_mcp_timeout(name: str, server: ServerConfig) -> Check:
    """The backstop row: `warn` when `call_timeout_s` is not greater than `--timeout-long` in `args` (AC27)."""
    title = f"revit-mcp call timeout {name}"
    role = server.roles.get("main")
    if role is None:
        return _row(title, "fail", "the main role is missing")
    value = role.call_timeout_s
    raw: str | None = None
    for index, arg in enumerate(server.args):
        if arg == "--timeout-long" and index + 1 < len(server.args):
            raw = server.args[index + 1]
        elif arg.startswith("--timeout-long="):
            raw = arg.partition("=")[2]
    if raw is None:
        return _row(title, "warn", f"call_timeout_s={value}; --timeout-long is not configured in args")
    try:
        long_s = int(raw)
    except ValueError:
        return _row(title, "warn", f"call_timeout_s={value}; --timeout-long {raw} is not a whole number of seconds")
    detail = f"call_timeout_s={value}; --timeout-long {long_s} s"
    return _row(title, "ok" if value > long_s else "warn", detail)


def _sap2000_fingerprint(
    name: str,
    role: str,
    facts: RoleFacts,
    allowlist: Allowlist | None,
    no_servers: bool = False,
    pin: str | None = None,
) -> Check:
    """The live `tools/list` fingerprint against the allowlist (no read_only flags on this server)."""
    return _standalone_fingerprint(name, role, facts, allowlist, no_servers, pin=pin)


def _standalone_fingerprint(
    name: str,
    role: str,
    facts: RoleFacts,
    allowlist: Allowlist | None,
    no_servers: bool = False,
    pin: str | None = None,
) -> Check:
    """The live `tools/list` fingerprint against the allowlist (no read_only flags on these servers)."""
    title = f"tool-list fingerprint {name}/{role}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if allowlist is None:
        return _row(title, "fail", "no allowlist is packaged for this adapter")
    if facts.error and not facts.tools:
        return _row(title, "fail", facts.error)
    missing = sorted(allowlist.tool_names - facts.tools.keys())
    if missing:
        return _row(title, "fail", f"allowlisted tool {', '.join(missing)} is not listed")
    seen = {tool: schema for tool, schema in facts.tools.items() if tool in allowlist.tool_names}
    if tool_list_fingerprint(seen) != (pin or allowlist.tool_fingerprint):
        what = (
            "differs from the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "differs from the allowlist"
        )
        return _row(title, "fail", what)
    what = "matches the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "matches the allowlist"
    return _row(title, "ok", what)


def _doctor_profile(name: str | None) -> GenericProfile | None:
    """The packaged generic-mcp profile `profiles/<name>.toml`; None when the section names none it ships."""
    if not name:
        return None
    try:
        text = (
            resources.files("eng_harness.adapters.generic_mcp")
            .joinpath(f"profiles/{name}.toml")
            .read_text(encoding="utf-8")
        )
    except OSError:
        return None
    return load_profile(text, f"profiles/{name}.toml")


def _generic_status_tool(profile: GenericProfile) -> str:
    """The status tool of a profiled server: its first read-kind tool (the server-info read first)."""
    for tool in profile.tools:
        if tool.kind == "read":
            return tool.name
    return profile.tools[0].name


def _generic_checks(
    name: str,
    role: str,
    server: ServerConfig,
    facts: RoleFacts,
    profile: GenericProfile | None,
    no_servers: bool = False,
) -> list[Check]:
    """Profiled-server doctor rows (plan 0022 T5; spec 0022 AC11): pin, live version, tool-list fingerprint.

    The CSI `read_only`/`script_enabled` flags have no twin on a generic-mcp server: these rows check
    the pinned profile build (the owner commit and lock beside the version, or the version alone for a
    third-party pin), the live status reply's version against the pin, and the live tool list against
    the profile instead.
    """
    if profile is None:
        missed = "no profile is packaged for this adapter"
        if no_servers:
            return [
                _row(f"generic-mcp pinned build {name}", "fail", missed),
                _row(f"server status {name}", "skip", _NO_SERVERS_DETAIL),
                _row(f"tool-list fingerprint {name}/{role}", "skip", _NO_SERVERS_DETAIL),
            ]
        return [
            _row(f"generic-mcp pinned build {name}", "fail", missed),
            _row(f"server status {name}", "fail", missed),
            _row(f"tool-list fingerprint {name}/{role}", "fail", missed),
        ]
    commit, want_commit = server.build.server_commit, profile.build.server_commit
    lock, want_lock = server.build.uv_lock_sha256, profile.build.uv_lock_sha256
    version, want_version = server.build.server_info_version, profile.build.version
    problems = [
        detail
        for seen, detail in (
            (commit == want_commit, f"commit {commit} is not the pinned {want_commit}"),
            (lock == want_lock, f"uv_lock {lock} is not the pinned {want_lock}"),
            (version == want_version, f"version {version} is not the pinned {want_version}"),
        )
        if not seen
    ]
    if want_commit is None:
        build = f"version {version} (third-party pin: no owner commit)"
    else:
        short = lock[:12] if isinstance(lock, str) else lock
        build = f"commit {commit}, version {version}, uv_lock {short}"
    # Lane 20: an owner profile also compares the `--project`/entry-point checkout with its pin;
    # a third-party profile pins no commit and keeps today's row.
    checkout_problems, interpreter = _pinned_checkout(
        want_commit is not None and want_lock is not None, want_commit, want_lock, server
    )
    problems.extend(checkout_problems)
    if problems:
        detail = f"{build}; {'; '.join(problems)}"
        pinned_status = "fail"
    elif interpreter:
        detail = f"{build}; {INTERPRETER_CHECKOUT_DETAIL}"
        pinned_status = "warn"
    else:
        detail = build
        pinned_status = "ok"
    rows = [_row(f"generic-mcp pinned build {name}", pinned_status, detail)]
    rows.append(_generic_status_row(name, facts, profile, no_servers))
    rows.append(_generic_fingerprint_row(name, role, facts, profile, no_servers, pin=server.tool_fingerprint_pin))
    rows.append(_generic_converters(name, facts.status, no_servers))
    return rows


def _generic_status_row(name: str, facts: RoleFacts, profile: GenericProfile, no_servers: bool = False) -> Check:
    """The live status reply's version against the pin (the profile's first read-kind tool reports it)."""
    tool = _generic_status_tool(profile)
    title = f"{tool} {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error is not None or facts.status is None:
        return _row(title, "fail", facts.error or f"{title} gave no JSON object")
    data = facts.status.get("data")
    if not isinstance(data, dict):
        return _row(title, "fail", "the reply is not a success envelope")
    version = data.get("version")
    want = profile.build.version
    if not isinstance(version, str) or not version:
        return _row(title, "fail", f"{title} version is missing")
    if version != want:
        return _row(title, "fail", f"version {version} is not the pinned {want}")
    return _row(title, "ok", f"version {version}; server {data.get('server', data.get('server_name'))}")


def _generic_fingerprint_row(
    name: str,
    role: str,
    facts: RoleFacts,
    profile: GenericProfile,
    no_servers: bool = False,
    pin: str | None = None,
) -> Check:
    """The live `tools/list` fingerprint against the profile (no read_only flags on this path)."""
    title = f"tool-list fingerprint {name}/{role}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    if facts.error and not facts.tools:
        return _row(title, "fail", facts.error)
    names = {tool.name for tool in profile.tools}
    missing = sorted(names - facts.tools.keys())
    if missing:
        return _row(title, "fail", f"profiled tool {', '.join(missing)} is not listed")
    seen = {tool: schema for tool, schema in facts.tools.items() if tool in names}
    if tool_list_fingerprint(seen) != (pin or profile.fingerprint):
        what = (
            "differs from the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "differs from the profile"
        )
        return _row(title, "fail", what)
    what = "matches the pinned fingerprint (tool_fingerprint_pin in use)" if pin else "matches the profile"
    return _row(title, "ok", what)


def _generic_converters(name: str, status: Mapping[str, Any] | None, no_servers: bool = False) -> Check:
    """The converter probe (spec 0022 AC11): informational, a missing reply or map only warns."""
    title = f"converters {name}"
    if no_servers:
        return _row(title, "skip", _NO_SERVERS_DETAIL)
    data = status.get("data") if isinstance(status, dict) else None
    capabilities = data.get("capabilities") if isinstance(data, dict) else None
    if not isinstance(capabilities, dict):
        if not isinstance(data, dict):
            return _row(title, "warn", "no status reply to read converters from")
        return _row(title, "warn", "the status reply names no converters (DXF needs none)")
    return _row(title, "ok", "converters " + json.dumps(capabilities, sort_keys=True))


def _level(name: str, rid: int | None, *, host: bool) -> Check:
    if rid is None:
        detail = "token cannot be read" if host else "the process token cannot be read"
        return _row(name, "skip" if host else "fail", detail)
    if rid == _MEDIUM:
        return _row(name, "ok", "medium")
    return _row(name, "warn", f"{_LEVELS.get(rid, f'RID {rid:#x}')}, not medium")


def _locks(config: ServersConfig, deps: DoctorDeps) -> Check:
    programs = list(config.host_programs)

    def lock_identity(name: str) -> ProcessIdentity | None:
        stem = name.removesuffix(".lock")
        for program in sorted(programs, key=len, reverse=True):
            prefix = f"host-{_UNSAFE.sub('_', program)}-"
            if not stem.startswith(prefix):
                continue
            pid_text, sep, started = stem[len(prefix) :].partition("-")
            if sep and pid_text.isdigit():
                return ProcessIdentity(int(pid_text), started, program)
        return None

    directory = default_lock_dir(deps.env, home=deps.home, windows=deps.windows)
    shown, current = _shown(str(directory), False), directory
    while not current.exists() and current.parent != current:
        current = current.parent
    if not (current.is_dir() and os.access(current, os.W_OK)):
        return _row("lock directory", "fail", f"{shown} is not writable")
    stale: list[str] = []
    for path in sorted(directory.glob("host-*.lock")) if directory.is_dir() else []:
        ident = lock_identity(path.name)
        if ident is None:
            continue
        try:
            live = deps.inspector.identity(ident.pid)
        except OSError:
            continue
        if live is None or _UNSAFE.sub("_", live.started_at) != ident.started_at:
            stale.append(path.name)
    detail = "writable; no stale lock" if not stale else "writable; stale " + ", ".join(stale)
    return _row("lock directory", "ok", detail)


def run(
    config_path: Path | None, *, json_output: bool, show_paths: bool, extra_checks: Sequence[CheckProvider] = (),
    out: TextIO | None = None, deps: DoctorDeps | None = None, env: Mapping[str, str] | None = None,
    no_servers: bool = False,
) -> int:  # fmt: skip
    config = ServersConfig() if config_path is None else load_servers_config(config_path)
    found = deps or default_deps()
    report = _collect(config, found if env is None else replace(found, env=env), show_paths, extra_checks, no_servers)
    (out or sys.stdout).write(
        json.dumps({"checks": [c.model_dump() for c in report.checks]}, indent=2) + "\n"
        if json_output
        else "".join(f"{c.status} | {c.name} | {c.detail}\n" for c in report.checks)
    )
    return 1 if any(item.status == "fail" for item in report.checks) else 0


def _parsed_reply(result: Any) -> dict[str, Any] | None:
    """The JSON object of a tool reply's first text block, or None when it carries none."""
    block = result.content[0] if result.content else None
    if result.is_error or not isinstance(block, types.TextContent):
        return None
    try:
        parsed = json.loads(block.text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def _one(
    manager: ServerManager, server: str, role: str, *, status_tool: str, model_status_tool: str | None = None
) -> RoleFacts:
    try:
        listed = await manager.list_tools(server, role)
        # Revit: call revit_connection_status (plan 0011 T4 build-check API); do not change Allowlist.build_expectation.
        result = await manager.call(server, role, status_tool, {}, CallEffect.READ)
    except ToolFailed as error:
        return RoleFacts({}, None, error.detail.message)
    status = _parsed_reply(result)
    model_status: Mapping[str, Any] | None = None
    if model_status_tool is not None:
        # revit-mcp only (AC27): the open-document read rides along with the server-info reply.
        try:
            extra = await manager.call(server, role, model_status_tool, {}, CallEffect.READ)
        except ToolFailed:
            extra = None
        model_status = _parsed_reply(extra) if extra is not None else None
    return RoleFacts({tool.name: tool.input_schema for tool in listed}, status, None, model_status)


async def _one_generic(manager: ServerManager, server: str, role: str, profile: GenericProfile | None) -> RoleFacts:
    """Live facts of a generic-mcp role: the tool list, and the profile's status-tool reply (spec 0022 AC11)."""
    if profile is None:
        try:
            listed = await manager.list_tools(server, role)
        except ToolFailed as error:
            return RoleFacts({}, None, error.detail.message)
        return RoleFacts({tool.name: tool.input_schema for tool in listed}, None, None)
    return await _one(manager, server, role, status_tool=_generic_status_tool(profile))


async def _gather(config: ServersConfig, run_dir: Path, launcher: ProcessLauncher) -> dict[tuple[str, str], RoleFacts]:
    status_tools = {
        _REVIT_ADAPTER: _REVIT_STATUS_TOOL,
        _IDEA_ADAPTER: _IDEA_STATUS_TOOL,
        _IDEA_STATICA_ADAPTER: _IDEA_STATICA_STATUS_TOOL,
        _ETABS_ADAPTER: _ETABS_STATUS_TOOL,
        _SAFE_ADAPTER: _SAFE_STATUS_TOOL,
        _SAP2000_ADAPTER: _SAP2000_STATUS_TOOL,
        _REVIT_MCP_ADAPTER: _REVIT_MCP_STATUS_TOOL,
    }
    model_status_tools = {_REVIT_MCP_ADAPTER: _REVIT_MCP_MODEL_STATUS_TOOL}
    pairs = [
        (name, role, status_tools.get(server.adapter, _CSI_STATUS_TOOL), model_status_tools.get(server.adapter))
        for name, server in config.servers.items()
        if server.adapter != _GENERIC_ADAPTER
        for role in server.roles
    ]
    generic = [
        (
            name,
            role,
            merge_declared_tools(profile, server.declared_tools) if profile is not None else None,
        )
        for name, server in config.servers.items()
        if server.adapter == _GENERIC_ADAPTER
        for role in server.roles
        for profile in [_doctor_profile(server.profile)]
    ]
    async with ServerManager(config, run_dir, launcher=launcher) as manager:
        found = {
            (name, role): await _one(manager, name, role, status_tool=tool, model_status_tool=model_tool)
            for name, role, tool, model_tool in pairs
        }
        for name, role, profile in generic:
            found[(name, role)] = await _one_generic(manager, name, role, profile)
        return found


def _windows_rid(pid: int | None) -> int | None:
    rid: int | None = None
    if sys.platform == "win32":
        import ctypes
        from ctypes import POINTER, byref, c_ubyte, c_uint32, c_void_p, create_string_buffer
        from ctypes.wintypes import BOOL, DWORD, HANDLE

        kernel, advapi = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
        # Prototypes first: without them GetCurrentProcess returns the pseudo-handle -1 as a
        # 32-bit int and OpenProcess truncates its HANDLE, so OpenProcessToken gets a wrong
        # HANDLE on 64-bit Python (winnt.h / winbase.h signatures).
        kernel.GetCurrentProcess.restype, kernel.GetCurrentProcess.argtypes = HANDLE, []
        kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = HANDLE, [DWORD, BOOL, DWORD]
        kernel.CloseHandle.restype, kernel.CloseHandle.argtypes = BOOL, [HANDLE]
        advapi.OpenProcessToken.restype, advapi.OpenProcessToken.argtypes = BOOL, [HANDLE, DWORD, POINTER(HANDLE)]
        advapi.GetTokenInformation.restype = BOOL
        advapi.GetTokenInformation.argtypes = [HANDLE, DWORD, c_void_p, DWORD, POINTER(DWORD)]
        advapi.GetSidSubAuthorityCount.restype, advapi.GetSidSubAuthorityCount.argtypes = (
            POINTER(c_ubyte),
            [c_void_p],
        )
        advapi.GetSidSubAuthority.restype, advapi.GetSidSubAuthority.argtypes = POINTER(c_uint32), [c_void_p, DWORD]
        token, needed = HANDLE(), DWORD()
        process = kernel.GetCurrentProcess() if pid is None else kernel.OpenProcess(0x1000, False, pid)
        opened = bool(process) and bool(advapi.OpenProcessToken(process, 0x0008, byref(token)))
        if pid is not None and process:
            kernel.CloseHandle(process)
        if not opened:
            return None
        advapi.GetTokenInformation(token, 25, None, 0, byref(needed))  # TokenIntegrityLevel = 25 (winnt.h)
        buffer = create_string_buffer(needed.value)
        read = bool(needed.value) and advapi.GetTokenInformation(token, 25, buffer, needed.value, byref(needed))
        kernel.CloseHandle(token)
        sid = c_void_p.from_buffer(buffer).value if read else None
        if not sid:
            return None
        count = advapi.GetSidSubAuthorityCount(sid).contents.value
        rid = int(advapi.GetSidSubAuthority(sid, count - 1).contents.value) if count else None
    return rid


# fmt: off
class WindowsTokens:
    def current(self) -> int | None: return _windows_rid(None)
    def of_pid(self, pid: int) -> int | None: return _windows_rid(pid)
