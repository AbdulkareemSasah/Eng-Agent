"""Record a session with the owner's safe-mcp server on a COPY of a model (owner only; spec 0017 section 4.8).

    uv run python acceptance/scripts/record_safe_mcp.py --config harness.toml --model D:/copy.FDB

Starts the configured safe-mcp server, opens the copy, reads the model state as the
adapter does, imports the owner-prepared joint loads when `--apply-loads` names them, with
`--analysis` runs the analysis (it locks the copy) and reads the status and the results of
the named cases and combinations, and reconciles every write it made. Everything goes through
record mode into `acceptance/recordings/safe-mcp-<commit>/`; read acceptance/recordings/README.md
before committing it.
Exit code 0: recorded; 1: the server refused a step (the recording is written anyway); 2: usage.
"""

import argparse
import itertools
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import anyio
from eng_contract.ids import SystemClock, SystemIdSource
from mcp import Client
from mcp.client.stdio import get_default_environment

from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.safe_mcp._state import SafeStateReader
from eng_harness.servers import (
    CallEffect,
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

RESULT_CASES = ["CASE1"]
RESULT_COMBOS = ["COMB1"]


class RefusedError(Exception):
    """The server answered a step with an error reply (it has been recorded by then)."""


async def _body(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = await client.call_tool(tool, arguments)
    if (body := reply_body(reply)) is None or reply.is_error:
        raise RefusedError(f"{tool}: {body}")
    return body


async def _reconciled(client: Client, op_id: str) -> None:
    body = await _body(client, "safe_reconcile_operation", {"op_id": op_id})
    if body.get("data", {}).get("status") not in ("applied", "partial", "not_applied", "undetermined"):
        raise RefusedError(f"safe_reconcile_operation: {body}")


async def _session(
    client: Client,
    model: Path,
    analysis: bool,
    cases: list[str],
    combos: list[str],
    apply_loads: list[dict[str, Any]] | None,
) -> None:
    page = await client.list_tools()
    while page.next_cursor is not None:
        page = await client.list_tools(cursor=page.next_cursor)
    await _body(client, "safe_get_server_info", {})
    op_ids = (f"record-{number:04d}" for number in itertools.count(1))
    await _body(client, "safe_open_model", {"op_id": next(op_ids), "path": str(model)})

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        del effect
        reply = await client.call_tool(tool, arguments)
        return reply.model_dump(by_alias=True, mode="json", exclude_none=True)

    await SafeStateReader(call=call, ids=SystemIdSource(SystemClock())).read()
    await _body(client, "safe_check_model", {})
    if apply_loads is not None:
        assigning = next(op_ids)
        await _body(client, "safe_assign_joint_loads", {"op_id": assigning, "items": apply_loads})
        await _reconciled(client, assigning)
    saving = next(op_ids)
    await _body(client, "safe_save_model", {"op_id": saving, "confirm": True})
    await _reconciled(client, saving)
    if not analysis:
        return
    running = next(op_ids)
    await _body(client, "safe_run_analysis", {"op_id": running, "wait": True})
    await _reconciled(client, running)
    await _body(client, "safe_get_analysis_status", {})
    results = {"load_cases": cases, "load_combinations": combos}
    await _body(client, "safe_get_soil_pressures", results)
    await _body(client, "safe_get_base_reactions", results)


async def record(
    server: ServerConfig,
    model: Path,
    out: Path,
    run_dir: Path,
    *,
    analysis: bool,
    cases: list[str],
    combos: list[str],
    apply_loads: Path | None,
) -> Path:
    """Record one session on the copy `model` into a folder under `out`; `RefusedError` after writing it."""
    role_name, role = next(iter(server.roles.items()))
    commit = server.build.server_commit or ""
    folder = out / f"{server.adapter}-{commit[:12]}"
    if folder.exists():
        raise RefusedError("the output already exists")
    items = json.loads(apply_loads.read_bytes()) if apply_loads else None
    if items is not None and not isinstance(items, list):
        raise RefusedError(f"{apply_loads}: the loads file holds no item list")
    staged = Path(shutil.copyfile(model, run_dir / "model.FDB"))
    spec = LaunchSpec(
        argv=launch_argv(server, server.host_key, role_name, role, run_dir),
        env={**get_default_environment(), **server.env}, cwd=run_dir,
        stderr_path=run_dir / "servers" / f"{server.host_key}-{role_name}.stderr.log", job=JobPolicy.SERVER,
    )  # fmt: skip
    allow = safe_mcp_allowlist()
    recording = Recording(folder, run_dir, adapter=server.adapter, build=commit, tool_names=allow.tool_names)
    transport = RecordMode(
        ProcessTransport(platform_launcher(platform_inspector()).start(spec), grace_s=server.shutdown_grace_s),
        recording,
    )
    refusal: RefusedError | None = None
    backstop = role.call_timeout_s + server.client_grace_s
    async with Client(transport, mode=server.mcp_mode, cache=None, read_timeout_seconds=backstop) as client:
        try:
            await _session(client, staged, analysis, cases, combos, items)
        except RefusedError as error:  # raised again outside the client, whose task group would wrap it
            refusal = error
    if refusal is not None:
        raise refusal
    return folder


def main(argv: list[str] | None = None) -> int:
    """The command line; see the module text."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("harness.toml"))
    parser.add_argument("--model", type=Path, required=True, help="a COPY of the .FDB model to open")
    parser.add_argument("--out", type=Path, default=Path("acceptance/recordings"))
    parser.add_argument("--run-dir", type=Path, help="keeps the name mapping (default: a new temporary folder)")
    parser.add_argument("--analysis", action="store_true", help="also run the analysis and read the results")
    parser.add_argument("--cases", nargs="*", default=list(RESULT_CASES), help="load cases of the results to read")
    parser.add_argument("--combos", nargs="*", default=list(RESULT_COMBOS), help="combinations of the results to read")
    parser.add_argument(
        "--apply-loads", type=Path, help="authorize a joint-load write using this owner-prepared items JSON"
    )
    args = parser.parse_args(argv)
    servers = [s for s in load_servers_config(args.config).servers.values() if s.adapter == "safe-mcp"]
    server = servers[0] if servers else None
    if server is None or not args.model.is_file() or args.model.suffix.lower() != ".fdb":
        parser.error("no safe-mcp server in the configuration, or the model copy was not found")
    if args.analysis and not (args.cases or args.combos):
        parser.error("recording results needs an explicit case list (--cases and/or --combos)")
    run_dir = args.run_dir or Path(tempfile.mkdtemp(prefix="record-safe-mcp-"))
    try:
        folder = anyio.run(
            lambda: record(
                server,
                args.model,
                args.out,
                run_dir,
                analysis=args.analysis,
                cases=args.cases,
                combos=args.combos,
                apply_loads=args.apply_loads,
            )
        )
    except RefusedError as refusal:
        sys.stderr.write(f"refused: {refusal} (the recording was written)\n")
        return 1
    sys.stdout.write(f"recorded {folder}; name mapping in {run_dir}; review the files before committing them\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
