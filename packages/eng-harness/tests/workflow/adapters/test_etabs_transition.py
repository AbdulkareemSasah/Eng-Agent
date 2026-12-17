"""EDB routing to the etabs-mcp server (plan 0016 T3; spec 0016 AC20, section 4.3).

A `.EDB` model goes to the `etabs-mcp` server section; the CSI adapter keeps SAFE (`.FDB`) and
SAP2000 (`.SDB`) unchanged. The routing helper is pure configuration: no server starts here.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from pydantic import JsonValue

from eng_harness.servers import ConfigError, ServerManager, ServersConfig
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._platform import platform_inspector
from eng_harness.servers._procinfo import ProcessIdentity

CSI_COMMIT = "0" * 40
ETABS_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)


def _csi_section(product: str, host_key: str) -> dict[str, Any]:
    """A minimal CSI server section for `product` (a fake command: no server ever starts here)."""
    return {
        "adapter": "sasaah-csi-mcp",
        "command": "C:\\fake\\sasaah-csi-mcp",
        "args": ["--disable-script"],
        "client_grace_s": 5,
        "build": {"sasaah_commit": CSI_COMMIT, "exe_sha256": "2" * 64},
        "host_key": host_key,
        "product": product,
        "roles": {
            "main": {"classes": ["session", "call"], "call_timeout_s": 30},
            "long": {"classes": ["long"], "call_timeout_s": 30},
        },
    }


def _etabs_section(host_key: str = "etabs") -> dict[str, Any]:
    """A minimal etabs-mcp server section (a fake command: no server ever starts here)."""
    return {
        "adapter": "etabs-mcp",
        "command": "C:\\fake\\etabs-mcp",
        "args": [
            "serve",
            "--toolsets",
            "core,read",
            "--timeout-fast",
            "10",
            "--timeout-normal",
            "60",
            "--timeout-long",
            "7200",
        ],
        "client_grace_s": 5,
        "build": {
            "server_commit": ETABS_COMMIT,
            "uv_lock_sha256": "1" * 64,
            "version": "0.1.0",
        },
        "host_key": host_key,
        "audit_log": False,
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }


def _config(*sections: tuple[str, dict[str, Any]]) -> ServersConfig:
    """A harness config with one CSI SAFE, one CSI SAP2000 and one etabs-mcp section by default."""
    servers = {"csi": _csi_section("SAFE", "csi"), "csi_sap2000": _csi_section("SAP2000", "csi_sap2000")}
    for name, section in sections:
        servers[name] = section
    return ServersConfig.model_validate(
        {"servers": servers, "host_programs": {"etabs": {"executables": ["ETABS.exe"]}}}
    )


def test_edb_routes_to_etabs_mcp(tmp_path: Path) -> None:
    """AC20: with CSI (SAFE, SAP2000) and etabs-mcp sections, a .EDB model goes to etabs-mcp."""
    from eng_harness.adapters.etabs_mcp._session_ops import route_model_file  # fails until T3

    config = _config(("etabs_mcp", _etabs_section()))
    assert route_model_file(config, tmp_path / "model.EDB") == "etabs_mcp"
    assert route_model_file(config, tmp_path / "model.edb") == "etabs_mcp"
    assert route_model_file(config, r"C:\Projects\Tower\model.edb") == "etabs_mcp"  # Windows form, on any host
    assert route_model_file(config, r"C:\Projects\Tower\model.FDB") is None


def test_fdb_and_sdb_stay_with_csi(tmp_path: Path) -> None:
    """AC20: SAFE and SAP2000 models are not routed to etabs-mcp; the CSI adapter keeps them."""
    from eng_harness.adapters.etabs_mcp._session_ops import route_model_file  # fails until T3

    config = _config(("etabs_mcp", _etabs_section()))
    assert route_model_file(config, tmp_path / "model.FDB") is None
    assert route_model_file(config, tmp_path / "model.SDB") is None


def test_edb_without_etabs_section_is_none(tmp_path: Path) -> None:
    """AC20: without an etabs-mcp section, a .EDB model routes nowhere (CSI keeps ETABS until T9)."""
    from eng_harness.adapters.etabs_mcp._session_ops import route_model_file  # fails until T3

    config = ServersConfig.model_validate(
        {
            "servers": {"csi": _csi_section("ETABS", "csi")},
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
        }
    )
    assert route_model_file(config, tmp_path / "model.EDB") is None


def test_several_etabs_sections_refused(tmp_path: Path) -> None:
    """Two etabs-mcp sections would bind two instances (HOST_LOCKED): refused at config and at routing."""
    from eng_harness.adapters.etabs_mcp._session_ops import route_model_file  # fails until T3

    with pytest.raises(ConfigError) as refused_config:
        _config(("etabs_mcp", _etabs_section("etabs")), ("etabs_mcp2", _etabs_section("etabs2")))
    assert refused_config.value.key == "servers.etabs_mcp2.adapter"

    first = _config(("etabs_mcp", _etabs_section("etabs")))
    second = _config(("etabs_mcp2", _etabs_section("etabs2")))
    unvalidated = ServersConfig.model_construct(
        servers={"etabs_mcp": first.servers["etabs_mcp"], "etabs_mcp2": second.servers["etabs_mcp2"]}
    )
    with pytest.raises(ConfigError, match="etabs-mcp") as refused:
        route_model_file(unvalidated, tmp_path / "model.EDB")
    assert refused.value.key == "servers"


def test_server_flag_parsing() -> None:
    """Launch, attach, workspace and keep-host flags read both `--flag value` and `--flag=value`."""
    from eng_harness.adapters.etabs_mcp._session_ops import (  # fails until T3
        attach_pid,
        host_mode,
        keep_host_on_exit,
        server_workspace,
    )

    launch = ("serve", "--toolsets", "core,read", "--host-mode", "launch", "--workspace", "C:\\ws")
    assert host_mode(launch) == "launch"
    assert host_mode(("serve", "--toolsets", "core,read")) == "attach"
    assert host_mode(("serve", "--host-mode", "attach", "--host-instance", "4242")) == "attach"
    assert host_mode(("serve", "--host-mode=launch")) == "launch"
    assert attach_pid(launch) is None
    assert attach_pid(("serve", "--host-instance", "4242")) == 4242
    assert attach_pid(("serve", "--host-instance=4243")) == 4243
    assert attach_pid(("serve", "--host-instance")) is None
    assert attach_pid(("serve", "--host-instance", "many")) is None
    assert keep_host_on_exit(launch) is False
    assert keep_host_on_exit([*launch, "--keep-host-on-exit"]) is True
    assert server_workspace(launch) == Path("C:\\ws")
    assert server_workspace(("serve", "--workspace=C:\\other")) == Path("C:\\other")
    assert server_workspace(("serve", "--toolsets", "core,read")) is None


def test_attach_args_rewrite() -> None:
    """The relaunch rewrite replaces the instance flags and keeps every other flag."""
    from eng_harness.adapters.etabs_mcp._session_ops import _attach_args  # fails until T3

    assert _attach_args(("serve", "--toolsets", "core,read", "--host-mode", "launch"), 4242) == (
        "serve",
        "--toolsets",
        "core,read",
        "--host-mode",
        "attach",
        "--host-instance",
        "4242",
    )
    assert _attach_args(("serve", "--host-mode=launch", "--workspace", "C:\\ws"), 7) == (
        "serve",
        "--workspace",
        "C:\\ws",
        "--host-mode",
        "attach",
        "--host-instance",
        "7",
    )
    rewritten = _attach_args(("serve", "--host-mode", "attach", "--host-instance", "1", "--keep-host-on-exit"), 4242)
    assert rewritten == ("serve", "--keep-host-on-exit", "--host-mode", "attach", "--host-instance", "4242")
    bare = _attach_args(("serve", "--host-instance"), 4242)
    assert bare == ("serve", "--host-mode", "attach", "--host-instance", "4242")


def test_windows_path_conversion() -> None:
    """Model paths go on the wire backslash-absolute where ETABS reads them, native elsewhere (V-19)."""
    from eng_harness.adapters.etabs_mcp._session_ops import _windows_path  # fails until T3

    if os.name == "nt":
        assert _windows_path(Path("C:/models/copy.EDB")) == "C:\\models\\copy.EDB"
        assert _windows_path(Path("C:\\models\\copy.EDB")) == "C:\\models\\copy.EDB"
    else:
        assert _windows_path(Path("/models/copy.EDB")) == "/models/copy.EDB"


def test_envelope_and_status_helpers() -> None:
    """The envelope `data` and required string fields parse strictly."""
    from eng_harness.adapters.etabs_mcp._session_ops import _required_str, envelope_data  # fails until T3

    assert envelope_data({"ok": True, "data": {"units": "kN_m_C"}}, "etabs_get_model_status") == {"units": "kN_m_C"}
    for body in ({"ok": True}, {"ok": True, "data": None}, {"ok": True, "data": ["units"]}, {}):
        with pytest.raises(ContractError) as refused:
            envelope_data(body, "etabs_get_model_status")
        assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert _required_str({"units": "kN_m_C"}, "etabs_get_model_status", "units") == "kN_m_C"
    for data in ({}, {"units": None}, {"units": 7}):
        with pytest.raises(ContractError) as refused:
            _required_str(data, "etabs_get_model_status", "units")
        assert refused.value.detail.code is ErrorCode.HOST_ERROR


def test_sha_helper(tmp_path: Path) -> None:
    """The file hash helper names a missing file NOT_FOUND."""
    import hashlib

    from eng_harness.adapters.etabs_mcp._session_ops import _sha_file  # fails until T3

    model = tmp_path / "model.EDB"
    model.write_bytes(b"model-v1")
    assert _sha_file(model) == hashlib.sha256(b"model-v1").hexdigest()
    with pytest.raises(ContractError, match="not there") as refused:
        _sha_file(tmp_path / "missing.EDB")
    assert refused.value.detail.code is ErrorCode.NOT_FOUND


def test_instance_records_reading(tmp_path: Path) -> None:
    """The instance record reader tolerates a missing, broken or mixed registry file."""
    from eng_harness.adapters.etabs_mcp._session_ops import (  # fails until T3
        instance_records_path,
        read_instance_records,
    )

    assert instance_records_path(tmp_path / "ws") == tmp_path / "ws" / ".eng" / "state" / "instances.json"
    assert read_instance_records(tmp_path / "ws") == []
    instance_records_path(tmp_path / "ws").parent.mkdir(parents=True, exist_ok=True)
    for text in ("not json", "[1, 2]", json.dumps({"instances": {}})):
        instance_records_path(tmp_path / "ws").write_text(text)
        assert read_instance_records(tmp_path / "ws") == []
    instance_records_path(tmp_path / "ws").write_text(
        json.dumps(
            {
                "instances": [
                    "junk",
                    {"server_pid": 9},
                    {"host_pid": "many", "server_pid": 9},
                    {"host_pid": True, "server_pid": 9},
                    {"host_pid": 4242, "server_pid": 9, "launched_at": "t", "host_created_at": 5},
                ]
            }
        )
    )
    [record] = read_instance_records(tmp_path / "ws")
    assert (record.host_pid, record.server_pid, record.launched_at, record.host_created_at) == (
        4242,
        9,
        "t",
        5,
    )


def test_left_open_merge(tmp_path: Path) -> None:
    """The left-open listing merges on disk: rows replace; malformed/mixed listings are quarantined."""
    from eng_harness.adapters.etabs_mcp._session_ops import _merge_left_open  # fails until T3

    path = tmp_path / "left_open.json"
    entry: dict[str, JsonValue] = {"pid": 1, "started_at": "a", "program": "etabs"}
    assert _merge_left_open(path, [entry]) == [entry]
    assert json.loads(path.read_text()) == [entry]
    assert list(tmp_path.glob("left_open.json.bak-*")) == []  # clean/missing: nothing to quarantine

    path.write_bytes(b"broken")
    assert _merge_left_open(path, [entry]) == [entry]
    assert json.loads(path.read_text()) == [entry]  # atomically replaced, host recorded
    backups = list(tmp_path.glob("left_open.json.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == b"broken"  # exact original bytes in the unique backup

    payload = json.dumps([{"pid": 2, "started_at": "b", "program": "etabs"}, "junk"]).encode()
    path.write_bytes(payload)
    assert _merge_left_open(path, [entry]) == [
        {"pid": 2, "started_at": "b", "program": "etabs"},
        entry,
    ]
    backups = sorted(tmp_path.glob("left_open.json.bak-*"))
    assert len(backups) == 2
    assert payload in {backup.read_bytes() for backup in backups}  # mixed valid rows kept, bytes backed up


def test_build_expectation_uses_server_info() -> None:
    """The preflight expectation reads `etabs_get_server_info` for the ETABS product (AC2)."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist
    from eng_harness.adapters.etabs_mcp._session_ops import etabs_build_expectation  # fails until T3

    want = etabs_build_expectation()
    assert (want.status_tool, want.product) == ("etabs_get_server_info", "ETABS")
    assert want.tool_names == frozenset(tool.name for tool in etabs_mcp_allowlist().tools)


class _DeadSessions(ServerManager):
    """A manager that never started any role (covers the server-down paths)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass  # no roles: every role lookup misses


def test_reset_launch_args_without_role_refused(tmp_path: Path) -> None:
    """Resetting the launch args with no role for the server reports INTERNAL."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsSession  # fails until T3

    clock = FixedClock(1_700_000_000_000)
    ids = SeededIdSource(b"role", clock)
    session = EtabsSession(
        sessions=_DeadSessions(),
        inspector=platform_inspector(),
        locks=HostLocks(
            tmp_path / "locks",
            run_id="b692",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        ids=ids,
        clock=clock,
        server="missing",
        args=("serve", "--host-mode", "launch"),
        workspace=None,
        run_dir=tmp_path / "run",
        host_key="etabs",
    )

    with pytest.raises(ContractError, match="has no 'main' role") as refused:
        session.reset_launch_args()
    assert refused.value.detail.code is ErrorCode.INTERNAL
