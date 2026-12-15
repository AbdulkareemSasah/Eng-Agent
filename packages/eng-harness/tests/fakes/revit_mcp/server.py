"""Synthetic revit-mcp server: a test double, never packaged (spec 0019 section 4.13, ADR-0037 item 3).

Run as a script over stdio. The tool list is generated from ``schemas.json`` (the documented input
schemas of the 31 allowlisted ``revit_*`` tools at the pinned commit, with the toolset, server
timeout class, output kind and annotations each tool is listed with). Replies follow the
revit-mcp envelope shape: a success envelope (``ok``, ``kind``, ``summary``, ``data``,
``complete``, ``warnings``, ``provenance`` with ``host`` carrying program, version, pid,
``model_id`` and ``model_revision``) as both ``structuredContent`` and one JSON text block, and
``isError`` with the failure envelope on failure.

T2 scope: only ``tools/list`` and the two documented replies ``revit_get_server_info`` and
``revit_get_model_status`` are served; every other allowlisted tool is refused with
``INVALID_ARGUMENT`` until a later task wires it. The fake imports no revit-mcp code: every reply
shape above is written fresh from the documented replies. Documented deviations from the live
server: the fake reports its own fixed instance (pid 4242, channel ``revit-mcp-4242``,
``model_id`` ``mdl_fake0001``) where the live server stamps ``mdl_<ULID>`` for the bound Revit
instance; ``capabilities`` is empty; the envelope timestamp and duration are fixed.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

SCHEMAS = json.loads((Path(__file__).resolve().parent / "schemas.json").read_text())
TOOLS: dict[str, dict[str, Any]] = {t["name"]: t["input_schema"] for t in SCHEMAS["tools"]}
META: dict[str, dict[str, Any]] = {
    t["name"]: {
        "timeout_class": t["timeout_class"],
        "toolset": t["toolset"],
        "outputKind": t["output_kind"],
    }
    for t in SCHEMAS["tools"]
}
DESCRIPTIONS: dict[str, str] = {t["name"]: t["description"] for t in SCHEMAS["tools"]}
ANNOTATIONS: dict[str, dict[str, bool]] = {t["name"]: t["annotations"] for t in SCHEMAS["tools"]}

PID = 4242  # the bound instance; the fake serves one instance with no target (spec 0019 section 4.2)
PROGRAM = "Revit"
HOST_VERSION = "2026"  # the fake host version reported in provenance and status
SERVER_VERSION = "1.0.0rc1"  # the server version at the pinned commit
STARTED_AT = "2026-01-01T00:00:00.000Z"  # the fake reports a fixed envelope timestamp
# The six toolsets the allowlist section enables (spec 0019 section 4.4).
TOOLSETS = ("core", "read", "structure_read", "families", "file", "edit")
MODEL_ID = "mdl_fake0001"  # the live server stamps mdl_<ULID>; the fake stamps a fixed id
MODEL_REVISION = 41
DOCUMENT = "tower.rvt"


def _host() -> dict[str, Any]:
    """The provenance host block of the documented replies."""
    return {
        "program": PROGRAM,
        "version": HOST_VERSION,
        "pid": PID,
        "addin_version": "1.0.0.0",
        "document": DOCUMENT,
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
    }


def _success(tool: str, summary: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """One documented success envelope (``revit.<suffix>/1`` kind from ``schemas.json``)."""
    return {
        "ok": True,
        "kind": META[tool]["outputKind"],
        "summary": summary,
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": f"revit-mcp/{tool}",
            "tool_version": SERVER_VERSION,
            "host": _host(),
            "started_at": STARTED_AT,
            "duration_ms": 30,
        },
    }


def _failure(tool: str, code: str, message: str) -> dict[str, Any]:
    """One documented failure envelope for a tool the T2 fake does not serve yet."""
    return {"ok": False, "error": {"code": code, "message": message, "retryable": False}}


def _server_info() -> dict[str, Any]:
    """The documented ``revit_get_server_info`` reply over the fixed fake instance."""
    data = {
        "server_version": SERVER_VERSION,
        "protocol_version": "1",
        "toolsets": list(TOOLSETS),
        "connected": True,
        "instances": [
            {
                "pid": PID,
                "revit_year": 2026,
                "addin_version": "1.0.0.0",
                "channel": f"revit-mcp-{PID}",
                "documents": [],
            }
        ],
        "capabilities": {},
        "plans_count": 0,
    }
    return _success("revit_get_server_info", {"count": 1}, data)


def _model_status() -> dict[str, Any]:
    """The documented ``revit_get_model_status`` reply over the fixed fake document."""
    data = {
        "connected": True,
        "model_id": MODEL_ID,
        "document": DOCUMENT,
        "path": "C:\\models\\tower.rvt",
        "model_revision": MODEL_REVISION,
        "dirty": False,
        "workshared": False,
    }
    return _success("revit_get_model_status", {"count": 1}, data)


def _reply(body: dict[str, Any], *, error: bool) -> types.CallToolResult:
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=error,
    )


async def on_list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    """Serve the tool list generated from ``schemas.json``."""
    del ctx, params
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=name,
                description=DESCRIPTIONS[name],
                input_schema=TOOLS[name],
                annotations=types.ToolAnnotations(
                    read_only_hint=ANNOTATIONS[name]["read_only_hint"],
                    destructive_hint=ANNOTATIONS[name]["destructive_hint"],
                    idempotent_hint=ANNOTATIONS[name]["idempotent_hint"],
                    open_world_hint=ANNOTATIONS[name]["open_world_hint"],
                ),
                _meta=META[name],
            )
            for name in TOOLS
        ]
    )


async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    """Answer the two documented replies; refuse every other tool until a later task wires it."""
    del ctx
    if params.name == "revit_get_server_info":
        return _reply(_server_info(), error=False)
    if params.name == "revit_get_model_status":
        return _reply(_model_status(), error=False)
    if params.name not in TOOLS:
        return _reply(
            _failure(params.name, "INVALID_ARGUMENT", f"unknown tool {params.name!r}"),
            error=True,
        )
    return _reply(
        _failure(
            params.name,
            "INVALID_ARGUMENT",
            f"{params.name} is not served by the synthetic fake yet (plan 0019 T2 serves only "
            "revit_get_server_info and revit_get_model_status)",
        ),
        error=True,
    )


async def main() -> None:
    """Serve over stdio until the client closes the pipe."""
    server: Server[Any] = Server("revit-mcp-fake", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
