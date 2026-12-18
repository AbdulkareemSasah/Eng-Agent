"""Build check of a server (plan 0002 T6b; spec 0002 AC9, section 4.3.4)."""

import copy
import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import types

from eng_harness.servers import BuildPin
from eng_harness.servers._buildcheck import (
    BuildExpectation,
    GenericExpectation,
    Observed,
    check_build,
    tool_list_fingerprint,
)

COMMIT = "a" * 40
OTHER_COMMIT = "c" * 40
EXE = "b" * 64
SCHEMAS: dict[str, Any] = {
    "csi_beta": {
        "type": "object",
        "title": "Beta",
        "description": "Describes beta.",
        "properties": {
            "description": {"type": "string", "description": "A property that is named description."},
            "count": {"type": "integer", "title": "Count", "minimum": 1},
        },
    },
    "csi_alpha": {"type": "object", "properties": {}, "additionalProperties": False},
}
# What the spec defines, written out by hand: tools sorted by name, `description` and `title` members that hold a
# string removed except the members of a `properties` object, canonical JSON (RFC 8785), SHA-256.
HAND_WRITTEN = (
    '[{"input_schema":{"additionalProperties":false,"properties":{},"type":"object"},"name":"csi_alpha"},'
    '{"input_schema":{"properties":{"count":{"minimum":1,"type":"integer"},'
    '"description":{"type":"string"}},"type":"object"},"name":"csi_beta"}]'
)


def test_fingerprint_definition() -> None:
    assert tool_list_fingerprint(SCHEMAS) == hashlib.sha256(HAND_WRITTEN.encode()).hexdigest()


def test_fingerprint_ignores_order_and_descriptions_only() -> None:
    base = tool_list_fingerprint(SCHEMAS)
    assert tool_list_fingerprint(dict(reversed(SCHEMAS.items()))) == base
    reworded = copy.deepcopy(SCHEMAS)
    reworded["csi_beta"]["description"] = "Another text."
    reworded["csi_beta"]["properties"]["count"]["title"] = "Number"
    assert tool_list_fingerprint(reworded) == base
    changes: list[Callable[[dict[str, Any]], object]] = [
        lambda s: s["csi_beta"]["properties"]["count"].update(minimum=2),
        lambda s: s["csi_beta"]["properties"].update(extra={"type": "string"}),
        lambda s: s["csi_beta"]["properties"].pop("description"),
        lambda s: s.pop("csi_alpha"),
    ]
    for change in changes:
        changed = copy.deepcopy(SCHEMAS)
        change(changed)
        assert tool_list_fingerprint(changed) != base


def test_non_string_description_is_kept() -> None:
    plain = {"t": {"type": "object", "properties": {"x": {"type": "string"}}}}
    odd = {"t": {"type": "object", "description": {"x": 1}, "properties": {"x": {"type": "string"}}}}
    assert tool_list_fingerprint(odd) != tool_list_fingerprint(plain)


PIN = BuildPin(sasaah_commit=COMMIT, exe_sha256=EXE)
EXPECTED = BuildExpectation(
    sasaah_commit=COMMIT,
    also_tested_commits=(OTHER_COMMIT,),
    tool_fingerprint=tool_list_fingerprint(SCHEMAS),
    tool_names=frozenset(SCHEMAS),
    product="ETABS",
)


def _observed(**changes: Any) -> Observed:
    base = Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="srv", version="1.0"),
        tools={**copy.deepcopy(SCHEMAS), "csi_db_tables_apply": {"type": "object"}, "csi_other": {"type": "object"}},
        status={"read_only": False, "script_enabled": False},
    )
    return replace(base, **changes)


def _tools_with(**extra: Any) -> dict[str, Any]:
    return {**copy.deepcopy(SCHEMAS), **extra}


def test_matching_build_is_ok() -> None:
    check = check_build("csi", PIN, EXPECTED, _observed(), COMMIT, product="ETABS")
    assert check.ok is True
    assert check.reason is None
    assert check.server == "csi"
    assert check.build == f"{COMMIT[:12]}+{EXE[:12]}"
    assert check.min_build == COMMIT
    assert check.fingerprint == check.expected_fingerprint == EXPECTED.tool_fingerprint


def test_other_tested_commit_satisfies_the_minimum() -> None:
    assert check_build("csi", PIN, EXPECTED, _observed(), OTHER_COMMIT, product="ETABS").ok is True


def test_no_minimum_is_not_checked() -> None:
    assert check_build("csi", PIN, EXPECTED, _observed(), product="ETABS").ok is True


@pytest.mark.parametrize(
    ("what", "keyword"),
    [
        ("exe", "executable"),
        ("info_version", "serverinfo"),
        ("info_missing", "serverinfo"),
        ("pin_commit", "commit"),
        ("minimum", "minimum"),
        ("fingerprint", "fingerprint"),
        ("missing_tool", "csi_beta"),
        ("run_script", "csi_run_script"),
        ("invoke", "csi_invoke"),
        ("object_add", "csi_object_add"),
        ("read_only", "read_only"),
        ("script_enabled", "script_enabled"),
        ("script_unreported", "script_enabled"),
    ],
)
def test_each_mismatch(what: str, keyword: str) -> None:
    pin, minimum, observed = PIN, COMMIT, _observed()
    pinned = BuildPin(sasaah_commit=COMMIT, exe_sha256=EXE, server_info_version="1.0")
    match what:
        case "exe":
            observed = _observed(exe_sha256="d" * 64)
        case "info_version":
            pin, observed = pinned.model_copy(update={"server_info_version": "2.0"}), _observed()
        case "info_missing":
            pin, observed = pinned, _observed(server_info=None)
        case "pin_commit":
            pin = BuildPin(sasaah_commit=OTHER_COMMIT, exe_sha256=EXE)
            minimum = OTHER_COMMIT
        case "minimum":
            minimum = "e" * 40
        case "fingerprint":
            changed = _tools_with(csi_alpha={"type": "object", "properties": {"x": {"type": "string"}}})
            observed = _observed(tools=changed)
        case "missing_tool":
            observed = _observed(tools={"csi_alpha": SCHEMAS["csi_alpha"]})
        case "run_script" | "invoke" | "object_add":
            name = {"run_script": "csi_run_script", "invoke": "csi_invoke", "object_add": "csi_object_add"}[what]
            observed = _observed(tools=_tools_with(**{name: {"type": "object"}}))
        case "read_only":
            observed = _observed(status={"read_only": True, "script_enabled": False})
        case "script_enabled":
            observed = _observed(status={"read_only": False, "script_enabled": True})
        case "script_unreported":
            observed = _observed(status={"read_only": False})
    check = check_build("csi", pin, EXPECTED, observed, minimum, product="ETABS")
    assert check.ok is False
    assert check.reason is not None
    assert keyword in check.reason.lower()


def test_db_tables_apply_is_tolerated_when_listed() -> None:
    observed = _observed(tools=_tools_with(csi_db_tables_apply={"type": "object"}))
    assert check_build("csi", PIN, EXPECTED, observed, COMMIT, product="ETABS").ok is True


def test_fingerprint_per_product() -> None:
    """AC4: each product is checked against the fingerprint of its own tools; a wrong product never passes."""
    etabs = BuildExpectation(
        sasaah_commit=COMMIT,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint({"csi_alpha": SCHEMAS["csi_alpha"]}),
        tool_names=frozenset({"csi_alpha"}),
        product="ETABS",
    )
    safe = replace(
        etabs, tool_fingerprint=tool_list_fingerprint(SCHEMAS), tool_names=frozenset(SCHEMAS), product="SAFE"
    )
    assert etabs.tool_fingerprint != safe.tool_fingerprint
    for want, server in ((etabs, "csi"), (safe, "csi_safe")):
        check = check_build(server, PIN, want, _observed(), product=want.product)
        assert (check.ok, check.reason) == (True, None)
        assert check.fingerprint == check.expected_fingerprint == want.tool_fingerprint
    # A tool only the other product lists does not move this product's fingerprint (adding SAFE leaves ETABS as it was).
    grown = _observed(tools={**_observed().tools, "csi_safe_only": {"type": "object"}})
    assert check_build("csi", PIN, etabs, grown, product="ETABS").ok is True
    # The expectation of one product is refused for a server of the other.
    wrong = check_build("csi_safe", PIN, etabs, _observed(), product="SAFE")
    assert wrong.ok is False
    assert wrong.reason is not None
    assert "ETABS" in wrong.reason
    assert "SAFE" in wrong.reason


def test_addin_hashes(tmp_path: Any) -> None:
    addin1 = tmp_path / "addin1.dll"
    addin2 = tmp_path / "addin2.dll"
    addin1.write_bytes(b"addin-one")
    addin2.write_bytes(b"addin-two")
    d1 = hashlib.sha256(b"addin-one").hexdigest()
    d2 = hashlib.sha256(b"addin-two").hexdigest()
    pin = BuildPin(sasaah_commit=COMMIT, exe_sha256=EXE, addin_paths=(str(addin1), str(addin2)), addin_sha256=(d1, d2))
    assert check_build("csi", pin, EXPECTED, _observed(), product="ETABS").ok
    addin2.write_bytes(b"changed")
    result = check_build("csi", pin, EXPECTED, _observed(), product="ETABS")
    assert not result.ok
    assert result.reason is not None
    assert "add-in" in result.reason
    addin2.write_bytes(b"addin-two")
    addin1.unlink()
    missing = check_build("csi", pin, EXPECTED, _observed(), product="ETABS")
    assert not missing.ok
    assert missing.reason is not None
    assert "add-in" in missing.reason


def test_fingerprint_three_products() -> None:
    """AC3: each of ETABS, SAFE and SAP2000 is checked against its own fingerprint; a wrong product never passes."""
    from eng_harness.adapters.csi import csi_allowlist

    # The packaged allowlist must pin three distinct product fingerprints (fails until SAP2000 is added).
    pinned = csi_allowlist().fingerprint
    assert set(pinned) == {"ETABS", "SAFE", "SAP2000"}
    assert pinned["ETABS"] == "67e0f08ace144fdc41f43882b6671c4296899b36bbfb122433ef879c2e2ebdd1"
    assert pinned["SAFE"] == "ccdab3c9461b60387569af2ec7acc214c0803bd7953a5d66ca380e1c87c38025"
    assert len(set(pinned.values())) == 3

    etabs = BuildExpectation(
        sasaah_commit=COMMIT,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint({"csi_alpha": SCHEMAS["csi_alpha"]}),
        tool_names=frozenset({"csi_alpha"}),
        product="ETABS",
    )
    safe = replace(
        etabs, tool_fingerprint=tool_list_fingerprint(SCHEMAS), tool_names=frozenset(SCHEMAS), product="SAFE"
    )
    sap = replace(
        etabs,
        tool_fingerprint=tool_list_fingerprint({"csi_beta": SCHEMAS["csi_beta"]}),
        tool_names=frozenset({"csi_beta"}),
        product="SAP2000",
    )
    assert len({etabs.tool_fingerprint, safe.tool_fingerprint, sap.tool_fingerprint}) == 3
    for want, server in ((etabs, "csi"), (safe, "csi_safe"), (sap, "csi_sap2000")):
        check = check_build(server, PIN, want, _observed(), product=want.product)
        assert (check.ok, check.reason) == (True, None)
        assert check.fingerprint == check.expected_fingerprint == want.tool_fingerprint
    grown = _observed(tools={**_observed().tools, "csi_sap2000_only": {"type": "object"}})
    assert check_build("csi", PIN, etabs, grown, product="ETABS").ok is True
    wrong = check_build("csi_sap2000", PIN, etabs, _observed(), product="SAP2000")
    assert wrong.ok is False
    assert wrong.reason is not None
    assert "ETABS" in wrong.reason
    assert "SAP2000" in wrong.reason


def test_etabs_mcp_fingerprint_definition() -> None:
    """AC2: the etabs-mcp pin names the server commit, lock hash and version, and its tool-list
    fingerprint covers exactly the allowlisted etabs_* entries."""
    from importlib.resources import files

    from eng_harness.adapters import load_allowlist

    text = files("eng_harness.adapters.etabs_mcp").joinpath("_allowlist.toml").read_text(encoding="utf-8")
    allowlist = load_allowlist(text, "etabs_mcp/_allowlist.toml")
    assert allowlist.adapter == "etabs-mcp"
    # Pinned etabs-mcp commit, lock hash and server version (verified against the checkout when pinned:
    # the fingerprint below is tool_list_fingerprint over the live tools/list schemas at that commit,
    # with the v1 toolsets and --include-unverified; recompute it the same way when the set changes).
    assert allowlist.sasaah_commit == "cfa7b2b0b660bb182163efa8787a02d141de4961"
    assert allowlist.also_tested_commits == ()
    assert set(allowlist.fingerprint) == {"ETABS"}
    assert allowlist.fingerprint["ETABS"] == allowlist.tool_fingerprint
    assert allowlist.tool_fingerprint == "5c3d9c2cd0fb19be6a721e4c42b9c43f38ba157747e78b714cf645085d4b2521"
    expectation = allowlist.build_expectation()
    assert (expectation.sasaah_commit, expectation.tool_fingerprint, expectation.product) == (
        "cfa7b2b0b660bb182163efa8787a02d141de4961",
        "5c3d9c2cd0fb19be6a721e4c42b9c43f38ba157747e78b714cf645085d4b2521",
        "ETABS",
    )
    assert expectation.tool_names == {tool.name for tool in allowlist.tools}
    assert expectation.tool_names
    assert all(name.startswith("etabs_") for name in expectation.tool_names)


def _etabs_seen(want: BuildExpectation) -> Observed:
    """A started etabs-mcp with placeholder schemas (the fingerprint is over the live schemas)."""
    return Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="etabs-mcp", version="0.1.0"),
        tools={name: {"type": "object"} for name in want.tool_names},
        status={"read_only": False, "script_enabled": False},
    )


def _etabs_pin() -> BuildPin:
    """A normalized etabs-mcp pin (the config copies the commit and version onto the shared fields)."""
    pin = BuildPin(
        server_commit="cfa7b2b0b660bb182163efa8787a02d141de4961",
        uv_lock_sha256="5" * 64,
        version="0.1.0",
    )
    assert pin.exe_sha256 is None  # a Python server pins no executable
    return pin.model_copy(update={"sasaah_commit": pin.server_commit, "server_info_version": pin.version})


def test_etabs_mcp_build_check_skips_the_missing_executable() -> None:
    """AC2: with no executable pin, the entry-point hash never fails the check; the placeholder
    schemas fail it on the fingerprint row instead."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    want = etabs_mcp_allowlist().build_expectation()
    checked = check_build("etabs_mcp", _etabs_pin(), want, _etabs_seen(want), product="ETABS")
    assert checked.ok is False
    assert checked.reason is not None
    assert "executable" not in checked.reason
    assert "fingerprint" in checked.reason


def test_etabs_mcp_build_check_pin_mismatches() -> None:
    """AC2: a wrong normalized version or commit fails the check with its reason."""
    from eng_harness.adapters.etabs_mcp import etabs_mcp_allowlist

    want = etabs_mcp_allowlist().build_expectation()
    seen = _etabs_seen(want)
    wrong_version = check_build(
        "etabs_mcp",
        _etabs_pin().model_copy(update={"version": "0.2.0", "server_info_version": "0.2.0"}),
        want,
        seen,
        product="ETABS",
    )
    assert wrong_version.ok is False
    assert wrong_version.reason is not None
    assert "serverinfo" in wrong_version.reason.lower()
    wrong_commit = check_build(
        "etabs_mcp",
        _etabs_pin().model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT}),
        want,
        seen,
        product="ETABS",
    )
    assert wrong_commit.ok is False
    assert wrong_commit.reason is not None
    assert "commit" in wrong_commit.reason.lower()


_IDEA_STATICA_COMMIT = "e3a38727f57cf90065d9ad53c26eebced87c615c"
_IDEA_STATICA_LOCK = "ea32fd9a434b67fa3870c6c32437b620de4ed8f9b13bae662662082a176132f9"
_IDEA_STATICA_VERSION = "0.1.0"


def _idea_statica_schemas(route: str) -> dict[str, Any]:
    """The documented input schemas of one route's served set, from the synthetic fake catalog."""
    raw = Path(__file__).resolve().parents[2] / "fakes" / "idea_statica" / "schemas.json"
    documented = {tool["name"]: tool for tool in json.loads(raw.read_text(encoding="utf-8"))["tools"]}
    major = "21" if route == "legacy21" else "24"
    return {
        name: tool["input_schema"]
        for name, tool in documented.items()
        if tool["toolset"] != "view" and tool["support"][major] == "implemented"
    }


def _idea_statica_pin(lock: str | None = _IDEA_STATICA_LOCK) -> BuildPin:
    """A normalized idea-statica-mcp pin (the config copies commit and version onto the shared fields)."""
    pin = BuildPin(server_commit=_IDEA_STATICA_COMMIT, uv_lock_sha256=lock, version=_IDEA_STATICA_VERSION)
    return pin.model_copy(update={"sasaah_commit": pin.server_commit, "server_info_version": pin.version})


def _idea_statica_seen(route: str, want: BuildExpectation, **tools_extra: Any) -> Observed:
    """A started idea-statica-mcp on `route`: handshake version pinned, backend facts unverified."""
    return Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="idea-statica-mcp", version=_IDEA_STATICA_VERSION),
        tools={**_idea_statica_schemas(route), **tools_extra},
        status={
            "ok": True,
            "kind": "idea.server_info/1",
            "data": {
                "server_name": "idea-statica-mcp",
                "server_version": _IDEA_STATICA_VERSION,
                "python_version": "synthetic",
                "host_mode": route,
                "enabled_toolsets": ["core"],
                "backend": route,
                "selected_version": "21.1" if route == "legacy21" else "24.1",
                "verified": False,
                "discovered_versions": [],
                "capabilities": {},
                "license": "unknown",
            },
        },
    )


def test_idea_statica_pins() -> None:
    """AC3: the IDEA pins hold as recorded per route (commit, lock, version, backend, fingerprint over the
    served set); verified flags are recorded, not required; a listed refused or unknown tool fails."""
    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist

    for route, fingerprint in (
        ("legacy21", "c14075f577e5791d35606473fcf7529be63c8d90c0ed0eb96e18ae00b8b1f62c"),
        ("rest", "3071d0c433955f4d3c242ddefe9163050d433a2fa15fa787225695d4769dfd88"),
    ):
        allowlist = idea_statica_mcp_allowlist(route)
        assert allowlist.sasaah_commit == _IDEA_STATICA_COMMIT
        assert allowlist.tool_fingerprint == fingerprint
        want = allowlist.build_expectation()
        assert want.status_tool == "idea_get_server_info"
        assert (want.route, want.expected_backend, want.product) == (route, route, "IDEA")
        assert "idea_list_windows" in want.refused_names  # the view toolset is never served
        checked = check_build("idea", _idea_statica_pin(), want, _idea_statica_seen(route, want), product="IDEA")
        assert checked.ok is True
        assert checked.reason is None
        assert checked.build == f"{_IDEA_STATICA_COMMIT[:12]}+{_IDEA_STATICA_LOCK[:12]}"
        assert checked.fingerprint == checked.expected_fingerprint == fingerprint

    legacy = idea_statica_mcp_allowlist("legacy21").build_expectation()
    seen = _idea_statica_seen("legacy21", legacy)

    # Wrong commit, missing lock and wrong version each fail with their reason.
    wrong_commit = _idea_statica_pin().model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT})
    failed = check_build("idea", wrong_commit, legacy, seen, product="IDEA")
    assert failed.ok is False
    assert failed.reason is not None
    assert "commit" in failed.reason.lower()
    missing_lock = check_build("idea", _idea_statica_pin(lock=None), legacy, seen, product="IDEA")
    assert missing_lock.ok is False
    assert missing_lock.reason is not None
    assert "uv_lock_sha256" in missing_lock.reason
    wrong_version = check_build(
        "idea",
        _idea_statica_pin().model_copy(update={"version": "0.2.0", "server_info_version": "0.2.0"}),
        legacy,
        seen,
        product="IDEA",
    )
    assert wrong_version.ok is False
    assert wrong_version.reason is not None
    assert "serverinfo" in wrong_version.reason.lower()

    # A backend that is not the recorded route backend fails; verified false alone never does (above).
    wrong_status = {**seen.status, "data": {**seen.status["data"], "backend": "rest"}}
    wrong_backend = replace(seen, status=wrong_status)
    failed_backend = check_build("idea", _idea_statica_pin(), legacy, wrong_backend, product="IDEA")
    assert failed_backend.ok is False
    assert failed_backend.reason is not None
    assert "backend" in failed_backend.reason

    # A listed unsupported-for-route tool and a listed unknown tool each fail the check.
    unsupported = _idea_statica_seen("legacy21", legacy, idea_list_templates={"type": "object"})
    failed_unsupported = check_build("idea", _idea_statica_pin(), legacy, unsupported, product="IDEA")
    assert failed_unsupported.ok is False
    assert failed_unsupported.reason is not None
    assert "idea_list_templates" in failed_unsupported.reason
    assert "unsupported" in failed_unsupported.reason
    unknown = _idea_statica_seen("legacy21", legacy, idea_bogus_tool={"type": "object"})
    failed_unknown = check_build("idea", _idea_statica_pin(), legacy, unknown, product="IDEA")
    assert failed_unknown.ok is False
    assert failed_unknown.reason is not None
    assert "idea_bogus_tool" in failed_unknown.reason


_SAFE_COMMIT = "4e07f758b4088f1cf325133f33654b290b1d5437"
_SAFE_LOCK = "c91dd105848db7fafcd1e9934a22f869d56ee23e8b32e437998534573455a59d"
_SAFE_VERSION = "0.1.0"
_SAFE_FINGERPRINT = "c9b2b46ee7829033c5ce5f1d19f8acf88264f192b465b986e7a34d0ef50c1387"


def _safe_seen(want: BuildExpectation) -> Observed:
    """A started safe-mcp with placeholder schemas (the fingerprint is over the live schemas)."""
    return Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="safe-mcp", version=_SAFE_VERSION),
        tools={name: {"type": "object"} for name in want.tool_names},
        status={"read_only": False, "script_enabled": False},
    )


def _safe_pin() -> BuildPin:
    """A normalized safe-mcp pin (the config copies the commit and version onto the shared fields)."""
    pin = BuildPin(
        server_commit=_SAFE_COMMIT,
        uv_lock_sha256=_SAFE_LOCK,
        version=_SAFE_VERSION,
    )
    assert pin.exe_sha256 is None  # a Python server pins no executable
    return pin.model_copy(update={"sasaah_commit": pin.server_commit, "server_info_version": pin.version})


def test_safe_mcp_fingerprint() -> None:
    """AC4: the safe-mcp pin names the server commit, lock hash and version, and its tool-list
    fingerprint covers exactly the allowlisted core and file entries."""
    from eng_harness.adapters.safe_mcp import safe_mcp_allowlist

    allowlist = safe_mcp_allowlist()
    assert allowlist.adapter == "safe-mcp"
    # Pinned safe-mcp commit, lock hash and server version (verified against the checkout when pinned:
    # the fingerprint below is tool_list_fingerprint over the live tools/list input schemas at that commit,
    # with the v1 toolsets and --include-unverified; recompute it the same way when the set changes).
    assert allowlist.sasaah_commit == _SAFE_COMMIT
    assert allowlist.also_tested_commits == ()
    assert set(allowlist.fingerprint) == {"SAFE"}
    assert allowlist.fingerprint["SAFE"] == allowlist.tool_fingerprint
    assert allowlist.tool_fingerprint == _SAFE_FINGERPRINT
    expectation = allowlist.build_expectation()
    assert (expectation.sasaah_commit, expectation.tool_fingerprint, expectation.product) == (
        _SAFE_COMMIT,
        _SAFE_FINGERPRINT,
        "SAFE",
    )
    assert expectation.tool_names == {tool.name for tool in allowlist.tools}
    assert expectation.tool_names
    assert all(name.startswith("safe_") for name in expectation.tool_names)
    # With no executable pin, the entry-point hash never fails the check; the placeholder
    # schemas fail it on the fingerprint row instead.
    checked = check_build("safe", _safe_pin(), expectation, _safe_seen(expectation), product="SAFE")
    assert checked.ok is False
    assert checked.reason is not None
    assert "executable" not in checked.reason
    assert "fingerprint" in checked.reason
    # A wrong normalized version or commit fails the check with its reason.
    wrong_version = check_build(
        "safe",
        _safe_pin().model_copy(update={"version": "0.2.0", "server_info_version": "0.2.0"}),
        expectation,
        _safe_seen(expectation),
        product="SAFE",
    )
    assert wrong_version.ok is False
    assert wrong_version.reason is not None
    assert "serverinfo" in wrong_version.reason.lower()
    wrong_commit = check_build(
        "safe",
        _safe_pin().model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT}),
        expectation,
        _safe_seen(expectation),
        product="SAFE",
    )
    assert wrong_commit.ok is False
    assert wrong_commit.reason is not None
    assert "commit" in wrong_commit.reason.lower()


def test_safe_mcp_pins() -> None:
    """Lane 12 (spec 0017 section 4.1, AC4): the safe-mcp build check names the first cause of a mismatch
    (checkout HEAD, the uv.lock hash, the server version, the tool list, the fingerprint, then the
    `safe_get_server_info` facts: connected, pinned server version, forbidden toolsets), labels the build
    with the commit and lock hash, and with no checkout (the installed-package form) runs the shared checks."""
    from eng_harness.servers._buildcheck import CheckoutObserved, check_safe_mcp_build, safe_checkout_path

    tools: dict[str, Any] = {
        "safe_get_server_info": {"type": "object"},
        "safe_get_model_status": {"type": "object"},
    }
    pin = _safe_pin()
    want = BuildExpectation(
        sasaah_commit=_SAFE_COMMIT,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(tools),
        tool_names=frozenset(tools),
        product="SAFE",
        status_tool="safe_get_server_info",
    )
    good_status: dict[str, Any] = {
        "ok": True,
        "data": {
            "server_name": "safe-mcp",
            "server_version": _SAFE_VERSION,
            "connected": True,
            "enabled_toolsets": ["core", "read", "file"],
        },
    }
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="safe-mcp", version=_SAFE_VERSION),
        tools=tools,
        status=good_status,
    )
    checkout = CheckoutObserved(head=_SAFE_COMMIT, lock_sha256=_SAFE_LOCK, years=frozenset())
    ok = check_safe_mcp_build("safe", pin, want, seen, checkout)
    assert ok.ok is True
    assert ok.reason is None
    assert ok.build == f"{_SAFE_COMMIT[:12]}+{_SAFE_LOCK[:12]}"

    def failed_status(**data: Any) -> Observed:
        return replace(seen, status={"ok": True, "data": {**good_status["data"], **data}})

    mismatches: list[tuple[str, CheckoutObserved, Observed, str]] = [
        ("HEAD", replace(checkout, head=OTHER_COMMIT), seen, "head"),
        ("no .git", replace(checkout, head=None), seen, ".git"),
        ("uv.lock", replace(checkout, lock_sha256="0" * 64), seen, "uv.lock"),
        ("disconnected", checkout, failed_status(connected=False), "connected"),
        ("status version", checkout, failed_status(server_version="0.2.0"), "server_version"),
        ("plans toolset", checkout, failed_status(enabled_toolsets=["core", "plans"]), "plans"),
        ("view toolset", checkout, failed_status(enabled_toolsets=["core", "view"]), "view"),
    ]
    for label, observed_checkout, observed_server, keyword in mismatches:
        failed = check_safe_mcp_build("safe", pin, want, observed_server, observed_checkout)
        assert failed.ok is False, label
        assert failed.reason is not None, label
        assert keyword in failed.reason.lower(), label
    stale = replace(want, tool_fingerprint="0" * 64)
    failed = check_safe_mcp_build("safe", pin, stale, seen, checkout)
    assert failed.ok is False
    assert failed.reason is not None
    assert "fingerprint" in failed.reason.lower()
    # No checkout (installed-package form): the shared checks still run.
    assert check_safe_mcp_build("safe", pin, want, seen, None).ok is True
    # The checkout is the `--project` value of `uv run --project <checkout> safe-mcp`, either spelling.
    assert safe_checkout_path(("run", "--project", "/srv/safe-mcp", "safe-mcp")) == Path("/srv/safe-mcp")
    assert safe_checkout_path(("run", "--project=/srv/safe-mcp", "safe-mcp")) == Path("/srv/safe-mcp")
    assert safe_checkout_path(("safe-mcp", "--host-mode", "launch")) is None


def test_idea_status_flags() -> None:
    """AC3: IDEA build check requires idea_status.read_only and script_enabled false; idea_run_script listed fails."""
    from eng_harness.adapters.idea import idea_allowlist

    allowlist = idea_allowlist()
    want = allowlist.build_expectation()
    assert want.product == "IDEA"
    assert want.status_tool == "idea_status"
    schemas = {name: {"type": "object"} for name in want.tool_names}
    # Matching fingerprint over the served names with empty schemas would not equal the pinned one; use the live pin.
    want = BuildExpectation(
        sasaah_commit=want.sasaah_commit,
        also_tested_commits=want.also_tested_commits,
        tool_fingerprint=tool_list_fingerprint(schemas),
        tool_names=want.tool_names,
        product="IDEA",
        status_tool="idea_status",
    )
    pin = BuildPin(sasaah_commit=want.sasaah_commit, exe_sha256=EXE)
    ok = Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="idea", version="0.1.0"),
        tools=schemas,
        status={"read_only": False, "script_enabled": False},
    )
    assert check_build("idea", pin, want, ok, product="IDEA").ok is True

    script_on = replace(ok, status={"read_only": False, "script_enabled": True})
    failed = check_build("idea", pin, want, script_on, product="IDEA")
    assert failed.ok is False
    assert failed.reason is not None
    assert "script_enabled" in failed.reason
    assert "idea_status" in failed.reason

    read_only = replace(ok, status={"read_only": True, "script_enabled": False})
    failed_ro = check_build("idea", pin, want, read_only, product="IDEA")
    assert failed_ro.ok is False
    assert failed_ro.reason is not None
    assert "read_only" in failed_ro.reason

    with_script = replace(ok, tools={**schemas, "idea_run_script": {"type": "object"}})
    failed_hatch = check_build("idea", pin, want, with_script, product="IDEA")
    assert failed_hatch.ok is False
    assert failed_hatch.reason is not None
    assert "idea_run_script" in failed_hatch.reason


_GENERIC_SCHEMAS: dict[str, Any] = {
    "test_check_model": {
        "type": "object",
        "title": "Check",
        "description": "Checks the model.",
        "properties": {
            "tolerance_mm": {"type": "number", "title": "Tolerance", "minimum": 0},
        },
    },
    "test_add_entities": {"type": "object", "properties": {}, "additionalProperties": False},
}
# What the spec defines, written out by hand: tools sorted by name, `description` and `title` members that hold a
# string removed except the members of a `properties` object, canonical JSON (RFC 8785), SHA-256.
_GENERIC_HAND_WRITTEN = (
    '[{"input_schema":{"additionalProperties":false,"properties":{},"type":"object"},"name":"test_add_entities"},'
    '{"input_schema":{"properties":{"tolerance_mm":{"minimum":0,"type":"number"}},"type":"object"},'
    '"name":"test_check_model"}]'
)


def _generic_seen(extra: dict[str, Any] | None = None, **changes: Any) -> Observed:
    base = Observed(
        exe_sha256=EXE,
        server_info=types.Implementation(name="test-mcp", version="1.0"),
        tools={**copy.deepcopy(_GENERIC_SCHEMAS), **(extra or {})},
        status={},
    )
    return replace(base, **changes)


def test_generic_fingerprint_definition() -> None:
    """AC11: the generic pin is the owner commit or the third-party version-only pin, and its tool-list
    fingerprint covers exactly the profiled tools."""
    from eng_harness.adapters.generic_mcp._profile import load_profile
    from eng_harness.servers._buildcheck import GenericExpectation, check_generic_build

    fingerprint = tool_list_fingerprint(_GENERIC_SCHEMAS)
    assert fingerprint == hashlib.sha256(_GENERIC_HAND_WRITTEN.encode()).hexdigest()
    profile = load_profile(
        f"""adapter = "generic-mcp"
server = "test-mcp"
fingerprint = "{fingerprint}"
fingerprint_source = "recording"
[build]
server_commit = "{COMMIT}"
uv_lock_sha256 = "{EXE}"
version = "1.0"
[[tool]]
name = "test_check_model"
kind = "read"
timeout_class = "fast"
effect = "read"
[[tool]]
name = "test_add_entities"
kind = "write"
timeout_class = "normal"
effect = "write"
op_id_param = "op_id"
""",
        "test.toml",
    )
    want = profile.build_expectation()
    assert isinstance(want, GenericExpectation)
    assert (want.server_commit, want.version, want.tool_fingerprint, want.tool_names) == (
        COMMIT,
        "1.0",
        fingerprint,
        frozenset(_GENERIC_SCHEMAS),
    )
    check = check_generic_build("dxf_mcp", want, _generic_seen())
    assert (check.ok, check.reason) == (True, None)
    assert check.server == "dxf_mcp"
    assert check.build == f"{COMMIT[:12]}+{EXE[:12]}"
    assert check.min_build == ""
    assert check.fingerprint == check.expected_fingerprint == fingerprint
    # A tool outside the profile never moves its fingerprint.
    grown = check_generic_build("dxf_mcp", want, _generic_seen({"test_unprofiled": {"type": "object"}}))
    assert (grown.ok, grown.reason) == (True, None)
    # The third-party pin carries no commit; the build string keeps the entry-point hash half only.
    third_party = replace(want, server_commit=None, version="2.0")
    third_seen = _generic_seen(server_info=types.Implementation(name="test-mcp", version="2.0"))
    third = check_generic_build("dxf_mcp", third_party, third_seen)
    assert (third.ok, third.reason) == (True, None)
    assert third.build == f"+{EXE[:12]}"
    mismatches = [
        (_generic_seen(server_info=types.Implementation(name="test-mcp", version="9.9")), "serverinfo"),
        (_generic_seen(server_info=None), "serverinfo"),
        (
            replace(_generic_seen(), tools={"test_check_model": _GENERIC_SCHEMAS["test_check_model"]}),
            "test_add_entities",
        ),
        (_generic_seen({"csi_run_script": {"type": "object"}}), "csi_run_script"),
        (
            _generic_seen(
                {
                    "test_add_entities": {
                        "type": "object",
                        "properties": {"x": {"type": "string"}},
                    }
                }
            ),
            "fingerprint",
        ),
    ]
    for seen, keyword in mismatches:
        failed = check_generic_build("dxf_mcp", want, seen)
        assert failed.ok is False
        assert failed.reason is not None
        assert keyword in failed.reason.lower()


def _generic_want() -> GenericExpectation:
    """A version-only pin over the profiled tools (the third-party pin variant of spec 0022 AC11)."""
    return GenericExpectation(
        server_commit=None,
        version="1.0",
        tool_fingerprint=tool_list_fingerprint(_GENERIC_SCHEMAS),
        tool_names=frozenset(_GENERIC_SCHEMAS),
    )


@pytest.mark.parametrize(
    ("what", "keyword"),
    [
        ("info_version", "serverinfo"),
        ("info_missing", "serverinfo"),
        ("missing_tool", "test_check_model"),
        ("run_script", "csi_run_script"),
        ("idea_hatch", "idea_run_script"),
        ("revit_code", "revit_send_code_to_revit"),
        ("object_add", "csi_object_add"),
        ("fingerprint", "fingerprint"),
    ],
)
def test_generic_each_mismatch(what: str, keyword: str) -> None:
    """AC11: any version, tool-list or fingerprint mismatch fails the generic check with the reason."""
    from eng_harness.servers._buildcheck import check_generic_build

    want = _generic_want()
    match what:
        case "info_version":
            seen = _generic_seen(server_info=types.Implementation(name="test-mcp", version="9.9"))
        case "info_missing":
            seen = _generic_seen(server_info=None)
        case "missing_tool":
            seen = replace(_generic_seen(), tools={"test_add_entities": _GENERIC_SCHEMAS["test_add_entities"]})
        case "run_script" | "idea_hatch" | "object_add" | "revit_code":
            name = {
                "run_script": "csi_run_script",
                "idea_hatch": "idea_run_script",
                "object_add": "csi_object_add",
                "revit_code": "revit_send_code_to_revit",
            }[what]
            seen = _generic_seen({name: {"type": "object"}})
        case "fingerprint":
            seen = _generic_seen(
                {
                    "test_add_entities": {
                        "type": "object",
                        "properties": {"x": {"type": "string"}},
                    }
                }
            )
    check = check_generic_build("dxf_mcp", want, seen)
    assert check.ok is False
    assert check.reason is not None
    assert keyword in check.reason.lower()


_REVIT_MCP_COMMIT = "7" * 40
_REVIT_MCP_LOCK = "6" * 64
_REVIT_MCP_VERSION = "0.1.0"
_REVIT_MCP_TOOLS: dict[str, Any] = {
    "revit_get_server_info": {"type": "object"},
    "revit_list_levels": {"type": "object"},
}


def test_revit_mcp_pins() -> None:
    """AC3: the revit-mcp build check names the first cause of a mismatch (HEAD, the uv.lock hash, the server
    version, the tool list, the fingerprint or the Revit year) and labels the build with the commit and lock hash."""
    from eng_harness.servers._buildcheck import CheckoutObserved, check_revit_mcp_build

    pin = BuildPin(server_commit=_REVIT_MCP_COMMIT, uv_lock_sha256=_REVIT_MCP_LOCK, version=_REVIT_MCP_VERSION)
    pin = pin.model_copy(update={"sasaah_commit": pin.server_commit, "server_info_version": pin.version})
    assert pin.exe_sha256 is None  # a Python server pins no executable
    want = BuildExpectation(
        sasaah_commit=_REVIT_MCP_COMMIT,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(_REVIT_MCP_TOOLS),
        tool_names=frozenset(_REVIT_MCP_TOOLS),
        product="Revit",
        status_tool="revit_get_server_info",
    )
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="revit-mcp", version=_REVIT_MCP_VERSION),
        tools=_REVIT_MCP_TOOLS,
        status={},
    )
    checkout = CheckoutObserved(head=_REVIT_MCP_COMMIT, lock_sha256=_REVIT_MCP_LOCK, years=frozenset({"2026"}))
    ok = check_revit_mcp_build("revit", pin, want, seen, checkout, year=2026)
    assert ok.ok is True
    assert ok.reason is None
    assert ok.build == f"{_REVIT_MCP_COMMIT[:12]}+{_REVIT_MCP_LOCK[:12]}"
    wrong_version = replace(seen, server_info=types.Implementation(name="revit-mcp", version="0.2.0"))
    missing_tool = replace(seen, tools={"revit_get_server_info": {"type": "object"}})
    mismatches: list[tuple[str, CheckoutObserved, Observed, str]] = [
        ("HEAD", replace(checkout, head=OTHER_COMMIT), seen, "head"),
        ("no .git", replace(checkout, head=None), seen, ".git"),
        ("uv.lock", replace(checkout, lock_sha256="0" * 64), seen, "uv.lock"),
        ("year", replace(checkout, years=frozenset({"2025"})), seen, "versions/2026.toml"),
        ("version", checkout, wrong_version, "serverinfo"),
        ("tool", checkout, missing_tool, "revit_list_levels"),
    ]
    for label, observed_checkout, observed_server, keyword in mismatches:
        failed = check_revit_mcp_build("revit", pin, want, observed_server, observed_checkout, year=2026)
        assert failed.ok is False, label
        assert failed.reason is not None, label
        assert keyword in failed.reason.lower(), label
    stale = replace(want, tool_fingerprint="0" * 64)
    failed = check_revit_mcp_build("revit", pin, stale, seen, checkout, year=2026)
    assert failed.ok is False
    assert failed.reason is not None
    assert "fingerprint" in failed.reason.lower()


_SAP2000_MCP_TOOLS: dict[str, Any] = {
    "sap_get_server_info": {"type": "object"},
    "sap_read_table": {"type": "object"},
}


def test_sap2000_mcp_pins() -> None:
    """Lane 9b (spec 0018 section 4.1, Q8): the sap2000-mcp build check names the first cause of a mismatch
    (checkout HEAD, the uv.lock hash, the server version, the tool list, the fingerprint), labels the build
    with the commit and lock hash, and with no checkout (the installed-package form) runs the shared checks."""
    from eng_harness.servers._buildcheck import CheckoutObserved, check_sap2000_mcp_build, sap2000_checkout_path

    pin = BuildPin(server_commit=_REVIT_MCP_COMMIT, uv_lock_sha256=_REVIT_MCP_LOCK, version=_REVIT_MCP_VERSION)
    pin = pin.model_copy(update={"sasaah_commit": pin.server_commit, "server_info_version": pin.version})
    want = BuildExpectation(
        sasaah_commit=_REVIT_MCP_COMMIT,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(_SAP2000_MCP_TOOLS),
        tool_names=frozenset(_SAP2000_MCP_TOOLS),
        product="SAP2000",
        status_tool="sap_get_server_info",
    )
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="sap2000-mcp", version=_REVIT_MCP_VERSION),
        tools=_SAP2000_MCP_TOOLS,
        status={},
    )
    checkout = CheckoutObserved(head=_REVIT_MCP_COMMIT, lock_sha256=_REVIT_MCP_LOCK, years=frozenset())
    ok = check_sap2000_mcp_build("sap2000", pin, want, seen, checkout)
    assert ok.ok is True
    assert ok.reason is None
    assert ok.build == f"{_REVIT_MCP_COMMIT[:12]}+{_REVIT_MCP_LOCK[:12]}"
    wrong_version = replace(seen, server_info=types.Implementation(name="sap2000-mcp", version="0.2.0"))
    missing_tool = replace(seen, tools={"sap_get_server_info": {"type": "object"}})
    mismatches: list[tuple[str, CheckoutObserved, Observed, str]] = [
        ("HEAD", replace(checkout, head=OTHER_COMMIT), seen, "head"),
        ("no .git", replace(checkout, head=None), seen, ".git"),
        ("uv.lock", replace(checkout, lock_sha256="0" * 64), seen, "uv.lock"),
        ("version", checkout, wrong_version, "serverinfo"),
        ("tool", checkout, missing_tool, "sap_read_table"),
    ]
    for label, observed_checkout, observed_server, keyword in mismatches:
        failed = check_sap2000_mcp_build("sap2000", pin, want, observed_server, observed_checkout)
        assert failed.ok is False, label
        assert failed.reason is not None, label
        assert keyword in failed.reason.lower(), label
    stale = replace(want, tool_fingerprint="0" * 64)
    failed = check_sap2000_mcp_build("sap2000", pin, stale, seen, checkout)
    assert failed.ok is False
    assert failed.reason is not None
    assert "fingerprint" in failed.reason.lower()
    # No checkout (installed-package form): the shared checks still run, and the version still fails.
    unchecked = check_sap2000_mcp_build("sap2000", pin, want, seen, None)
    assert unchecked.ok is True
    failed = check_sap2000_mcp_build("sap2000", pin, want, wrong_version, None)
    assert failed.ok is False
    assert failed.reason is not None
    assert "serverinfo" in failed.reason.lower()
    # The checkout is the `--project` value of `uv run --project <checkout> sap2000-mcp`, either spelling.
    assert sap2000_checkout_path(("run", "--project", "/srv/sap2000-mcp", "sap2000-mcp")) == Path("/srv/sap2000-mcp")
    assert sap2000_checkout_path(("run", "--project=/srv/sap2000-mcp", "sap2000-mcp")) == Path("/srv/sap2000-mcp")
    assert sap2000_checkout_path(("sap2000-mcp", "--host-mode", "launch")) is None


def _entry_point_checkout(base: Path, entry_name: str = "safe-mcp.exe") -> tuple[Path, Path, str, str]:
    """A throwaway git checkout holding `uv.lock` and an installed entry point in its `.venv`."""
    from helpers.tasklog_git import git

    base.mkdir(parents=True)
    (base / "uv.lock").write_bytes(b"# standalone uv.lock fixture\n")
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    git(base, *identity, "init", "-q")
    git(base, *identity, "add", "uv.lock")
    git(base, *identity, "commit", "-q", "-m", "pin")
    head = git(base, *identity, "rev-parse", "HEAD").strip()
    lock = hashlib.sha256((base / "uv.lock").read_bytes()).hexdigest()
    entry = base / ".venv" / "Scripts" / entry_name
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"")
    return base, entry, head, lock


def test_standalone_checkout_from_the_installed_entry_point(tmp_path: Path) -> None:
    """Lane 20: naming `<checkout>/.venv/Scripts/safe-mcp.exe` must not skip the checkout pin check —
    the helper finds the checkout, `--project` still wins, and a tool outside any checkout has none."""
    from eng_harness.servers._buildcheck import (
        check_safe_mcp_build,
        check_sap2000_mcp_build,
        observe_checkout,
        safe_checkout_path,
        sap2000_checkout_path,
        standalone_checkout,
    )

    checkout, entry, head, lock = _entry_point_checkout(tmp_path / "checkout")
    found = standalone_checkout(str(entry), ())
    assert found == checkout.resolve()
    assert safe_checkout_path((), str(entry)) == checkout.resolve()
    assert sap2000_checkout_path((), str(entry)) == checkout.resolve()
    # `--project` wins when both forms are present, in either spelling.
    other = tmp_path / "other-checkout"
    assert standalone_checkout(str(entry), ("run", "--project", str(other), "safe-mcp")) == other
    assert standalone_checkout(str(entry), ("run", f"--project={other}", "safe-mcp")) == other
    assert safe_checkout_path(("run", "--project", str(other), "safe-mcp"), str(entry)) == other
    # An entry point outside any checkout (and a plain file) names no checkout.
    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "safe-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    assert standalone_checkout(str(outside), ()) is None
    assert safe_checkout_path((), str(outside)) is None
    plain = tmp_path / "tool.exe"
    plain.write_bytes(b"")
    assert standalone_checkout(str(plain), ()) is None
    # The venv interpreter itself (`sys.executable`) is not an installed entry point.
    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    assert standalone_checkout(str(interpreter), ()) is None
    assert safe_checkout_path((), str(interpreter)) is None

    observed = observe_checkout(checkout)
    assert (observed.head, observed.lock_sha256) == (head, lock)

    safe_pin = BuildPin(server_commit=head, uv_lock_sha256=lock, version=_SAFE_VERSION)
    safe_pin = safe_pin.model_copy(
        update={"sasaah_commit": safe_pin.server_commit, "server_info_version": safe_pin.version}
    )
    safe_tools: dict[str, Any] = {
        "safe_get_server_info": {"type": "object"},
        "safe_get_model_status": {"type": "object"},
    }
    safe_want = BuildExpectation(
        sasaah_commit=head,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(safe_tools),
        tool_names=frozenset(safe_tools),
        product="SAFE",
        status_tool="safe_get_server_info",
    )
    safe_seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="safe-mcp", version=_SAFE_VERSION),
        tools=safe_tools,
        status={
            "ok": True,
            "data": {
                "server_name": "safe-mcp",
                "server_version": _SAFE_VERSION,
                "connected": True,
                "enabled_toolsets": ["core", "read", "file"],
            },
        },
    )
    assert check_safe_mcp_build("safe", safe_pin, safe_want, safe_seen, observed).ok is True
    stale_safe_pin = safe_pin.model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT})
    failed_safe = check_safe_mcp_build("safe", stale_safe_pin, safe_want, safe_seen, observed)
    assert failed_safe.ok is False
    assert failed_safe.reason == "checkout HEAD differs from the pinned commit"

    sap_pin = BuildPin(server_commit=head, uv_lock_sha256=lock, version=_REVIT_MCP_VERSION)
    sap_pin = sap_pin.model_copy(
        update={"sasaah_commit": sap_pin.server_commit, "server_info_version": sap_pin.version}
    )
    sap_want = BuildExpectation(
        sasaah_commit=head,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(_SAP2000_MCP_TOOLS),
        tool_names=frozenset(_SAP2000_MCP_TOOLS),
        product="SAP2000",
        status_tool="sap_get_server_info",
    )
    sap_seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="sap2000-mcp", version=_REVIT_MCP_VERSION),
        tools=dict(_SAP2000_MCP_TOOLS),
        status={},
    )
    assert check_sap2000_mcp_build("sap2000", sap_pin, sap_want, sap_seen, observed).ok is True
    stale_sap_pin = sap_pin.model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT})
    failed_sap = check_sap2000_mcp_build("sap2000", stale_sap_pin, sap_want, sap_seen, observed)
    assert failed_sap.ok is False
    assert failed_sap.reason == "checkout HEAD differs from the pinned commit"


def test_etabs_mcp_checkout_pin(tmp_path: Path) -> None:
    """Lane 20: the etabs-mcp pin is compared with the `--project`/entry-point checkout, fail closed
    outside one; the interpreter form (`sys.executable <fake>`) keeps the shared checks."""
    from eng_harness.servers._buildcheck import (
        CHECKOUT_NOT_FOUND_REASON,
        check_etabs_mcp_build,
        is_interpreter_command,
        observe_checkout,
        requires_standalone_checkout,
        standalone_checkout,
    )

    checkout, entry, head, lock = _entry_point_checkout(tmp_path / "checkout", "etabs-mcp.exe")
    tools: dict[str, Any] = {"etabs_get_server_info": {"type": "object"}}
    want = BuildExpectation(
        sasaah_commit=head,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(tools),
        tool_names=frozenset(tools),
        product="ETABS",
        status_tool="etabs_get_server_info",
    )
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="etabs-mcp", version="0.1.0"),
        tools=tools,
        status={},
    )
    pin = BuildPin(server_commit=head, uv_lock_sha256=lock, version="0.1.0").model_copy(
        update={"sasaah_commit": head, "server_info_version": "0.1.0"}
    )
    observed = observe_checkout(checkout)
    assert standalone_checkout(str(entry), ()) == checkout.resolve()
    assert requires_standalone_checkout(str(entry), ()) is True
    ok = check_etabs_mcp_build("etabs_mcp", pin, want, seen, observed, fail_closed=True)
    assert ok.ok is True, ok.reason
    assert ok.build == f"{head[:12]}+{lock[:12]}"

    stale_head = pin.model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT})
    failed = check_etabs_mcp_build("etabs_mcp", stale_head, want, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "checkout HEAD differs from the pinned commit"

    stale_lock = pin.model_copy(update={"uv_lock_sha256": "0" * 64})
    failed = check_etabs_mcp_build("etabs_mcp", stale_lock, want, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "uv.lock SHA-256 differs from the pinned build or cannot be read"

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "etabs-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    assert standalone_checkout(str(outside), ()) is None
    assert requires_standalone_checkout(str(outside), ()) is True
    failed = check_etabs_mcp_build("etabs_mcp", pin, want, seen, None, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == CHECKOUT_NOT_FOUND_REASON

    # The `--project` form (command `uv`) finds and compares the same checkout.
    project_args = ("run", "--project", str(checkout), "etabs-mcp")
    assert standalone_checkout("uv", project_args) == checkout
    assert requires_standalone_checkout("uv", project_args) is True
    assert check_etabs_mcp_build("etabs_mcp", pin, want, seen, observed, fail_closed=True).ok is True

    # The interpreter form names no checkout: preflight keeps the shared checks unchanged.
    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    assert is_interpreter_command(str(interpreter), ()) is True
    assert is_interpreter_command("uv", ()) is True
    assert requires_standalone_checkout(str(interpreter), ()) is False
    assert standalone_checkout(str(interpreter), ()) is None
    assert check_etabs_mcp_build("etabs_mcp", pin, want, seen, None).ok is True


def test_idea_statica_mcp_checkout_pin(tmp_path: Path) -> None:
    """Lane 20: the idea-statica-mcp pin is compared with the `--project`/entry-point checkout,
    fail closed outside one; the interpreter form keeps the shared (route) checks unchanged."""
    from eng_harness.servers._buildcheck import (
        CHECKOUT_NOT_FOUND_REASON,
        check_idea_statica_mcp_build,
        is_interpreter_command,
        observe_checkout,
        requires_standalone_checkout,
        standalone_checkout,
    )

    checkout, entry, head, lock = _entry_point_checkout(tmp_path / "checkout", "idea-statica-mcp.exe")
    tools = _idea_statica_schemas("legacy21")
    want = BuildExpectation(
        sasaah_commit=head,
        also_tested_commits=(),
        tool_fingerprint=tool_list_fingerprint(tools),
        tool_names=frozenset(tools),
        product="IDEA",
        status_tool="idea_get_server_info",
        route="legacy21",
        expected_backend="legacy21",
    )
    seen = _idea_statica_seen("legacy21", want)
    pin = _idea_statica_pin().model_copy(update={"server_commit": head, "sasaah_commit": head, "uv_lock_sha256": lock})
    observed = observe_checkout(checkout)
    assert standalone_checkout(str(entry), ()) == checkout.resolve()
    assert requires_standalone_checkout(str(entry), ()) is True
    ok = check_idea_statica_mcp_build("idea", pin, want, seen, observed, fail_closed=True)
    assert ok.ok is True, ok.reason
    assert ok.build == f"{head[:12]}+{lock[:12]}"

    stale_head = pin.model_copy(update={"server_commit": OTHER_COMMIT, "sasaah_commit": OTHER_COMMIT})
    failed = check_idea_statica_mcp_build("idea", stale_head, want, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "checkout HEAD differs from the pinned commit"

    stale_lock = pin.model_copy(update={"uv_lock_sha256": "0" * 64})
    failed = check_idea_statica_mcp_build("idea", stale_lock, want, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "uv.lock SHA-256 differs from the pinned build or cannot be read"

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "idea-statica-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    assert standalone_checkout(str(outside), ()) is None
    assert requires_standalone_checkout(str(outside), ()) is True
    failed = check_idea_statica_mcp_build("idea", pin, want, seen, None, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == CHECKOUT_NOT_FOUND_REASON

    project_args = ("run", "--project", str(checkout), "idea-statica-mcp")
    assert standalone_checkout("uv", project_args) == checkout
    assert requires_standalone_checkout("uv", project_args) is True
    assert check_idea_statica_mcp_build("idea", pin, want, seen, observed, fail_closed=True).ok is True

    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    assert is_interpreter_command(str(interpreter), ()) is True
    assert requires_standalone_checkout(str(interpreter), ()) is False
    assert check_idea_statica_mcp_build("idea", pin, want, seen, None).ok is True


def test_generic_owner_checkout_pin(tmp_path: Path) -> None:
    """Lane 20: an owner generic profile (commit and lock, as `dxf_mcp.toml`) pins the
    `--project`/entry-point checkout, fail closed outside one; the interpreter form keeps
    today's preflight result."""
    from eng_harness.servers._buildcheck import (
        CHECKOUT_NOT_FOUND_REASON,
        check_generic_build,
        is_interpreter_command,
        observe_checkout,
        requires_standalone_checkout,
        standalone_checkout,
    )

    checkout, entry, head, lock = _entry_point_checkout(tmp_path / "checkout", "dxf-mcp.exe")
    tools: dict[str, Any] = {"dxf_get_server_info": {"type": "object"}}
    want = GenericExpectation(
        server_commit=head,
        version="0.1.0",
        tool_fingerprint=tool_list_fingerprint(tools),
        tool_names=frozenset(tools),
        uv_lock_sha256=lock,
    )
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="dxf-mcp", version="0.1.0"),
        tools=tools,
        status={},
    )
    observed = observe_checkout(checkout)
    assert standalone_checkout(str(entry), ()) == checkout.resolve()
    assert requires_standalone_checkout(str(entry), ()) is True
    assert check_generic_build("dxf_mcp", want, seen, observed, fail_closed=True).ok is True

    stale_head = replace(want, server_commit=OTHER_COMMIT)
    failed = check_generic_build("dxf_mcp", stale_head, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "checkout HEAD differs from the pinned commit"

    stale_lock = replace(want, uv_lock_sha256="0" * 64)
    failed = check_generic_build("dxf_mcp", stale_lock, seen, observed, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == "uv.lock SHA-256 differs from the pinned build or cannot be read"

    outside = tmp_path / "elsewhere" / ".venv" / "Scripts" / "dxf-mcp.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"")
    assert standalone_checkout(str(outside), ()) is None
    assert requires_standalone_checkout(str(outside), ()) is True
    failed = check_generic_build("dxf_mcp", want, seen, None, fail_closed=True)
    assert failed.ok is False
    assert failed.reason == CHECKOUT_NOT_FOUND_REASON

    project_args = ("run", "--project", str(checkout), "dxf-mcp")
    assert standalone_checkout("uv", project_args) == checkout
    assert requires_standalone_checkout("uv", project_args) is True
    assert check_generic_build("dxf_mcp", want, seen, observed, fail_closed=True).ok is True

    interpreter = checkout / ".venv" / "Scripts" / "python.exe"
    interpreter.write_bytes(b"")
    assert is_interpreter_command(str(interpreter), ()) is True
    assert requires_standalone_checkout(str(interpreter), ()) is False
    assert check_generic_build("dxf_mcp", want, seen, None).ok is True


def test_generic_third_party_profile_ignores_the_checkout() -> None:
    """Lane 20: a third-party generic profile pins no commit (ADR-0038 item 4), so the checkout
    comparison never applies to it, even fail-closed arguments aside."""
    from eng_harness.servers._buildcheck import CheckoutObserved, check_generic_build

    tools: dict[str, Any] = {"dxf_get_server_info": {"type": "object"}}
    want = GenericExpectation(
        server_commit=None,
        version="0.1.0",
        tool_fingerprint=tool_list_fingerprint(tools),
        tool_names=frozenset(tools),
    )
    seen = Observed(
        exe_sha256="",
        server_info=types.Implementation(name="dxf-mcp", version="0.1.0"),
        tools=tools,
        status={},
    )
    stale = CheckoutObserved(head=OTHER_COMMIT, lock_sha256="0" * 64, years=frozenset())
    assert check_generic_build("dxf_mcp", want, seen, stale, fail_closed=True).ok is True
    assert check_generic_build("dxf_mcp", want, seen, None, fail_closed=True).ok is True


def test_a_sections_fingerprint_pin_replaces_the_packaged_one_in_the_build_check(tmp_path: Path) -> None:
    """Lane 18 D4: with `tool_fingerprint_pin` set, the manager's expectation carries the pin, so the
    same build-check comparison runs against it and passes where the packaged fingerprint would fail."""
    import sys

    from eng_harness.servers import ServersConfig
    from eng_harness.servers._session import ServerManager

    pin = tool_list_fingerprint(SCHEMAS)
    packaged = replace(EXPECTED, tool_fingerprint="0" * 64)
    assert check_build("csi", PIN, packaged, _observed(), product="ETABS").ok is False
    config = ServersConfig.model_validate(
        {
            "servers": {
                "csi": {
                    "adapter": "sasaah-csi-mcp", "command": sys.executable, "args": ["--disable-script"],
                    "client_grace_s": 5, "build": {"sasaah_commit": COMMIT, "exe_sha256": EXE},
                    "host_key": "csi", "product": "ETABS", "tool_fingerprint_pin": pin,
                    "roles": {"main": {"classes": ["session", "call"], "call_timeout_s": 30}},
                }
            }
        }
    )  # fmt: skip
    manager = ServerManager(config, tmp_path, check={"csi": packaged})
    expectation = manager._expectation(manager._roles["csi", "main"])  # the build check's own lookup
    assert expectation is not None
    assert expectation.tool_fingerprint == pin
    checked = check_build("csi", PIN, expectation, _observed(), product="ETABS")
    assert checked.ok is True
    assert checked.expected_fingerprint == pin
