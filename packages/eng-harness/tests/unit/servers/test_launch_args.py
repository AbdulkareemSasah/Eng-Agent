"""Role argv of spec 0002 section 4.3.2 (plan 0002 T20; AC40)."""

from pathlib import Path

from eng_harness.servers import load_servers_config

COMMIT = "a" * 40
SHA = "b" * 64


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _section(extra: str = "") -> str:
    return f"""
[servers.csi]
adapter = "sasaah-csi-mcp"
command = "/opt/x"
args = ["--disable-script"]
client_grace_s = 5
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}" }}
host_key = "csi"
product = "ETABS"
{extra}
[servers.csi.roles.main]
classes = ["call"]
call_timeout_s = 10
"""


def test_audit_log_default_and_off(tmp_path: Path) -> None:
    """AC40: the default argv carries --audit-log; audit_log false omits the flag and its path."""
    from eng_harness.servers._launch_args import launch_argv

    run_dir = tmp_path / "run"
    audit = str(run_dir / "servers" / "csi-main-audit.jsonl")
    default = load_servers_config(_write(tmp_path, _section())).servers["csi"]
    assert launch_argv(default, "csi", "main", default.roles["main"], run_dir) == [
        "/opt/x",
        "--disable-script",
        "--call-timeout-sec",
        "10",
        "--audit-log",
        audit,
    ]
    off = load_servers_config(_write(tmp_path, _section("audit_log = false"))).servers["csi"]
    assert launch_argv(off, "csi", "main", off.roles["main"], run_dir) == [
        "/opt/x",
        "--disable-script",
        "--call-timeout-sec",
        "10",
    ]


def test_dxf_mcp_argv_allow_dirs(tmp_path: Path) -> None:
    """B-990 (spec 0022 section 4.7): a dxf-mcp generic section always gets `--allow-dir` for the run
    folder and the workspace; a non-dxf generic section's argv is unchanged."""
    from eng_harness.servers._launch_args import launch_argv

    def section(profile: str) -> str:
        return f"""
[servers.dxf]
adapter = "generic-mcp"
command = "/opt/dxf-mcp"
args = ["serve", "--toolsets", "core"]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "0.1.0" }}
host_key = "dxf"
profile = "{profile}"
[servers.dxf.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""

    run_dir = tmp_path / "run"
    workspace = tmp_path / "ws"
    dxf = load_servers_config(_write(tmp_path, section("dxf_mcp"))).servers["dxf"]
    assert launch_argv(dxf, "dxf", "main", dxf.roles["main"], run_dir, workspace=workspace) == [
        "/opt/dxf-mcp",
        "serve",
        "--toolsets",
        "core",
        "--call-timeout-sec",
        "10",
        "--audit-log",
        str(run_dir / "servers" / "dxf-main-audit.jsonl"),
        "--allow-dir",
        str(run_dir),
        "--allow-dir",
        str(workspace),
    ]
    other = load_servers_config(_write(tmp_path, section("test_fake"))).servers["dxf"]
    assert "--allow-dir" not in launch_argv(other, "dxf", "main", other.roles["main"], run_dir, workspace=workspace)


def test_idea_argv_has_no_audit_log(tmp_path: Path) -> None:
    """Spec 0014 AC1: the IDEA argv never carries --audit-log; the section's folder and loopback URL are passed."""
    from eng_harness.servers._launch_args import launch_argv

    text = f"""
[servers.idea]
adapter = "sasaah-idea-mcp"
command = "/opt/idea"
args = ["--disable-script"]
client_grace_s = 5
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}" }}
host_key = "idea"
route = "rest"
service_url = "http://127.0.0.1:5000"
idea_dir = "/opt/idea-install"
audit_log = false
[servers.idea.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
"""
    run_dir = tmp_path / "run"
    idea = load_servers_config(_write(tmp_path, text)).servers["idea"]
    argv = launch_argv(idea, "idea", "main", idea.roles["main"], run_dir)
    assert argv == [
        "/opt/idea",
        "--disable-script",
        "--call-timeout-sec",
        "90",
        "--idea-dir",
        "/opt/idea-install",
        "--service-url",
        "http://127.0.0.1:5000",
    ]
    assert "--audit-log" not in argv
    assert not any("audit" in item for item in argv)
    native = load_servers_config(_write(tmp_path, text.replace('route = "rest"', 'route = "native"'))).servers["idea"]
    assert "--audit-log" not in launch_argv(native, "idea", "main", native.roles["main"], run_dir)


def test_etabs_argv_has_no_call_timeout_or_audit(tmp_path: Path) -> None:
    """Spec 0016 section 4.2: the etabs-mcp CLI has neither timeout nor audit flag (argparse rejects them at
    startup), so the launcher passes the section's command and args plus `--include-unverified` (lane 9: the
    real server lists only verified tools without it, and none is verified at the pin, so tools/list would be
    core-only); the role call timeout stays client-side."""
    from eng_harness.servers._launch_args import launch_argv

    text = f"""
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp"
args = ["serve", "--toolsets", "core,read", "--host-mode", "launch", "--timeout-fast", "10",
        "--timeout-normal", "60", "--timeout-long", "7200"]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "0.1.0" }}
host_key = "etabs"
audit_log = false
[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
"""
    run_dir = tmp_path / "run"
    etabs = load_servers_config(_write(tmp_path, text)).servers["etabs_mcp"]
    argv = launch_argv(etabs, "etabs_mcp", "main", etabs.roles["main"], run_dir)
    assert argv == [
        "/opt/etabs-mcp",
        "serve",
        "--toolsets",
        "core,read",
        "--host-mode",
        "launch",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
        "--include-unverified",
    ]
    assert "--call-timeout-sec" not in argv
    assert "--audit-log" not in argv
    # A section that already carries the flag is not given it twice.
    flagged = load_servers_config(_write(tmp_path, text.replace('"7200"]', '"7200", "--include-unverified"]'))).servers[
        "etabs_mcp"
    ]
    flagged_argv = launch_argv(flagged, "etabs_mcp", "main", flagged.roles["main"], run_dir)
    assert flagged_argv.count("--include-unverified") == 1


def test_idea_statica_argv(tmp_path: Path) -> None:
    """Spec 0020 section 4.2: the launcher builds the idea-statica argv (toolsets, host mode, host instance, service
    URL, the timeouts from args, the run folder and the launcher constants); no audit log and no call timeout."""
    from eng_harness.servers._launch_args import launch_argv

    text = f"""
[servers.idea]
adapter = "idea-statica-mcp"
command = "/opt/idea-statica-mcp"
args = ["--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "0.1.0" }}
host_key = "idea"
route = "rest"
service_url = "http://127.0.0.1:5000"
host_instance = "/opt/idea-install"
toolsets = ["core", "file", "read", "edit", "link", "analysis", "results", "define"]
audit_log = false
[servers.idea.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
"""
    run_dir = tmp_path / "run"
    idea = load_servers_config(_write(tmp_path, text)).servers["idea"]
    argv = launch_argv(idea, "idea", "main", idea.roles["main"], run_dir)
    assert argv == [
        "/opt/idea-statica-mcp",
        "--toolsets",
        "core,file,read,edit,link,analysis,results,define",
        "--host-mode",
        "rest",
        "--host-instance",
        "/opt/idea-install",
        "--service-url",
        "http://127.0.0.1:5000",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
        "--workspace",
        str(run_dir),
        "--log-level",
        "warning",
        "--include-unverified",
    ]
    assert not any("audit" in item or item == "--call-timeout-sec" for item in argv)


def test_sap2000_mcp_argv_has_no_call_timeout_or_audit_log(tmp_path: Path) -> None:
    """Lane 9b: the sap2000-mcp argv is the command plus the section args only (spec 0018 section 4.1):
    the args already carry `--host-mode launch`, `--toolsets` and the three server timeouts, and the real
    server's argparse refuses `--call-timeout-sec` and `--audit-log`."""
    from eng_harness.servers._launch_args import launch_argv

    text = f"""
[servers.sap2000]
adapter = "sap2000-mcp"
command = "/opt/sap2000-mcp"
args = [
  "sap2000-mcp", "--host-mode", "launch", "--toolsets",
  "core,read,results,file,define,edit,loads,analysis,host_design,tables",
  "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified",
]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "0.1.0" }}
host_key = "sap2000"
audit_log = false
[servers.sap2000.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
[host_programs.sap2000]
executables = ["SAP2000.exe"]
"""
    run_dir = tmp_path / "run"
    sap = load_servers_config(_write(tmp_path, text)).servers["sap2000"]
    argv = launch_argv(sap, "sap2000", "main", sap.roles["main"], run_dir)
    assert argv == ["/opt/sap2000-mcp", *sap.args]
    assert "--call-timeout-sec" not in argv
    assert "--audit-log" not in argv


def test_safe_mcp_argv_has_no_call_timeout_or_audit_log(tmp_path: Path) -> None:
    """Lane 12 (spec 0017 section 4.1): the safe-mcp argv is the command plus the section args only: the
    args already carry `--host-mode launch`, `--toolsets`, the three server timeouts and
    `--include-unverified`, and the real server's argparse refuses `--call-timeout-sec` and `--audit-log`
    (its CLI has neither flag, proved against the installed server)."""
    from eng_harness.servers._launch_args import launch_argv

    text = f"""
[servers.safe]
adapter = "safe-mcp"
command = "/opt/safe-mcp"
args = [
  "safe-mcp", "--host-mode", "launch", "--toolsets",
  "core,read,file,define,edit,loads,analysis,results,tables",
  "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200", "--include-unverified",
]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "0.1.0" }}
host_key = "safe"
audit_log = false
[servers.safe.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
[host_programs.safe]
executables = ["SAFE.exe"]
"""
    run_dir = tmp_path / "run"
    safe = load_servers_config(_write(tmp_path, text)).servers["safe"]
    argv = launch_argv(safe, "safe", "main", safe.roles["main"], run_dir)
    assert argv == ["/opt/safe-mcp", *safe.args]
    assert "--call-timeout-sec" not in argv
    assert "--audit-log" not in argv
