"""Revit-MCP build check on a real checkout, and its launch argv (plan 0019 T1; spec 0019 AC1, AC3, sections 4.2, 4.3).

The checkout is a throwaway git repository with a committed `uv.lock`, so HEAD and the lock hash are read the way the
build check reads them on the owner's checkout. No `revit-mcp` process starts here (the fake-mode server is run in T2).
"""

import hashlib
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from mcp import types

from eng_harness.ports import ServerCheck
from eng_harness.servers import servers_config
from eng_harness.servers._buildcheck import BuildExpectation, Observed, tool_list_fingerprint
from eng_harness.servers._config import ServerConfig
from eng_harness.servers._launch_args import launch_argv

_VERSION = "0.1.0"
_LOCK = b"# revit-mcp uv.lock fixture\n"
_LOCK_SHA = hashlib.sha256(_LOCK).hexdigest()
_COMMIT = "7" * 40
_TOOLS: dict[str, Any] = {
    "revit_get_server_info": {"type": "object"},
    "revit_list_levels": {"type": "object"},
}


def _git(path: Path, *args: str) -> str:
    """One git command in `path` with a fixed identity; the fixture commit is never signed."""
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
    argv = ["git", *identity, *args]
    done = subprocess.run(argv, cwd=path, check=True, capture_output=True, text=True)  # noqa: S603  # B-739: fixture git
    return done.stdout.strip()


def _checkout(base: Path, *, git: bool = True) -> tuple[Path, str]:
    """A revit-mcp checkout fixture: `uv.lock` committed at HEAD, or no `.git` at all when `git` is false."""
    base.mkdir(parents=True)
    (base / "uv.lock").write_bytes(_LOCK)
    if not git:
        return base, ""
    _git(base, "init", "-q")
    _git(base, "add", "uv.lock")
    _git(base, "commit", "-q", "-m", "pin")
    return base, _git(base, "rev-parse", "HEAD")


def _section(
    checkout: str,
    commit: str,
    lock_sha: str,
    *,
    host_instance: str | None = None,
    workspace: str | None = None,
    toolsets: str = '["core", "read", "structure_read"]',
) -> ServerConfig:
    """The `[servers.revit]` section of spec 0019 section 4.2, loaded through the configuration."""
    extra = ""
    if host_instance is not None:
        extra += f'host_instance = "{host_instance}"\n'
    if workspace is not None:
        extra += f'workspace = "{workspace}"\n'
    text = f"""
[servers.revit]
adapter = "revit-mcp"
command = "/usr/bin/uv"
args = ["run", "--project", "{checkout}", "revit-mcp", "serve",
  "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "600"]
checkout = "{checkout}"
toolsets = {toolsets}
{extra}client_grace_s = 5
build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock_sha}", version = "{_VERSION}" }}
host_key = "revit"
audit_log = false

[servers.revit.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 1200
"""
    return servers_config(tomllib.loads(text)).servers["revit"]


def _expectation(commit: str) -> BuildExpectation:
    return BuildExpectation(
        sasaah_commit=commit,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(_TOOLS),
        tool_names=frozenset(_TOOLS),
        product="Revit",
        status_tool="revit_get_server_info",
    )


def _seen(version: str = _VERSION, tools: dict[str, Any] = _TOOLS) -> Observed:
    return Observed(
        exe_sha256="",
        server_info=types.Implementation(name="revit-mcp", version=version),
        tools=tools,
        status={},
    )


def _refused(check: ServerCheck) -> str:
    assert check.ok is False
    assert check.reason is not None
    return check.reason


def test_build_check_reasons(tmp_path: Path) -> None:
    """AC3: the build check reads HEAD, the uv.lock hash and the Revit year, and names the first cause."""
    from eng_harness.servers._buildcheck import check_revit_mcp_build, observe_checkout

    checkout, commit = _checkout(tmp_path / "revit-mcp")
    server = _section(checkout.as_posix(), commit, _LOCK_SHA)
    (checkout / "src" / "revit_mcp" / "versions").mkdir(parents=True)
    (checkout / "src" / "revit_mcp" / "versions" / "2026.toml").write_text("", encoding="utf-8")
    want = _expectation(commit)

    ok = check_revit_mcp_build("revit", server.build, want, _seen(), observe_checkout(checkout), year=2026)
    assert ok.ok is True, ok.reason
    assert ok.build == f"{commit[:12]}+{_LOCK_SHA[:12]}"

    year = check_revit_mcp_build("revit", server.build, want, _seen(), observe_checkout(checkout), year=2025)
    assert "src/revit_mcp/versions/2025.toml" in _refused(year)

    version = check_revit_mcp_build("revit", server.build, want, _seen("0.2.0"), observe_checkout(checkout), year=2026)
    assert "serverinfo" in _refused(version).lower()

    tool = check_revit_mcp_build(
        "revit",
        server.build,
        want,
        _seen(tools={"revit_get_server_info": {"type": "object"}}),
        observe_checkout(checkout),
        year=2026,
    )
    assert "revit_list_levels" in _refused(tool)

    moved = _section(checkout.as_posix(), "0" * 40, _LOCK_SHA)
    head = check_revit_mcp_build(
        "revit", moved.build, _expectation("0" * 40), _seen(), observe_checkout(checkout), year=2026
    )
    assert "HEAD" in _refused(head)

    (checkout / "uv.lock").write_bytes(b"# edited after the pin\n")
    lock = check_revit_mcp_build("revit", server.build, want, _seen(), observe_checkout(checkout), year=2026)
    assert "uv.lock" in _refused(lock)

    plain, _none = _checkout(tmp_path / "plain", git=False)
    unversioned = _section(plain.as_posix(), _COMMIT, _LOCK_SHA)
    no_git = check_revit_mcp_build("revit", unversioned.build, _expectation(_COMMIT), _seen(), observe_checkout(plain))
    assert ".git" in _refused(no_git)


def test_revit_mcp_argv(tmp_path: Path) -> None:
    """Spec 0019 section 4.2 rule 3: the argv is the section's command and args, plus attach mode and the toolsets;
    the call-timeout and audit flags are never passed."""
    server = _section("/opt/revit-mcp", _COMMIT, _LOCK_SHA)
    argv = launch_argv(server, "revit", "main", server.roles["main"], tmp_path)
    assert argv == [
        "/usr/bin/uv",
        "run",
        "--project",
        "/opt/revit-mcp",
        "revit-mcp",
        "serve",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "600",
        "--host-mode",
        "attach",
        "--toolsets",
        "core,read,structure_read",
    ]
    assert "--call-timeout-sec" not in argv
    assert "--audit-log" not in argv


def test_argv_toolsets_instance_workspace(tmp_path: Path) -> None:
    """B-761: argv order is host-mode, host-instance (when set), toolsets, workspace (when set); never plans-dir."""
    base = [
        "/usr/bin/uv",
        "run",
        "--project",
        "/opt/revit-mcp",
        "revit-mcp",
        "serve",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "600",
    ]
    plain = _section("/opt/revit-mcp", _COMMIT, _LOCK_SHA)
    assert launch_argv(plain, "revit", "main", plain.roles["main"], tmp_path) == [
        *base,
        "--host-mode",
        "attach",
        "--toolsets",
        "core,read,structure_read",
    ]
    full = _section("/opt/revit-mcp", _COMMIT, _LOCK_SHA, host_instance="4242", workspace="/opt/ws")
    argv = launch_argv(full, "revit", "main", full.roles["main"], tmp_path)
    assert argv == [
        *base,
        "--host-mode",
        "attach",
        "--host-instance",
        "4242",
        "--toolsets",
        "core,read,structure_read",
        "--workspace",
        "/opt/ws",
    ]
    assert "--call-timeout-sec" not in argv
    assert "--audit-log" not in argv
    assert "--plans-dir" not in argv


def test_versions_under_package(tmp_path: Path) -> None:
    """B-761: Revit years live under src/revit_mcp/versions/; an unsupported year names that path."""
    from eng_harness.servers._buildcheck import check_revit_mcp_build, observe_checkout

    checkout, commit = _checkout(tmp_path / "revit-mcp")
    server = _section(checkout.as_posix(), commit, _LOCK_SHA)
    years_dir = checkout / "src" / "revit_mcp" / "versions"
    years_dir.mkdir(parents=True)
    (years_dir / "2026.toml").write_text("", encoding="utf-8")
    want = _expectation(commit)

    ok = check_revit_mcp_build("revit", server.build, want, _seen(), observe_checkout(checkout), year=2026)
    assert ok.ok is True, ok.reason

    refused = check_revit_mcp_build("revit", server.build, want, _seen(), observe_checkout(checkout), year=2025)
    assert "src/revit_mcp/versions/2025.toml" in _refused(refused)
