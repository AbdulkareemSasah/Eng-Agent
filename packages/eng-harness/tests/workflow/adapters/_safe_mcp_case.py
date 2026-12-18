"""Shared fake-host harness of the safe-mcp session, isolation, idempotency and gap tests (plan 0017 T3).

The SAFE fake runs as a real server process through the harness launcher (spec 0017 section 4.8,
Q2). The inspector reads the fake's launch record from the control file, so the session confirms
the launched instance by before/after snapshot exactly as against the live server (spec 0017
section 4.2). This module is test-only: it is never packaged.
"""

import json
import sys
from pathlib import Path
from typing import Any

from eng_harness.servers import ServersConfig
from eng_harness.servers._procinfo import ProcessIdentity

FAKE_SAFE = Path(__file__).resolve().parents[2] / "fakes" / "safe_mcp" / "server.py"
SAFE_EXE = "SAFE.exe"  # spec 0017 section 4.1, the image name that identifies a SAFE instance

_SAFE_COMMIT = "9" * 40  # the build pin is never checked here (no preflight); shape only
_SAFE_LOCK = "8" * 64
_SAFE_VERSION = "0.1.0"


def make_safe_config(
    tmp_path: Path,
    control: Path,
    *,
    call_timeout_s: int = 30,
    commit: str = _SAFE_COMMIT,
    lock: str = _SAFE_LOCK,
    version: str = _SAFE_VERSION,
) -> ServersConfig:
    """A `ServersConfig` with one `safe` server (the single `main` role) driving the fake.

    The section carries the spec 0017 section 4.1 shape: the `safe-mcp` adapter, the server
    timeout flags and `--host-mode launch` in `args`, and the shared build pin. The fake
    ignores the server flags; the control file reaches it through `SAFE_MCP_FAKE_CONTROL`.
    The pin is a shape pin unless `commit`/`lock`/`version` carry the allowlist's real ones
    (the build_ports preflight slice, lane 12).
    """
    # Validated from a plain dict in one pass: a second pass would re-read the normalized pin.
    return ServersConfig.model_validate(
        {
            "servers": {
                "safe": {
                    "adapter": "safe-mcp",
                    "command": sys.executable,
                    "args": [
                        str(FAKE_SAFE),
                        "--toolsets",
                        "core,read,file,define,edit,loads,analysis,results,tables",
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
                    "env": {"SAFE_MCP_FAKE_CONTROL": str(control)},
                    "audit_log": False,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": commit,
                        "uv_lock_sha256": lock,
                        "version": version,
                    },
                    "host_key": "safe",
                    "product": "SAFE",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": call_timeout_s}},
                }
            }
        }
    )


class SafeLaunchInspector:
    """Processes the fake has launched, read from its control file; `terminate` removes a matching one."""

    def __init__(self, control: Path) -> None:
        self._control = control
        self.running: dict[int, ProcessIdentity] = {}
        self.terminated: list[ProcessIdentity] = []

    def _ingest(self) -> None:
        data = json.loads(self._control.read_text())
        launched = data.get("launched", [])
        assert isinstance(launched, list)
        for pid in launched:
            assert isinstance(pid, int)
            if pid not in self.running:
                self.running[pid] = ProcessIdentity(pid, f"launched-{pid}", SAFE_EXE)

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid`."""
        self._ingest()
        return self.running.get(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid and start time match a process the fake launched and this inspector has not ended."""
        self._ingest()
        found = self.running.get(identity.pid)
        return found is not None and found.started_at == identity.started_at

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The fake's host processes have no children."""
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


def safe_body(result: Any) -> dict[str, Any]:
    """The JSON envelope of a fake reply (the one text block)."""
    block = result.content[0]
    assert block.type == "text"
    body: dict[str, Any] = json.loads(block.text)
    return body


def safe_calls(control: Path) -> list[dict[str, Any]]:
    """The calls the fake has answered, in order (its `_note` record)."""
    data = json.loads(control.read_text())
    calls = data.get("calls", [])
    assert isinstance(calls, list)
    return calls


def arm_fault(control: Path, fault: str, tool: str, **extra: Any) -> None:
    """Arm one fake fault, keeping the seed, the launch record and the calls answered so far."""
    data = json.loads(control.read_text())
    assert isinstance(data, dict)
    faults = data.get("faults", [])
    assert isinstance(faults, list)
    faults.append({"fault": fault, "tool": tool, **extra})
    data["faults"] = faults
    control.write_text(json.dumps(data))
