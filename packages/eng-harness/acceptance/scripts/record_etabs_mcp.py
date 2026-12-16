"""Record a session with the real etabs-mcp server on a COPY of a model (owner only; spec 0016 §4.9).

    uv run python acceptance/scripts/record_etabs_mcp.py --config harness.toml --model D:/copies/copy.EDB

The `harness.toml` etabs-mcp section's `args` must carry the three server timeouts and
`--include-unverified` (`"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200",
"--include-unverified"`, spec 0016 section 4.2); without them the configuration is refused at load.

Starts the configured etabs-mcp server, opens the copy, reads the model state as the adapter does
(`EtabsStateReader`), checks the model, saves with confirmation, and with `--analysis` runs the
analysis (it locks the copy) and reads the status and the steel design results. Every probed refusal
(a save without confirm, reactions before the analysis, an analysis without `confirm_save`) is
recorded as the adapter's contract tests expect it. Everything goes through record mode into
`acceptance/recordings/etabs-mcp-<build>/`; read acceptance/recordings/README.md before committing it.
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

from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
from eng_harness.adapters.etabs_mcp._state import EtabsStateReader
from eng_harness.servers import (
    CallEffect,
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


async def _dump(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The dumped `tools/call` result; an error reply is a `RefusedError` (recorded by then)."""
    reply = await client.call_tool(tool, arguments)
    if reply.is_error:
        raise RefusedError(f"{tool}: {reply_body(reply)}")
    return reply.model_dump(mode="json", by_alias=True, exclude_none=True)


async def _probe(client: Client, tool: str, arguments: dict[str, Any]) -> None:
    """A refusal the contract tests pin: recorded either way, never fatal to the session."""
    try:
        await _body(client, tool, arguments)
    except RefusedError:
        return


async def _selection(client: Client, cases: list[str], combos: list[str]) -> tuple[list[str], list[str]]:
    """The owner's selection, or the model's first case and combination when none was named.

    The results readers refuse an empty selection, so an unnamed selection reads what the model
    names. A reply without a usable item list is a `RefusedError`, never a silent default.
    """
    if cases or combos:
        return list(cases), list(combos)
    first: list[str] = []
    for tool in ("etabs_list_load_cases", "etabs_list_load_combinations"):
        body = await _body(client, tool, {})
        data = body.get("data")
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise RefusedError(f"{tool}: the reply has no item list (reply keys: {sorted(body)})")
        for row in items:
            if isinstance(row, dict) and isinstance(row.get("name"), str):
                first.append(row["name"])
                break
    if not first:
        raise RefusedError("the model names no load case or combination to read")
    return first[:1], first[1:2]


async def _session(client: Client, model: Path, *, analysis: bool, cases: list[str], combos: list[str]) -> None:
    await client.list_tools()
    await _body(client, "etabs_get_server_info", {})
    await _body(client, "etabs_get_model_status", {})
    await _body(client, "etabs_open_model", {"path": str(model)})

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        return await _dump(client, tool, arguments)

    await EtabsStateReader(call=call).read()
    await _body(client, "etabs_check_model", {})
    await _probe(client, "etabs_save_model", {"op_id": "record-1"})  # no confirm: CONFIRMATION_REQUIRED
    await _body(client, "etabs_save_model", {"op_id": "record-2", "confirm": True})
    if not analysis:
        return
    read_cases, read_combos = await _selection(client, cases, combos)
    await _probe(client, "etabs_get_joint_reactions", {"cases": read_cases})  # stale analysis
    await _probe(client, "etabs_run_analysis", {"cases": cases})  # no confirm_save: INVALID_ARGUMENT
    await _body(client, "etabs_run_analysis", {"cases": cases, "confirm_save": True, "wait": True})
    await _body(client, "etabs_get_model_status", {})
    await _body(client, "etabs_get_analysis_status", {})
    for tool in ("etabs_get_joint_reactions", "etabs_get_frame_forces", "etabs_get_story_drifts"):
        await _body(client, tool, {"cases": read_cases, "combos": read_combos})
    await _body(client, "etabs_run_design", {"kind": "steel"})
    await _body(client, "etabs_get_design_results", {"kind": "steel"})


async def record(
    server: ServerConfig,
    model: Path,
    out: Path,
    run_dir: Path,
    *,
    analysis: bool = False,
    cases: list[str] | None = None,
    combos: list[str] | None = None,
) -> Path:
    """Record one session on the copy `model` into a folder under `out`; `RefusedError` after writing it."""
    role_name, role = next(iter(server.roles.items()))
    commit, version = server.build.sasaah_commit, server.build.server_info_version
    if commit is None or version is None:  # unreachable: the section validator normalizes both
        raise ConfigError("servers", "the etabs-mcp build pin has no server commit or version")
    build = f"{commit[:12]}+{version}"
    folder = out / f"{server.adapter}-{build}"
    spec = LaunchSpec(
        argv=launch_argv(server, server.host_key, role_name, role, run_dir),
        env={**get_default_environment(), **server.env}, cwd=run_dir,
        stderr_path=run_dir / "servers" / f"{server.host_key}-{role_name}.stderr.log", job=JobPolicy.SERVER,
    )  # fmt: skip
    allowlist = etabs_mcp_allowlist()
    recording = Recording(folder, run_dir, adapter=server.adapter, build=build, tool_names=allowlist.tool_names)
    transport = RecordMode(
        ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=server.shutdown_grace_s),
        recording,
    )
    refusal: RefusedError | None = None
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=None) as client:
        try:
            await _session(client, model, analysis=analysis, cases=list(cases or []), combos=list(combos or []))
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
    parser.add_argument("--analysis", action="store_true", help="also run the analysis and read the results")
    parser.add_argument("--cases", nargs="*", default=[], help="load cases of the results to read")
    parser.add_argument("--combos", nargs="*", default=[], help="combinations of the results to read")
    args = parser.parse_args(argv)
    servers = [s for s in load_servers_config(args.config).servers.values() if s.adapter == "etabs-mcp"]
    server = servers[0] if servers else None
    if server is None or not args.model.is_file():
        parser.error("no etabs-mcp server in the configuration, or the model copy was not found")
    run_dir = args.run_dir or Path(tempfile.mkdtemp(prefix="record-etabs-mcp-"))
    try:
        folder = anyio.run(
            lambda: record(
                server, args.model, args.out, run_dir, analysis=args.analysis, cases=args.cases, combos=args.combos
            )
        )
    except RefusedError as refusal:
        sys.stderr.write(f"refused: {refusal} (the recording was written)\n")
        return 1
    sys.stdout.write(f"recorded {folder}; name mapping in {run_dir}; review the files before committing them\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
