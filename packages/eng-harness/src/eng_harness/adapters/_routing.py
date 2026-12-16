"""Routed tool and host ports over several server sections (docs/build/proposals/multi-server-runs.md).

Purpose: one `ToolPort` and one `HostPort` that fan out to the per-section ports: a tool goes to the one section
whose allowlist or profile serves it, a host-keyed call goes to the section with that `host_key`, and a
model-keyed call goes to the section the model-to-section map names. Approval and path gates stay inside each
section's own port, so every argument passes through unchanged. Not here: wiring into `build_ports`, which still
refuses several sections until the owner chooses how they are assembled.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eng_contract.envelope import Envelope
from eng_contract.errors import ContractError, ErrorCode
from pydantic import JsonValue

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

__all__ = ["RoutedHostPort", "RoutedToolPort"]

_Obj = Mapping[str, JsonValue]
_PROPOSAL = "docs/build/proposals/multi-server-runs.md"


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

    def __init__(self, sections: Mapping[str, tuple[HostPort, str]], model_sections: Mapping[str, str]) -> None:
        """Hold each section's port by section name and by `host_key`, and the model-to-section map.

        Raises:
            ValueError: two sections carry the same `host_key`, or `model_sections` names no section.
        """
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
        """Every section's preflight with the same `min_builds`, concatenated in section order."""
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
