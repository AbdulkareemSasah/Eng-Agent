"""IDEA StatiCa licensing outcomes on the synthetic fake (plan 0020 T4; spec 0020 AC16, section 4.9).

The synthetic idea-statica-mcp fake runs as a real process started by the harness `ServerManager` (the way
`test_etabs_session.py` starts its fake), with the `license_refused` and `license_hang` control faults. No
tool port is involved: the raw reply is parsed and mapped by the T4 error table. The launcher builds the
idea-statica-mcp argv from the section keys (`[command, --toolsets, ..., *args]`), so the fake script cannot
ride in `args`; the section's `command` is a small wrapper (a shell script on POSIX, a compiled C# shim on
Windows) that runs the fake with the launcher's flags.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.adapters.idea_statica_mcp._errors import (
    IdeaStaticaErrorMapper,
    parse_idea_statica_error_reply,
)
from eng_harness.errors import ToolFailed
from eng_harness.servers import CallEffect, ServerManager, ServersConfig
from eng_harness.servers._platform import platform_inspector, platform_launcher

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "idea_statica" / "server.py"
COMMIT = "5c154b5" + "0" * 33  # the pinned idea-statica-mcp commit (spec 0020 section 1), zero-padded to 40 hex
_START = 1_700_000_000_000


_WRAPPER_CS = """
using System;
using System.Diagnostics;
using System.Text;
class Wrapper {
  static string Quote(string s) {
    if (s.Length == 0 || s.IndexOfAny(new char[]{' ', '\\t', '"'}) < 0) return s;
    var sb = new StringBuilder();
    sb.Append('"');
    foreach (char c in s) { if (c == '"' || c == '\\\\') sb.Append('\\\\'); sb.Append(c); }
    sb.Append('"');
    return sb.ToString();
  }
  static int Main(string[] args) {
    var sb = new StringBuilder();
    sb.Append(Quote("__FAKE__"));
    foreach (string a in args) { sb.Append(' '); sb.Append(Quote(a)); }
    var psi = new ProcessStartInfo("__PYTHON__") { Arguments = sb.ToString(), UseShellExecute = false };
    using (Process p = Process.Start(psi)) { p.WaitForExit(); return p.ExitCode; }
  }
}
"""


def _wrapper(tmp_path: Path) -> Path:
    """The section `command`: a wrapper executable that runs the fake python script with its arguments."""
    if os.name != "nt":
        script = tmp_path / "idea-statica-mcp"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n', encoding="utf-8")
        script.chmod(0o755)
        return script
    source = tmp_path / "wrapper.cs"
    exe = tmp_path / "idea-statica-mcp.exe"
    source.write_text(
        _WRAPPER_CS.replace("__FAKE__", str(FAKE).replace("\\", "\\\\")).replace(
            "__PYTHON__", sys.executable.replace("\\", "\\\\")
        ),
        encoding="utf-8",
    )
    csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.exists():
        pytest.skip(f"the C# wrapper compiler is not available at {csc}")
    subprocess.run([str(csc), "/nologo", f"/out:{exe}", str(source)], check=True, capture_output=True)  # noqa: S603
    return exe


def _config(control: Path, wrapper: Path, route: str, *, call_timeout_s: int = 30, grace_s: int = 1) -> ServersConfig:
    """One idea-statica-mcp server section over the synthetic fake."""
    section: dict[str, object] = {
        "adapter": "idea-statica-mcp",
        "command": str(wrapper),
        "args": ["--timeout-fast", "5", "--timeout-normal", "5", "--timeout-long", "60"],
        "env": {"STATICA_FAKE_CONTROL": str(control)},
        "route": route,
        "toolsets": ["core", "file", "read", "edit", "link", "analysis", "results"],
        "client_grace_s": grace_s,
        "max_restarts_per_run": 1,
        "shutdown_grace_s": 5,
        "build": {"server_commit": COMMIT, "uv_lock_sha256": "1" * 64, "version": "0.1.0"},
        "host_key": "idea",
        "audit_log": False,
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": call_timeout_s}},
    }
    if route == "rest":
        section["service_url"] = "http://127.0.0.1:5000"
    return ServersConfig.model_validate({"servers": {"idea": section}})


def _control(tmp_path: Path, faults: list[dict[str, object]]) -> Path:
    path = tmp_path / "statica_control.json"
    path.write_text(json.dumps({"faults": faults, "seed": {}}), encoding="utf-8")
    return path


def _manager(config: ServersConfig, tmp_path: Path) -> ServerManager:
    return ServerManager(config, tmp_path / "run", launcher=platform_launcher(platform_inspector()))


@pytest.mark.parametrize("route", ["rest", "legacy21"])
def test_refusal_maps(tmp_path: Path, route: str) -> None:
    """AC16: a license-seat refusal on either route maps to `HOST_NOT_CONNECTED` naming the seat."""
    control = _control(tmp_path, [{"fault": "license_refused", "tool": "idea_list_connections"}])
    config = _config(control, _wrapper(tmp_path), route)
    mapper = IdeaStaticaErrorMapper(SeededIdSource(b"license", FixedClock(_START, 1)))

    async def body() -> None:
        async with _manager(config, tmp_path) as manager:
            result = await manager.call("idea", "main", "idea_list_connections", {}, CallEffect.READ)
            assert result.is_error is True
            reply = parse_idea_statica_error_reply(result.model_dump(by_alias=True))
            assert reply is not None
            detail = mapper.map(reply, effect=CallEffect.READ, tool="idea_list_connections", op_id="op-1")
            assert detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert detail.retryable is True  # retryable only after the owner frees a seat
            assert detail.hint is not None
            assert "seat" in detail.hint.lower()

    anyio.run(body)


def test_hang_bounded(tmp_path: Path) -> None:
    """AC16: a hung call stays bounded by the harness backstop and resolves as a write timeout."""
    control = _control(
        tmp_path,
        [{"fault": "license_hang", "tool": "idea_set_load_effects", "seconds": 30}],
    )
    config = _config(control, _wrapper(tmp_path), "rest", call_timeout_s=5, grace_s=2)  # backstop 5 s + 2 s grace

    async def body() -> None:
        async with _manager(config, tmp_path) as manager:
            started = time.monotonic()
            with pytest.raises(ToolFailed) as lost:
                await manager.call(
                    "idea",
                    "main",
                    "idea_set_load_effects",
                    {"items": [], "op_id": "op-hang"},
                    CallEffect.WRITE,
                )
            assert time.monotonic() - started < 20  # bounded by the backstop, not the 30 s hang
            assert lost.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
            assert lost.value.detail.retryable is False

    anyio.run(body)
