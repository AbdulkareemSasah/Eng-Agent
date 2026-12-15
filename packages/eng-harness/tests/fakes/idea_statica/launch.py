"""Shared launcher for the synthetic idea-statica-mcp fake (plan 0020 T8a, concern 1).

The harness launcher builds the idea-statica-mcp argv from the section keys
(`[command, --toolsets, ..., *args]`), so the fake script cannot ride in `args`; the
section's `command` is a small wrapper (a shell script on POSIX, a compiled C# shim
on Windows, skipped when `csc.exe` is absent) that runs the fake with the launcher's
flags. Workflow tests (licensing, calculation, reconciliation, later session ops,
loads and cycles) share `wrapper`, `config`, `control` and `manager` from here.

The fake's behaviour is unchanged: faults and seeds live in the JSON control file
named by `STATICA_FAKE_CONTROL` (see `server.py`).
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from eng_harness.servers import ServerManager, ServersConfig
from eng_harness.servers._platform import platform_inspector, platform_launcher

FAKE = Path(__file__).resolve().parent / "server.py"
COMMIT = "e3a38727" + "0" * 32  # the pinned idea-statica-mcp commit (spec 0020 section 1), zero-padded to 40 hex
SERVER = "idea"
ROLE = "main"
HOST_KEY = "idea"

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
    __EXTRA__
    var psi = new ProcessStartInfo("__PYTHON__") { Arguments = sb.ToString(), UseShellExecute = false };
    using (Process p = Process.Start(psi)) { p.WaitForExit(); return p.ExitCode; }
  }
}
"""


def wrapper(tmp_path: Path, extra_args: Sequence[str] = ()) -> Path:
    """The section `command`: a wrapper executable that runs the fake python script with its arguments.

    `extra_args` are appended after the launcher's argv on both platforms (empty by default).
    """
    if os.name != "nt":
        script = tmp_path / "idea-statica-mcp"
        suffix = "".join(f" {shlex.quote(arg)}" for arg in extra_args)
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"{suffix}\n', encoding="utf-8")
        script.chmod(0o755)
        return script
    source = tmp_path / "wrapper.cs"
    exe = tmp_path / "idea-statica-mcp.exe"
    extra_code = "\n    ".join(f"sb.Append(' '); sb.Append(Quote({json.dumps(arg)}));" for arg in extra_args)
    source.write_text(
        _WRAPPER_CS.replace("__FAKE__", str(FAKE).replace("\\", "\\\\"))
        .replace("__PYTHON__", sys.executable.replace("\\", "\\\\"))
        .replace("__EXTRA__", extra_code),
        encoding="utf-8",
    )
    csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.exists():
        pytest.skip(reason="the C# wrapper compiler csc.exe is not available (B-684); expires 2027-06-30")
    asyncio.run(_compile(csc, source, exe))
    return exe


async def _compile(csc: Path, source: Path, exe: Path) -> None:
    """Run the fixed-path `%WINDIR%` C# compiler through asyncio's subprocess API; fail on its exit code."""
    process = await asyncio.create_subprocess_exec(
        str(csc),
        "/nologo",
        f"/out:{exe}",
        str(source),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"the C# wrapper compiler failed ({process.returncode}): {stderr.decode(errors='replace')}")


def config(
    control: Path,
    wrapper_path: Path,
    route: str = "rest",
    *,
    call_timeout_s: int = 30,
    grace_s: int = 1,
    server_name: str = SERVER,
) -> ServersConfig:
    """One idea-statica-mcp server section over the synthetic fake."""
    section: dict[str, Any] = {
        "adapter": "idea-statica-mcp",
        "command": str(wrapper_path),
        "args": ["--timeout-fast", "5", "--timeout-normal", "5", "--timeout-long", "60"],
        "env": {"STATICA_FAKE_CONTROL": str(control)},
        "route": route,
        "toolsets": ["core", "file", "read", "edit", "link", "analysis", "results"],
        "client_grace_s": grace_s,
        "max_restarts_per_run": 1,
        "shutdown_grace_s": 5,
        "build": {"server_commit": COMMIT, "uv_lock_sha256": "1" * 64, "version": "0.1.0"},
        "host_key": HOST_KEY,
        "audit_log": False,
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": call_timeout_s}},
    }
    if route == "rest":
        section["service_url"] = "http://127.0.0.1:5000"
    return ServersConfig.model_validate({"servers": {server_name: section}})


def control(tmp_path: Path, faults: list[dict[str, Any]], seed: dict[str, Any] | None = None) -> Path:
    """The fake control file: pending `faults` plus the session `seed` (server.py docstring)."""
    path = tmp_path / "statica_control.json"
    path.write_text(json.dumps({"faults": faults, "seed": seed or {}}), encoding="utf-8")
    return path


def set_faults(path: Path, faults: list[dict[str, Any]], seed: dict[str, Any] | None = None) -> None:
    """Re-arm the control file mid-test (the fake pops one fault per matching call)."""
    path.write_text(json.dumps({"faults": faults, "seed": seed or {}}), encoding="utf-8")


def manager(cfg: ServersConfig, tmp_path: Path) -> ServerManager:
    """A `ServerManager` over `cfg` with the platform launcher, rooted at `tmp_path/run`."""
    return ServerManager(cfg, tmp_path / "run", launcher=platform_launcher(platform_inspector()))
