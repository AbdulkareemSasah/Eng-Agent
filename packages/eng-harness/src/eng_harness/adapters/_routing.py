"""Routed tool and host ports over several server sections (docs/build/proposals/multi-server-runs.md).

Purpose: one `ToolPort` and one `HostPort` that fan out to the per-section ports: a tool goes to the one section
whose allowlist or profile serves it, a host-keyed call goes to the section with that `host_key`, and a
model-keyed call goes to the section the model-to-section map names. Approval and path gates stay inside each
section's own port, so every argument passes through unchanged. `build_ports` wires them when the configuration
names several server sections (lane 18, option A); a single-section run keeps its own ports.
"""

from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eng_contract.envelope import Envelope
from eng_contract.errors import ContractError, ErrorCode
from pydantic import JsonValue

from eng_harness.adapters.csi.products import profile as _product_profile
from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.ctx import Preview
from eng_harness.errors import NotImplementedGap
from eng_harness.ports import (
    HostInstance,
    HostLease,
    HostModelState,
    HostPort,
    Reconciliation,
    SavedModel,
    ServerCheck,
    ToolInfo,
    ToolPort,
    UnitsState,
)
from eng_harness.servers._config import ConfigError
from eng_harness.servers._session import _refuse_ambiguous_min_builds

if TYPE_CHECKING:
    from eng_harness.adapters.generic_mcp._profile import GenericProfile
    from eng_harness.servers._config import ServerConfig

__all__ = ["RoutedHostPort", "RoutedToolPort", "adapter_extensions", "route_models"]

_Obj = Mapping[str, JsonValue]
_PROPOSAL = "docs/build/proposals/multi-server-runs.md"

# Model file extensions by adapter (lane 18; extensions compare case-insensitively). A pinned CSI adapter
# (etabs-mcp, safe-mcp, sap2000-mcp) claims the extensions of the one product its packaged allowlist pins,
# asked from that product's CSI profile (`adapters/csi/products/`, spec 0008 section 4.1); sasaah-csi-mcp
# claims the extensions of its section's product profile the same way. revit-mcp `.rvt` (spec 0019) and
# idea-statica-mcp `.ideacon` (spec 0020) keep their literals here, as do sasaah-revit-mcp `.rvt` (spec 0011)
# and sasaah-idea-mcp `.ideacon` (spec 0014) in `adapter_extensions` below. generic-mcp claims its profile's
# `[session]` extensions instead (spec 0022 section 4.10; `adapter_extensions` below).
_ADAPTER_EXTENSIONS: Mapping[str, frozenset[str]] = {
    "revit-mcp": frozenset({".rvt"}),
    "idea-statica-mcp": frozenset({".ideacon"}),
}
_PINNED_ALLOWLISTS = {
    "etabs-mcp": etabs_mcp_allowlist,
    "safe-mcp": safe_mcp_allowlist,
    "sap2000-mcp": sap2000_mcp_allowlist,
}


def _profile_extensions(name: str) -> frozenset[str]:
    """The extensions of the product profile `name`, lower-case with the dot; empty when it has none."""
    try:
        found = _product_profile(name)
    except KeyError:
        return frozenset()
    return frozenset(ext.lower() for ext in found.model_extensions)


@cache
def _pinned_extensions(adapter: str) -> frozenset[str]:
    """The extensions of the one product `adapter`'s allowlist pins, from its profile, lower-case with the dot."""
    pinned = _product_profile(_PINNED_ALLOWLISTS[adapter]().product)
    return frozenset(ext.lower() for ext in pinned.model_extensions)


def adapter_extensions(adapter: str, product: str = "", profile: GenericProfile | None = None) -> frozenset[str]:
    """The model file extensions `adapter` (for `product`) claims, lower-case with the dot; empty when it claims none.

    A generic-mcp section claims the native and import extensions of its profile's `[session]` table, and none
    without one. A sasaah-csi-mcp section claims its `product` profile's extensions, and none for an unknown or
    empty `product`.
    """
    if adapter == "generic-mcp":
        session = profile.session if profile is not None else None
        if session is None:
            return frozenset()
        return frozenset(ext.lower() for ext in (*session.native_extensions, *session.import_extensions))
    if adapter == "sasaah-csi-mcp":
        return _profile_extensions(product)
    if adapter in _PINNED_ALLOWLISTS:
        return _pinned_extensions(adapter)
    if adapter == "sasaah-revit-mcp":
        return frozenset({".rvt"})
    if adapter == "sasaah-idea-mcp":
        return frozenset({".ideacon"})
    return _ADAPTER_EXTENSIONS.get(adapter, frozenset())


def route_models(
    files: Mapping[str, Path],
    servers: Mapping[str, ServerConfig],
    model_servers: Mapping[str, str],
    profiles: Mapping[str, GenericProfile | None],
) -> dict[str, str]:
    """Map each model key of `files` to its server section (lane 18): the `[model_servers]` override when given,
    else the one section claiming the file's extension (case-insensitive; a `@copy` suffix does not hide it).

    Raises:
        ConfigError: `files.<key>` when no section claims the extension, several do, or the override names no
            section. Nothing is guessed.
    """
    routed: dict[str, str] = {}
    for key, path in files.items():
        override = model_servers.get(key)
        if override is None and key.endswith("@copy"):
            override = model_servers.get(key.removesuffix("@copy"))
        if override is not None:
            if override not in servers:
                raise ConfigError(
                    f"files.{key}", f"model server section {override!r} is not one of the server sections"
                )
            routed[key] = override
            continue
        suffix = Path(path).suffix.lower()
        if suffix.endswith("@copy"):
            suffix = suffix[: -len("@copy")]
        candidates = [
            name
            for name, section in servers.items()
            if suffix and suffix in adapter_extensions(section.adapter, section.product, profiles.get(name))
        ]
        if len(candidates) != 1:
            claimed = ", ".join(candidates) or "none"
            raise ConfigError(
                f"files.{key}",
                f"model {key!r} extension {suffix or '(none)'} is claimed by {len(candidates)} server sections "
                f"({claimed}); name its section in [model_servers]",
            )
        routed[key] = candidates[0]
    return routed


class RoutedToolPort:
    """Tools of several sections, each served by the one section whose allowlist or profile names it."""

    def __init__(self, sections: Mapping[str, tuple[ToolPort, frozenset[str]]]) -> None:
        """Hold each section's port by its tools; a tool served by two sections is refused.

        Raises:
            ValueError: a tool name is served by two sections (both named).
        """
        self._ports: dict[str, ToolPort] = {}
        self._tool_section: dict[str, str] = {}
        for section, (port, tools) in sections.items():
            self._ports[section] = port
            for tool in tools:
                if tool in self._tool_section:
                    raise ValueError(
                        f"tool {tool!r} is served by both sections {self._tool_section[tool]!r} and {section!r}"
                    )
                self._tool_section[tool] = section

    def _port(self, tool: str) -> ToolPort:
        """The port of the section serving `tool`; `ContractError` `INVALID_ARGUMENT` for an unserved tool."""
        section = self._tool_section.get(tool)
        if section is None:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} is not served by any section", field="tool")
        return self._ports[section]

    async def describe(self, tool: str) -> ToolInfo:
        """The serving section's info for `tool`."""
        return await self._port(tool).describe(tool)

    def unreleased_tools(self) -> Mapping[str, str]:
        """The union of every section's unreleased tools."""
        merged: dict[str, str] = {}
        for port in self._ports.values():
            merged.update(port.unreleased_tools())
        return merged

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None, **extra: Any) -> Envelope:
        """The serving section's call of `tool`, with every argument passed through unchanged."""
        return await self._port(tool).call(tool, args, op_id=op_id, model=model, **extra)

    def supports_reconcile(self, tool: str) -> bool:
        """The serving section's answer; `False` for a tool no section serves."""
        section = self._tool_section.get(tool)
        return False if section is None else self._ports[section].supports_reconcile(tool)

    async def reconcile(self, tool: str, args: _Obj, op_id: str) -> Reconciliation:
        """The serving section's reconciliation of `tool`."""
        return await self._port(tool).reconcile(tool, args, op_id)

    async def read_back(self, tool: str, args: _Obj) -> Envelope | None:
        """The serving section's read-back of `tool`."""
        return await self._port(tool).read_back(tool, args)

    async def preview(self, tool: str, args: _Obj) -> Preview:
        """The serving section's preview of `tool`."""
        return await self._port(tool).preview(tool, args)


class RoutedHostPort:
    """Hosts of several sections, routed by `host_key` where the protocol carries one, else by model key."""

    def __init__(
        self,
        sections: Mapping[str, tuple[HostPort, str]],
        model_sections: Mapping[str, str],
        *,
        servers: Mapping[str, ServerConfig] | None = None,
    ) -> None:
        """Hold each section's port by section name and by `host_key`, and the model-to-section map.

        `servers` is every section of the run (`config.servers`), kept so `preflight` can refuse a
        `min_server_builds` key matching two sections before any child is called; `None` (direct
        unit callers) skips that check.

        Raises:
            ValueError: two sections carry the same `host_key`, or `model_sections` names no section.
        """
        self._servers: Mapping[str, ServerConfig] | None = dict(servers) if servers is not None else None
        self._ports: dict[str, HostPort] = {}
        self._by_host_key: dict[str, HostPort] = {}
        host_key_section: dict[str, str] = {}
        for section, (port, host_key) in sections.items():
            self._ports[section] = port
            if host_key in host_key_section:
                raise ValueError(
                    f"host key {host_key!r} is served by both sections {host_key_section[host_key]!r} and {section!r}"
                )
            host_key_section[host_key] = section
            self._by_host_key[host_key] = port
        self._model_sections = dict(model_sections)
        for model_key, section in self._model_sections.items():
            if section not in self._ports:
                names = ", ".join(self._ports) or "none"
                raise ValueError(
                    f"model {model_key!r} is routed to section {section!r}, which is not one of the sections ({names})"
                )

    def _host_port(self, host_key: str) -> HostPort:
        """The section with `host_key`; `ContractError` `NOT_FOUND` for an unknown host key."""
        port = self._by_host_key.get(host_key)
        if port is None:
            raise ContractError(
                ErrorCode.NOT_FOUND, f"host key {host_key!r} is not served by any section", field="host_key"
            )
        return port

    def _model_port(self, model_key: str) -> HostPort:
        """The section owning `model_key`; an unmapped model is a `NotImplementedGap` naming the proposal."""
        section = self._model_sections.get(model_key)
        if section is None:
            raise NotImplementedGap(
                f"routing model {model_key!r} across server sections needs the owner decision of {_PROPOSAL}"
            )
        return self._ports[section]

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        """Every section's preflight with the same `min_builds`, concatenated in section order.

        A `min_server_builds` key matching two sections of the run is refused before any child
        port is called (each child's single-section manager would otherwise never see ambiguity).
        """
        if self._servers is not None:
            _refuse_ambiguous_min_builds(min_builds, self._servers)
        checks: list[ServerCheck] = []
        for port in self._ports.values():
            checks.extend(await port.preflight(min_builds))
        return checks

    async def acquire(self, host_key: str) -> HostLease:
        """Lease the section with `host_key`."""
        return await self._host_port(host_key).acquire(host_key)

    async def release(self, lease: HostLease) -> None:
        """Release `lease` on the section with its `host_key`."""
        await self._host_port(lease.host_key).release(lease)

    def session_epoch(self, host_key: str) -> int:
        """The session epoch of the section with `host_key`."""
        return self._host_port(host_key).session_epoch(host_key)

    async def locate(self, model_key: str) -> HostInstance | None:
        """The bound instance of `model_key` on its section."""
        return await self._model_port(model_key).locate(model_key)

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        """The state of `model_key` on its section."""
        return await self._model_port(model_key).model_state(model_key, instance_id)

    async def check_model(self, model_key: str) -> Envelope:
        """The model check of `model_key` on its section."""
        return await self._model_port(model_key).check_model(model_key)

    async def save(self, model_key: str, role: str) -> SavedModel:
        """Save `model_key` on its section."""
        return await self._model_port(model_key).save(model_key, role)

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        """The units of `model_key` on its section."""
        return await self._model_port(model_key).read_units(model_key, instance_id)

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Copy `model_key` on its section."""
        return await self._model_port(model_key).working_copy(model_key, folder)

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Open `saved` for `model_key` on its section."""
        return await self._model_port(model_key).restore(model_key, saved)

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        """The files of `model_key` on its section."""
        return self._model_port(model_key).model_files(model_key)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        """The instances the section with `host_key` started."""
        return await self._host_port(host_key).started_instances(host_key)

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        """Close the given instances on the section with `host_key`."""
        await self._host_port(host_key).close_started(host_key, instances)
