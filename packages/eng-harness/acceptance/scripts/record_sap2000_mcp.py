"""Record a session with the real sap2000-mcp server on a COPY of a model (owner only; spec 0018 section 4.9).

    uv run python acceptance/scripts/record_sap2000_mcp.py --config harness.toml --model D:/copies/copy.SDB

Starts the configured sap2000-mcp server in launch mode, opens the copy, reads the model status and
the load cases, selects every case and runs the analysis (it locks the copy), reads the status, the
Table Information catalog with every table's fields, and the rows of the declared table keys, then
closes the model. One refused read of an unknown table is recorded too, as the error-path evidence.
Everything goes through record mode into `acceptance/recordings/sap2000-mcp-<build>/`; read
acceptance/recordings/README.md before committing it.
Exit code 0: recorded; 1: the server refused a step (the recording is written anyway); 2: usage.
"""

import argparse
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.stdio import get_default_environment

from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.adapters.sap2000_mcp._tables import DECLARED_TABLES
from eng_harness.servers import (
    Recording,
    RecordMode,
    ServerConfig,
    load_servers_config,
    platform_inspector,
    platform_launcher,
)
from eng_harness.servers._launch_args import launch_argv
from eng_harness.servers._launcher import JobPolicy, LaunchSpec
from eng_harness.servers._session import reply_body
from eng_harness.servers._transport import ProcessTransport

_UNKNOWN_TABLE = "No Such Table"  # the refused read below names a table the server cannot hold


class RefusedError(Exception):
    """The server answered a step with an error reply (it has been recorded by then)."""


async def _body(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = await client.call_tool(tool, arguments)
    if (body := reply_body(reply)) is None or reply.is_error:
        raise RefusedError(f"{tool}: {body}")
    return body


async def _paged(
    call: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]], tool: str, arguments: dict[str, Any]
) -> list[dict[str, Any]]:
    """Every page of a paged list tool (the record covers short pages, not the adapter's limit)."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        body = await call(tool, {**arguments, "offset": offset, "limit": 200})
        items = body["data"]["items"]
        rows.extend(item for item in items if isinstance(item, dict))
        if len(items) < 200:
            return rows
        offset += len(items)


def _server_toolsets(args: Sequence[str]) -> list[str]:
    """The `--toolsets` value of the server arguments, split on commas (empty when the flag is absent)."""
    if "--toolsets" not in args:
        return []
    flag = args.index("--toolsets")
    return args[flag + 1].split(",") if flag + 1 < len(args) else []


async def _session(client: Client, model: Path) -> None:
    await client.list_tools()
    await _body(client, "sap_get_server_info", {})
    await _body(client, "sap_get_model_status", {})

    async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await _body(client, tool, arguments)

    opened = False
    try:
        await call("sap_open_model", {"path": str(model), "confirm": True})
        opened = True
        cases = [
            str(row["name"])
            for row in await _paged(call, "sap_list_load_cases", {})
            if isinstance(row.get("name"), str)
        ]
        if cases:
            await call(
                "sap_set_run_cases",
                {"op_id": uuid.uuid4().hex, "items": [{"case": name, "run": True} for name in cases]},
            )
            await call("sap_run_analysis", {"op_id": uuid.uuid4().hex, "wait": True})
            await call("sap_get_analysis_status", {})
        keys = [
            str(entry["key"])
            for entry in await _paged(call, "sap_list_tables", {})
            if isinstance(entry.get("key"), str)
        ]
        for key in keys:
            await _paged(call, "sap_get_table_fields", {"table_key": key})
        for key in keys:
            if key in DECLARED_TABLES:
                await _paged(call, "sap_read_table", {"table_key": key})
        # The refused read is the error-path evidence; it is recorded either way.
        with suppress(RefusedError):
            await call("sap_read_table", {"table_key": _UNKNOWN_TABLE})
    finally:  # the instance this script launched is closed, whatever happened after the open
        if opened:
            await client.call_tool("sap_close_model", {"confirm": True})


async def record(server: ServerConfig, model: Path, out: Path, run_dir: Path) -> Path:
    """Record one session on the copy `model` into a folder under `out`."""
    role_name, role = next(iter(server.roles.items()))
    commit, lock = server.build.server_commit or "", server.build.uv_lock_sha256 or ""
    build = f"{commit[:12]}+{lock[:12]}"
    folder = out / f"{server.adapter}-{build}"
    spec = LaunchSpec(
        argv=launch_argv(server, server.host_key, role_name, role, run_dir),
        env={**get_default_environment(), **server.env}, cwd=run_dir,
        stderr_path=run_dir / "servers" / f"{server.host_key}-{role_name}.stderr.log", job=JobPolicy.SERVER,
    )  # fmt: skip
    allowlist = sap2000_mcp_allowlist()
    # Table titles are program vocabulary, not document titles (spec 0018 section 4.9): record them verbatim.
    recording = Recording(
        folder, run_dir, adapter=server.adapter, build=build, tool_names=allowlist.tool_names,
        sanitize_titles=False,
    )  # fmt: skip
    transport = RecordMode(
        ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=server.shutdown_grace_s),
        recording,
    )
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=None) as client:
        await _session(client, model)
    return folder


def main(argv: list[str] | None = None) -> int:
    """The command line; see the module text."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("harness.toml"))
    parser.add_argument("--model", type=Path, required=True, help="a COPY of the model to open")
    parser.add_argument("--out", type=Path, default=Path("acceptance/recordings"))
    parser.add_argument("--run-dir", type=Path, help="keeps the name mapping (default: a new temporary folder)")
    args = parser.parse_args(argv)
    servers = [s for s in load_servers_config(args.config).servers.values() if s.adapter == "sap2000-mcp"]
    server = servers[0] if servers else None
    if server is None or not args.model.is_file():
        parser.error("no sap2000-mcp server in the configuration, or the model copy was not found")
    if "tables" not in _server_toolsets(server.args):
        parser.error("the sap2000-mcp server section must enable the tables toolset for this scenario")
    run_dir = args.run_dir or Path(tempfile.mkdtemp(prefix="record-sap2000-mcp-"))
    try:
        folder = anyio.run(lambda: record(server, args.model, args.out, run_dir))
    except RefusedError as refusal:
        sys.stderr.write(f"refused: {refusal} (the recording was written)\n")
        return 1
    sys.stdout.write(f"recorded {folder}; name mapping in {run_dir}; review the files before committing them\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
