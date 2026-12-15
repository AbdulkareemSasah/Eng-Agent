"""Record a read-only session with the owner's revit-mcp server (owner only; spec 0019 section 4.13, AC26).

    uv run python acceptance/scripts/record_revit_mcp.py --config harness.toml

The configured `[servers.revit]` section (adapter `revit-mcp`) is started in attach mode through the
harness argv (`--host-mode attach`, plus `--host-instance` when the section sets one): the server binds
the owner's already-running Revit instance. This script never starts, exits or closes Revit, and it
never opens, saves or writes a document: it lists the tools, reads the server info and model status
(the bound instance pid and document identity), the levels, grids, structural columns and framing,
the family types, worksets and model warnings, runs `revit_check_model`, reads the change records,
reconciles one never-journaled `op_id` (a read), and records one refused read as error-path evidence.
Open the model copy you want recorded in Revit first; the recording captures the document that is
active in that instance. Everything goes through record mode (titles, paths and user names dropped;
`model_id` and `op_id` values replaced by stable placeholders) into
`acceptance/recordings/revit-mcp-<build>/`; read acceptance/recordings/README.md before committing it.
Exit code 0: recorded; 1: the server refused a step (the recording is written anyway); 2: usage.
"""

import argparse
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.stdio import get_default_environment

from eng_harness.adapters.revit import revit_mcp_allowlist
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

_MISSING_TYPE = {"unique_id": "type-recorded-missing"}  # the refused read below names a type that cannot exist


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


async def _session(client: Client) -> None:
    page = await client.list_tools()
    while page.next_cursor is not None:
        page = await client.list_tools(cursor=page.next_cursor)
    await _body(client, "revit_get_server_info", {})
    await _body(client, "revit_get_model_status", {})

    async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await _body(client, tool, arguments)

    for tool in (
        "revit_list_levels",
        "revit_list_grids",
        "revit_list_structural_columns",
        "revit_list_structural_framing",
        "revit_list_family_types",
        "revit_list_worksets",
    ):
        await _paged(call, tool, {})
    await call("revit_get_model_warnings", {})
    await call("revit_check_model", {})
    await _paged(call, "revit_list_change_records", {})
    await call("revit_get_change_impact", {})
    # A never-journaled op settles as not_applied (a read); it is the reconcile evidence.
    await call("revit_reconcile_operation", {"op_id": f"record-{uuid.uuid4().hex}"})
    # The refused read is the error-path evidence; it is recorded either way.
    with suppress(RefusedError):
        await call("revit_get_type_parameters", {"type": _MISSING_TYPE})


async def record(server: ServerConfig, out: Path, run_dir: Path) -> Path:
    """Record one attach-mode session into a folder under `out`; `RefusedError` after writing it."""
    if server.adapter != "revit-mcp":
        raise RefusedError(f"the record scenario serves revit-mcp sections, not {server.adapter!r}")
    role_name, role = next(iter(server.roles.items()))
    commit, lock = server.build.server_commit or "", server.build.uv_lock_sha256 or ""
    build = f"{commit[:12]}+{lock[:12]}"
    folder = out / f"{server.adapter}-{build}"
    spec = LaunchSpec(
        argv=launch_argv(server, server.host_key, role_name, role, run_dir),
        env={**get_default_environment(), **server.env}, cwd=run_dir,
        stderr_path=run_dir / "servers" / f"{server.host_key}-{role_name}.stderr.log", job=JobPolicy.SERVER,
    )  # fmt: skip
    allowlist = revit_mcp_allowlist()
    # Spec 0019 section 4.13: titles, paths and user names are dropped, and `model_id`/`op_id`
    # values become stable placeholders so recorded requests still match on replay.
    recording = Recording(
        folder, run_dir, adapter=server.adapter, build=build, tool_names=allowlist.tool_names, sanitize_ids=True
    )  # fmt: skip
    transport = RecordMode(
        ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=server.shutdown_grace_s),
        recording,
    )
    refusal: RefusedError | None = None
    backstop = role.call_timeout_s + server.client_grace_s
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=backstop) as client:
        try:
            await _session(client)
        except RefusedError as error:  # raised again outside the client, whose task group would wrap it
            refusal = error
    if refusal is not None:
        raise refusal
    return folder


def main(argv: list[str] | None = None) -> int:
    """The command line; see the module text."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("harness.toml"))
    parser.add_argument("--out", type=Path, default=Path("acceptance/recordings"))
    parser.add_argument("--run-dir", type=Path, help="keeps the name mapping (default: a new temporary folder)")
    args = parser.parse_args(argv)
    servers = [s for s in load_servers_config(args.config).servers.values() if s.adapter == "revit-mcp"]
    server = servers[0] if servers else None
    if server is None:
        parser.error("no revit-mcp server in the configuration; open the model in your running Revit first")
    run_dir = args.run_dir or Path(tempfile.mkdtemp(prefix="record-revit-mcp-"))
    try:
        folder = anyio.run(lambda: record(server, args.out, run_dir))
    except RefusedError as refusal:
        sys.stderr.write(f"refused: {refusal} (the recording was written)\n")
        return 1
    sys.stdout.write(f"recorded {folder}; name mapping in {run_dir}; review the files before committing them\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
