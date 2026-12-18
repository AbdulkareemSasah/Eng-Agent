"""eng-harness doctor (plan 0002 T18; spec 0002 AC37, AC39, section 4.9)."""

import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from eng_contract.store import FakeLocationProbe, LocationClass
from fakes.sasaah_idea.server import DEFAULT_INSTALLED, DEFAULT_SERVICE, SCRIPT_TOOL, TOOLS
from helpers.tasklog_git import git

from eng_harness.adapters import Allowlist
from eng_harness.servers import ServersConfig
from eng_harness.servers._buildcheck import tool_list_fingerprint
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector

SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}
COMMIT = "a" * 40


def _sha(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _tool(name: str, **extra: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": name,
        "kind": "session",
        "timeout_class": "session",
        "effect": "read",
        "action": "plain",
        "args_model": "StatusArgs",
        "units": "none",
        "confirm": "never",
        "products": ["ETABS"],
    }
    entry.update(extra)
    return entry


def _allowlist(entries: list[dict[str, object]], schemas: Mapping[str, Any]) -> Allowlist:
    return Allowlist.model_validate(
        {
            "adapter": "sasaah-csi-mcp",
            "sasaah_commit": COMMIT,
            "fingerprint": {"ETABS": tool_list_fingerprint(schemas)},
            "fingerprint_source": "s12-inventory",
            "tool": entries,
        }
    )


def _write(
    path: Path,
    command: str,
    sha: str,
    install: str,
    roles: list[tuple[str, str, int]],
    *,
    args: list[str] | None = None,
    cli: bool = False,
) -> None:
    blocks = [
        "[servers.csi]",
        'adapter = "sasaah-csi-mcp"',
        f"command = {json.dumps(command)}",
        f"args = {json.dumps(args if args is not None else ['--disable-script'])}",
        "client_grace_s = 5",
        "shutdown_grace_s = 1",
        f'build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{sha}" }}',
        'host_key = "csi"',
        'product = "ETABS"',
        "",
    ]
    for name, classes, timeout in roles:
        blocks += [f"[servers.csi.roles.{name}]", f"classes = [{classes}]", f"call_timeout_s = {timeout}", ""]
    blocks += ["[host_programs.etabs]", 'executables = ["ETABS.exe"]', f"install_dirs = [{json.dumps(install)}]", ""]
    if cli:
        blocks += [
            "[cli_tools.prep]",
            'shell = "/bin/sh"',
            'script = "/opt/prep.sh"',
            "timeout_s = 15",
            'release = "unreleased"',
            'release_record = "docs/gaps/prep.md"',
            "",
        ]
    path.write_text("\n".join(blocks), encoding="utf-8")


class _Roles:
    def __init__(self, facts: Mapping[tuple[str, str], Any]) -> None:
        self._facts = facts

    def inspect(self, config: ServersConfig, run_dir: Path) -> Mapping[tuple[str, str], Any]:
        return self._facts


class _Dirs:
    def __init__(self, present: set[str]) -> None:
        self.present = present

    def exists(self, directory: str) -> bool:
        return directory in self.present


class _Procs(ProcessInspector):
    def __init__(self, ids: Mapping[int, ProcessIdentity]) -> None:
        self._ids = dict(ids)

    def identity(self, pid: int) -> ProcessIdentity | None:
        return self._ids.get(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        return self._ids.get(identity.pid) == identity

    def children(self, pid: int) -> list[ProcessIdentity]:
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        return [item for item in self._ids.values() if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        return False


def _deps(doctor: Any, home: Path, **overrides: Any) -> Any:
    values: dict[str, Any] = {
        "env": {"ENG_WORKSPACE": str(home / "ws")},
        "which": lambda name: "/usr/bin/uv" if name == "uv" else None,
        "uv_version": lambda: "uv 0.9.0",
        "implementation": "CPython",
        "version": (3, 14),
        "location": FakeLocationProbe(),
        "programs": _Dirs(set()),
        "roles": _Roles({}),
        "allowlist_for": lambda _adapter: None,
        "inspector": _Procs({}),
        "tokens": None,
        "home": home,
        "windows": False,
    }
    values.update(overrides)
    return doctor.DoctorDeps(**values)


def _run(
    doctor: Any,
    path: Path,
    deps: Any,
    *,
    json_output: bool,
    show_paths: bool,
    extra: tuple[Any, ...] = (),
    no_servers: bool = False,
) -> tuple[int, str]:
    from io import StringIO

    buf = StringIO()
    code = doctor.run(
        path,
        json_output=json_output,
        show_paths=show_paths,
        extra_checks=extra,
        out=buf,
        deps=deps,
        no_servers=no_servers,
    )
    return code, buf.getvalue()


def test_checks_and_output(tmp_path: Path) -> None:
    """AC37: every check, table and JSON with base names, exit 0 without a failure and 1 with any."""
    import eng_harness.doctor as doctor

    exe = tmp_path / "sasaah-csi-mcp"
    exe.write_bytes(b"server-bytes")
    sha = _sha(exe)
    install = tmp_path / "ETABS"
    install.mkdir()
    schemas = {"csi_status": SCHEMA}
    allowlist = _allowlist([_tool("csi_status")], schemas)
    status = {"read_only": False, "script_enabled": False, "products": ["ETABS 22"]}
    facts = {
        ("csi", "main"): doctor.RoleFacts(schemas, status, None),
        ("csi", "long"): doctor.RoleFacts(schemas, status, None),
    }
    live = ProcessIdentity(pid=7, started_at="a:b", exe_name="ETABS.exe")
    home = tmp_path / "home"
    lock_dir = home / ".local" / "state" / "eng" / "locks"
    lock_dir.mkdir(parents=True)
    (lock_dir / "host-etabs-99-100.lock").write_text("stale", encoding="utf-8")
    (lock_dir / "host-etabs-7-a_b.lock").write_text("live", encoding="utf-8")
    config = tmp_path / "harness.toml"
    _write(
        config,
        str(exe),
        sha,
        str(install),
        [("main", '"session", "call"', 30), ("long", '"long"', 900)],
    )
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({7: live}),
    )
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 0
    lines = [line.split(" | ") for line in table.splitlines()]
    assert [item[0] for item in lines] == ["ok"] * 5 + ["skip"] + ["ok"] * 4
    assert [item[1] for item in lines] == [
        "uv and Python",
        "server executable csi",
        "tool-list fingerprint csi/main",
        "tool-list fingerprint csi/long",
        "installed host programs",
        "integrity level",
        "workspace",
        "timeouts",
        "lock directory",
        "unreleased tools",
    ]
    joined = "\n".join(item[2] for item in lines)
    assert "uv 0.9.0" in joined
    assert "CPython 3.14" in joined
    assert "matches the allowlist" in joined
    assert "read_only=False" in joined
    assert "script_enabled=False" in joined
    assert "ETABS 22" in joined
    assert "local" in joined
    assert "Sasaah default 120 s" in joined
    assert "host-etabs-99-100.lock" in joined
    assert "host-etabs-7-a_b.lock" not in joined
    assert str(exe) not in table
    assert exe.name in table
    assert str(install) not in table
    assert "single topology" not in table
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False)
    report = doctor.DoctorReport.model_validate_json(text)
    assert code == 0
    assert [(c.name, c.status) for c in report.checks] == [(item[1], item[0]) for item in lines]
    assert str(exe) not in text
    code, shown = _run(doctor, config, deps, json_output=True, show_paths=True)
    assert code == 0
    shown_report = doctor.DoctorReport.model_validate_json(shown)
    assert any(str(exe) in check.detail for check in shown_report.checks)
    assert any(str(install) in check.detail for check in shown_report.checks)

    _write(config, str(exe), "c" * 64, str(install), [("main", '"session", "call"', 30), ("long", '"long"', 900)])
    code, bad = _run(doctor, config, deps, json_output=True, show_paths=False)
    assert code == 1
    assert "differs" in bad

    missing = tmp_path / "missing-server"
    _write(config, str(missing), sha, str(install), [("main", '"session", "call"', 30)])
    code, gone = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "missing" in gone
    assert "single topology" in gone
    assert "30" in gone
    assert "120" in gone

    _write(
        config, str(exe), sha, str(tmp_path / "absent"), [("main", '"session", "call"', 30), ("long", '"long"', 900)]
    )
    code, absent = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "missing" in absent

    net = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
        location=FakeLocationProbe(default=LocationClass.NETWORK),
    )
    _write(config, str(exe), sha, str(install), [("main", '"session", "call"', 30), ("long", '"long"', 900)])
    code, network = _run(doctor, config, net, json_output=False, show_paths=False)
    assert code == 1
    assert "not local" in network

    no_uv = _deps(
        doctor,
        home,
        which=lambda _name: None,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, pathless = _run(doctor, config, no_uv, json_output=False, show_paths=False)
    assert code == 1
    assert "PATH" in pathless

    other = _deps(
        doctor,
        home,
        implementation="PyPy",
        version=(3, 13),
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, python = _run(doctor, config, other, json_output=False, show_paths=False)
    assert code == 1
    assert "CPython 3.14" in python

    flagged = dict(facts)
    flagged["csi", "main"] = doctor.RoleFacts(schemas, {"read_only": True, "script_enabled": False}, None)
    flagged_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(flagged),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, flags = _run(doctor, config, flagged_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "read_only is not false" in flags

    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x", encoding="utf-8")
    blocked_deps = _deps(
        doctor,
        blocked,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, locked = _run(doctor, config, blocked_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "not writable" in locked

    live_config = tmp_path / "live.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "sasaah_csi" / "server.py"
    _write(
        live_config,
        sys.executable,
        _sha(Path(sys.executable)),
        str(install),
        [("main", '"session", "call"', 30)],
        args=[str(fake), "--disable-script"],
    )
    live_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=doctor.LiveRoles(),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, started = _run(doctor, live_config, live_deps, json_output=False, show_paths=False)
    assert "read_only=False" in started
    assert "script_enabled=False" in started
    assert code == 1  # the one-tool allowlist fingerprint is not the fake's csi_status schema


class _Warn:
    name = "page"

    def checks(self) -> tuple[Any, ...]:
        import eng_harness.doctor as doctor

        return (doctor.Check(name="page binding", status="warn", detail="127.0.0.1"),)


class _Fail:
    name = "calendar"

    def checks(self) -> tuple[Any, ...]:
        import eng_harness.doctor as doctor

        return (doctor.Check(name="calendar", status="fail", detail="not gregorian"),)


class _Boom:
    name = "locale"

    def checks(self) -> tuple[Any, ...]:
        raise RuntimeError("boom")


def test_extra_checks_and_unreleased_tools(tmp_path: Path) -> None:
    """AC39: extra checks follow section 4.9, a failure exits 1, a raising provider is one fail; unreleased warns."""
    import eng_harness.doctor as doctor

    exe = tmp_path / "sasaah-csi-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "ETABS"
    install.mkdir()
    schemas = {"csi_status": SCHEMA, "csi_attach": SCHEMA}
    entries = [
        _tool("csi_status"),
        _tool("csi_attach", release="unreleased", release_record="docs/gaps/attach.md"),
    ]
    allowlist = _allowlist(entries, schemas)
    status = {"read_only": False, "script_enabled": False}
    facts = {("csi", "main"): doctor.RoleFacts(schemas, status, None)}
    config = tmp_path / "harness.toml"
    _write(config, str(exe), _sha(exe), str(install), [("main", '"session"', 30)], cli=True)
    home = tmp_path / "home"
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        inspector=_Procs({}),
    )
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False, extra=(_Warn(),))
    report = doctor.DoctorReport.model_validate_json(text)
    assert code == 0
    names = [item.name for item in report.checks]
    assert names[-1] == "page binding"
    assert names.index("unreleased tools") < names.index("page binding")
    released = next(item for item in report.checks if item.name == "unreleased tools")
    assert released.status == "warn"
    assert "csi_attach (docs/gaps/attach.md)" in released.detail
    assert "prep (docs/gaps/prep.md)" in released.detail

    code, failed = _run(doctor, config, deps, json_output=True, show_paths=False, extra=(_Fail(),))
    assert code == 1
    assert "not gregorian" in failed

    code, blown = _run(doctor, config, deps, json_output=True, show_paths=False, extra=(_Boom(), _Warn()))
    blown_report = doctor.DoctorReport.model_validate_json(blown)
    assert code == 1
    by_name = {item.name: item for item in blown_report.checks}
    assert by_name["locale"].status == "fail"
    assert by_name["locale"].detail == "RuntimeError"
    assert by_name["page binding"].status == "warn"
    assert blown_report.checks[-2].name == "locale"
    assert blown_report.checks[-1].name == "page binding"


def test_live_roles_use_platform_launcher(tmp_path: Path, monkeypatch: Any) -> None:
    """AC49: the roles start through `platform_launcher` over the inspector the doctor reports with."""
    import eng_harness.doctor as doctor

    seen: list[object] = []
    inspector = _Procs({})
    sentinel = object()

    class _Manager:
        def __init__(self, config: object, run_dir: Path, *, launcher: object = None) -> None:
            seen.append(launcher)
            self.servers = config

        async def __aenter__(self) -> _Manager:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

    def launcher_of(given: object) -> object:
        seen.append(given)
        return sentinel

    monkeypatch.setattr(doctor, "platform_launcher", launcher_of)
    monkeypatch.setattr(doctor, "ServerManager", _Manager)
    assert doctor.LiveRoles(inspector).inspect(ServersConfig(), tmp_path) == {}
    assert seen == [inspector, sentinel]


def test_no_config_file_and_environment(tmp_path: Path) -> None:
    """AC49: `run(None, ...)` checks no server section; `env` replaces the environment of the dependencies."""
    from io import StringIO

    import eng_harness.doctor as doctor

    home = tmp_path / "home"
    blocked = tmp_path / "file"
    blocked.write_text("not a folder", encoding="utf-8")
    deps = _deps(doctor, home, env={"ENG_WORKSPACE": str(home / "ws"), "XDG_STATE_HOME": str(blocked)})
    own = StringIO()
    assert doctor.run(None, json_output=False, show_paths=False, out=own, deps=deps) == 1
    assert "lock directory | " in own.getvalue()
    assert "not writable" in own.getvalue()
    given = StringIO()
    env = {"ENG_WORKSPACE": str(home / "ws"), "XDG_STATE_HOME": str(tmp_path / "state")}
    assert doctor.run(None, json_output=False, show_paths=False, out=given, deps=deps, env=env) == 0
    rows = [line.split(" | ") for line in given.getvalue().splitlines()]
    names = [row[1] for row in rows]
    assert not any(name.startswith(("server executable", "tool-list fingerprint")) for name in names)
    assert ["ok", "lock directory", "writable; no stale lock"] in rows
    assert ["ok", "installed host programs", "none declared"] in rows


def _write_revit(
    path: Path,
    command: str,
    sha: str,
    addin: str,
    addin_sha: str,
    pipe: str,
    *,
    write_timeout_s: int,
    read_timeout_s: int = 90,
) -> None:
    """Minimal `[servers.revit]` section (spec 0011 section 4.2)."""
    path.write_text(
        "\n".join(
            [
                "[servers.revit]",
                'adapter = "sasaah-revit-mcp"',
                f"command = {json.dumps(command)}",
                f"pipe_name = {json.dumps(pipe)}",
                "client_grace_s = 5",
                "shutdown_grace_s = 1",
                (
                    f'build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{sha}", '
                    f'addin_sha256 = ["{addin_sha}"], addin_paths = [{json.dumps(addin)}] }}'
                ),
                'host_key = "revit"',
                "",
                "[servers.revit.roles.read]",
                'classes = ["session", "call"]',
                f"call_timeout_s = {read_timeout_s}",
                "",
                "[servers.revit.roles.write]",
                'classes = ["attended"]',
                f"call_timeout_s = {write_timeout_s}",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_revit_checks(tmp_path: Path) -> None:
    """AC32: Revit doctor rows for pipe/bridge, hashes, toolset, version, document, timeout warn; fail exits 1."""
    import eng_harness.doctor as doctor

    exe = tmp_path / "sasaah-revit-mcp"
    exe.write_bytes(b"revit-server-bytes")
    addin = tmp_path / "Sasaah.Agent.Revit.Bridge.dll"
    addin.write_bytes(b"revit-addin-bytes")
    sha, addin_sha = _sha(exe), _sha(addin)
    pipe = r"\\.\pipe\sasaah.revit.bridge.v1"
    # Spec 0011 section 4.4: bridge-destructive MCP names (kind destructive).
    destructive = {
        "revit_set_type_parameter_values",
        "revit_set_element_parameter_values",
        "revit_set_parameter_value_by_guid",
        "revit_change_element_type",
    }
    schemas = dict.fromkeys(("revit_connection_status", "revit_ping", *destructive), SCHEMA)
    status = {
        "ping_status": "ok",
        "catalog_version": "cat-1",
        "pipe_name": pipe,
        "revit_version": "2026",
        "title": "Tower",
        "path": r"C:\models\Tower.rvt",
    }
    facts = {
        ("revit", "read"): doctor.RoleFacts({"revit_connection_status": SCHEMA}, status, None),
        ("revit", "write"): doctor.RoleFacts(schemas, status, None),
    }
    home = tmp_path / "home"
    config = tmp_path / "harness.toml"
    _write_revit(config, str(exe), sha, str(addin), addin_sha, pipe, write_timeout_s=90)
    deps = _deps(doctor, home, roles=_Roles(facts), inspector=_Procs({}))
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 0
    lines = [line.split(" | ", 2) for line in table.splitlines()]
    by_name = {name: (row_status, detail) for row_status, name, detail in lines}
    assert "pipe and bridge revit" in by_name
    assert by_name["pipe and bridge revit"][0] == "ok"
    assert "sasaah.revit.bridge.v1" in by_name["pipe and bridge revit"][1]
    assert "ping_status=ok" in by_name["pipe and bridge revit"][1]
    assert "add-in hashes revit" in by_name
    assert by_name["add-in hashes revit"][0] == "ok"
    assert "matches" in by_name["add-in hashes revit"][1]
    assert "destructive toolset revit" in by_name
    assert by_name["destructive toolset revit"][0] == "ok"
    assert "Revit version revit" in by_name
    assert "2026" in by_name["Revit version revit"][1]
    assert "open document revit" in by_name
    assert "Tower.rvt" in by_name["open document revit"][1]
    assert "write call_timeout_s revit" in by_name
    assert by_name["write call_timeout_s revit"][0] == "ok"
    assert "60" in by_name["write call_timeout_s revit"][1]
    assert by_name["server executable revit"][0] == "ok"
    # No CSI fingerprint rows for Revit (spec 0011 AC32; CSI flags do not apply).
    assert not any(name.startswith("tool-list fingerprint revit/") for name in by_name)

    # Write timeout not greater than the add-in queue deadline (60 s, §4.2 rule 1) → warn, exit still 0.
    _write_revit(config, str(exe), sha, str(addin), addin_sha, pipe, write_timeout_s=60)
    code, warned = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 0
    warn_row = next(line for line in warned.splitlines() if "write call_timeout_s revit" in line)
    assert warn_row.startswith("warn |")
    assert "60" in warn_row

    # Bridge down → fail and exit 1.
    down = dict(status, ping_status="down")
    down_facts = {
        ("revit", "read"): doctor.RoleFacts({"revit_connection_status": SCHEMA}, down, None),
        ("revit", "write"): doctor.RoleFacts(schemas, down, None),
    }
    _write_revit(config, str(exe), sha, str(addin), addin_sha, pipe, write_timeout_s=90)
    code, failed = _run(
        doctor,
        config,
        _deps(doctor, home, roles=_Roles(down_facts), inspector=_Procs({})),
        json_output=False,
        show_paths=False,
    )
    assert code == 1
    assert "ping_status" in failed
    assert "fail | pipe and bridge revit |" in failed

    # Destructive toolset off (write tools missing) → fail naming bridgeToolsets.
    off_facts = {
        ("revit", "read"): doctor.RoleFacts({"revit_connection_status": SCHEMA}, status, None),
        ("revit", "write"): doctor.RoleFacts({"revit_connection_status": SCHEMA}, status, None),
    }
    code, toolset = _run(
        doctor,
        config,
        _deps(doctor, home, roles=_Roles(off_facts), inspector=_Procs({})),
        json_output=False,
        show_paths=False,
    )
    assert code == 1
    assert "bridgeToolsets" in toolset
    assert "fail | destructive toolset revit |" in toolset

    # Add-in hash mismatch → fail.
    _write_revit(config, str(exe), sha, str(addin), "b" * 64, pipe, write_timeout_s=90)
    code, bad_addin = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | add-in hashes revit |" in bad_addin


def _write_etabs(
    path: Path,
    command: str,
    install: str,
    *,
    commit: str,
    version: str,
    lock: str = "1" * 64,
    host_key: str = "etabs",
    project: str | None = None,
) -> None:
    """Minimal `[servers.etabs_mcp]` section (spec 0016 section 4.2)."""
    serve_args = (
        f'["run", "--project", {json.dumps(project)}, "etabs-mcp", "serve", "--toolsets", "core,read", '
        '"--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]'
        if project is not None
        else '["serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", '
        '"--timeout-long", "7200"]'
    )
    path.write_text(
        "\n".join(
            [
                "[servers.etabs_mcp]",
                'adapter = "etabs-mcp"',
                f"command = {json.dumps(command)}",
                f"args = {serve_args}",
                "client_grace_s = 5",
                "max_restarts_per_run = 1",
                "shutdown_grace_s = 5",
                f'build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "{version}" }}',
                f'host_key = "{host_key}"',
                "audit_log = false",
                "",
                "[servers.etabs_mcp.roles.main]",
                'classes = ["session", "call", "long"]',
                "call_timeout_s = 30",
                "",
                "[host_programs.etabs]",
                'executables = ["ETABS.exe"]',
                f"install_dirs = [{json.dumps(install)}]",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _etabs_schemas() -> dict[str, Any]:
    """The live input schemas of the synthetic fake (its tool list is generated from them)."""
    documented = json.loads(
        (Path(__file__).resolve().parents[1] / "fakes" / "etabs_mcp" / "schemas.json").read_text(encoding="utf-8")
    )
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


def _etabs_status() -> dict[str, Any]:
    """A server-info reply in the real server's envelope shape (version and host in `data`)."""
    return {
        "ok": True,
        "kind": "etabs.server_info/1",
        "summary": {"version": "0.1.0", "host_connected": True, "toolsets": ["core", "read"]},
        "data": {
            "server": "etabs-mcp",
            "version": "0.1.0",
            "enabled_toolsets": ["core", "read"],
            "host": {"connected": True, "program": "ETABS", "version": "22.0.0", "mode": "launch", "pid": 4242},
        },
    }


def test_etabs_mcp_checks_and_output(tmp_path: Path) -> None:
    """AC19: the public doctor reports the etabs entry point, pin, live fingerprint and install probe."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    allow = etabs_mcp_allowlist()
    exe = tmp_path / "etabs-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "ETABS"
    install.mkdir()
    home = tmp_path / "home"
    schemas = _etabs_schemas()
    status = _etabs_status()
    facts = {("etabs_mcp", "main"): doctor.RoleFacts(schemas, status, None)}
    config = tmp_path / "harness.toml"
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 0
    lines = [line.split(" | ", 2) for line in table.splitlines()]
    assert [item[1] for item in lines] == [
        "uv and Python",
        "server executable etabs_mcp",
        "ETABS pinned build etabs_mcp",
        "etabs_get_server_info etabs_mcp",
        "tool-list fingerprint etabs_mcp/main",
        "installed host programs",
        "integrity level",
        "workspace",
        "timeouts",
        "lock directory",
        "unreleased tools",
    ]
    assert [item[0] for item in lines] == ["ok"] * 6 + ["skip", "ok", "warn", "ok", "ok"]
    by_name = {name: (row_status, detail) for row_status, name, detail in lines}
    assert allow.sasaah_commit[:12] in by_name["ETABS pinned build etabs_mcp"][1]
    assert "0.1.0" in by_name["etabs_get_server_info etabs_mcp"][1]
    assert "ETABS 22.0.0" in by_name["etabs_get_server_info etabs_mcp"][1]
    assert "matches the allowlist" in by_name["tool-list fingerprint etabs_mcp/main"][1]
    assert "etabs" in by_name["installed host programs"][1]
    assert "present" in by_name["installed host programs"][1]
    assert "single topology" in by_name["timeouts"][1]
    assert str(exe) not in table
    assert exe.name in table
    assert str(install) not in table
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False)
    report = doctor.DoctorReport.model_validate_json(text)
    assert code == 0
    assert [(item.name, item.status) for item in report.checks] == [(name, state) for state, name, _ in lines]
    code, shown = _run(doctor, config, deps, json_output=True, show_paths=True)
    shown_report = doctor.DoctorReport.model_validate_json(shown)
    shown_by_name = {item.name: item.detail for item in shown_report.checks}
    assert str(exe) in shown_by_name["server executable etabs_mcp"]
    assert str(install) in shown_by_name["installed host programs"]

    _write_etabs(config, str(exe), str(install), commit="b" * 40, version="0.1.0")
    code, bad_commit = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | ETABS pinned build etabs_mcp |" in bad_commit
    assert "expected" in bad_commit

    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="9.9.9")
    code, bad_version = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | etabs_get_server_info etabs_mcp |" in bad_version
    assert "9.9.9" in bad_version
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")

    down = {**status, "data": {**status["data"], "version": "9.9.8"}}
    down_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(
            {
                ("etabs_mcp", "main"): doctor.RoleFacts(
                    schemas,
                    down,
                    None,
                )
            }
        ),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, live_version = _run(doctor, config, down_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | etabs_get_server_info etabs_mcp |" in live_version
    assert "9.9.8" in live_version

    error_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("etabs_mcp", "main"): doctor.RoleFacts(schemas, None, "the role was not inspected")}),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, errored = _run(doctor, config, error_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | etabs_get_server_info etabs_mcp |" in errored

    missing_version = {
        **status,
        "data": {key: value for key, value in status["data"].items() if key != "version"},
    }
    missing_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("etabs_mcp", "main"): doctor.RoleFacts(schemas, missing_version, None)}),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, no_version = _run(doctor, config, missing_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "version is missing" in no_version

    short = {name: schema for name, schema in schemas.items() if name != "etabs_open_model"}
    short_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("etabs_mcp", "main"): doctor.RoleFacts(short, status, None)}),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, missing_tool = _run(doctor, config, short_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | tool-list fingerprint etabs_mcp/main |" in missing_tool
    assert "etabs_open_model" in missing_tool

    tampered = dict(schemas, etabs_open_model={"type": "object", "properties": {"other": {}}})
    tampered_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("etabs_mcp", "main"): doctor.RoleFacts(tampered, status, None)}),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, differs = _run(doctor, config, tampered_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "differs from the allowlist" in differs

    _write_etabs(config, str(tmp_path / "missing-server"), str(install), commit=allow.sasaah_commit, version="0.1.0")
    code, gone = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "missing" in gone
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")

    none_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: None,
        inspector=_Procs({}),
    )
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")
    code, no_allowlist = _run(doctor, config, none_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "no allowlist is packaged for this adapter" in no_allowlist


@pytest.mark.parametrize(("route", "requirement"), [("native", "hidden calculator"), ("rest", "service")])
def test_idea_section(tmp_path: Path, route: str, requirement: str) -> None:
    """Spec 0014 AC22: the public doctor reports IDEA build, status, route and shared read timeout."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.idea import idea_allowlist

    allow = idea_allowlist(route)
    exe = tmp_path / "sasaah-idea-mcp"
    exe.write_bytes(b"synthetic IDEA server")
    sha = _sha(exe)
    config = tmp_path / "harness.toml"
    service_url = 'service_url = "http://127.0.0.1:9/"\n' if route == "rest" else ""
    config.write_text(
        f"""[servers.idea]
adapter = "sasaah-idea-mcp"
command = {json.dumps(str(exe))}
args = ["--disable-script"]
route = "{route}"
audit_log = false
host_key = "idea"
client_grace_s = 2
{service_url}build = {{ sasaah_commit = "{allow.sasaah_commit}", exe_sha256 = "{sha}" }}
[servers.idea.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 90
""",
        encoding="utf-8",
    )
    status = {"installed": DEFAULT_INSTALLED, "service": DEFAULT_SERVICE, "read_only": False, "script_enabled": False}
    schemas = {name: schema for name, schema in TOOLS.items() if name != SCRIPT_TOOL}
    facts = {("idea", "main"): doctor.RoleFacts(schemas, status, None)}
    deps = _deps(doctor, tmp_path, roles=_Roles(facts), allowlist_for=lambda adapter: allow)
    _, report = _run(doctor, config, deps, json_output=False, show_paths=False)

    rows = [line.lower() for line in report.splitlines()]
    assert any(re.search(rf"\b{route}\b", row) and requirement in row for row in rows), report
    for fact in (allow.sasaah_commit[:12], sha, "24.1", "reachable", "read_only", "script_enabled"):
        assert fact.lower() in report.lower(), report
    assert any(row.startswith("warn |") and "120" in row and "90" in row and "read" in row for row in rows), report


def _write_sap2000_mcp(
    path: Path, command: str, commit: str, lock: str, version: str, install: str, *, project: str | None = None
) -> None:
    """Minimal `[servers.sap2000]` section (spec 0018 section 4.1); `project` adds the `uv run --project` prefix."""
    args = [
        *(["run", "--project", project] if project is not None else []),
        "--host-mode",
        "launch",
        "--toolsets",
        "core,read,tables",
        "--timeout-fast",
        "5",
        "--timeout-normal",
        "30",
        "--timeout-long",
        "60",
        "--include-unverified",
    ]
    path.write_text(
        "\n".join(
            [
                "[servers.sap2000]",
                'adapter = "sap2000-mcp"',
                f"command = {json.dumps(command)}",
                f"args = {json.dumps(args)}",
                "audit_log = false",
                "client_grace_s = 5",
                "shutdown_grace_s = 1",
                (f'build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "{version}" }}'),
                'host_key = "sap2000"',
                'product = "SAP2000"',
                "",
                "[servers.sap2000.roles.main]",
                'classes = ["session", "call", "long"]',
                "call_timeout_s = 30",
                "",
                "[host_programs.sap2000]",
                'executables = ["SAP2000.exe"]',
                f"install_dirs = [{json.dumps(install)}]",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _sap2000_status_envelope(
    version: str = "0.1.0",
    *,
    host_mode: str = "launch",
    connected: bool = True,
    server_name: str = "sap2000-mcp",
    toolsets: list[str] | None = None,
) -> dict[str, Any]:
    """A `sap_get_server_info` success envelope with the T7 toolsets."""
    return {
        "ok": True,
        "kind": "sap.server_info/1",
        "summary": {"server_version": version, "connected": connected},
        "data": {
            "server_name": server_name,
            "server_version": version,
            "enabled_toolsets": (
                toolsets
                if toolsets is not None
                else ["core", "read", "results", "file", "define", "edit", "loads", "analysis", "tables", "host_design"]
            ),
            "host_mode": host_mode,
            "connected": connected,
            "host_version": "26.0.0",
            "adapter": "com",
        },
        "complete": True,
        "warnings": [],
        "provenance": {"tool": "sap2000-mcp/test", "host": {"program": "SAP2000", "pid": 4242}},
    }


def test_sap2000_mcp_checks_and_output(tmp_path: Path) -> None:
    """AC20: the sap2000-mcp doctor rows for the pinned build, server info and tool-list fingerprint."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    allow = sap2000_mcp_allowlist()
    exe = tmp_path / "sap2000-mcp"
    exe.write_bytes(b"synthetic sap2000-mcp server")
    install = tmp_path / "SAP2000"
    install.mkdir()
    home = tmp_path / "home"
    lock_dir = home / ".local" / "state" / "eng" / "locks"
    lock_dir.mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "sap2000_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}
    _write_sap2000_mcp(config, str(exe), allow.sasaah_commit, "8" * 64, "0.1.0", str(install))

    def run_with(
        status: dict[str, Any] | None, tools: Mapping[str, Any], *, error: str | None = None
    ) -> tuple[int, str]:
        facts = {("sap2000", "main"): doctor.RoleFacts(dict(tools), status, error)}
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    code, table = run_with(_sap2000_status_envelope(), schemas)
    assert code == 0
    rows = [line.split(" | ") for line in table.splitlines()]
    names = [row[1] for row in rows]
    assert "sap2000-mcp pinned build sap2000" in names
    assert "sap_get_server_info sap2000" in names
    assert "tool-list fingerprint sap2000/main" in names
    assert "single topology" in table
    assert "matches the allowlist" in table

    _write_sap2000_mcp(config, str(exe), "0" * 40, "8" * 64, "0.1.0", str(install))
    code, bad_commit = run_with(_sap2000_status_envelope(), schemas)
    assert code == 1
    assert "fail | sap2000-mcp pinned build sap2000 |" in bad_commit
    _write_sap2000_mcp(config, str(exe), allow.sasaah_commit, "8" * 64, "0.1.0", str(install))

    code, refused = run_with(None, schemas, error="the role was not inspected")
    assert code == 1
    assert "fail | sap_get_server_info sap2000 | the role was not inspected" in refused
    assert "ok | tool-list fingerprint sap2000/main | matches the allowlist" in refused

    code, failed = run_with(None, {}, error="the role was not inspected")
    assert code == 1
    assert "fail | tool-list fingerprint sap2000/main | the role was not inspected" in failed

    for envelope, detail in (
        (_sap2000_status_envelope(connected=False), "connected=False"),
        (_sap2000_status_envelope(host_mode="attach"), "host_mode=attach"),
        (_sap2000_status_envelope(version="9.9.9"), "server_version=9.9.9"),
        (_sap2000_status_envelope(server_name="other-mcp"), "server_name=other-mcp"),
        (
            _sap2000_status_envelope(toolsets=["core", "read", "plans", "view"]),
            "forbidden toolsets enabled: plans, view",
        ),
    ):
        code, broken = run_with(envelope, schemas)
        assert code == 1, detail
        assert "fail | sap_get_server_info sap2000 | " in broken, detail
        assert detail in broken, detail

    kept = {name: schemas[name] for name in allow.tool_names if name != "sap_read_table"}
    code, missing = run_with(_sap2000_status_envelope(), kept)
    assert code == 1
    assert "fail | tool-list fingerprint sap2000/main | allowlisted tool sap_read_table is not listed" in missing

    other = dict(schemas)
    other["sap_list_tables"] = {"type": "object", "properties": {"offset": {"type": "integer"}}}
    code, differs = run_with(_sap2000_status_envelope(), other)
    assert code == 1
    assert "fail | tool-list fingerprint sap2000/main | differs from the allowlist" in differs

    gone = tmp_path / "missing-server"
    _write_sap2000_mcp(config, str(gone), allow.sasaah_commit, "8" * 64, "0.1.0", str(install))
    code, gone_table = run_with(_sap2000_status_envelope(), schemas)
    assert code == 1
    assert "fail | server executable sap2000 |" in gone_table


def test_sap2000_mcp_pinned_build_reads_the_project_checkout(tmp_path: Path) -> None:
    """Lane 9b (spec 0018 section 4.1, Q8): with `uv run --project <checkout>` in args, the doctor's pinned-build
    row compares the checkout HEAD and uv.lock hash with the pin, not only the pin strings."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist

    checkout, head, lock = _git_checkout(tmp_path / "sap2000-checkout")
    # The injected allowlist is re-pinned on the throwaway checkout's HEAD, as in the revit-mcp doctor test.
    allow = sap2000_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    exe = tmp_path / "sap2000-mcp"
    exe.write_bytes(b"synthetic sap2000-mcp server")
    install = tmp_path / "SAP2000"
    install.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "sap2000_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}

    def run_with() -> tuple[int, str]:
        facts = {("sap2000", "main"): doctor.RoleFacts(dict(schemas), _sap2000_status_envelope(), None)}
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    _write_sap2000_mcp(config, str(exe), head, lock, "0.1.0", str(install), project=str(checkout))
    code, table = run_with()
    assert code == 0, table
    assert "ok | sap2000-mcp pinned build sap2000 |" in table

    # The section pin moves off the checkout HEAD (the allowlist follows the section, so only the
    # checkout comparison can fail the row).
    allow = allow.model_copy(update={"sasaah_commit": "0" * 40})
    _write_sap2000_mcp(config, str(exe), "0" * 40, lock, "0.1.0", str(install), project=str(checkout))
    code, stale_head = run_with()
    assert code == 1
    assert "fail | sap2000-mcp pinned build sap2000 |" in stale_head
    assert "checkout HEAD" in stale_head

    allow = allow.model_copy(update={"sasaah_commit": head})
    _write_sap2000_mcp(config, str(exe), head, "0" * 64, "0.1.0", str(install), project=str(checkout))
    code, stale_lock = run_with()
    assert code == 1
    assert "fail | sap2000-mcp pinned build sap2000 |" in stale_lock
    assert "uv.lock" in stale_lock

    # A --project directory without .git cannot give a HEAD.
    plain = tmp_path / "plain-checkout"
    plain.mkdir()
    (plain / "uv.lock").write_bytes((checkout / "uv.lock").read_bytes())
    _write_sap2000_mcp(config, str(exe), head, lock, "0.1.0", str(install), project=str(plain))
    code, no_git = run_with()
    assert code == 1
    assert "fail | sap2000-mcp pinned build sap2000 |" in no_git
    assert ".git" in no_git


def test_etabs_mcp_pinned_build_reads_the_checkout(tmp_path: Path) -> None:
    """Lane 20: the ETABS pinned-build row compares the entry-point/`--project` checkout HEAD and
    `uv.lock` with the pin (fail closed outside a checkout), warns for an interpreter section,
    and still runs under `--no-servers`."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    checkout, head, lock = _git_checkout(tmp_path / "etabs-checkout")
    entry = checkout / ".venv" / "Scripts" / "etabs-mcp.exe"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"")
    allow = etabs_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    install = tmp_path / "ETABS"
    install.mkdir()
    home = tmp_path / "home"
    config = tmp_path / "harness.toml"
    schemas, status = _etabs_schemas(), _etabs_status()

    def run_with(*, no_servers: bool = False) -> tuple[int, str]:
        facts = {("etabs_mcp", "main"): doctor.RoleFacts(dict(schemas), status, None)}
        hosts = _NeverRoles() if no_servers else _Roles(facts)
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=hosts,
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=no_servers)

    _write_etabs(config, str(entry), str(install), commit=head, version="0.1.0", lock=lock)
    code, table = run_with()
    assert code == 0, table
    assert "ok | ETABS pinned build etabs_mcp |" in table

    code, table = run_with(no_servers=True)
    assert code == 0, table
    assert "ok | ETABS pinned build etabs_mcp |" in table

    _write_etabs(config, str(entry), str(install), commit="0" * 40, version="0.1.0", lock=lock)
    # The allowlist follows the section pin, so only the checkout comparison can fail the row.
    allow = allow.model_copy(update={"sasaah_commit": "0" * 40})
    code, table = run_with()
    assert code == 1
    assert "fail | ETABS pinned build etabs_mcp |" in table
    assert "checkout HEAD differs" in table
    allow = allow.model_copy(update={"sasaah_commit": head})

    _write_etabs(config, str(entry), str(install), commit=head, version="0.1.0", lock="0" * 64)
    code, table = run_with()
    assert code == 1
    assert "fail | ETABS pinned build etabs_mcp |" in table
    assert "uv.lock SHA-256 differs" in table

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "etabs-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    _write_etabs(config, str(outside), str(install), commit=head, version="0.1.0", lock=lock)
    code, table = run_with()
    assert code == 1
    assert "fail | ETABS pinned build etabs_mcp |" in table
    assert "checkout cannot be found" in table

    uv = tmp_path / "uv"
    uv.write_bytes(b"")
    _write_etabs(config, str(uv), str(install), commit=head, version="0.1.0", lock=lock, project=str(checkout))
    code, table = run_with()
    assert code == 0, table
    assert "ok | ETABS pinned build etabs_mcp |" in table

    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    _write_etabs(config, str(interpreter), str(install), commit=head, version="0.1.0", lock=lock)
    code, table = run_with()
    assert code == 0, table
    assert "warn | ETABS pinned build etabs_mcp |" in table
    assert "checkout not checked: the section runs an interpreter, not a server entry point" in table


def _write_generic(
    path: Path,
    command: str,
    install: str,
    *,
    version: str,
    commit: str | None = None,
    lock: str | None = None,
    project: str | None = None,
) -> None:
    """Minimal `[servers.draw]` section (spec 0022 section 4.3): the owner triple or the version alone."""
    pin = f'version = "{version}"'
    if commit is not None or lock is not None:
        pin = f'server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "{version}"'
    serve_args = (
        f'["run", "--project", {json.dumps(project)}, "test-mcp", "serve", "--toolsets", "core,read"]'
        if project is not None
        else '["serve", "--toolsets", "core,read"]'
    )
    path.write_text(
        "\n".join(
            [
                "[servers.draw]",
                'adapter = "generic-mcp"',
                f"command = {json.dumps(command)}",
                f"args = {serve_args}",
                "client_grace_s = 5",
                "max_restarts_per_run = 1",
                "shutdown_grace_s = 5",
                f"build = {{ {pin} }}",
                'host_key = "test"',
                'profile = "test_fake"',
                "",
                "[servers.draw.roles.main]",
                'classes = ["session", "call", "long"]',
                "call_timeout_s = 30",
                "",
                "[host_programs.test]",
                'executables = ["test.exe"]',
                f"install_dirs = [{json.dumps(install)}]",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _generic_profile() -> Any:
    """The reviewed T2 test profile driving the synthetic fake."""
    from eng_harness.adapters.generic_mcp import load_profile

    fake = Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp"
    return load_profile((fake / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _generic_schemas() -> dict[str, Any]:
    """The live input schemas of the synthetic fake (its tool list is generated from them)."""
    documented = json.loads(
        (Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp" / "schemas.json").read_text(encoding="utf-8")
    )
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


def _generic_status(version: str = "0.1.0", *, capabilities: dict[str, Any] | None = None) -> dict[str, Any]:
    """A `test_get_server_info` success envelope in the fake's shape (only what the doctor rows read)."""
    return {
        "ok": True,
        "kind": "test.server_info/1",
        "summary": {"toolsets_count": 4, "version": version},
        "data": {
            "capabilities": (
                {"dwg_conversion": False, "reconcile": True, "sessions": True} if capabilities is None else capabilities
            ),
            "server": "test-mcp",
            "toolsets": ["convert", "core", "edit", "read"],
            "version": version,
        },
        "complete": True,
        "warnings": [],
        "provenance": {"tool": "test-mcp/test_get_server_info", "tool_version": version},
    }


def test_generic_mcp_checks_and_output(tmp_path: Path) -> None:
    """AC11: the public doctor reports the profiled entry point, pin, live version, fingerprint and converters."""
    import eng_harness.doctor as doctor

    profile = _generic_profile()
    exe = tmp_path / "test-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "test"
    install.mkdir()
    home = tmp_path / "home"
    schemas = _generic_schemas()
    status = _generic_status()
    config = tmp_path / "harness.toml"
    _write_generic(config, str(exe), str(install), version="0.1.0")

    def run_with(
        reported: dict[str, Any] | None, tools: Mapping[str, Any], *, error: str | None = None
    ) -> tuple[int, str]:
        facts = {("draw", "main"): doctor.RoleFacts(dict(tools), reported, error)}
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: profile,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    code, table = run_with(status, schemas)
    assert code == 0
    lines = [line.split(" | ", 2) for line in table.splitlines()]
    assert [item[1] for item in lines] == [
        "uv and Python",
        "server executable draw",
        "generic-mcp pinned build draw",
        "test_get_server_info draw",
        "tool-list fingerprint draw/main",
        "converters draw",
        "installed host programs",
        "integrity level",
        "workspace",
        "timeouts",
        "lock directory",
        "unreleased tools",
    ]
    assert [item[0] for item in lines] == ["ok"] * 7 + ["skip", "ok", "warn", "ok", "ok"]
    by_name = {name: (row_status, detail) for row_status, name, detail in lines}
    assert "0.1.0" in by_name["generic-mcp pinned build draw"][1]
    assert "third-party" in by_name["generic-mcp pinned build draw"][1]
    assert "0.1.0" in by_name["test_get_server_info draw"][1]
    assert "test-mcp" in by_name["test_get_server_info draw"][1]
    assert "matches the profile" in by_name["tool-list fingerprint draw/main"][1]
    assert "dwg_conversion" in by_name["converters draw"][1]
    assert "test" in by_name["installed host programs"][1]
    assert "present" in by_name["installed host programs"][1]
    assert "single topology" in by_name["timeouts"][1]
    assert str(exe) not in table
    assert exe.name in table
    assert str(install) not in table
    code, text = _run(
        doctor,
        config,
        _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=_Roles({("draw", "main"): doctor.RoleFacts(schemas, status, None)}),
            allowlist_for=lambda _adapter: profile,
            inspector=_Procs({}),
        ),
        json_output=True,
        show_paths=False,
    )
    report = doctor.DoctorReport.model_validate_json(text)
    assert code == 0
    assert [(item.name, item.status) for item in report.checks] == [(name, state) for state, name, _ in lines]

    owner = _generic_owner_profile()
    _write_generic(config, str(exe), str(install), version="0.2.0", commit="a" * 40, lock="b" * 64)
    code, pinned = run_with(status, schemas)
    assert code == 1
    assert "fail | generic-mcp pinned build draw |" in pinned
    _write_generic(config, str(exe), str(install), version="0.1.0", commit="a" * 40, lock="b" * 64)
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("draw", "main"): doctor.RoleFacts(schemas, status, None)}),
        allowlist_for=lambda _adapter: owner,
        inspector=_Procs({}),
    )
    code, owned = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 0
    assert "commit aaaaaaaaaaaa" in owned

    _write_generic(config, str(exe), str(install), version="9.9.9")
    code, bad_version = run_with(status, schemas)
    assert code == 1
    assert "fail | generic-mcp pinned build draw |" in bad_version
    assert "9.9.9" in bad_version
    _write_generic(config, str(exe), str(install), version="0.1.0")

    code, refused = run_with(None, schemas, error="the role was not inspected")
    assert code == 1
    assert "fail | test_get_server_info draw | the role was not inspected" in refused
    assert "ok | tool-list fingerprint draw/main | matches the profile" in refused
    assert "warn | converters draw |" in refused

    code, failed = run_with(None, {}, error="the role was not inspected")
    assert code == 1
    assert "fail | tool-list fingerprint draw/main | the role was not inspected" in failed

    down = dict(status, data={**status["data"], "version": "9.9.8"})
    code, live_version = run_with(down, schemas)
    assert code == 1
    assert "fail | test_get_server_info draw |" in live_version
    assert "9.9.8" in live_version

    missing_version = dict(status, data={key: value for key, value in status["data"].items() if key != "version"})
    code, no_version = run_with(missing_version, schemas)
    assert code == 1
    assert "version is missing" in no_version

    code, no_data = run_with({"ok": True}, schemas)
    assert code == 1
    assert "fail | test_get_server_info draw |" in no_data

    code, no_caps = run_with(_generic_status(capabilities={}), schemas)
    assert code == 0
    assert "ok | converters draw |" in no_caps

    bare = {key: value for key, value in status.items() if key != "data"}
    code, no_caps_at_all = run_with(bare, schemas)
    assert code == 1
    assert "fail | test_get_server_info draw |" in no_caps_at_all
    assert "warn | converters draw |" in no_caps_at_all

    short = {name: schema for name, schema in schemas.items() if name != "test_open_drawing"}
    code, missing_tool = run_with(status, short)
    assert code == 1
    assert "fail | tool-list fingerprint draw/main |" in missing_tool
    assert "test_open_drawing" in missing_tool

    tampered = dict(schemas, test_open_drawing={"type": "object", "properties": {"other": {}}})
    code, differs = run_with(status, tampered)
    assert code == 1
    assert "differs from the profile" in differs

    _write_generic(config, str(tmp_path / "missing-server"), str(install), version="0.1.0")
    code, gone = run_with(status, schemas)
    assert code == 1
    assert "fail | server executable draw |" in gone
    _write_generic(config, str(exe), str(install), version="0.1.0")

    none_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles({("draw", "main"): doctor.RoleFacts(schemas, status, None)}),
        allowlist_for=lambda _adapter: None,
        inspector=_Procs({}),
    )
    code, no_profile = _run(doctor, config, none_deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | generic-mcp pinned build draw | no profile is packaged for this adapter" in no_profile
    assert "fail | server status draw | no profile is packaged for this adapter" in no_profile
    assert "fail | tool-list fingerprint draw/main | no profile is packaged for this adapter" in no_profile


def test_generic_pinned_build_reads_the_checkout(tmp_path: Path) -> None:
    """Lane 20: an owner generic profile's pinned-build row compares the entry-point/`--project`
    checkout HEAD and `uv.lock` with the pin (fail closed outside a checkout), warns for an
    interpreter section, and still runs under `--no-servers`."""
    import eng_harness.doctor as doctor

    checkout, head, lock = _git_checkout(tmp_path / "generic-checkout")
    entry = checkout / ".venv" / "Scripts" / "test-mcp.exe"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"")
    profile = _generic_owner_profile(head, lock)
    install = tmp_path / "test"
    install.mkdir()
    home = tmp_path / "home"
    config = tmp_path / "harness.toml"
    schemas, status = _generic_schemas(), _generic_status()

    def run_with(*, no_servers: bool = False) -> tuple[int, str]:
        facts = {("draw", "main"): doctor.RoleFacts(dict(schemas), status, None)}
        hosts = _NeverRoles() if no_servers else _Roles(facts)
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=hosts,
            allowlist_for=lambda _adapter: profile,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=no_servers)

    def write(command: str, *, commit: str = head, pin_lock: str = lock, project: str | None = None) -> None:
        _write_generic(config, command, str(install), version="0.1.0", commit=commit, lock=pin_lock, project=project)

    write(str(entry))
    code, table = run_with()
    assert code == 0, table
    assert "ok | generic-mcp pinned build draw |" in table

    code, table = run_with(no_servers=True)
    assert code == 0, table
    assert "ok | generic-mcp pinned build draw |" in table

    write(str(entry), commit="0" * 40)
    profile = _generic_owner_profile("0" * 40, lock)
    code, table = run_with()
    assert code == 1
    assert "fail | generic-mcp pinned build draw |" in table
    assert "checkout HEAD differs" in table
    profile = _generic_owner_profile(head, lock)

    write(str(entry), pin_lock="0" * 64)
    profile = _generic_owner_profile(head, "0" * 64)
    code, table = run_with()
    assert code == 1
    assert "fail | generic-mcp pinned build draw |" in table
    assert "uv.lock SHA-256 differs" in table
    profile = _generic_owner_profile(head, lock)

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "test-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    write(str(outside))
    code, table = run_with()
    assert code == 1
    assert "fail | generic-mcp pinned build draw |" in table
    assert "checkout cannot be found" in table

    uv = tmp_path / "uv"
    uv.write_bytes(b"")
    write(str(uv), project=str(checkout))
    code, table = run_with()
    assert code == 0, table
    assert "ok | generic-mcp pinned build draw |" in table

    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    write(str(interpreter))
    code, table = run_with()
    assert code == 0, table
    assert "warn | generic-mcp pinned build draw |" in table
    assert "checkout not checked: the section runs an interpreter, not a server entry point" in table


def _generic_tool_entry(tool: Any) -> str:
    """One `[[tool]]` entry round-tripping the reviewed entry (only declared fields are written)."""
    lines = [
        "[[tool]]",
        f'name = "{tool.name}"',
        f'kind = "{tool.kind}"',
        f'timeout_class = "{tool.timeout_class}"',
        f'effect = "{tool.effect}"',
    ]
    if tool.op_id_param is not None:
        lines.append(f'op_id_param = "{tool.op_id_param}"')
    if tool.reconcile_tool is not None:
        lines.append(f'reconcile_tool = "{tool.reconcile_tool}"')
    if tool.readback_tool is not None:
        lines.append(f'readback_tool = "{tool.readback_tool}"')
    return "\n".join(lines)


def _generic_owner_profile(commit: str = "a" * 40, lock: str = "b" * 64) -> Any:
    """A third-party test profile re-pinned as an owner build (the commit and lock beside the version)."""
    from eng_harness.adapters.generic_mcp import load_profile

    profile = _generic_profile()
    tools = "\n".join(_generic_tool_entry(tool) for tool in profile.tools)
    return load_profile(
        f"""adapter = "generic-mcp"
server = "test-mcp"
fingerprint = "{profile.fingerprint}"
fingerprint_source = "recording"
[build]
server_commit = "{commit}"
uv_lock_sha256 = "{lock}"
version = "0.1.0"
{tools}
""",
        "owner.toml",
    )


def test_generic_status_tool_mapping() -> None:
    """The doctor calls the profile's first read-kind tool for the status (spec 0022 AC11)."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.generic_mcp import load_profile

    assert doctor._generic_status_tool(_generic_profile()) == "test_get_server_info"
    assert doctor._doctor_profile(None) is None
    assert doctor._doctor_profile("test_fake") is None
    writes_only = load_profile(
        """adapter = "generic-mcp"
server = "test-mcp"
fingerprint = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
fingerprint_source = "synthetic"
[build]
version = "0.1.0"
[[tool]]
name = "test_write_only"
kind = "write"
timeout_class = "normal"
effect = "write"
""",
        "writes.toml",
    )
    assert doctor._generic_status_tool(writes_only) == "test_write_only"


def _write_safe_mcp(
    path: Path, command: str, commit: str, lock: str, version: str, install: str, *, project: str | None = None
) -> None:
    """Minimal `[servers.safe]` section (spec 0017 section 4.1); `project` adds the `uv run --project` prefix."""
    args = [
        *(["run", "--project", project, "--no-sync", "--locked", "safe-mcp"] if project is not None else []),
        "--host-mode",
        "launch",
        "--toolsets",
        "core,read,file,define,edit,loads,analysis,results,tables",
        "--timeout-fast",
        "5",
        "--timeout-normal",
        "30",
        "--timeout-long",
        "60",
        "--include-unverified",
    ]
    path.write_text(
        "\n".join(
            [
                "[servers.safe]",
                'adapter = "safe-mcp"',
                f"command = {json.dumps(command)}",
                f"args = {json.dumps(args)}",
                "audit_log = false",
                "client_grace_s = 5",
                "shutdown_grace_s = 1",
                (f'build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "{version}" }}'),
                'host_key = "safe"',
                "",
                "[servers.safe.roles.main]",
                'classes = ["session", "call", "long"]',
                "call_timeout_s = 30",
                "",
                "[host_programs.safe]",
                'executables = ["SAFE.exe"]',
                f"install_dirs = [{json.dumps(install)}]",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _safe_status_envelope(
    version: str = "0.1.0",
    *,
    connected: bool = True,
    server_name: str = "safe-mcp",
    toolsets: list[str] | None = None,
) -> dict[str, Any]:
    """A `safe_get_server_info` success envelope in the fake's `_server_info` shape."""
    enabled = (
        toolsets
        if toolsets is not None
        else ["core", "read", "file", "define", "edit", "loads", "analysis", "results", "tables"]
    )
    return {
        "ok": True,
        "kind": "safe.server_info/1",
        "summary": {"server_version": version, "connected": connected},
        "data": {
            "server_name": server_name,
            "server_version": version,
            "enabled_toolsets": enabled,
            "connected": connected,
            "adapter": "com",
            "host": {"program": "SAFE", "version": "22.0.0", "pid": 4242},
            "capabilities": {},
            "running_instances": [{"pid": 4242, "version": "22.0.0"}],
            "saved_plans_count": 0,
        },
        "complete": True,
        "warnings": [],
        "provenance": {"tool": "safe-mcp/test", "host": {"program": "SAFE", "pid": 4242}},
    }


def test_safe_mcp_checks_and_output(tmp_path: Path) -> None:
    """Spec 0017 section 4.9: the safe-mcp doctor rows for the pinned build, server info and fingerprint."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    allow = safe_mcp_allowlist()
    # The command is an absolute `uv` path found through the injected `which`, not a file on disk
    # (spec 0017 section 4.1: `command` is `uv` or an installed entry point on PATH).
    uv_command = str(tmp_path / "uv")
    install = tmp_path / "SAFE"
    install.mkdir()
    home = tmp_path / "home"
    lock_dir = home / ".local" / "state" / "eng" / "locks"
    lock_dir.mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "safe_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}
    _write_safe_mcp(config, uv_command, allow.sasaah_commit, "8" * 64, "0.1.0", str(install))

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", uv_command} else None

    def run_with(
        status: dict[str, Any] | None, tools: Mapping[str, Any], *, error: str | None = None
    ) -> tuple[int, str]:
        facts = {("safe", "main"): doctor.RoleFacts(dict(tools), status, error)}
        deps = _deps(
            doctor,
            home,
            which=which,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    assert doctor._SAFE_STATUS_TOOL == "safe_get_server_info"
    doctor_allowlist = doctor._doctor_allowlist("safe-mcp")
    assert doctor_allowlist is not None
    assert doctor_allowlist.sasaah_commit == allow.sasaah_commit

    code, table = run_with(_safe_status_envelope(), schemas)
    assert code == 0
    rows = [line.split(" | ") for line in table.splitlines()]
    names = [row[1] for row in rows]
    assert "safe-mcp pinned build safe" in names
    assert "safe_get_server_info safe" in names
    assert "tool-list fingerprint safe/main" in names
    by_name = {row[1]: row[0] for row in rows}
    assert by_name["server executable safe"] == "ok"
    assert "matches the allowlist" in table

    _write_safe_mcp(config, uv_command, "0" * 40, "8" * 64, "0.1.0", str(install))
    code, bad_commit = run_with(_safe_status_envelope(), schemas)
    assert code == 1
    assert "fail | safe-mcp pinned build safe |" in bad_commit
    _write_safe_mcp(config, uv_command, allow.sasaah_commit, "8" * 64, "0.1.0", str(install))

    kept = {name: schemas[name] for name in allow.tool_names if name != "safe_save_model"}
    code, missing = run_with(_safe_status_envelope(), kept)
    assert code == 1
    assert "fail | tool-list fingerprint safe/main | allowlisted tool safe_save_model is not listed" in missing

    extra = dict(schemas, safe_extra_tool=SCHEMA)
    code, with_extra = run_with(_safe_status_envelope(), extra)
    assert code == 0
    assert "ok | tool-list fingerprint safe/main | matches the allowlist" in with_extra

    tampered = dict(schemas, safe_save_model={"type": "object", "properties": {"other": {}}})
    code, differs = run_with(_safe_status_envelope(), tampered)
    assert code == 1
    assert "fail | tool-list fingerprint safe/main | differs from the allowlist" in differs

    code, failed = run_with(None, {}, error="the role was not inspected")
    assert code == 1
    assert "fail | tool-list fingerprint safe/main | the role was not inspected" in failed
    assert "fail | safe_get_server_info safe | the role was not inspected" in failed

    for status, detail in (
        (_safe_status_envelope(connected=False), "connected=False"),
        (_safe_status_envelope(version="9.9.9"), "server_version=9.9.9"),
        (_safe_status_envelope(server_name="other-mcp"), "server_name=other-mcp"),
        (_safe_status_envelope(toolsets=["core", "plans"]), "plans"),
        (_safe_status_envelope(toolsets=["core", "view"]), "view"),
        (_safe_status_envelope(toolsets=["core", "host_design"]), "host_design"),
        (dict(_safe_status_envelope(), ok=False), "not a success envelope"),
    ):
        code, broken = run_with(status, schemas)
        assert code == 1, detail
        assert "fail | safe_get_server_info safe | " in broken, detail
        assert detail in broken, detail


def test_safe_mcp_pinned_build_reads_the_project_checkout(tmp_path: Path) -> None:
    """Lane 12 (spec 0017 section 4.1, AC4): with `uv run --project <checkout>` in args, the doctor's
    pinned-build row compares the checkout HEAD and uv.lock hash with the pin, not only the pin strings."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    checkout, head, lock = _git_checkout(tmp_path / "safe-checkout")
    # The injected allowlist is re-pinned on the throwaway checkout's HEAD, as in the sap2000-mcp doctor test.
    allow = safe_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    uv_command = str(tmp_path / "uv")
    install = tmp_path / "SAFE"
    install.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "safe_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", uv_command} else None

    def run_with() -> tuple[int, str]:
        facts = {("safe", "main"): doctor.RoleFacts(dict(schemas), _safe_status_envelope(), None)}
        deps = _deps(
            doctor,
            home,
            which=which,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    _write_safe_mcp(config, uv_command, head, lock, "0.1.0", str(install), project=str(checkout))
    code, table = run_with()
    assert code == 0, table
    assert "ok | safe-mcp pinned build safe |" in table

    # The section pin moves off the checkout HEAD (the allowlist follows the section, so only the
    # checkout comparison can fail the row).
    allow = allow.model_copy(update={"sasaah_commit": "0" * 40})
    _write_safe_mcp(config, uv_command, "0" * 40, lock, "0.1.0", str(install), project=str(checkout))
    code, stale_head = run_with()
    assert code == 1
    assert "fail | safe-mcp pinned build safe |" in stale_head
    assert "checkout HEAD" in stale_head

    allow = allow.model_copy(update={"sasaah_commit": head})
    _write_safe_mcp(config, uv_command, head, "0" * 64, "0.1.0", str(install), project=str(checkout))
    code, stale_lock = run_with()
    assert code == 1
    assert "fail | safe-mcp pinned build safe |" in stale_lock
    assert "uv.lock" in stale_lock

    # A --project directory without .git cannot give a HEAD.
    plain = tmp_path / "plain-checkout"
    plain.mkdir()
    (plain / "uv.lock").write_bytes((checkout / "uv.lock").read_bytes())
    _write_safe_mcp(config, uv_command, head, lock, "0.1.0", str(install), project=str(plain))
    code, no_git = run_with()
    assert code == 1
    assert "fail | safe-mcp pinned build safe |" in no_git
    assert ".git" in no_git


def test_safe_mcp_pinned_build_reads_the_entry_point_checkout(tmp_path: Path) -> None:
    """Lane 20 (spec 0017 section 4.1, AC4): with `command` naming the installed entry point inside a
    checkout's `.venv` (and no `--project`), the doctor's pinned-build row compares that checkout's
    HEAD and uv.lock hash with the pin, so the check cannot be skipped by naming the entry point."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    checkout, head, lock = _git_checkout(tmp_path / "safe-entry-checkout")
    # The injected allowlist is re-pinned on the throwaway checkout's HEAD, as in the project test.
    allow = safe_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    entry = checkout / ".venv" / "Scripts" / "safe-mcp.exe"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"synthetic safe-mcp entry point")
    install = tmp_path / "SAFE"
    install.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "safe_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", str(entry)} else None

    def run_with() -> tuple[int, str]:
        facts = {("safe", "main"): doctor.RoleFacts(dict(schemas), _safe_status_envelope(), None)}
        deps = _deps(
            doctor,
            home,
            which=which,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    _write_safe_mcp(config, str(entry), head, lock, "0.1.0", str(install))
    code, table = run_with()
    assert code == 0, table
    assert "ok | safe-mcp pinned build safe |" in table

    # The section pin moves off the checkout HEAD (the allowlist follows the section, so only the
    # checkout comparison can fail the row).
    allow = allow.model_copy(update={"sasaah_commit": "0" * 40})
    _write_safe_mcp(config, str(entry), "0" * 40, lock, "0.1.0", str(install))
    code, stale_head = run_with()
    assert code == 1
    assert "fail | safe-mcp pinned build safe |" in stale_head
    assert "checkout HEAD" in stale_head


@pytest.mark.skipif(
    sys.platform != "win32", reason="Windows only: reads the process token integrity level (B-847); expires 2027-12-31"
)
def test_windows_tokens_current_and_of_pid() -> None:
    """The mandatory integrity RID (winnt.h) of this process, by pseudo-handle and by pid."""
    import eng_harness.doctor as doctor

    tokens = doctor.WindowsTokens()
    current = tokens.current()
    assert current in {0x0000, 0x1000, 0x2000, 0x2100, 0x3000, 0x4000}
    assert tokens.of_pid(os.getpid()) == current


class _NeverRoles:
    """Fails the test if `doctor --no-servers` starts a server."""

    def inspect(self, config: ServersConfig, run_dir: Path) -> Mapping[tuple[str, str], Any]:
        raise AssertionError("roles.inspect must not be called with --no-servers")


def test_doctor_no_servers(tmp_path: Path) -> None:
    """Lane 8 concern 3: --no-servers starts nothing, skips live rows, keeps static and pinned rows."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    allow = etabs_mcp_allowlist()
    exe = tmp_path / "etabs-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "ETABS"
    install.mkdir()
    home = tmp_path / "home"
    config = tmp_path / "harness.toml"
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_NeverRoles(),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=True)
    assert code == 0
    rows = {name: (state, detail) for state, name, detail in (line.split(" | ", 2) for line in table.splitlines())}
    # Live rows are skip with the --no-servers detail.
    for live in ("etabs_get_server_info etabs_mcp", "tool-list fingerprint etabs_mcp/main"):
        assert rows[live] == ("skip", "not started (--no-servers)")
    # Static rows still run with their usual verdicts.
    assert rows["uv and Python"][0] == "ok"
    assert rows["server executable etabs_mcp"][0] == "ok"
    assert "no executable hash pinned" in rows["server executable etabs_mcp"][1]
    assert rows["ETABS pinned build etabs_mcp"][0] == "ok"
    assert rows["installed host programs"][0] == "ok"
    assert "present" in rows["installed host programs"][1]
    for static in ("integrity level", "workspace", "timeouts", "lock directory", "unreleased tools"):
        assert static in rows
        assert rows[static][1] != "not started (--no-servers)"

    # A switched-off section gets one skip row and no other row (D2: left out as if absent, not started).
    _write_etabs(config, str(exe), str(install), commit=allow.sasaah_commit, version="0.1.0")
    header = "[servers.etabs_mcp]\n"
    text = config.read_text(encoding="utf-8").replace(header, header + "enabled = false\n", 1)
    config.write_text(text, encoding="utf-8")
    live_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_NeverRoles(),  # nothing enabled to inspect: starting a server would fail the test
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, table = _run(doctor, config, live_deps, json_output=False, show_paths=False, no_servers=False)
    rows = {name: (state, detail) for state, name, detail in (line.split(" | ", 2) for line in table.splitlines())}
    assert rows["server etabs_mcp"][0] == "skip"
    assert "switched off" in rows["server etabs_mcp"][1]
    assert "server executable etabs_mcp" not in rows
    assert "ETABS pinned build etabs_mcp" not in rows

    # The pinned-build row still fails on a wrong server_commit, without live facts.
    _write_etabs(config, str(exe), str(install), commit="b" * 40, version="0.1.0")
    code, bad = _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=True)
    assert code == 1
    assert "fail | ETABS pinned build etabs_mcp |" in bad
    assert "skip | etabs_get_server_info etabs_mcp | not started (--no-servers)" in bad

    # CSI: the fingerprint row skips and no host products come from a status tool.
    csi_exe = tmp_path / "sasaah-csi-mcp"
    csi_exe.write_bytes(b"server-bytes")
    _write(config, str(csi_exe), _sha(csi_exe), str(install), [("main", '"session", "call"', 30)])
    csi_deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_NeverRoles(),
        allowlist_for=lambda _adapter: _allowlist([_tool("csi_status")], {"csi_status": SCHEMA}),
        inspector=_Procs({}),
    )
    code, csi_table = _run(doctor, config, csi_deps, json_output=False, show_paths=False, no_servers=True)
    assert code == 0
    assert "skip | tool-list fingerprint csi/main | not started (--no-servers)" in csi_table
    assert "installed products" not in csi_table


def _git_checkout(base: Path) -> tuple[Path, str, str]:
    """A throwaway revit-mcp checkout: committed `uv.lock`, HEAD, and `versions/2026.toml` (spec 0019 §4.3)."""
    base.mkdir(parents=True)
    (base / "uv.lock").write_bytes(b"# revit-mcp uv.lock fixture\n")
    years = base / "src" / "revit_mcp" / "versions"
    years.mkdir(parents=True)
    (years / "2026.toml").write_text("", encoding="utf-8")

    identity = ("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    git(base, *identity, "init", "-q")
    git(base, *identity, "add", "uv.lock")
    git(base, *identity, "commit", "-q", "-m", "pin")
    return base, git(base, *identity, "rev-parse", "HEAD").strip(), _sha(base / "uv.lock")


def _write_revit_mcp(
    path: Path,
    command: str,
    checkout: str,
    commit: str,
    lock: str,
    install: str,
    *,
    version: str = "1.0.0rc1",
    host_instance: str | None = None,
    allow_dirs: tuple[str, ...] = (),
    timeout_long: int = 600,
    call_timeout_s: int = 1200,
) -> None:
    """Minimal `[servers.revit]` section for revit-mcp (spec 0019 section 4.2)."""
    args = [
        "run",
        "--project",
        checkout,
        "revit-mcp",
        "serve",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        str(timeout_long),
    ]
    for directory in allow_dirs:
        args += ["--allow-dir", directory]
    lines = [
        "[servers.revit]",
        'adapter = "revit-mcp"',
        f"command = {json.dumps(command)}",
        f"args = {json.dumps(args)}",
        f"checkout = {json.dumps(checkout)}",
        'toolsets = ["core", "read", "structure_read", "families", "file", "edit"]',
    ]
    if host_instance is not None:
        lines.append(f'host_instance = "{host_instance}"')
    lines += [
        "audit_log = false",
        "client_grace_s = 5",
        "shutdown_grace_s = 1",
        f'build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "{version}" }}',
        'host_key = "revit"',
        "",
        "[servers.revit.roles.main]",
        'classes = ["session", "call", "long"]',
        f"call_timeout_s = {call_timeout_s}",
        "",
        "[host_programs.revit]",
        'executables = ["Revit.exe"]',
        f"install_dirs = [{json.dumps(install)}]",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _revit_mcp_allowlist() -> Any:
    """The packaged revit-mcp allowlist, loaded as data (no loader ships in the adapter yet)."""
    import importlib.resources

    from eng_harness.adapters._allowlist import load_allowlist

    text = (
        importlib.resources.files("eng_harness.adapters.revit")
        .joinpath("_allowlist_mcp.toml")
        .read_text(encoding="utf-8")
    )
    return load_allowlist(text, "revit/_allowlist_mcp.toml")


def _revit_mcp_status(
    version: str = "1.0.0rc1", *, pid: int = 4242, year: int = 2026, document: str = "Tower.rvt"
) -> dict[str, Any]:
    """A `revit_get_server_info` success envelope in the fake's shape (only what the doctor rows read)."""
    return {
        "ok": True,
        "kind": "revit.server_info/1",
        "summary": {"count": 1},
        "data": {
            "server_version": version,
            "protocol_version": "1",
            "toolsets": ["core", "read", "structure_read", "families", "file", "edit"],
            "connected": True,
            "instances": [
                {
                    "pid": pid,
                    "revit_year": year,
                    "addin_version": "1.0.0.0",
                    "channel": f"revit-mcp-{pid}",
                    "documents": [],
                }
            ],
            "capabilities": {},
            "plans_count": 0,
        },
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": "revit-mcp/revit_get_server_info",
            "tool_version": version,
            "host": {
                "program": "Revit",
                "version": str(year),
                "pid": pid,
                "addin_version": "1.0.0.0",
                "document": document,
                "model_id": "mdl_fake0001",
                "model_revision": 41,
            },
        },
    }


def _revit_mcp_model_status(document: str = r"C:\models\Tower.rvt") -> dict[str, Any]:
    """A `revit_get_model_status` success envelope in the fake's shape."""
    return {
        "ok": True,
        "kind": "revit.model_status/1",
        "summary": {"count": 1},
        "data": {
            "connected": True,
            "model_id": "mdl_fake0001",
            "document": document,
            "path": document,
            "model_revision": 41,
            "dirty": False,
            "workshared": False,
        },
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": "revit-mcp/revit_get_model_status",
            "tool_version": "1.0.0rc1",
            "host": {"program": "Revit", "version": "2026", "pid": 4242, "document": "Tower.rvt"},
        },
    }


def test_revit_mcp_checks(tmp_path: Path) -> None:
    """AC27: the revit-mcp doctor rows for checkout, pin, fingerprint, bound instance, approval mode,
    allowed dirs, open document and the timeout-long backstop; a fail gives exit 1."""
    import eng_harness.doctor as doctor

    # The injected allowlist is re-pinned on the throwaway checkout's HEAD, so the pin row compares
    # the section, the checkout HEAD and the allowlist commit on the same commit (the packaged
    # allowlist commit itself is checked by the allowlist tests and by `_doctor_allowlist`).
    checkout, head, lock = _git_checkout(tmp_path / "revit-mcp")
    allow = _revit_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    uv = tmp_path / "uv"
    uv.write_bytes(b"uv-bytes")
    install = tmp_path / "Revit"
    install.mkdir()
    models = tmp_path / "models"
    models.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    fake = Path(__file__).resolve().parents[1] / "fakes" / "revit_mcp" / "schemas.json"
    schemas = {tool["name"]: tool["input_schema"] for tool in json.loads(fake.read_text(encoding="utf-8"))["tools"]}
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", str(uv)} else None

    def run_with(
        status: dict[str, Any] | None,
        tools: Mapping[str, Any],
        model_status: dict[str, Any] | None = None,
        *,
        error: str | None = None,
    ) -> tuple[int, str]:
        fact = doctor.RoleFacts(dict(tools), status, error)
        if model_status is not None and "model_status" in doctor.RoleFacts.__dataclass_fields__:
            from dataclasses import replace

            fact = replace(fact, model_status=model_status)
        facts = {("revit", "main"): fact}
        deps = _deps(
            doctor,
            home,
            which=which,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    code, table = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 0, table
    lines = [line.split(" | ", 2) for line in table.splitlines()]
    assert [item[1] for item in lines] == [
        "uv and Python",
        "server executable revit",
        "revit-mcp checkout revit",
        "revit-mcp pinned build revit",
        "revit_get_server_info revit",
        "tool-list fingerprint revit/main",
        "bound instance revit",
        "approval mode revit",
        "allowed dirs revit",
        "open document revit",
        "revit-mcp call timeout revit",
        "installed host programs",
        "integrity level",
        "workspace",
        "timeouts",
        "lock directory",
        "unreleased tools",
    ]
    assert [item[0] for item in lines] == ["ok"] * 12 + ["skip", "ok", "warn", "ok", "ok"]
    by_name = {name: (row_status, detail) for row_status, name, detail in lines}
    assert by_name["server executable revit"][0] == "ok"
    assert ".git" in by_name["revit-mcp checkout revit"][1]
    assert head[:12] in by_name["revit-mcp pinned build revit"][1]
    assert lock[:12] in by_name["revit-mcp pinned build revit"][1]
    assert "1.0.0rc1" in by_name["revit_get_server_info revit"][1]
    assert by_name["tool-list fingerprint revit/main"] == ("ok", "matches the allowlist")
    assert "4242" in by_name["bound instance revit"][1]
    assert "2026" in by_name["bound instance revit"][1]
    # The approval mode is reported as not reported by the server, never a fail (spec 0019 §4.2 rule 6).
    assert by_name["approval mode revit"][0] == "ok"
    assert "not reported by the server" in by_name["approval mode revit"][1]
    assert "add-in settings" in by_name["approval mode revit"][1]
    assert "--allow-dir" in by_name["allowed dirs revit"][1]
    assert "models" in by_name["allowed dirs revit"][1]
    assert str(models) not in table
    assert by_name["open document revit"] == ("ok", "base name Tower.rvt")
    assert r"C:\models\Tower.rvt" not in table
    assert "call_timeout_s=1200" in by_name["revit-mcp call timeout revit"][1]
    assert "600" in by_name["revit-mcp call timeout revit"][1]
    assert str(checkout) not in table
    assert checkout.name in table

    # No --allow-dir in args: informational, any absolute path is accepted.
    _write_revit_mcp(config, str(uv), str(checkout), head, lock, str(install), host_instance="4242")
    code, none_allowed = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 0
    assert "ok | allowed dirs revit | none configured: any absolute path is accepted" in none_allowed
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    # Backstop: call_timeout_s not greater than --timeout-long warns, exit stays 0.
    _write_revit_mcp(
        config,
        str(uv),
        str(checkout),
        head,
        lock,
        str(install),
        host_instance="4242",
        allow_dirs=(str(models),),
        call_timeout_s=600,
    )
    code, warned = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 0
    assert "warn | revit-mcp call timeout revit |" in warned
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    # Pinned commit and lock hash against the checkout and the allowlist.
    _write_revit_mcp(
        config, str(uv), str(checkout), "0" * 40, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )
    code, bad_commit = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | revit-mcp pinned build revit |" in bad_commit
    _write_revit_mcp(
        config, str(uv), str(checkout), head, "0" * 64, str(install), host_instance="4242", allow_dirs=(str(models),)
    )
    code, bad_lock = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | revit-mcp pinned build revit |" in bad_lock
    assert "uv.lock" in bad_lock
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    # A checkout without .git fails the checkout row.
    plain = tmp_path / "plain-checkout"
    plain.mkdir()
    (plain / "uv.lock").write_bytes((checkout / "uv.lock").read_bytes())
    _write_revit_mcp(
        config, str(uv), str(plain), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )
    code, no_git = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | revit-mcp checkout revit |" in no_git
    assert ".git" in no_git
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    # The uv command missing.
    _write_revit_mcp(
        config,
        str(tmp_path / "missing-uv"),
        str(checkout),
        head,
        lock,
        str(install),
        host_instance="4242",
        allow_dirs=(str(models),),
    )
    code, gone = run_with(_revit_mcp_status(), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | server executable revit |" in gone
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    # A live server version other than the pin.
    code, bad_version = run_with(_revit_mcp_status(version="9.9.9"), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | revit_get_server_info revit |" in bad_version
    assert "9.9.9" in bad_version

    # The bound instance pid and Revit year.
    code, wrong_pid = run_with(_revit_mcp_status(pid=9999), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | bound instance revit |" in wrong_pid
    assert "4242" in wrong_pid
    code, wrong_year = run_with(_revit_mcp_status(year=2025), schemas, _revit_mcp_model_status())
    assert code == 1
    assert "fail | bound instance revit |" in wrong_year
    assert "versions/2025.toml" in wrong_year

    # The role was not inspected: status, bound instance and open document fail, fingerprint still reads.
    code, refused = run_with(None, schemas, None, error="the role was not inspected")
    assert code == 1
    assert "fail | revit_get_server_info revit | the role was not inspected" in refused
    assert "fail | bound instance revit | the role was not inspected" in refused
    assert "fail | open document revit | the role was not inspected" in refused
    assert "ok | tool-list fingerprint revit/main | matches the allowlist" in refused
    assert "ok | approval mode revit |" in refused

    # A missing allowlisted tool and a tampered schema fail the fingerprint.
    kept = {name: schemas[name] for name in allow.tool_names if name != "revit_list_levels"}
    code, missing = run_with(_revit_mcp_status(), kept, _revit_mcp_model_status())
    assert code == 1
    assert "fail | tool-list fingerprint revit/main | allowlisted tool revit_list_levels is not listed" in missing
    tampered = dict(schemas, revit_list_levels={"type": "object", "properties": {"other": {}}})
    code, differs = run_with(_revit_mcp_status(), tampered, _revit_mcp_model_status())
    assert code == 1
    assert "fail | tool-list fingerprint revit/main | differs from the allowlist" in differs


def test_revit_mcp_no_servers(tmp_path: Path) -> None:
    """revit-mcp under --no-servers: inspector never called, live rows skip, pinned build still runs."""
    import eng_harness.doctor as doctor

    checkout, head, lock = _git_checkout(tmp_path / "revit-mcp")
    allow = _revit_mcp_allowlist().model_copy(update={"sasaah_commit": head})
    uv = tmp_path / "uv"
    uv.write_bytes(b"uv-bytes")
    install = tmp_path / "Revit"
    install.mkdir()
    models = tmp_path / "models"
    models.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    _write_revit_mcp(
        config, str(uv), str(checkout), head, lock, str(install), host_instance="4242", allow_dirs=(str(models),)
    )

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", str(uv)} else None

    deps = _deps(
        doctor,
        home,
        which=which,
        programs=_Dirs({str(install)}),
        roles=_NeverRoles(),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=True)
    assert code == 0, table
    rows = {name: (state, detail) for state, name, detail in (line.split(" | ", 2) for line in table.splitlines())}
    for live in (
        "revit_get_server_info revit",
        "tool-list fingerprint revit/main",
        "bound instance revit",
        "open document revit",
    ):
        assert rows[live] == ("skip", "not started (--no-servers)"), live
    assert rows["revit-mcp pinned build revit"][0] == "ok"
    assert head[:12] in rows["revit-mcp pinned build revit"][1]
    assert lock[:12] in rows["revit-mcp pinned build revit"][1]
    assert rows["revit-mcp checkout revit"][0] == "ok"
    assert rows["approval mode revit"][0] == "ok"
    assert "--allow-dir" in rows["allowed dirs revit"][1]
    assert rows["revit-mcp call timeout revit"][0] == "ok"


_IDEA_STATICA_LOCK = "ea32fd9a434b67fa3870c6c32437b620de4ed8f9b13bae662662082a176132f9"


def _write_idea_statica(
    path: Path,
    command: str,
    install: str,
    *,
    route: str,
    commit: str,
    host_instance: str | None = None,
    service_url: str | None = "http://127.0.0.1:5000",
    lock: str = _IDEA_STATICA_LOCK,
) -> None:
    """Minimal `[servers.idea]` section for idea-statica-mcp (spec 0020 section 4.2)."""
    args = ["--timeout-fast", "5", "--timeout-normal", "30", "--timeout-long", "7200"]
    lines = [
        "[servers.idea]",
        'adapter = "idea-statica-mcp"',
        f"command = {json.dumps(command)}",
        f"args = {json.dumps(args)}",
        'toolsets = ["core", "file", "read", "edit", "link", "analysis", "results"]',
        f'route = "{route}"',
    ]
    if host_instance is not None:
        lines.append(f"host_instance = {json.dumps(host_instance)}")
    if service_url is not None:
        lines.append(f"service_url = {json.dumps(service_url)}")
    lines += [
        "client_grace_s = 5",
        "max_restarts_per_run = 1",
        "shutdown_grace_s = 5",
        f'build = {{ server_commit = "{commit}", uv_lock_sha256 = "{lock}", version = "0.1.0" }}',
        'host_key = "idea"',
        "audit_log = false",
        "",
        "[servers.idea.roles.main]",
        'classes = ["session", "call", "long"]',
        "call_timeout_s = 30",
        "",
        "[host_programs.idea]",
        'executables = ["IdeaStatiCa.exe"]',
        f"install_dirs = [{json.dumps(install)}]",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _idea_statica_schemas(route: str) -> dict[str, Any]:
    """The served set's live input schemas for one route, from the synthetic fake catalog."""
    raw = Path(__file__).resolve().parents[1] / "fakes" / "idea_statica" / "schemas.json"
    documented = {tool["name"]: tool for tool in json.loads(raw.read_text(encoding="utf-8"))["tools"]}
    major = "21" if route == "legacy21" else "24"
    return {
        name: tool["input_schema"]
        for name, tool in documented.items()
        if tool["toolset"] != "view" and tool["support"][major] == "implemented"
    }


def _idea_statica_status(
    route: str,
    *,
    backend: str | None = None,
    discovered: list[dict[str, Any]] | None = None,
    version: str = "0.1.0",
) -> dict[str, Any]:
    """A recorded `idea_get_server_info` success envelope for one route (all `ServerInfo` fields)."""
    selected = "21.1" if route == "legacy21" else "24.1"
    if discovered is None:
        discovered = [
            {
                "version": selected,
                "backend": route,
                "install_dir": r"C:\Program Files\IDEA StatiCa\21.1" if route == "legacy21" else r"C:\IDEA\24",
                "verified": False,
                "is_fallback": False,
                "warning": None,
            }
        ]
    return {
        "ok": True,
        "kind": "idea.server_info/1",
        "summary": {},
        "data": {
            "server_name": "idea-statica-mcp",
            "server_version": version,
            "python_version": "3.14.0",
            "host_mode": route,
            "enabled_toolsets": ["core", "file", "read", "edit", "link", "analysis", "results"],
            "backend": backend if backend is not None else route,
            "selected_version": selected,
            "verified": False,
            "discovered_versions": discovered,
            "capabilities": {},
            "license": "unknown",
        },
        "complete": True,
        "warnings": [],
        "provenance": {},
    }


def test_idea_statica_section(tmp_path: Path) -> None:
    """AC19: the idea-statica-mcp rows print the pin, server-info facts, route prerequisite and timeout bounds."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    exe = tmp_path / "idea-statica-mcp"
    exe.write_bytes(b"synthetic idea-statica-mcp server")
    install = tmp_path / "IDEA"
    install.mkdir()
    home = tmp_path / "home"
    lock_dir = home / ".local" / "state" / "eng" / "locks"
    lock_dir.mkdir(parents=True)
    config = tmp_path / "harness.toml"
    use_allow = object()

    def run_with(
        reported: dict[str, Any] | None,
        tools: Mapping[str, Any],
        route_allow: Any,
        *,
        error: str | None = None,
        allowlist: Any = use_allow,
    ) -> tuple[int, str]:
        facts = {("idea", "main"): doctor.RoleFacts(dict(tools), reported, error)}
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=_Roles(facts),
            allowlist_for=lambda _adapter: route_allow if allowlist is use_allow else allowlist,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False)

    for route in ("legacy21", "rest"):
        allow = idea_statica_mcp_allowlist(route)
        schemas = _idea_statica_schemas(route)
        status = _idea_statica_status(route)
        if route == "legacy21":
            _write_idea_statica(
                config,
                str(exe),
                str(install),
                route=route,
                commit=allow.sasaah_commit,
                host_instance="21.1",
                service_url=None,
            )
        else:
            _write_idea_statica(config, str(exe), str(install), route=route, commit=allow.sasaah_commit)

        code, table = run_with(status, schemas, allow)
        assert code == 0, table
        lines = [line.split(" | ", 2) for line in table.splitlines()]
        assert [item[1] for item in lines] == [
            "uv and Python",
            "server executable idea",
            "idea-statica-mcp pinned build idea",
            "idea_get_server_info idea",
            "tool-list fingerprint idea/main",
            "idea-statica-mcp route idea",
            "idea-statica-mcp timeout idea",
            "installed host programs",
            "integrity level",
            "workspace",
            "timeouts",
            "lock directory",
            "unreleased tools",
        ]
        by_name = {name: (row_status, detail) for row_status, name, detail in lines}
        assert allow.sasaah_commit in by_name["idea-statica-mcp pinned build idea"][1]
        assert _IDEA_STATICA_LOCK in by_name["idea-statica-mcp pinned build idea"][1]
        info_row = by_name["idea_get_server_info idea"][1]
        assert f"backend={route}" in info_row
        assert "selected_version=" in info_row
        assert "verified=False" in info_row
        assert "discovered_versions" in info_row
        assert by_name["tool-list fingerprint idea/main"][0] == "ok"
        assert "matches the allowlist" in by_name["tool-list fingerprint idea/main"][1]
        assert by_name["idea-statica-mcp route idea"][0] == "ok"
        timeout_row = by_name["idea-statica-mcp timeout idea"]
        assert timeout_row[0] == "warn"
        assert "call_timeout_s=30" in timeout_row[1]
        assert "--timeout-long=7200 s" in timeout_row[1]
        assert "single role" in timeout_row[1]
        assert str(install) not in table
        assert "Program Files" not in table

        # Failure paths: each exits 1 with its row failed.
        _write_idea_statica(
            config,
            str(exe),
            str(install),
            route=route,
            commit="b" * 40,
            host_instance="21.1" if route == "legacy21" else None,
            service_url=None if route == "legacy21" else "http://127.0.0.1:5000",
        )
        code, bad_commit = run_with(status, schemas, allow)
        assert code == 1
        assert "fail | idea-statica-mcp pinned build idea |" in bad_commit
        assert allow.sasaah_commit in bad_commit

        if route == "legacy21":
            _write_idea_statica(
                config,
                str(exe),
                str(install),
                route=route,
                commit=allow.sasaah_commit,
                host_instance="21.1",
                service_url=None,
            )
        else:
            _write_idea_statica(config, str(exe), str(install), route=route, commit=allow.sasaah_commit)
        code, wrong_backend = run_with(_idea_statica_status(route, backend="none"), schemas, allow)
        assert code == 1
        assert "fail | idea_get_server_info idea |" in wrong_backend
        assert "backend=none" in wrong_backend

        broken = _idea_statica_status(route)
        del broken["data"]["backend"]
        code, malformed = run_with(broken, schemas, allow)
        assert code == 1
        assert "fail | idea_get_server_info idea |" in malformed
        assert "invalid server-info" in malformed

        code, refused = run_with(None, schemas, allow, error="the role was not inspected")
        assert code == 1
        assert "fail | idea_get_server_info idea | the role was not inspected" in refused

        short = {name: schema for name, schema in schemas.items() if name != "idea_get_server_info"}
        code, missing_tool = run_with(status, short, allow)
        assert code == 1
        assert "fail | tool-list fingerprint idea/main |" in missing_tool
        assert "idea_get_server_info" in missing_tool

        tampered = dict(schemas, idea_get_server_info={"type": "object", "properties": {"other": {}}})
        code, differs = run_with(status, tampered, allow)
        assert code == 1
        assert "differs from the allowlist" in differs

        code, no_allowlist = run_with(status, schemas, allow, allowlist=None)
        assert code == 1
        assert "no allowlist is packaged for this adapter" in no_allowlist

    # Route prerequisites without the configured key: only a matching discovered install passes.
    allow = idea_statica_mcp_allowlist("legacy21")
    other_discovered = [
        {
            "version": "24.1",
            "backend": "rest",
            "install_dir": r"C:\IDEA\24",
            "verified": False,
            "is_fallback": False,
            "warning": None,
        }
    ]
    _write_idea_statica(config, str(exe), str(install), route="legacy21", commit=allow.sasaah_commit, service_url=None)
    facts = {
        ("idea", "main"): doctor.RoleFacts(
            _idea_statica_schemas("legacy21"),
            _idea_statica_status("legacy21", discovered=other_discovered),
            None,
        )
    }
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, no_route = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | idea-statica-mcp route idea |" in no_route
    assert "host_instance" in no_route

    allow = idea_statica_mcp_allowlist("rest")
    _write_idea_statica(config, str(exe), str(install), route="rest", commit=allow.sasaah_commit, service_url=None)
    facts = {
        ("idea", "main"): doctor.RoleFacts(
            _idea_statica_schemas("rest"),
            _idea_statica_status("rest", discovered=[]),
            None,
        )
    }
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, no_service = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | idea-statica-mcp route idea |" in no_service
    assert "service_url" in no_service

    _write_idea_statica(
        config, str(tmp_path / "missing-server"), str(install), route="rest", commit=allow.sasaah_commit
    )
    code, gone = _run(doctor, config, deps, json_output=False, show_paths=False)
    assert code == 1
    assert "fail | server executable idea |" in gone


def test_idea_statica_pinned_build_reads_the_checkout(tmp_path: Path) -> None:
    """Lane 20: the idea-statica-mcp pinned-build row compares the entry-point checkout HEAD and
    `uv.lock` with the pin (fail closed outside a checkout), warns for an interpreter section,
    and still runs under `--no-servers`."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    checkout, head, lock = _git_checkout(tmp_path / "idea-checkout")
    entry = checkout / ".venv" / "Scripts" / "idea-statica-mcp.exe"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"")
    allow = idea_statica_mcp_allowlist("legacy21").model_copy(update={"sasaah_commit": head})
    install = tmp_path / "IDEA"
    install.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    schemas, status = _idea_statica_schemas("legacy21"), _idea_statica_status("legacy21")

    def run_with(*, no_servers: bool = False) -> tuple[int, str]:
        facts = {("idea", "main"): doctor.RoleFacts(dict(schemas), status, None)}
        hosts = _NeverRoles() if no_servers else _Roles(facts)
        deps = _deps(
            doctor,
            home,
            programs=_Dirs({str(install)}),
            roles=hosts,
            allowlist_for=lambda _adapter: allow,
            inspector=_Procs({}),
        )
        return _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=no_servers)

    def write(command: str, *, commit: str = head, pin_lock: str = lock) -> None:
        _write_idea_statica(
            config,
            command,
            str(install),
            route="legacy21",
            commit=commit,
            host_instance="21.1",
            service_url=None,
            lock=pin_lock,
        )

    write(str(entry))
    code, table = run_with()
    assert code == 0, table
    assert "ok | idea-statica-mcp pinned build idea |" in table

    code, table = run_with(no_servers=True)
    assert code == 0, table
    assert "ok | idea-statica-mcp pinned build idea |" in table

    write(str(entry), commit="0" * 40)
    allow = allow.model_copy(update={"sasaah_commit": "0" * 40})
    code, table = run_with()
    assert code == 1
    assert "fail | idea-statica-mcp pinned build idea |" in table
    assert "checkout HEAD differs" in table
    allow = allow.model_copy(update={"sasaah_commit": head})

    write(str(entry), pin_lock="0" * 64)
    code, table = run_with()
    assert code == 1
    assert "fail | idea-statica-mcp pinned build idea |" in table
    assert "uv.lock SHA-256 differs" in table

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "idea-statica-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    write(str(outside))
    code, table = run_with()
    assert code == 1
    assert "fail | idea-statica-mcp pinned build idea |" in table
    assert "checkout cannot be found" in table

    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    write(str(interpreter))
    code, table = run_with()
    assert code == 0, table
    assert "warn | idea-statica-mcp pinned build idea |" in table
    assert "checkout not checked: the section runs an interpreter, not a server entry point" in table


def test_idea_statica_no_servers(tmp_path: Path) -> None:
    """idea-statica-mcp under --no-servers: inspector never called, live rows skip, pinned build still runs."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    allow = idea_statica_mcp_allowlist("legacy21")
    exe = tmp_path / "idea-statica-mcp"
    exe.write_bytes(b"synthetic idea-statica-mcp server")
    install = tmp_path / "IDEA"
    install.mkdir()
    home = tmp_path / "home"
    (home / ".local" / "state" / "eng" / "locks").mkdir(parents=True)
    config = tmp_path / "harness.toml"
    _write_idea_statica(
        config,
        str(exe),
        str(install),
        route="legacy21",
        commit=allow.sasaah_commit,
        host_instance="21.1",
        service_url=None,
    )
    deps = _deps(
        doctor,
        home,
        programs=_Dirs({str(install)}),
        roles=_NeverRoles(),
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs({}),
    )
    code, table = _run(doctor, config, deps, json_output=False, show_paths=False, no_servers=True)
    assert code == 0, table
    rows = {name: (state, detail) for state, name, detail in (line.split(" | ", 2) for line in table.splitlines())}
    for live in ("idea_get_server_info idea", "tool-list fingerprint idea/main"):
        assert rows[live] == ("skip", "not started (--no-servers)"), live
    assert rows["idea-statica-mcp pinned build idea"][0] == "ok"
    assert allow.sasaah_commit in rows["idea-statica-mcp pinned build idea"][1]
    assert rows["idea-statica-mcp route idea"][0] == "ok"
    assert rows["idea-statica-mcp timeout idea"][1] != "not started (--no-servers)"


def _write_two_sections(path: Path, command: str, sha: str, install: str) -> None:
    """A two-section CSI configuration (ETABS and SAFE products) with a `[model_servers]` override."""

    def section(name: str, product: str, host_key: str) -> list[str]:
        return [
            f"[servers.{name}]",
            'adapter = "sasaah-csi-mcp"',
            f"command = {json.dumps(command)}",
            'args = ["--disable-script"]',
            "client_grace_s = 5",
            "shutdown_grace_s = 1",
            f'build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{sha}" }}',
            f'host_key = "{host_key}"',
            f'product = "{product}"',
            "",
            f"[servers.{name}.roles.main]",
            'classes = ["session", "call"]',
            "call_timeout_s = 30",
            "",
        ]

    blocks = section("csi", "ETABS", "csi") + section("csi_safe", "SAFE", "csi_safe")
    blocks += [
        "[host_programs.etabs]",
        'executables = ["ETABS.exe"]',
        f"install_dirs = [{json.dumps(install)}]",
        "",
        "[model_servers]",
        'tower = "csi"',
        "",
    ]
    path.write_text("\n".join(blocks), encoding="utf-8")


def _write_two_distinct_sections(
    path: Path,
    etabs_command: str,
    safe_command: str,
    etabs_commit: str,
    safe_commit: str,
    etabs_install: str,
    safe_install: str,
) -> None:
    """A two-section configuration with distinct adapters (`etabs-mcp` + `safe-mcp`) and `[model_servers]`."""
    blocks = [
        "[servers.etabs_mcp]",
        'adapter = "etabs-mcp"',
        f"command = {json.dumps(etabs_command)}",
        'args = ["serve", "--toolsets", "core,read", "--timeout-fast", "10", '
        '"--timeout-normal", "60", "--timeout-long", "7200"]',
        "client_grace_s = 5",
        "max_restarts_per_run = 1",
        "shutdown_grace_s = 5",
        f'build = {{ server_commit = "{etabs_commit}", uv_lock_sha256 = "{"1" * 64}", version = "0.1.0" }}',
        'host_key = "etabs"',
        "audit_log = false",
        "",
        "[servers.etabs_mcp.roles.main]",
        'classes = ["session", "call", "long"]',
        "call_timeout_s = 30",
        "",
        "[servers.safe]",
        'adapter = "safe-mcp"',
        f"command = {json.dumps(safe_command)}",
        'args = ["--host-mode", "launch", "--toolsets", '
        '"core,read,file,define,edit,loads,analysis,results,tables", '
        '"--timeout-fast", "5", "--timeout-normal", "30", "--timeout-long", "60", "--include-unverified"]',
        "audit_log = false",
        "client_grace_s = 5",
        "shutdown_grace_s = 1",
        f'build = {{ server_commit = "{safe_commit}", uv_lock_sha256 = "{"8" * 64}", version = "0.1.0" }}',
        'host_key = "safe"',
        "",
        "[servers.safe.roles.main]",
        'classes = ["session", "call", "long"]',
        "call_timeout_s = 30",
        "",
        "[host_programs.etabs]",
        'executables = ["ETABS.exe"]',
        f"install_dirs = [{json.dumps(etabs_install)}]",
        "",
        "[host_programs.safe]",
        'executables = ["SAFE.exe"]',
        f"install_dirs = [{json.dumps(safe_install)}]",
        "",
        "[model_servers]",
        'tower = "etabs_mcp"',
        'vault = "safe"',
        "",
    ]
    path.write_text("\n".join(blocks), encoding="utf-8")


def test_doctor_multi_section_run_row(tmp_path: Path) -> None:
    """Lane 18: distinct adapters keep their per-section rows and gain one row naming the multi-section run."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    etabs_allow = etabs_mcp_allowlist()
    safe_allow = safe_mcp_allowlist()
    allows = {"etabs-mcp": etabs_allow, "safe-mcp": safe_allow}
    exe = tmp_path / "etabs-mcp"
    exe.write_bytes(b"server-bytes")
    uv_command = str(tmp_path / "uv")
    etabs_install = tmp_path / "ETABS"
    etabs_install.mkdir()
    safe_install = tmp_path / "SAFE"
    safe_install.mkdir()
    config = tmp_path / "harness.toml"
    _write_two_distinct_sections(
        config,
        str(exe),
        uv_command,
        etabs_allow.sasaah_commit,
        safe_allow.sasaah_commit,
        str(etabs_install),
        str(safe_install),
    )
    safe_schemas = {
        tool["name"]: tool["input_schema"]
        for tool in json.loads(
            (Path(__file__).resolve().parents[1] / "fakes" / "safe_mcp" / "schemas.json").read_text(encoding="utf-8")
        )["tools"]
    }
    facts = {
        ("etabs_mcp", "main"): doctor.RoleFacts(_etabs_schemas(), _etabs_status(), None),
        ("safe", "main"): doctor.RoleFacts(safe_schemas, _safe_status_envelope(), None),
    }

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", uv_command} else None

    deps = _deps(
        doctor,
        tmp_path / "home",
        which=which,
        programs=_Dirs({str(etabs_install), str(safe_install)}),
        roles=_Roles(facts),
        allowlist_for=lambda adapter: allows.get(adapter),
        inspector=_Procs({}),
    )
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False)
    report = doctor.DoctorReport.model_validate_json(text)
    by_name = {check.name: check for check in report.checks}
    assert "server executable etabs_mcp" in by_name
    assert "server executable safe" in by_name
    assert "ETABS pinned build etabs_mcp" in by_name
    assert "safe-mcp pinned build safe" in by_name
    multi = by_name["multi-section run"]
    assert multi.status == "ok"
    assert "2 server sections" in multi.detail
    assert "etabs_mcp (adapter etabs-mcp, host_key etabs)" in multi.detail
    assert "safe (adapter safe-mcp, host_key safe)" in multi.detail
    assert "[model_servers]" in multi.detail
    assert "extension" in multi.detail
    assert "tower -> etabs_mcp" in multi.detail
    assert "vault -> safe" in multi.detail
    # H3: with several sections the warning names the single-role sections (both here), in order.
    assert by_name["timeouts"].detail.startswith(
        "single-role topology on etabs_mcp, safe: on each of these servers a hung read waits as long as an analysis; "
    )
    assert by_name["timeouts"].status == "warn"
    assert code == 0


def test_doctor_multi_section_timeouts_names_single_role_servers(tmp_path: Path) -> None:
    """H3: two single-role sections (`etabs-mcp` + `safe-mcp`) name both servers in the timeouts row."""
    import eng_harness.doctor as doctor
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    etabs_allow = etabs_mcp_allowlist()
    safe_allow = safe_mcp_allowlist()
    allows = {"etabs-mcp": etabs_allow, "safe-mcp": safe_allow}
    exe = tmp_path / "etabs-mcp"
    exe.write_bytes(b"server-bytes")
    uv_command = str(tmp_path / "uv")
    etabs_install = tmp_path / "ETABS"
    etabs_install.mkdir()
    safe_install = tmp_path / "SAFE"
    safe_install.mkdir()
    config = tmp_path / "harness.toml"
    _write_two_distinct_sections(
        config,
        str(exe),
        uv_command,
        etabs_allow.sasaah_commit,
        safe_allow.sasaah_commit,
        str(etabs_install),
        str(safe_install),
    )
    safe_schemas = {
        tool["name"]: tool["input_schema"]
        for tool in json.loads(
            (Path(__file__).resolve().parents[1] / "fakes" / "safe_mcp" / "schemas.json").read_text(encoding="utf-8")
        )["tools"]
    }
    facts = {
        ("etabs_mcp", "main"): doctor.RoleFacts(_etabs_schemas(), _etabs_status(), None),
        ("safe", "main"): doctor.RoleFacts(safe_schemas, _safe_status_envelope(), None),
    }

    def which(name: str) -> str | None:
        return "/usr/bin/uv" if name in {"uv", uv_command} else None

    deps = _deps(
        doctor,
        tmp_path / "home",
        which=which,
        programs=_Dirs({str(etabs_install), str(safe_install)}),
        roles=_Roles(facts),
        allowlist_for=lambda adapter: allows.get(adapter),
        inspector=_Procs({}),
    )
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False)
    report = doctor.DoctorReport.model_validate_json(text)
    timeouts = next(check for check in report.checks if check.name == "timeouts")
    assert timeouts.status == "warn"
    assert timeouts.detail.startswith(
        "single-role topology on etabs_mcp, safe: on each of these servers a hung read waits as long as an analysis; "
    )
    assert "etabs_mcp" in timeouts.detail
    assert "safe" in timeouts.detail
    assert "other sections keep their own timeouts" not in timeouts.detail
    assert "etabs_mcp/main call_timeout_s=30" in timeouts.detail
    assert "safe/main call_timeout_s=30" in timeouts.detail
    assert "Sasaah default 120 s" in timeouts.detail
    assert code == 0


def test_doctor_multi_section_duplicate_csi_adapter_fails(tmp_path: Path) -> None:
    """Two `sasaah-csi-mcp` sections share overlapping tool names and are refused by `build_ports`."""
    import eng_harness.doctor as doctor

    exe = tmp_path / "sasaah-csi-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "ETABS"
    install.mkdir()
    config = tmp_path / "harness.toml"
    _write_two_sections(config, str(exe), _sha(exe), str(install))
    deps = _deps(
        doctor,
        tmp_path / "home",
        programs=_Dirs({str(install)}),
        roles=_Roles({}),
        allowlist_for=lambda _adapter: _allowlist([_tool("csi_status")], {"csi_status": SCHEMA}),
        inspector=_Procs({}),
    )
    code, text = _run(doctor, config, deps, json_output=True, show_paths=False)
    report = doctor.DoctorReport.model_validate_json(text)
    by_name = {check.name: check for check in report.checks}
    assert "server executable csi" in by_name
    assert "server executable csi_safe" in by_name
    multi = by_name["multi-section run"]
    assert multi.status == "fail"
    assert "sasaah-csi-mcp" in multi.detail
    assert "csi" in multi.detail
    assert "csi_safe" in multi.detail
    assert "overlapping" in multi.detail
    assert "build_ports" in multi.detail
    assert "etabs-mcp" in multi.detail
    assert "safe-mcp" in multi.detail
    assert code == 1


class _Store:
    """A credential store in memory: `get`/`set`/`delete` by name, values never shown by doctor."""

    def __init__(self, values: dict[str, str]) -> None:
        self.values = dict(values)

    def get(self, key_ref: str) -> Any:
        from pydantic import SecretStr

        return SecretStr(self.values[key_ref]) if key_ref in self.values else None

    def set(self, key_ref: str, secret: Any) -> None:
        self.values[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.values.pop(key_ref, None) is not None


def test_the_secret_row_and_the_fingerprint_pin(tmp_path: Path) -> None:
    """Lane 18 D4: one secret row per section (present/missing, never a value), and the pin replaces
    the allowlist fingerprint in the tool-list row, which says the pin is in use."""
    import eng_harness.doctor as doctor

    exe = tmp_path / "sasaah-csi-mcp"
    exe.write_bytes(b"server-bytes")
    install = tmp_path / "ETABS"
    install.mkdir()
    live_schemas = {"csi_status": {"type": "object", "properties": {"x": {"type": "integer"}}}}
    packaged_schemas = {"csi_status": SCHEMA}
    allowlist = _allowlist([_tool("csi_status")], packaged_schemas)
    pin = tool_list_fingerprint(live_schemas)
    assert pin != allowlist.tool_fingerprint  # the pin, not the packaged fingerprint, is what must match
    status = {"read_only": False, "script_enabled": False}
    facts = {("csi", "main"): doctor.RoleFacts(live_schemas, status, None)}
    config = tmp_path / "harness.toml"
    _write(config, str(exe), _sha(exe), str(install), [("main", '"session", "call"', 30)])
    text = config.read_text(encoding="utf-8").replace(
        'product = "ETABS"',
        'product = "ETABS"\nsecret_env = ["LICENSE_TOKEN", "OTHER_TOKEN"]\ntool_fingerprint_pin = "' + pin + '"',
    )
    config.write_text(text, encoding="utf-8")
    sentinel = "-".join(("doctor", "secret", "value"))
    store = _Store({"server/csi/LICENSE_TOKEN": sentinel})
    deps = _deps(
        doctor,
        tmp_path / "home",
        programs=_Dirs({str(install)}),
        roles=_Roles(facts),
        allowlist_for=lambda _adapter: allowlist,
        credentials=store,
    )
    code, table = _run(doctor, config, deps, json_output=True, show_paths=False)
    assert code == 1  # the missing secret fails the report
    report = doctor.DoctorReport.model_validate_json(table)
    by_name = {check.name: check for check in report.checks}
    secrets = by_name["server secrets csi"]
    assert secrets.status == "fail"  # OTHER_TOKEN is not stored yet
    assert secrets.detail == (
        "LICENSE_TOKEN present in the credential store; OTHER_TOKEN missing in the credential store"
    )
    fingerprint = by_name["tool-list fingerprint csi/main"]
    assert fingerprint.status == "ok"  # against the pin, although it differs from the packaged fingerprint
    assert "matches the pinned fingerprint (tool_fingerprint_pin in use)" in fingerprint.detail
    assert sentinel not in table  # the value is never shown
    store.set("server/csi/OTHER_TOKEN", store.get("server/csi/LICENSE_TOKEN"))
    code, table = _run(doctor, config, deps, json_output=True, show_paths=False)
    assert code == 0
    report = doctor.DoctorReport.model_validate_json(table)
    by_name = {check.name: check for check in report.checks}
    assert by_name["server secrets csi"].status == "ok"
    assert sentinel not in table
