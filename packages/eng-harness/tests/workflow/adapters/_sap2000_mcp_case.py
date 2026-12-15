"""Shared fake-host harness of the sap2000-mcp session, isolation and guard tests (plan 0018 T3).

The SAP2000 fake runs as a real server process through the harness launcher (spec 0018 section 4.11,
route A). The inspector learns the bound pid from the fake's call record in the control file and the
fake server's pid from the fake's own lock file, so the session confirms the bound pid and its start
time against the fake server exactly as against the live server (spec 0018 section 4.2). This module
is test-only: it is never packaged.
"""

import json
import sys
from pathlib import Path
from typing import Any

from eng_harness.servers import ServersConfig
from eng_harness.servers._procinfo import ProcessIdentity

FAKE_SAP2000 = Path(__file__).resolve().parents[2] / "fakes" / "sap2000_mcp" / "server.py"
SAP2000_EXE = "SAP2000.exe"  # spec 0018 section 4.1, the image name that identifies a SAP2000 instance

_SAP2000_COMMIT = "9" * 40  # the build pin is never checked here (no preflight); shape only
_SAP2000_LOCK = "8" * 64
_SAP2000_VERSION = "0.1.0"


def make_sap2000_config(tmp_path: Path, control: Path, *, call_timeout_s: int = 30) -> ServersConfig:
    """A `ServersConfig` with one `sap2000` server (the single `main` role) driving the fake.

    The section carries the spec 0018 section 4.1 shape: the `sap2000-mcp` adapter, the server
    timeout flags and `--host-mode launch` in `args`, and the shared build pin. The fake
    ignores the server flags; the control file reaches it through `SAP2000_MCP_FAKE_CONTROL`.
    """
    # Validated from a plain dict in one pass: a second pass would re-read the normalized pin.
    return ServersConfig.model_validate(
        {
            "servers": {
                "sap2000": {
                    "adapter": "sap2000-mcp",
                    "command": sys.executable,
                    "args": [
                        str(FAKE_SAP2000),
                        "--toolsets",
                        "core,read,results,file,define,edit,loads,analysis,tables,host_design",
                        "--host-mode",
                        "launch",
                        "--timeout-fast",
                        "5",
                        "--timeout-normal",
                        "30",
                        "--timeout-long",
                        "60",
                        "--include-unverified",
                        "--workspace",
                        str(tmp_path),
                        "--plans-dir",
                        str(tmp_path),
                    ],
                    "env": {"SAP2000_MCP_FAKE_CONTROL": str(control)},
                    "audit_log": False,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": _SAP2000_COMMIT,
                        "uv_lock_sha256": _SAP2000_LOCK,
                        "version": _SAP2000_VERSION,
                    },
                    "host_key": "sap2000",
                    "product": "SAP2000",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": call_timeout_s}},
                }
            }
        }
    )


def section_dict(section: Any) -> dict[str, Any]:
    """The section as raw data for one single validation.

    A validated section carries the normalized pin aliases (`sasaah_commit`,
    `server_info_version`, derived from `server_commit`/`version` by
    `ServerConfig._standalone_build`); a second validation refuses the aliases,
    so they are dropped here and re-derived on the next pass.
    """
    data: dict[str, Any] = section.model_dump(mode="json", exclude_none=True)
    build = data.get("build")
    if isinstance(build, dict):
        build.pop("sasaah_commit", None)
        build.pop("server_info_version", None)
    return data


class SapLaunchInspector:
    """Processes the fake has bound, read from its call record; `terminate` removes a matching one.

    The bound host's `started_at` is `host_started_at` and the fake server process's (learned from
    the fake's own `<control-dir>/sap2000-mcp-fake.lock`, the pid it writes there) is
    `server_started_at`; both default to comparable numbers with the host the newer, so a test can
    make the host older than the server by setting `host_started_at` before the launch.
    """

    def __init__(self, control: Path) -> None:
        self._control = control
        self.running: dict[int, ProcessIdentity] = {}
        self.terminated: list[ProcessIdentity] = []
        self.host_started_at = "2000"  # after the server's, like a host the server just launched
        self.server_started_at = "1000"

    def _ingest(self) -> None:
        data = json.loads(self._control.read_text())
        calls = data.get("calls", [])
        assert isinstance(calls, list)
        for call in calls:
            assert isinstance(call, dict)
            pid = call.get("pid")
            assert isinstance(pid, int)
            if pid not in self.running:
                self.running[pid] = ProcessIdentity(pid, self.host_started_at, SAP2000_EXE)

    def _fake_owner(self) -> int | None:
        """The fake server's pid from its own lock file, or `None` before its first call."""
        lock = self._control.parent / "sap2000-mcp-fake.lock"
        try:
            return int(lock.read_text().strip())
        except OSError, ValueError:
            return None

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid`: a bound host, or the fake server process itself.

        The launched pid is the venv interpreter shim while the fake runs as its child, so any pid
        that is not a bound host answers as the server process while the fake's lock is held.
        """
        self._ingest()
        if pid in self.running:
            return self.running[pid]
        if self._fake_owner() is not None:
            return ProcessIdentity(pid, self.server_started_at, "python.exe")
        return None

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid and start time match a process the fake bound and this inspector has not ended."""
        self._ingest()
        found = self.running.get(identity.pid)
        return found is not None and found.started_at == identity.started_at

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The fake server process as the launched shim's child; a bound host has no children."""
        self._ingest()
        if pid in self.running:
            return []
        owner = self._fake_owner()
        if owner is not None and owner != pid:
            return [ProcessIdentity(owner, self.server_started_at, "python.exe")]
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Running processes whose image is in `exe_names`."""
        self._ingest()
        return [item for item in self.running.values() if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End a matching process."""
        if not self.alive(identity):
            return False
        self.terminated.append(self.running.pop(identity.pid))
        return True


def sap_body(result: Any) -> dict[str, Any]:
    """The JSON envelope of a fake reply (the one text block)."""
    block = result.content[0]
    assert block.type == "text"
    body: dict[str, Any] = json.loads(block.text)
    return body


def sap_calls(control: Path) -> list[dict[str, Any]]:
    """The calls the fake has answered, in order (its `_note` record)."""
    data = json.loads(control.read_text())
    calls = data.get("calls", [])
    assert isinstance(calls, list)
    return calls


def arm_fault(control: Path, fault: str, tool: str, **extra: Any) -> None:
    """Arm one fake fault, keeping the seed, the call record and the calls answered so far."""
    data = json.loads(control.read_text())
    assert isinstance(data, dict)
    faults = data.get("faults", [])
    assert isinstance(faults, list)
    faults.append({"fault": fault, "tool": tool, **extra})
    data["faults"] = faults
    control.write_text(json.dumps(data))
