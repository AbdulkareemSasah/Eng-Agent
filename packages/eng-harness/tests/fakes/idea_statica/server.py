"""Stateful stdio fake from the documented IDEA reply models.

Envelope: idea-statica-mcp@5c154b5:src/idea_statica_mcp/kinds/envelope.py:99-110.
Info/status/check: idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/core.py:70-94,165-194,251-269.
Session: idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/file.py:159-175,726-737.
Load write/read: idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/edit.py:160-205,
idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/_write_common.py:34-45,
idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/read.py:226-242,828-839.
Calculation/results: idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/analysis.py:81-99,
idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/results.py:195-204. Fixture quantities and IDs are sentinels.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

TOOLS = {x["name"]: x for x in json.loads((Path(__file__).parent / "schemas.json").read_text())["tools"]}
MODEL_ID = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
SERVER_INFO: dict[str, Any] = {
    "server_name": "idea-statica-mcp",
    "server_version": "test",
    "python_version": "test",
    "host_mode": "auto",
    "enabled_toolsets": ["core", "file", "read", "results"],
    "backend": "none",
    "selected_version": None,
    "verified": False,
    "discovered_versions": [],
    "capabilities": {},
    "license": "unknown",
}


class State:
    """One session, canonical load rows, and calculation currency."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.path: str | None = None
        self.model_id: str | None = None
        self.revision = 0
        self.dirty = self.analysis = False
        self.loads: list[dict[str, Any]] = []

    def host(self) -> dict[str, Any]:
        return {
            "backend": "legacy21" if self.path else "none",
            "version": "21" if self.path else None,
            "project_path": self.path,
            "model_id": self.model_id,
            "model_revision": self.revision if self.path else None,
        }

    def envelope(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "kind": TOOLS[name]["output_kind"],
            "summary": {},
            "data": data,
            "complete": True,
            "warnings": [],
            "provenance": {
                "tool": name,
                "tool_version": "test",
                "host": self.host(),
                "started_at": "test",
                "duration_ms": 0,
            },
        }

    def status(self) -> dict[str, Any]:
        return {
            "is_open": self.path is not None,
            "original_path": self.path,
            "working_copy_path": self.path,
            "dirty": self.dirty,
            "analysis_current": self.analysis,
            "backend": "legacy21" if self.path else "none",
            "version": "21" if self.path else None,
            "model_id": self.model_id,
            "model_revision": self.revision if self.path else None,
            "outside_change_detected": False,
        }

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any]
        if name == "idea_get_server_info":
            data = SERVER_INFO
        elif name == "idea_get_model_status":
            data = self.status()
        elif name == "idea_open_project":
            self.path, self.model_id, self.revision = str(args["path"]), MODEL_ID, 0
            self.dirty = self.analysis = False
            self.loads = []
            data = {
                "model_id": MODEL_ID,
                "model_revision": 0,
                "original_path": self.path,
                "working_copy_path": self.path,
                "project_name": "synthetic",
                "design_code": "synthetic",
                "connections": [],
                "dirty": False,
                "analysis_current": False,
            }
        elif name == "idea_set_load_effects":
            self.loads.extend(dict(x) for x in args["items"])
            self.revision += 1
            self.dirty, self.analysis = True, False
            data = {
                "op_id": args["op_id"],
                "dry_run": False,
                "replayed": False,
                "model_revision": self.revision,
                "dirty": True,
                "change_set": {},
                "host_ids": [],
            }
        elif name == "idea_list_load_effects":
            items = [
                {
                    "name": x["load_effect_name"],
                    "id": None,
                    "active": True,
                    "segments": [
                        {
                            "member_id": x["member_id"],
                            "position": x["position"],
                            "nx_kN": x["n_kN"],
                            "vy_kN": x["qy_kN"],
                            "vz_kN": x["qz_kN"],
                            "mx_kNm": x["mx_kNm"],
                            "my_kNm": x["my_kNm"],
                            "mz_kNm": x["mz_kNm"],
                        }
                    ],
                    "connection_id": x["connection_id"],
                    "connection_name": "synthetic-connection",
                    "segment_count": 1,
                }
                for x in self.loads
            ]
            offset, limit = int(args.get("offset", 0)), int(args.get("limit", 200))
            data = {
                "items": items[offset : offset + limit],
                "total": len(items),
                "offset": offset,
                "limit": limit,
                "has_more": offset + limit < len(items),
            }
        elif name == "idea_run_calculation":
            self.analysis = True
            data = {
                "status": "completed",
                "completed": True,
                "analysis_current": True,
                "connections": [],
                "pending_connections": [],
            }
        elif name == "idea_get_check_results":
            data = {"items": [], "connections": [], "kernel_messages": []}
        elif name == "idea_check_model":
            self.dirty = False
            data = {"issues": [], "not_evaluated": [], "checked_connections": 0, "dirty_cleared": True}
        elif name == "idea_close_project":
            data = {
                "closed": True,
                "model_id": self.model_id,
                "original_path": self.path,
                "was_dirty": self.dirty,
                "close_path": None,
            }
        else:
            raise ValueError(f"Unknown synthetic tool: {name}")
        reply = self.envelope(name, data)
        if name == "idea_close_project":
            self.reset()
        return reply


STATE = State()


async def on_list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    del ctx, params
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=n,
                description=f"Documented IDEA StatiCa {n} shape.",
                input_schema=t["input_schema"],
                output_schema=t["output_schema"],
            )
            for n, t in TOOLS.items()
        ]
    )


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    del ctx
    body = STATE.call(params.name, dict(params.arguments or {}))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(body, separators=(",", ":")))],
        structured_content=body,
        is_error=False,
    )


async def main() -> None:
    server: Server[Any] = Server("idea-statica-fake", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
