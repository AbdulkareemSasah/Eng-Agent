"""EDB routing to the etabs-mcp server (plan 0016 T3; spec 0016 AC20, section 4.3).

A `.EDB` model goes to the `etabs-mcp` server section; the CSI adapter keeps SAFE (`.FDB`) and
SAP2000 (`.SDB`) unchanged. The routing helper is pure configuration: no server starts here.
"""

import sys
from pathlib import Path
from typing import Any

import pytest

from eng_harness.servers import ConfigError, ServersConfig

CSI_COMMIT = "0" * 40
ETABS_COMMIT = "faa20c88dc3214b8bdac5ef141521ce492dfc1c2"  # the pinned etabs-mcp commit (plan 0016 T1)


def _csi_section(product: str, host_key: str) -> dict[str, Any]:
    """A minimal CSI server section for `product`."""
    return {
        "adapter": "sasaah-csi-mcp",
        "command": sys.executable,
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
    """A minimal etabs-mcp server section."""
    return {
        "adapter": "etabs-mcp",
        "command": sys.executable,
        "args": ["serve", "--toolsets", "core,read"],
        "client_grace_s": 5,
        "build": {
            "etabs_mcp_commit": ETABS_COMMIT,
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
    """Two etabs-mcp sections would bind two instances (HOST_LOCKED): the routing refuses them."""
    from eng_harness.adapters.etabs_mcp._session_ops import route_model_file  # fails until T3

    config = _config(("etabs_mcp", _etabs_section("etabs")), ("etabs_mcp2", _etabs_section("etabs2")))
    with pytest.raises(ConfigError, match="etabs-mcp") as refused:
        route_model_file(config, tmp_path / "model.EDB")
    assert refused.value.key == "servers"
