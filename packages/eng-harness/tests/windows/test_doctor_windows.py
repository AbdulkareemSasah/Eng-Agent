"""Doctor integrity level (plan 0002 T18; spec 0002 AC37, section 4.9, architecture 16 section 6).

The decision runs on every platform over a fake token reader. The read of this process's token is defined only on
Windows (marker ``windows``) and has not run there yet: it is an owner local test. Nothing writes a token.
"""

import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eng_contract.store import FakeLocationProbe

from eng_harness.servers._procinfo import ProcessIdentity

# winnt.h SECURITY_MANDATORY_MEDIUM_RID and SECURITY_MANDATORY_HIGH_RID, the oracle of the fake.
MEDIUM, HIGH = 0x2000, 0x3000


class _Tokens:
    """Records every call. A pid mapped to None has a token that cannot be read."""

    def __init__(self, current: int | None, pids: Mapping[int, int | None]) -> None:
        self.current_rid = current
        self.pids = dict(pids)
        self.calls: list[str] = []

    def current(self) -> int | None:
        self.calls.append("current")
        return self.current_rid

    def of_pid(self, pid: int) -> int | None:
        self.calls.append(f"of_pid {pid}")
        if pid not in self.pids:
            return None
        return self.pids[pid]


class _Roles:
    def inspect(self, config: Any, run_dir: Path) -> Mapping[tuple[str, str], Any]:
        return {}


class _Dirs:
    def exists(self, directory: str) -> bool:
        return True


class _Procs:
    def __init__(self, running: list[ProcessIdentity]) -> None:
        self.running = running

    def identity(self, pid: int) -> ProcessIdentity | None:
        for item in self.running:
            if item.pid == pid:
                return item
        return None

    def alive(self, identity: ProcessIdentity) -> bool:
        return self.identity(identity.pid) == identity

    def children(self, pid: int) -> list[ProcessIdentity]:
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        return [item for item in self.running if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        return False


def _report(doctor: Any, tmp_path: Path, tokens: Any, running: list[ProcessIdentity]) -> Any:
    from io import StringIO

    tmp_path.mkdir(parents=True, exist_ok=True)
    exe = tmp_path / "sasaah-csi-mcp"
    exe.write_bytes(b"server")
    install = str(tmp_path / "ETABS")
    config = tmp_path / "harness.toml"
    config.write_text(
        "\n".join(
            [
                "[servers.csi]",
                'adapter = "sasaah-csi-mcp"',
                f"command = {json.dumps(str(exe))}",
                'args = ["--disable-script"]',
                "client_grace_s = 5",
                f'build = {{ sasaah_commit = "{"a" * 40}", exe_sha256 = "{"b" * 64}" }}',
                'host_key = "csi"',
                'product = "ETABS"',
                "",
                "[servers.csi.roles.main]",
                'classes = ["session"]',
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
    with exe.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    config.write_text(config.read_text(encoding="utf-8").replace("b" * 64, digest), encoding="utf-8")
    deps = doctor.DoctorDeps(
        env={"ENG_WORKSPACE": str(tmp_path / "ws")},
        which=lambda name: "/usr/bin/uv" if name == "uv" else None,
        uv_version=lambda: "uv 0.9.0",
        implementation="CPython",
        version=(3, 14),
        location=FakeLocationProbe(),
        programs=_Dirs(),
        roles=_Roles(),
        allowlist_for=lambda _adapter: None,
        inspector=_Procs(running),
        tokens=tokens,
        home=tmp_path / "home",
        windows=True,
    )
    buf = StringIO()
    doctor.run(config, json_output=True, show_paths=False, out=buf, deps=deps)
    return doctor.DoctorReport.model_validate_json(buf.getvalue())


def _etabs_report(
    doctor: Any, tmp_path: Path, tokens: Any, running: list[ProcessIdentity], facts: Any, install: str
) -> Any:
    """The doctor report over an etabs-mcp section (plan 0016 T7; spec 0016 AC19)."""
    from io import StringIO

    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    tmp_path.mkdir(parents=True, exist_ok=True)
    exe = tmp_path / "etabs-mcp"
    exe.write_bytes(b"server")
    config = tmp_path / "harness.toml"
    allow = etabs_mcp_allowlist()
    config.write_text(
        "\n".join(
            [
                "[servers.etabs_mcp]",
                'adapter = "etabs-mcp"',
                f"command = {json.dumps(str(exe))}",
                'args = ["serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", '
                '"--timeout-long", "7200"]',
                "client_grace_s = 5",
                "max_restarts_per_run = 1",
                "shutdown_grace_s = 5",
                f'build = {{ server_commit = "{allow.sasaah_commit}", '
                f'uv_lock_sha256 = "{"1" * 64}", version = "0.1.0" }}',
                'host_key = "etabs"',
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
    deps = doctor.DoctorDeps(
        env={"ENG_WORKSPACE": str(tmp_path / "ws")},
        which=lambda name: "/usr/bin/uv" if name == "uv" else None,
        uv_version=lambda: "uv 0.9.0",
        implementation="CPython",
        version=(3, 14),
        location=FakeLocationProbe(),
        programs=_Dirs(),
        roles=facts,
        allowlist_for=lambda _adapter: allow,
        inspector=_Procs(running),
        tokens=tokens,
        home=tmp_path / "home",
        windows=True,
    )
    buf = StringIO()
    doctor.run(config, json_output=True, show_paths=False, out=buf, deps=deps)
    return doctor.DoctorReport.model_validate_json(buf.getvalue())


def _etabs_facts(doctor: Any, status: dict[str, Any] | None, error: str | None = None) -> Any:
    """Fake live facts for the etabs-mcp role: the fake's server-info shape, or an inspection error."""
    schemas = {
        tool["name"]: tool["input_schema"]
        for tool in json.loads(
            (Path(__file__).resolve().parents[1] / "fakes" / "etabs_mcp" / "schemas.json").read_text(encoding="utf-8")
        )["tools"]
    }

    class _Facts:
        def inspect(self, config: Any, run_dir: Path) -> dict[Any, Any]:
            return {("etabs_mcp", "main"): doctor.RoleFacts(schemas, status, error)}

    return _Facts()


def test_etabs_mcp_integrity_level(tmp_path: Path) -> None:
    """AC19 on Windows: the etabs rows pass and a host token that cannot be read is skip. Nothing is changed."""
    import eng_harness.doctor as doctor

    host = ProcessIdentity(pid=42, started_at="100", exe_name="ETABS.exe")
    install = str(tmp_path / "ETABS")
    status = {
        "ok": True,
        "kind": "etabs.server_info/1",
        "data": {
            "server": "etabs-mcp",
            "version": "0.1.0",
            "host": {"connected": True, "program": "ETABS", "version": "22.0.0", "mode": "launch", "pid": 42},
        },
    }
    medium = _Tokens(MEDIUM, {42: MEDIUM})
    report = _etabs_report(doctor, tmp_path / "medium", medium, [host], _etabs_facts(doctor, status), install)
    by_name = {item.name: item for item in report.checks}
    assert by_name["server executable etabs_mcp"].status == "ok"
    assert by_name["ETABS pinned build etabs_mcp"].status == "ok"
    assert by_name["etabs_get_server_info etabs_mcp"].status == "ok"
    assert "ETABS 22.0.0" in by_name["etabs_get_server_info etabs_mcp"].detail
    assert by_name["tool-list fingerprint etabs_mcp/main"].status == "ok"
    assert "matches the allowlist" in by_name["tool-list fingerprint etabs_mcp/main"].detail
    assert by_name["installed host programs"].status == "ok"
    levels = [item for item in report.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in levels] == [
        ("integrity level", "ok"),
        ("integrity level ETABS.exe", "ok"),
    ]

    unreadable = _etabs_report(
        doctor, tmp_path / "skip", _Tokens(MEDIUM, {42: None}), [host], _etabs_facts(doctor, status), install
    )
    skipped = [item for item in unreadable.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in skipped] == [
        ("integrity level", "ok"),
        ("integrity level ETABS.exe", "skip"),
    ]
    assert "cannot be read" in skipped[1].detail

    refused = _etabs_report(
        doctor,
        tmp_path / "refused",
        _Tokens(MEDIUM, {42: MEDIUM}),
        [host],
        _etabs_facts(doctor, None, "the role was not inspected"),
        install,
    )
    failed = {item.name: item for item in refused.checks}
    assert failed["etabs_get_server_info etabs_mcp"].status == "fail"
    assert all(not call.startswith("Set") for call in medium.calls)


def _generic_report(
    doctor: Any, tmp_path: Path, tokens: Any, running: list[ProcessIdentity], facts: Any, install: str
) -> Any:
    """The doctor report over a generic-mcp section (plan 0022 T5; spec 0022 AC11)."""
    from io import StringIO

    from eng_harness.adapters.generic_mcp import load_profile

    tmp_path.mkdir(parents=True, exist_ok=True)
    exe = tmp_path / "test-mcp"
    exe.write_bytes(b"server")
    config = tmp_path / "harness.toml"
    profile = load_profile(
        (Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp" / "profile.toml").read_text(encoding="utf-8"),
        "profile.toml",
    )
    config.write_text(
        "\n".join(
            [
                "[servers.draw]",
                'adapter = "generic-mcp"',
                f"command = {json.dumps(str(exe))}",
                'args = ["serve", "--toolsets", "core,read"]',
                "client_grace_s = 5",
                "max_restarts_per_run = 1",
                "shutdown_grace_s = 5",
                'build = { version = "0.1.0" }',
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
    deps = doctor.DoctorDeps(
        env={"ENG_WORKSPACE": str(tmp_path / "ws")},
        which=lambda name: "/usr/bin/uv" if name == "uv" else None,
        uv_version=lambda: "uv 0.9.0",
        implementation="CPython",
        version=(3, 14),
        location=FakeLocationProbe(),
        programs=_Dirs(),
        roles=facts,
        allowlist_for=lambda _adapter: profile,
        inspector=_Procs(running),
        tokens=tokens,
        home=tmp_path / "home",
        windows=True,
    )
    buf = StringIO()
    doctor.run(config, json_output=True, show_paths=False, out=buf, deps=deps)
    return doctor.DoctorReport.model_validate_json(buf.getvalue())


def _generic_facts(doctor: Any, status: dict[str, Any] | None, error: str | None = None) -> Any:
    """Fake live facts for the generic-mcp role: the fake's server-info shape, or an inspection error."""
    schemas = {
        tool["name"]: tool["input_schema"]
        for tool in json.loads(
            (Path(__file__).resolve().parents[1] / "fakes" / "generic_mcp" / "schemas.json").read_text(encoding="utf-8")
        )["tools"]
    }

    class _Facts:
        def inspect(self, config: Any, run_dir: Path) -> dict[Any, Any]:
            return {("draw", "main"): doctor.RoleFacts(schemas, status, error)}

    return _Facts()


def test_generic_mcp_integrity_level(tmp_path: Path) -> None:
    """AC11 on Windows: the generic rows pass and a host token that cannot be read is skip. Nothing is changed."""
    import eng_harness.doctor as doctor

    host = ProcessIdentity(pid=42, started_at="100", exe_name="test.exe")
    install = str(tmp_path / "test")
    status = {
        "ok": True,
        "kind": "test.server_info/1",
        "summary": {"toolsets_count": 4, "version": "0.1.0"},
        "data": {
            "capabilities": {"dwg_conversion": False, "reconcile": True, "sessions": True},
            "server": "test-mcp",
            "toolsets": ["convert", "core", "edit", "read"],
            "version": "0.1.0",
        },
        "complete": True,
        "warnings": [],
        "provenance": {"tool": "test-mcp/test_get_server_info", "tool_version": "0.1.0"},
    }
    medium = _Tokens(MEDIUM, {42: MEDIUM})
    report = _generic_report(doctor, tmp_path / "medium", medium, [host], _generic_facts(doctor, status), install)
    by_name = {item.name: item for item in report.checks}
    assert by_name["server executable draw"].status == "ok"
    assert by_name["generic-mcp pinned build draw"].status == "ok"
    assert by_name["test_get_server_info draw"].status == "ok"
    assert "0.1.0" in by_name["test_get_server_info draw"].detail
    assert by_name["tool-list fingerprint draw/main"].status == "ok"
    assert "matches the profile" in by_name["tool-list fingerprint draw/main"].detail
    assert by_name["installed host programs"].status == "ok"
    levels = [item for item in report.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in levels] == [
        ("integrity level", "ok"),
        ("integrity level test.exe", "ok"),
    ]

    unreadable = _generic_report(
        doctor, tmp_path / "skip", _Tokens(MEDIUM, {42: None}), [host], _generic_facts(doctor, status), install
    )
    skipped = [item for item in unreadable.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in skipped] == [
        ("integrity level", "ok"),
        ("integrity level test.exe", "skip"),
    ]
    assert "cannot be read" in skipped[1].detail

    refused = _generic_report(
        doctor,
        tmp_path / "refused",
        _Tokens(MEDIUM, {42: MEDIUM}),
        [host],
        _generic_facts(doctor, None, "the role was not inspected"),
        install,
    )
    failed = {item.name: item for item in refused.checks}
    assert failed["test_get_server_info draw"].status == "fail"
    assert all(not call.startswith("Set") for call in medium.calls)


def test_integrity_level(tmp_path: Path) -> None:
    """Warn when the process is not medium; a host token that cannot be read is skip. Nothing is changed."""
    import eng_harness.doctor as doctor

    host = ProcessIdentity(pid=42, started_at="100", exe_name="ETABS.exe")
    high = _Tokens(HIGH, {42: None})
    report = _report(doctor, tmp_path / "high", high, [host])
    levels = [item for item in report.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in levels] == [
        ("integrity level", "warn"),
        ("integrity level ETABS.exe", "skip"),
    ]
    assert "not medium" in levels[0].detail
    assert "high" in levels[0].detail
    assert "cannot be read" in levels[1].detail
    assert all(not call.startswith("Set") for call in high.calls)

    medium = _Tokens(MEDIUM, {42: MEDIUM})
    ok = _report(doctor, tmp_path / "medium", medium, [host])
    ok_levels = [item for item in ok.checks if item.name.startswith("integrity level")]
    assert [(item.name, item.status) for item in ok_levels] == [
        ("integrity level", "ok"),
        ("integrity level ETABS.exe", "ok"),
    ]
    assert ok_levels[0].detail == "medium"
    assert all(not call.startswith("Set") for call in medium.calls)

    if sys.platform == "win32":
        real = doctor.WindowsTokens()
        first, second = real.current(), real.current()
        assert first is not None
        assert first == second
        probed = _report(doctor, tmp_path / "real", real, [])
        own = next(item for item in probed.checks if item.name == "integrity level")
        assert own.status in {"ok", "warn"}
