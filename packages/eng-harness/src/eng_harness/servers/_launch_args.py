"""Argv of one server role (spec 0002 section 4.3.2).

Purpose: build `[command, *args, "--call-timeout-sec", <call_timeout_s>]` and, when the section's `audit_log` is
true, `"--audit-log"` plus `run_dir/servers/<server>-<role>-audit.jsonl` (section 4.2 rule 5). The CSI argv is that
list; a server without the option (`audit_log` false) gets neither audit item. The IDEA section (spec 0014 section 4.2
rule 3) adds `"--idea-dir", <idea_dir>` and `"--service-url", <service_url>` after the timeout, each when its key is
set; the configuration refuses both keys for any other adapter. Units: `call_timeout_s` is seconds.
The idea-statica-mcp argv (spec 0020 section 4.2) is built by the launcher from the section's keys instead: toolsets,
host mode from the route, host instance, service URL, the timeouts from `args`, the run folder and the launcher
constants (`--include-unverified`); it carries no call timeout and no audit log.
The revit-mcp argv (spec 0019 section 4.2 rule 3) is `command`, `args`, `--host-mode attach`, `--host-instance`
when set, `--toolsets` always, and `--workspace` when set: the server's timeouts are already in `args`, and the
server has neither `--call-timeout-sec` nor `--audit-log`.
The etabs-mcp argv is `command` and `args` plus `--include-unverified` (unless the section already carries
it): the server lists only `verified` tools without it, and no allowlisted tool is verified at the pin, so a
live `tools/list` would show the core toolset only and the build check would stop every run. The server's CLI
has neither `--call-timeout-sec` nor `--audit-log` (its timeouts travel in `args`), so appending either would
fail its argument parsing at startup; the role's `call_timeout_s` still bounds the client's wait.
The sap2000-mcp argv (spec 0018 section 4.1) is `command` plus `args` only: the section's `args` already carry
`--host-mode launch`, `--toolsets`, the three server timeouts and `--include-unverified` (validated at load;
without the flag the server lists only verified tools, and none is verified at the pinned commit), and the real
server has neither `--call-timeout-sec` nor `--audit-log` (argparse refuses both).
The safe-mcp argv (spec 0017 section 4.1) is likewise `command` plus `args` only (lane 12, proved against the
real server's argparse, which refuses both flags): the section's `args` carry `--host-mode launch`,
`--toolsets`, the three server timeouts and `--include-unverified` (validated at load); the role's
`call_timeout_s` still bounds the client's wait.
Errors: none; a section that is not valid is refused when the configuration is loaded.
"""

from pathlib import Path

from eng_harness.servers._config import (
    _DXF_PROFILE,
    _ETABS_ADAPTER,
    _GENERIC_ADAPTER,
    _REVIT_MCP_ADAPTER,
    _SAFE_ADAPTER,
    _SAP2000_ADAPTER,
    RoleConfig,
    ServerConfig,
)


def _revit_mcp_argv(config: ServerConfig) -> list[str]:
    """The revit-mcp argv of spec 0019 section 4.2 rule 3 (B-761): attach, the instance when set, the toolsets
    always, and the workspace when set."""
    argv = [config.command, *config.args, "--host-mode", "attach"]
    if config.host_instance is not None:
        argv += ["--host-instance", config.host_instance]
    argv += ["--toolsets", ",".join(config.toolsets)]
    if config.workspace is not None:
        argv += ["--workspace", config.workspace]
    return argv


_IDEA_STATICA_ADAPTER = "idea-statica-mcp"  # spec 0020 section 4.2


def launch_argv(
    config: ServerConfig,
    server: str,
    role_name: str,
    role: RoleConfig,
    run_dir: Path,
    workspace: Path | None = None,
) -> list[str]:
    """Return one role's argv. The audit path is omitted, with its flag, when `config.audit_log` is false.

    A generic-mcp section whose profile is dxf-mcp always gets `--allow-dir <run folder>` and, when
    `workspace` is known, `--allow-dir <workspace>` appended (B-990, spec 0022 section 4.7): the
    server confines drawing I/O to those folders itself, behind the port's path gate. Every other
    adapter's argv is unchanged.
    """
    if config.adapter == _IDEA_STATICA_ADAPTER:
        return _idea_statica_argv(config, run_dir)
    if config.adapter == _REVIT_MCP_ADAPTER:
        return _revit_mcp_argv(config)
    if config.adapter == _ETABS_ADAPTER:
        argv = [config.command, *config.args]
        if "--include-unverified" not in config.args:
            argv.append("--include-unverified")
        return argv
    if config.adapter == _SAP2000_ADAPTER:
        return [config.command, *config.args]
    if config.adapter == _SAFE_ADAPTER:
        return [config.command, *config.args]
    argv = [config.command, *config.args, "--call-timeout-sec", str(role.call_timeout_s)]
    if config.audit_log:
        audit = run_dir / "servers" / f"{server}-{role_name}-audit.jsonl"
        argv += ["--audit-log", str(audit)]
    if config.idea_dir is not None:
        argv += ["--idea-dir", config.idea_dir]
    if config.service_url is not None:
        argv += ["--service-url", config.service_url]
    if config.adapter == _GENERIC_ADAPTER and config.profile == _DXF_PROFILE:
        argv += ["--allow-dir", str(run_dir)]
        if workspace is not None:
            argv += ["--allow-dir", str(workspace)]
    return argv


def _idea_statica_argv(config: ServerConfig, run_dir: Path) -> list[str]:
    """The idea-statica-mcp argv of spec 0020 section 4.2: the launcher's keys first, then the section's timeouts."""
    if config.route is None:
        raise ValueError("route is required for idea-statica-mcp (validated when the section loads)")
    argv = [config.command, "--toolsets", ",".join(config.toolsets), "--host-mode", config.route]
    if config.host_instance is not None:
        argv += ["--host-instance", config.host_instance]
    if config.service_url is not None:
        argv += ["--service-url", config.service_url]
    return [*argv, *config.args, "--workspace", str(run_dir), "--log-level", "warning", "--include-unverified"]
