"""Shared fake-host harness for the revit-mcp build_ports tests (plan 0019 T11, T12 slice).

The synthetic fake runs as a real server process through the harness launcher and the platform
inspector (`eng_harness.servers._platform`), never a POSIX launcher: the section command is this
interpreter running `tests/fakes/revit_mcp/server.py`, pinned to the packaged allowlist commit.
This module is test-only: it is never packaged.
"""

import sys
from pathlib import Path

from eng_harness.adapters.revit import revit_mcp_allowlist
from eng_harness.servers import ServersConfig

FAKE_REVIT_MCP = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"


def make_revit_mcp_config(tmp_path: Path, *, env_extra: dict[str, str] | None = None) -> ServersConfig:
    """A `ServersConfig` with one `revit` server (the single `main` role) driving the synthetic fake."""
    allowlist = revit_mcp_allowlist()
    return ServersConfig.model_validate(
        {
            "servers": {
                "revit": {
                    "adapter": "revit-mcp",
                    "command": sys.executable,
                    "args": [
                        str(FAKE_REVIT_MCP),
                        "--timeout-fast",
                        "10",
                        "--timeout-normal",
                        "60",
                        "--timeout-long",
                        "600",
                    ],
                    "checkout": str(tmp_path),
                    "toolsets": ["core", "read", "structure_read", "families", "file", "edit"],
                    "env": dict(env_extra or {}),
                    "audit_log": False,
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": allowlist.sasaah_commit,
                        "uv_lock_sha256": "8" * 64,
                        "version": "1.0.0rc1",
                    },
                    "host_key": "revit",
                    "product": "Revit",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )
