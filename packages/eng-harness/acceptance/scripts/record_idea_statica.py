"""Record a session with the real idea-statica-mcp server on a COPY of a model (owner only; spec 0020 section 4.12).

    uv run python acceptance/scripts/record_idea_statica.py --config harness.toml \
        --model D:/copies/copy.ideaCon --calculate

Starts the configured idea-statica-mcp server, reads the server info and the closed model status, opens
the copy, and reads the open status and the load effects as stored in the copy (the script writes no loads;
what it records is the copy's own model). With `--calculate` it also runs the calculation on the copy as
stored and reads the check results and the model check. Probed refusals are recorded either way: a second
open while one project is open (`CONFLICT`), a check-results read before the calculation (`analysis_current`
precondition), and a save without `confirm` (`CONFIRMATION_REQUIRED`). The save (confirmed) and the close
go through the server on the copy. Everything goes through record mode into
`acceptance/recordings/idea-statica-mcp-<build>/`; read acceptance/recordings/README.md before committing it.
Exit code 0: recorded; 1: the server refused a step (the recording is written anyway); 2: usage.
"""

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.stdio import get_default_environment

from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.servers import (
    ConfigError,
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


class RefusedError(Exception):
    """The server answered a step with an error reply (it has been recorded by then)."""


async def _body(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = await client.call_tool(tool, arguments)
    if (body := reply_body(reply)) is None or reply.is_error:
        raise RefusedError(f"{tool}: {body}")
    return body


async def _probe(client: Client, tool: str, arguments: dict[str, Any]) -> None:
    """A refusal the contract tests pin: recorded either way, never fatal to the session."""
    try:
        await _body(client, tool, arguments)
    except RefusedError:
        return


async def _session(client: Client, model: Path, *, calculate: bool) -> None:
    await client.list_tools()
    await _body(client, "idea_get_server_info", {})
    await _body(client, "idea_get_model_status", {})
    await _body(client, "idea_open_project", {"path": str(model)})
    opened = True
    try:
        await _body(client, "idea_get_model_status", {})
        await _probe(client, "idea_open_project", {"path": str(model)})  # already open: CONFLICT
        await _probe(client, "idea_get_check_results", {})  # stale results: analysis_current precondition
        await _body(client, "idea_list_load_effects", {})
        if calculate:
            await _body(client, "idea_run_calculation", {"wait": True})
            await _body(client, "idea_get_model_status", {})
            await _body(client, "idea_get_check_results", {})
        await _body(client, "idea_check_model", {})
        await _probe(client, "idea_save_project", {})  # no confirm: CONFIRMATION_REQUIRED
        await _body(client, "idea_save_project", {"confirm": True, "op_id": "record-save-1"})
    finally:  # the project this script opened is closed, whatever happened after the open
        if opened:
            await client.call_tool("idea_close_project", {"confirm": True})
    await _body(client, "idea_get_model_status", {})


async def record(server: ServerConfig, model: Path, out: Path, run_dir: Path, *, calculate: bool = False) -> Path:
    """Record one session on the copy `model` into a folder under `out`; `RefusedError` after writing it."""
    role_name, role = next(iter(server.roles.items()))
    commit, lock = server.build.server_commit or "", server.build.uv_lock_sha256 or ""
    if server.route is None:  # unreachable: the section validator requires the route
        raise ConfigError("route", "the idea-statica-mcp section names no route")
    build = f"{commit[:12]}+{lock[:12]}"
    folder = out / f"{server.adapter}-{build}"
    spec = LaunchSpec(
        argv=launch_argv(server, server.host_key, role_name, role, run_dir),
        env={**get_default_environment(), **server.env}, cwd=run_dir,
        stderr_path=run_dir / "servers" / f"{server.host_key}-{role_name}.stderr.log", job=JobPolicy.SERVER,
    )  # fmt: skip
    allowlist = idea_statica_mcp_allowlist(server.route)
    recording = Recording(folder, run_dir, adapter=server.adapter, build=build, tool_names=allowlist.tool_names)
    transport = RecordMode(
        ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=server.shutdown_grace_s),
        recording,
    )
    refusal: RefusedError | None = None
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=None) as client:
        try:
            await _session(client, model, calculate=calculate)
        except RefusedError as error:  # raised again outside the client, whose task group would wrap it
            refusal = error
    if refusal is not None:
        raise refusal
    return folder


def main(argv: list[str] | None = None) -> int:
    """The command line; see the module text."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("harness.toml"))
    parser.add_argument("--model", type=Path, required=True, help="a COPY of the model to open")
    parser.add_argument("--out", type=Path, default=Path("acceptance/recordings"))
    parser.add_argument("--run-dir", type=Path, help="keeps the name mapping (default: a new temporary folder)")
    parser.add_argument("--calculate", action="store_true", help="also run the calculation and read the check results")
    args = parser.parse_args(argv)
    servers = [s for s in load_servers_config(args.config).servers.values() if s.adapter == "idea-statica-mcp"]
    server = servers[0] if servers else None
    if server is None or not args.model.is_file():
        parser.error("no idea-statica-mcp server in the configuration, or the model copy was not found")
    if server.route == "rest" and "define" not in {toolset.casefold() for toolset in server.toolsets}:
        # Without `define` the server lists 39 of the route's 44 served tools, and the recording's
        # fingerprint cannot be the route allowlist's (spec 0020 section 4.4).
        parser.error("the idea-statica-mcp server section must enable the define toolset for this scenario")
    run_dir = args.run_dir or Path(tempfile.mkdtemp(prefix="record-idea-statica-"))
    try:
        folder = anyio.run(lambda: record(server, args.model, args.out, run_dir, calculate=args.calculate))
    except RefusedError as refusal:
        sys.stderr.write(f"refused: {refusal} (the recording was written)\n")
        return 1
    sys.stdout.write(f"recorded {folder}; name mapping in {run_dir}; review the files before committing them\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
