"""The tool catalogs of the platform's own MCP servers, read from ``data/tool_catalog.json``.

The file is generated from each server repository's ``docs/tools.md`` (for revit-mcp, from its tool definitions for
read or write), at the commit it names. It is demo data: once linked, the interface shows the tool list the server
reports when it is tested, and this file only tells which toolset a tool belongs to when the server does not say.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from importlib import resources


@dataclass(frozen=True)
class CatalogTool:
    name: str
    toolset: str
    read: bool
    destructive: bool
    description: str


@dataclass(frozen=True)
class ServerCatalog:
    server: str
    commit: str
    program: str
    default_toolsets: tuple[str, ...]
    tools: tuple[CatalogTool, ...]

    @property
    def toolsets(self) -> tuple[str, ...]:
        """Every toolset, ``core`` first, the rest in name order."""
        names = sorted({t.toolset for t in self.tools})
        return tuple(sorted(names, key=lambda n: (n != "core", n)))

    def in_toolsets(self, toolsets: tuple[str, ...]) -> tuple[CatalogTool, ...]:
        """The tools a server lists with these toolsets enabled; ``core`` is always on."""
        on = {"core", *toolsets}
        return tuple(t for t in self.tools if t.toolset in on)

    def count(self, toolset: str) -> int:
        return sum(1 for t in self.tools if t.toolset == toolset)


@cache
def catalogs() -> dict[str, ServerCatalog]:
    raw = json.loads(resources.files("eng_ui").joinpath("data/tool_catalog.json").read_text(encoding="utf-8"))
    out: dict[str, ServerCatalog] = {}
    for server, entry in raw["servers"].items():
        tools = tuple(
            CatalogTool(name, toolset, bool(read), bool(destructive), description)
            for name, toolset, read, destructive, description in entry["tools"]
        )
        out[server] = ServerCatalog(server, entry["commit"], entry["program"], tuple(entry["default_toolsets"]), tools)
    return out


def catalog(server: str) -> ServerCatalog | None:
    return catalogs().get(server)


def tool_count() -> int:
    return sum(len(c.tools) for c in catalogs().values())
