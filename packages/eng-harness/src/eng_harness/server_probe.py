"""The setup pages' server test, `probe_server`: start one server, list its tools, compare the fingerprint.

Purpose: what the engineer's "test" button does, read-only. It launches the configured server through the same path as
a run and as `eng-harness doctor` (`ServerManager` with the platform launcher: its checkout, pin and escape checks),
initialises the session and lists the tools, calls no tool, and compares the tool-list fingerprint with what the
server's profile or allowlist pins, using doctor's own fingerprint rows. It never re-pins: the result says drifted or
not, and a new pin is a reviewed edit to the profile file. It runs only when called, never by itself; it refuses while
a live run of the workspace uses the server; it ends every process it started, on success, error or timeout.

Starting some real servers may itself start or attach to a host program (an ETABS or Revit server, for example), so a
caller labels its button accordingly. Units: `timeout_s` in seconds. Errors: `ServerProbeRefusedError` for a server that
is not configured or is in use; a launch or protocol failure is a role result with its error, not an exception.
"""

import tempfile
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from eng_contract.store import Workspace

from eng_harness.adapters.etabs_mcp._session_ops import host_mode
from eng_harness.adapters.generic_mcp import GenericProfile
from eng_harness.cli._runlayer import list_runs, open_journal
from eng_harness.doctor import (
    RoleFacts,
    _doctor_allowlist,
    _doctor_profile,
    _generic_fingerprint_row,
    _standalone_fingerprint,
)
from eng_harness.errors import ToolFailed
from eng_harness.servers import ServerConfig, ServersConfig
from eng_harness.servers._buildcheck import tool_list_fingerprint
from eng_harness.servers._launcher import ProcessLauncher
from eng_harness.servers._session import ServerManager

_GENERIC = "generic-mcp"
_ETABS = "etabs-mcp"
# safe-mcp and sap2000-mcp: their config model refuses any section without `--host-mode launch` and any
# `--host-instance` (servers/_config.py; specs 0017 and 0018 section 4.1), so a valid section always launches.
_ALWAYS_LAUNCH = ("safe-mcp", "sap2000-mcp")
ATTACH_REFUSAL = (
    "a server that attaches to a running program cannot be tested from here: a run could bind the same instance"
)


class ServerProbeRefusedError(Exception):
    """The test was not started: the server is not configured, or a live run uses it."""


@dataclass(frozen=True)
class RoleProbe:
    """One role of the tested server.

    Attributes:
        role: The role name of the `[servers.<name>.roles]` table.
        tools: The listed tool names, in the server's order (empty when the list could not be read).
        fingerprint: `tool_list_fingerprint` over every listed tool, or `None` without a list.
        drifted: True when the pinned tools are missing or their fingerprint differs from the pin; `None` when no pin is
            packaged for this server or the list could not be read.
        detail: Doctor's words for the comparison, or the error.
    """

    role: str
    tools: tuple[str, ...]
    fingerprint: str | None
    drifted: bool | None
    detail: str


@dataclass(frozen=True)
class ServerProbe:
    """The result of `probe_server`: the server, its adapter and each role's result."""

    server: str
    adapter: str
    roles: tuple[RoleProbe, ...]


def attach_refusal(server: ServerConfig) -> str | None:
    """Why `server` may not be probed, or `None` when it may (lane 22: the conservative side for tonight).

    A probe's server could bind the same running instance a run binds, and no lock taken by a tools/list stops that,
    so a server that attaches to a running program is refused. The mode is read from each adapter's own rules:
    generic-mcp has no host program; etabs-mcp's own `host_mode(args)`; safe-mcp and sap2000-mcp always launch (their
    config model). Every other adapter (CSI, Revit, IDEA) attaches to a running program or its mode cannot be told
    from the configuration, and is refused. The proper fix, an adapter-level hook that names the instance a server
    binds so that the probe can take the run's own host lock, is a gap for the owner.
    """
    if server.adapter == _GENERIC or server.adapter in _ALWAYS_LAUNCH:
        return None
    if server.adapter == _ETABS and host_mode(server.args) == "launch":
        return None
    return ATTACH_REFUSAL


def probe_server(
    workspace: Workspace, config: ServersConfig, name: str, *, timeout_s: float,
    launcher: ProcessLauncher | None = None,
    profile_for: Callable[[str | None], GenericProfile | None] = _doctor_profile,
) -> ServerProbe:  # fmt: skip
    """Start `[servers.<name>]` once, list each role's tools and compare their fingerprint with the pin.

    `profile_for` finds a generic-mcp section's profile (doctor's lookup of the packaged profiles by default).

    Raises:
        ServerProbeRefusedError: no such section, a server that attaches to a running program (`attach_refusal`), or
            a live run of `workspace` that lists the server in its header.
    """
    server = config.servers.get(name)
    if server is None:
        raise ServerProbeRefusedError(f"there is no server section {name!r}")
    refusal = attach_refusal(server)
    if refusal is not None:
        raise ServerProbeRefusedError(refusal)
    _refuse_in_use(workspace, name)
    alone = config.model_copy(update={"servers": {name: server}, "model_servers": {}})  # this section only
    with tempfile.TemporaryDirectory(prefix="eng-server-test-") as folder:
        facts = anyio.run(_list, alone, name, Path(folder), workspace.root, launcher, timeout_s)
    profile = profile_for(server.profile) if server.adapter == _GENERIC else None
    allowlist = None if server.adapter == _GENERIC else _doctor_allowlist(server.adapter)
    return ServerProbe(
        name, server.adapter, tuple(_role(name, role, facts[role], profile, allowlist) for role in facts)
    )


def _refuse_in_use(workspace: Workspace, name: str) -> None:
    for listed in list_runs(workspace):
        if listed.view is None or listed.view.status != "RUNNING":
            continue
        with closing(open_journal(workspace, listed.run_id)) as journal:
            servers = {check.get("server") for check in journal.header().servers if isinstance(check, Mapping)}
        if name in servers:
            raise ServerProbeRefusedError(
                f"server {name!r} is in use by run {listed.run_id}; test it when the run ends"
            )


async def _list(
    config: ServersConfig, name: str, run_dir: Path, workspace: Path, launcher: ProcessLauncher | None,
    timeout_s: float,
) -> dict[str, RoleFacts]:  # fmt: skip
    found: dict[str, RoleFacts] = {}
    async with ServerManager(config, run_dir, launcher=launcher, workspace=workspace) as manager:
        for role in config.servers[name].roles:
            try:
                with anyio.fail_after(timeout_s):
                    listed = await manager.list_tools(name, role)
            except TimeoutError:
                found[role] = RoleFacts({}, None, f"no tool list within {timeout_s:g} s")
            except ToolFailed as error:
                found[role] = RoleFacts({}, None, error.detail.message)
            else:
                found[role] = RoleFacts({tool.name: tool.input_schema for tool in listed}, None, None)
    return found  # leaving the manager ends every process it started


def _role(name: str, role: str, facts: RoleFacts, profile: GenericProfile | None, allowlist: Any) -> RoleProbe:
    tools: Mapping[str, Any] = facts.tools
    fingerprint = tool_list_fingerprint(tools) if tools else None
    if facts.error and not tools:
        return RoleProbe(role, (), None, None, facts.error)
    if profile is not None:
        row = _generic_fingerprint_row(name, role, facts, profile)
    elif allowlist is not None:
        row = _standalone_fingerprint(name, role, facts, allowlist)
    else:
        return RoleProbe(role, tuple(tools), fingerprint, None, "no pinned fingerprint is packaged for this server")
    return RoleProbe(role, tuple(tools), fingerprint, row.status != "ok", row.detail)


__all__ = [
    "ATTACH_REFUSAL", "RoleProbe", "ServerProbe", "ServerProbeRefusedError", "attach_refusal", "probe_server",
]  # fmt: skip
