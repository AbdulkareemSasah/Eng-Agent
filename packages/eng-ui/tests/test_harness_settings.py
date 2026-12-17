"""The setup pages' writes through the harness's own writers (eng_harness.settings, ADR-0009 Proposed), and the
changes the harness does not support, refused with clear words. harness.toml read back by the harness is the oracle;
no key ever reaches the file or the interface."""

import asyncio
import hashlib
import io
import json
import time
import tomllib
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Provenance
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore, default_location_probe, resolve_workspace
from eng_harness import __version__, runs, server_probe, settings
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.journal import EventType, JournalWriter
from eng_harness.providers import key_status
from eng_harness.servers import ServersConfig, load_servers_config, servers_config
from eng_harness.servers._buildcheck import CheckoutObserved
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.testing.user_simulation import user_simulation
from pydantic import SecretStr

from eng_ui import applog
from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.demo import DemoGateway
from eng_ui.demo_system import PERIOD_DAYS
from eng_ui.engineering import Budget, BudgetPeriod, Price, TeamPreset
from eng_ui.gateway import (
    Confirm,
    ConnState,
    GatewayError,
    LinkState,
    PermissionMode,
    PointPolicy,
    ProviderDraft,
    ProviderKind,
    ProviderRole,
    ServerDraft,
    StopMode,
    ToolEffect,
    Transport,
)
from eng_ui.harness_link import LinkedGateway
from eng_ui.i18n import LABELS
from eng_ui.screens._common import ltr
from eng_ui.screens.maintenance import diagnostics

pytestmark = pytest.mark.anyio

COMMIT = "0" * 40  # test data: a build pin the harness checks for its shape only
SHA = "1" * 64
TOML = f"""
[servers.csi]
adapter = "sasaah-csi-mcp"
command = "/opt/sasaah/sasaah-csi-mcp"
args = ["--disable-script"]
toolsets = []
client_grace_s = 15
build = {{ sasaah_commit = "{COMMIT}", exe_sha256 = "{SHA}", server_info_version = "1.2" }}
host_key = "csi"
product = "ETABS"

[servers.csi.roles.main]
classes = ["session", "call"]
call_timeout_s = 30

[providers.llm]
name = "model_a"
base_url = "https://llm.example.invalid/v1"
model = "model-a"
model_version = "1"
key_ref = "model_a_key"
request_timeout_ms = 30000
max_output_tokens = 2000
"""


class MemoryStore:
    """A credential store in memory (the real one is the system keyring)."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.keys.pop(key_ref, None) is not None


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "harness.toml").write_text(TOML, encoding="utf-8")
    return folder


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def gw(root: Path, store: MemoryStore) -> LinkedGateway:
    return LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)


def _servers(root: Path) -> dict[str, object]:
    return dict(load_servers_config(root / "harness.toml").servers)


def _engine_table(root: Path) -> dict[str, Any]:
    """The raw `[engine]` table as written in the file (no harness default filled in)."""
    engine = tomllib.loads((root / "harness.toml").read_text(encoding="utf-8")).get("engine")
    return dict(engine) if isinstance(engine, dict) else {}


def _raw_default_mode(root: Path) -> str:
    """`[engine] default_mode` exactly as written in the file, "" when the key is absent."""
    value = _engine_table(root).get("default_mode")
    return value if isinstance(value, str) else ""


_MISSING_FIELD: object = object()


def _field(row: object, name: str) -> Any:
    """A record field the implementer creates, reached by name so this file type-checks before it exists."""
    value = getattr(row, name, _MISSING_FIELD)
    assert value is not _MISSING_FIELD, f"{type(row).__name__}.{name} is missing"
    return value


def _capabilities(gateway: object) -> Any:
    """The gateway's capability record, reached by name so this file type-checks before the method exists."""
    method = getattr(gateway, "capabilities", None)
    assert callable(method), "capabilities() is missing from the gateway"
    return method()


def _view_default_mode_raw(view: object) -> str:
    """`SettingsView.default_mode_raw`, reached by name so this file type-checks before the field exists."""
    value = getattr(view, "default_mode_raw", None)
    assert isinstance(value, str), "SettingsView.default_mode_raw is missing"
    return value


def _autonomous_gateway(tmp_path: Path, store: MemoryStore) -> tuple[LinkedGateway, Path]:
    """A workspace whose file already names `autonomous_logged` as its default mode, as a hand-written file may."""
    folder = tmp_path / "aws"
    folder.mkdir()
    (folder / "harness.toml").write_text(TOML + '\n[engine]\ndefault_mode = "autonomous_logged"\n', encoding="utf-8")
    return LinkedGateway({"ENG_WORKSPACE": str(folder)}, credentials=store), folder


# ---- servers -------------------------------------------------------------------------------------------------------


def test_editing_a_server_writes_its_command_args_and_env(gw: LinkedGateway, root: Path) -> None:
    draft = ServerDraft(
        name="csi",
        transport=Transport.STDIO,
        command="/opt/other/csi",
        args=("--disable-script", "--a"),
        env={"X": "1"},
    )
    gw.save_server(draft, new=False)
    section = load_servers_config(root / "harness.toml").servers["csi"]
    assert (section.command, section.args, dict(section.env)) == (
        "/opt/other/csi",
        ("--disable-script", "--a"),
        {"X": "1"},
    )
    assert section.build.sasaah_commit == COMMIT  # what the screen does not show is kept as it was
    assert (root / "harness.toml.orig").is_file()  # the engineer's own file is kept whole


_LOCK = b"# new server uv.lock fixture\n"
_NEW_HEAD = "2" * 40  # test data: the checkout HEAD the harness's reader is stubbed to report


def _checkout(base: Path, monkeypatch: pytest.MonkeyPatch, *, version: str = "0.3.0") -> tuple[Path, str, str]:
    """A throwaway server checkout folder, with the harness's checkout reader stubbed at the gateway's boundary
    to report this folder's HEAD and `uv.lock` hash (the reader itself is covered by eng-harness's own tests, and
    no git process is started here); the `pyproject.toml` version is read for real."""
    base.mkdir(parents=True)
    (base / "uv.lock").write_bytes(_LOCK)
    (base / "pyproject.toml").write_text(f'[project]\nname = "fixture"\nversion = "{version}"\n', encoding="utf-8")
    lock = hashlib.sha256(_LOCK).hexdigest()

    def observed(_path: Path) -> CheckoutObserved:
        return CheckoutObserved(head=_NEW_HEAD, lock_sha256=lock, years=frozenset())

    monkeypatch.setattr("eng_ui.harness_link.observe_checkout", observed)
    return base, _NEW_HEAD, lock


def test_a_new_etabs_server_section_is_written_and_read_back(
    gw: LinkedGateway, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, head, lock = _checkout(tmp_path / "etabs-mcp", monkeypatch)
    draft = ServerDraft(
        name="etabs2",
        transport=Transport.STDIO,
        command=str(checkout / "uv.exe"),
        args=(
            "run",
            "--project",
            str(checkout),
            "etabs-mcp",
            "serve",
            "--toolsets",
            "core,read",
            "--timeout-fast",
            "10",
            "--timeout-normal",
            "60",
            "--timeout-long",
            "7200",
        ),
        env={"PLAIN": "1"},
        program="ETABS",  # no adapter typed: it is filled from the program
    )
    gw.save_server(draft, new=True)
    section = load_servers_config(root / "harness.toml").servers["etabs2"]  # the file still validates
    assert (section.adapter, section.product, section.host_key) == ("etabs-mcp", "ETABS", "etabs")
    assert (section.build.server_commit, section.build.uv_lock_sha256, section.build.version) == (head, lock, "0.3.0")
    assert tuple(section.roles) == ("main",)
    assert section.roles["main"].classes == ("session", "call", "long")
    assert section.client_grace_s == 5
    assert dict(section.env) == {"PLAIN": "1"}
    assert [s.name for s in gw.servers()] == ["csi", "etabs2"]
    entry = gw.server("etabs2")
    assert entry is not None
    assert (entry.adapter, entry.program) == ("etabs-mcp", "ETABS")
    assert (root / "harness.toml.orig").is_file()  # the engineer's own file is kept whole, as for edits


def test_a_new_generic_dxf_server_section_is_written_and_read_back(
    gw: LinkedGateway, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, head, lock = _checkout(tmp_path / "dxf-mcp", monkeypatch)
    draft = ServerDraft(
        name="dxf2",
        transport=Transport.STDIO,
        command=str(checkout / "uv.exe"),
        args=("run", "--project", str(checkout), "dxf-mcp", "serve"),
        program="AutoCAD",
    )
    gw.save_server(draft, new=True)
    section = load_servers_config(root / "harness.toml").servers["dxf2"]
    assert (section.adapter, section.profile, section.product, section.host_key) == (
        "generic-mcp",
        "dxf_mcp",
        "",
        "dxf",
    )
    assert (section.build.server_commit, section.build.uv_lock_sha256, section.build.version) == (head, lock, "0.3.0")
    entry = gw.server("dxf2")
    assert entry is not None
    assert entry.adapter == "generic-mcp"


def test_a_new_remote_server_is_refused(gw: LinkedGateway, root: Path) -> None:
    draft = ServerDraft(name="other", transport=Transport.HTTP, url="https://mcp.example.invalid")
    with pytest.raises(GatewayError, match=r"stdio servers only"):
        gw.save_server(draft, new=True)
    assert set(_servers(root)) == {"csi"}


def test_a_new_server_without_a_build_pin_is_refused_in_words(gw: LinkedGateway, root: Path) -> None:
    draft = ServerDraft(
        name="etabs2",
        transport=Transport.STDIO,
        command="/opt/uv",
        args=("run", "etabs-mcp", "serve"),
        program="ETABS",
    )
    with pytest.raises(GatewayError, match=r"needs its build pin"):
        gw.save_server(draft, new=True)
    assert set(_servers(root)) == {"csi"}  # nothing was written


def test_remote_servers_are_refused(gw: LinkedGateway) -> None:
    draft = ServerDraft(name="csi", transport=Transport.HTTP, url="https://mcp.example.invalid")
    with pytest.raises(GatewayError, match=r"stdio servers only"):
        gw.save_server(draft, new=False)


def test_removing_a_server(gw: LinkedGateway, root: Path) -> None:
    gw.remove_server("csi")
    assert _servers(root) == {}
    with pytest.raises(GatewayError, match=r"no server section"):
        gw.remove_server("csi")


def test_a_change_to_the_file_since_it_was_read_is_refused(gw: LinkedGateway, root: Path) -> None:
    current = settings.read_settings(root / "harness.toml")
    (root / "harness.toml").write_text(TOML + "\n# changed by hand\n", encoding="utf-8")
    with pytest.raises(settings.SettingsConflictError):
        settings.remove_server(current, "csi")  # the harness's rule, which the gateway relies on (it reads first)
    gw.remove_server("csi")  # the gateway reads the file again for each change
    assert _servers(root) == {}


@pytest.mark.parametrize(
    ("call", "words"),
    [
        (lambda gw: gw.declare_tool("csi", "tool", ToolEffect.READ, Confirm.NEVER), "packaged and reviewed"),
        (lambda gw: gw.set_server_toolsets("csi", ("x",)), "has no toolsets setting"),
        (lambda gw: gw.request_stop("run_x", StopMode.CANCEL), "cannot cancel"),
        (lambda gw: gw.release_point("point", "record"), "no decision point"),  # v1: a real point releases
    ],
)
def test_what_the_harness_does_not_support_is_refused_in_words(
    gw: LinkedGateway, call: Callable[[LinkedGateway], object], words: str
) -> None:
    with pytest.raises(GatewayError, match=words):
        call(gw)


def test_switching_a_server_off_writes_enabled_false_and_on_removes_the_key(gw: LinkedGateway, root: Path) -> None:
    gw.set_server_enabled("csi", False)
    assert tomllib.loads((root / "harness.toml").read_text(encoding="utf-8"))["servers"]["csi"]["enabled"] is False
    [entry] = gw.servers()
    assert entry.enabled is False
    assert not entry.testable
    assert (root / "harness.toml.bak").is_file()
    gw.set_server_enabled("csi", True)
    assert "enabled" not in tomllib.loads((root / "harness.toml").read_text(encoding="utf-8"))["servers"]["csi"]
    [entry] = gw.servers()
    assert entry.enabled is True
    with pytest.raises(GatewayError, match="no server section"):
        gw.set_server_enabled("nope", False)
    gw.set_server_enabled("csi", False)
    with pytest.raises(GatewayError, match="switched off"):
        gw.test_server("csi")


_SECRET_VALUE = "-".join(("screen", "secret", "value"))  # built from parts, as the file's other test values are


def test_a_server_secret_goes_to_the_store_and_only_its_name_to_the_file(
    gw: LinkedGateway, root: Path, store: MemoryStore
) -> None:
    gw.set_server_secret("csi", "LICENSE_TOKEN", _SECRET_VALUE)
    assert store.keys == {"server/csi/LICENSE_TOKEN": _SECRET_VALUE}  # the value, in the credential store only
    text = (root / "harness.toml").read_text(encoding="utf-8")
    assert "LICENSE_TOKEN" in text  # the name, in the file
    assert _SECRET_VALUE not in text
    entry = gw.server("csi")
    assert entry is not None
    assert (entry.secret_env, entry.secrets_stored) == (("LICENSE_TOKEN",), ("LICENSE_TOKEN",))
    gw.delete_server_secret("csi", "LICENSE_TOKEN")
    assert store.keys == {}
    entry = gw.server("csi")
    assert entry is not None
    assert entry.secret_env == ()
    assert "secret_env" not in (root / "harness.toml").read_text(encoding="utf-8")


def test_a_secret_name_already_in_env_is_refused_and_nothing_is_stored(
    gw: LinkedGateway, root: Path, store: MemoryStore
) -> None:
    draft = ServerDraft(
        name="csi",
        transport=Transport.STDIO,
        command="/opt/other/csi",
        args=("--disable-script",),
        env={"MODE": "1"},
    )
    gw.save_server(draft, new=False)
    with pytest.raises(GatewayError, match="either plain or secret"):
        gw.set_server_secret("csi", "MODE", _SECRET_VALUE)
    with pytest.raises(GatewayError, match="not a valid variable name"):
        gw.set_server_secret("csi", "bad name", _SECRET_VALUE)
    with pytest.raises(GatewayError, match="enter the value"):
        gw.set_server_secret("csi", "OTHER_TOKEN", "  ")
    with pytest.raises(GatewayError, match="no server section"):
        gw.set_server_secret("nope", "OTHER_TOKEN", _SECRET_VALUE)
    assert store.keys == {}  # every refusal stored nothing
    assert _SECRET_VALUE not in (root / "harness.toml").read_text(encoding="utf-8")


_GENERIC_TOML = """
[servers.gen]
adapter = "generic-mcp"
command = "/opt/gen"
client_grace_s = 5
build = { version = "0.1.0" }
host_key = "gen"
profile = "test_fake"

[servers.gen.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""


def _generic_root(tmp_path: Path) -> Path:
    folder = tmp_path / "gen-ws"
    folder.mkdir()
    (folder / "harness.toml").write_text(_GENERIC_TOML, encoding="utf-8")
    return folder


def _stub_probe(monkeypatch: pytest.MonkeyPatch, fingerprint: str = "f" * 64) -> list[str]:
    """The server probe stubbed at the gateway's boundary: it lists one tool and starts nothing."""
    from eng_harness.server_probe import RoleProbe, ServerProbe

    started: list[str] = []

    def probe(
        workspace: object, config: object, name: str, *, timeout_s: float, credentials: object = None
    ) -> ServerProbe:
        started.append(name)
        return ServerProbe(name, "generic-mcp", (RoleProbe("main", ("tool_a",), fingerprint, None, "matches"),))

    monkeypatch.setattr("eng_ui.harness_link.server_probe.probe_server", probe)
    return started


def test_pinning_writes_the_live_fingerprint_and_a_switched_off_server_is_refused(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _generic_root(tmp_path)
    started = _stub_probe(monkeypatch)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    gw.pin_fingerprint("gen")
    assert started == ["gen"]  # the server was started once, as test_server starts it
    text = (root / "harness.toml").read_text(encoding="utf-8")
    assert f'tool_fingerprint_pin = "{"f" * 64}"' in text
    entry = gw.server("gen")
    assert entry is not None
    assert entry.pinned_fingerprint == "f" * 64
    gw.set_server_enabled("gen", False)
    with pytest.raises(GatewayError, match="switched off"):
        gw.pin_fingerprint("gen")
    assert started == ["gen"]  # the refusal started nothing


_CHECK_ALL_TOML = f"""
[servers.gen]
adapter = "generic-mcp"
command = "/opt/gen"
client_grace_s = 5
build = {{ version = "0.1.0" }}
host_key = "gen"
profile = "dxf_mcp"

[servers.gen.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

[servers.etabs]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp"
args = [
  "--toolsets", "core", "--host-mode", "launch",
  "--timeout-fast", "1", "--timeout-normal", "1", "--timeout-long", "1",
]
audit_log = false
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "1" }}
host_key = "etabs"

[servers.etabs.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30

[servers.off]
adapter = "generic-mcp"
command = "/opt/off"
client_grace_s = 5
build = {{ version = "0.1.0" }}
host_key = "off"
profile = "dxf_mcp"
enabled = false

[servers.off.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""


def _check_all_root(tmp_path: Path) -> Path:
    folder = tmp_path / "check-ws"
    folder.mkdir()
    (folder / "harness.toml").write_text(_CHECK_ALL_TOML, encoding="utf-8")
    return folder


def test_check_servers_tests_only_the_server_that_starts_no_host_program(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _check_all_root(tmp_path)
    started = _stub_probe(monkeypatch)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    statuses = {s.name: s for s in gw.check_servers()}
    assert started == ["gen"]  # only the generic server was started, as test_server starts it
    assert statuses["gen"].reachable is True
    assert statuses["etabs"].reachable is None  # launch mode: testing it would start ETABS
    assert "ETABS" in statuses["etabs"].detail
    assert statuses["off"].reachable is None  # switched off: never started
    assert "switched off" in statuses["off"].detail


def test_declare_tool_on_a_generic_server_writes_the_declaration(tmp_path: Path, store: MemoryStore) -> None:
    root = _check_all_root(tmp_path)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    gw.declare_tool("gen", "dxf_own_read", ToolEffect.READ, Confirm.NEVER)
    # dxf_get_server_info is profiled read/never; write/approved only tightens it.
    gw.declare_tool("gen", "dxf_get_server_info", ToolEffect.WRITE, Confirm.APPROVED)
    written = tomllib.loads((root / "harness.toml").read_text(encoding="utf-8"))["servers"]["gen"]["declared_tools"]
    assert written == {
        "dxf_own_read": {"effect": "read", "confirm": "never"},
        "dxf_get_server_info": {"effect": "write", "confirm": "approved"},
    }
    entry = gw.server("gen")
    assert entry is not None
    assert [(t.name, t.effect, t.confirm) for t in entry.declared_tools] == [
        ("dxf_get_server_info", ToolEffect.WRITE, Confirm.APPROVED),
        ("dxf_own_read", ToolEffect.READ, Confirm.NEVER),
    ]
    assert entry.reviewed_edits_only is False
    # dxf_delete_entities is profiled write/approved; read/never loosens it and is refused in words.
    with pytest.raises(GatewayError, match="only make it stricter"):
        gw.declare_tool("gen", "dxf_delete_entities", ToolEffect.READ, Confirm.NEVER)
    # A non-generic section keeps today's refusal: its allowlist is packaged and reviewed.
    with pytest.raises(GatewayError, match="packaged and reviewed"):
        gw.declare_tool("etabs", "etabs_own", ToolEffect.READ, Confirm.NEVER)


def _set_field(user: Any, marker: str, value: str) -> None:
    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


async def test_the_connectors_card_stores_and_deletes_a_secret_without_showing_it(
    root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        await user.should_see(marker="secrets-csi")
        _set_field(user, "secret-name-csi", "LICENSE_TOKEN")
        _set_field(user, "secret-value-csi", _SECRET_VALUE)
        user.find(marker="secret-store-csi").click()
        await _settle()
        assert store.keys == {"server/csi/LICENSE_TOKEN": _SECRET_VALUE}
        assert _SECRET_VALUE not in (root / "harness.toml").read_text(encoding="utf-8")
        await user.should_not_see(_SECRET_VALUE)  # the value is never rendered
        cleared = user.find(marker="secret-value-csi").elements.pop()
        assert isinstance(cleared, ValueElement)
        assert cleared.value == ""  # the field cleared as soon as the value was stored
        entry = gw.server("csi")
        assert entry is not None
        assert (entry.secret_env, entry.secrets_stored) == (("LICENSE_TOKEN",), ("LICENSE_TOKEN",))
        await user.should_see(marker="secret-csi-LICENSE_TOKEN")
        user.find(marker="secret-delete-csi-LICENSE_TOKEN").click()
        await _settle()
        assert store.keys == {}
        entry = gw.server("csi")
        assert entry is not None
        assert entry.secret_env == ()


async def test_the_connectors_card_pins_the_current_tools_behind_a_confirm(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _generic_root(tmp_path)
    _stub_probe(monkeypatch)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        assert len(user.find(LABELS["server.pin_none"]["en"]).elements) >= 1  # behind Details, before any pin
        user.find(marker="pin-gen").click()
        await user.should_see("Pin the fingerprint of the tools gen serves now")
        user.find(marker="confirm-yes").click()
        await _settle()
        assert f'tool_fingerprint_pin = "{"f" * 64}"' in (root / "harness.toml").read_text(encoding="utf-8")
        entry = gw.server("gen")
        assert entry is not None
        assert entry.pinned_fingerprint == "f" * 64
        assert len(user.find("f" * 64).elements) >= 1  # the pin, behind Details, never in a headline


async def test_test_all_shows_each_servers_result_on_its_card(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _check_all_root(tmp_path)
    started = _stub_probe(monkeypatch)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        user.find(marker="test-all-servers").click()
        await _settle()
        assert started == ["gen"]
        await user.should_see(marker="check-gen")
        await user.should_see(marker="check-etabs")  # not tested, with the reason on its card
        await user.should_see("ETABS")
        await user.should_see(marker="check-off")
        await user.should_see("switched off")


async def test_a_generic_card_declares_a_tool_and_a_dedicated_card_shows_no_form(
    tmp_path: Path, store: MemoryStore
) -> None:
    root = _check_all_root(tmp_path)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        await user.should_see(marker="declared-gen")
        await user.should_not_see(marker="declared-etabs")
        _set_field(user, "declare-tool-gen", "dxf_own_read")
        user.find(marker="declare-new-gen").click()
        await _settle()
        written = tomllib.loads((root / "harness.toml").read_text(encoding="utf-8"))["servers"]["gen"]["declared_tools"]
        assert written == {"dxf_own_read": {"effect": "write", "confirm": "approved"}}
        await user.should_see(marker="declared-tool-gen-dxf_own_read")


_ETABS_TOML = f"""
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp"
args = ["serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]
audit_log = false
client_grace_s = 15
build = {{ server_commit = "{"0" * 40}", uv_lock_sha256 = "{"1" * 64}", version = "1.2" }}
host_key = "etabs_mcp"

[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""


@pytest.fixture
def etabs_root(tmp_path: Path) -> Path:
    folder = tmp_path / "etabs-ws"
    folder.mkdir()
    (folder / "harness.toml").write_text(_ETABS_TOML, encoding="utf-8")
    return folder


def test_toolsets_are_written_into_the_etabs_args_and_plans_is_refused(etabs_root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(etabs_root)}, credentials=store)
    [entry] = gw.servers()
    assert entry.toolsets == ("core", "read")  # read from `--toolsets`, not the (absent) field
    assert {name for name, _ in entry.toolset_counts} >= {"core", "loads"}  # the catalog lists them
    gw.set_server_toolsets("etabs_mcp", ("loads",))
    section = load_servers_config(etabs_root / "harness.toml").servers["etabs_mcp"]
    assert "core,loads" in section.args  # core stays on although the choice did not name it
    [entry] = gw.servers()
    assert entry.toolsets == ("core", "loads")
    with pytest.raises(GatewayError, match="plans"):
        gw.set_server_toolsets("etabs_mcp", ("core", "plans"))
    section = load_servers_config(etabs_root / "harness.toml").servers["etabs_mcp"]
    assert "core,loads" in section.args  # the refusal wrote nothing


async def test_the_connectors_card_switches_a_server_off_and_picks_its_toolsets(
    etabs_root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(etabs_root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        await user.should_see(marker="enable-etabs_mcp")
        await user.should_see(marker="toolset-loads-etabs_mcp")
        # core is shown checked and locked on the card's picker
        core = user.find(marker="toolset-core-etabs_mcp").elements.pop()
        assert isinstance(core, ValueElement)
        assert core.value is True
        switch = user.find(marker="toolset-loads-etabs_mcp").elements.pop()
        assert isinstance(switch, ValueElement)
        switch.value = True
        user.find(marker="toolsets-save-etabs_mcp").click()
        for _ in range(5):
            await asyncio.sleep(0.01)
        section = load_servers_config(etabs_root / "harness.toml").servers["etabs_mcp"]
        assert "core,loads,read" in section.args  # read was already on; loads joined it, core first
        enable = user.find(marker="enable-etabs_mcp").elements.pop()
        assert isinstance(enable, ValueElement)
        enable.value = False
        for _ in range(5):
            await asyncio.sleep(0.01)
        [entry] = gw.servers()
        assert entry.enabled is False
        await user.should_see(LABELS["conn.disabled"]["en"])


def test_testing_an_unknown_server_is_refused(gw: LinkedGateway) -> None:
    with pytest.raises(GatewayError, match=r"no server section"):
        gw.test_server("nope")


GENERIC_TOML = f"""
[servers.dxf_mcp]
adapter = "generic-mcp"
profile = "dxf_mcp"
command = "/opt/dxf-mcp/dxf-mcp"
args = ["serve"]
client_grace_s = 5
build = {{ server_commit = "{COMMIT}", uv_lock_sha256 = "{SHA}", version = "1.0" }}
host_key = "dxf"

[servers.dxf_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 10
"""


def test_a_tested_server_keeps_its_result_on_the_next_read(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Found walking the server page in the browser (lane 7): Test answered at once and the page refreshed, but
    # the refresh re-read harness.toml (which tests nothing), so the result was lost and the page still said
    # "not checked" under a success message. The probe is replaced: no process is started here.
    folder = tmp_path / "tws"
    folder.mkdir()
    (folder / "harness.toml").write_text(GENERIC_TOML, encoding="utf-8")
    gw = LinkedGateway({"ENG_WORKSPACE": str(folder)}, credentials=store)
    unchecked = gw.server("dxf_mcp")
    assert unchecked is not None
    assert unchecked.state is ConnState.UNCHECKED

    def fake_probe(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(roles=(SimpleNamespace(tools=("walk_tool",), drifted=True, detail="tools changed"),))

    monkeypatch.setattr(server_probe, "probe_server", fake_probe)
    tested = gw.test_server("dxf_mcp")
    assert (tested.state, tested.error) == (ConnState.ERROR, "tools changed")
    reread = gw.server("dxf_mcp")
    assert reread is not None
    assert (reread.state, reread.error, reread.checked_at) == (
        ConnState.ERROR,
        "tools changed",
        tested.checked_at,
    )
    assert gw.servers()[0].state is ConnState.ERROR

    def fake_connected(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(roles=(SimpleNamespace(tools=("walk_tool",), drifted=False, detail=""),))

    monkeypatch.setattr(server_probe, "probe_server", fake_connected)
    assert gw.test_server("dxf_mcp").state is ConnState.CONNECTED
    connected = gw.server("dxf_mcp")
    assert connected is not None
    assert connected.state is ConnState.CONNECTED
    assert connected.error == ""


# ---- providers and keys ----------------------------------------------------------------------------------------------


def test_a_key_goes_to_the_credential_store_and_never_to_the_file(
    gw: LinkedGateway, root: Path, store: MemoryStore
) -> None:
    gw.set_key("model_a", "test-only-key")
    assert key_status(store, "model_a_key") == "key present"
    assert "test-only-key" not in (root / "harness.toml").read_text(encoding="utf-8")
    assert [p.key_stored for p in gw.providers() if p.name == "model_a"] == [True]
    gw.delete_key("model_a")
    assert key_status(store, "model_a_key") == "key absent"


def test_editing_a_provider(gw: LinkedGateway, root: Path) -> None:
    draft = ProviderDraft(
        name="model_a",
        kind=ProviderKind.OPENAI_COMPATIBLE,
        base_url="https://llm2.example.invalid/v1",
        model="model-b",
        model_version="2",
        request_timeout_ms=20000,
        max_output_tokens=1000,
    )
    gw.save_provider(draft, new=False)
    config = runs.load_providers(runs.production_services(), runs.load_config(root / "harness.toml"))
    assert config.llm is not None
    assert (config.llm.base_url, config.llm.model, config.llm.key_ref) == (
        "https://llm2.example.invalid/v1",
        "model-b",
        "model_a_key",  # the key's name is kept; the key itself is never in the file
    )


def test_an_anthropic_style_provider_is_saved_with_its_style(gw: LinkedGateway, root: Path) -> None:
    draft = ProviderDraft(
        name="model_a",
        kind=ProviderKind.ANTHROPIC_COMPATIBLE,
        base_url="https://llm.example.invalid/v1",
        model="m",
        model_version="1",
        request_timeout_ms=1000,
        max_output_tokens=10,
    )
    gw.save_provider(draft, new=False)
    config = runs.load_providers(runs.production_services(), runs.load_config(root / "harness.toml"))
    assert config.llm is not None
    assert config.llm.style == "anthropic"
    assert [p.kind for p in gw.providers() if p.name == "model_a"] == [ProviderKind.ANTHROPIC_COMPATIBLE]


def test_assigning_a_provider_to_the_language_model_role(gw: LinkedGateway, root: Path) -> None:
    gw.assign_role(ProviderRole.LLM, "model_a")  # already there: nothing changes and nothing fails
    assert gw.decisions().llm_provider == "model_a"


def test_local_only_is_written(gw: LinkedGateway, root: Path) -> None:
    gw.set_local_only(True)
    assert gw.decisions().local_only is True


def _point(gw: LinkedGateway, name: str = "footing_fix_strategy") -> PointPolicy:
    return next(p for p in gw.decisions().points if p.point == name)


def test_decisions_list_the_shipped_points_with_their_workflow_policies(gw: LinkedGateway) -> None:
    points = gw.decisions().points
    assert {p.point for p in points} == {
        "footing_fix_strategy",
        "footing_review",
        "edit_cycle_readback_result",
        "edit_cycle_analysis_messages",
        "edit_cycle_engineer_turn",
        "column_design_member_action",
        "column_design_engineer_turn",
        "column_revit_map_result",
        "column_revit_readback_result",
    }
    fix = _point(gw)  # the workflow's policy: decision model on, language model off, in shadow
    assert (fix.model, fix.llm, fix.min_confidence, fix.require_engineer, fix.shadow) == (
        True,
        False,
        0.85,
        False,
        True,
    )
    assert fix.workflow == "isolated_footing_design"
    review = _point(gw, "footing_review")
    assert review.require_engineer is True


def test_a_point_is_released_with_a_written_record_and_returned(gw: LinkedGateway, root: Path) -> None:
    with pytest.raises(GatewayError, match="write why this point may leave shadow mode"):
        gw.release_point("footing_fix_strategy", "  ")
    with pytest.raises(GatewayError, match="no decision point"):
        gw.release_point("ghost", "owner review")
    gw.release_point("footing_fix_strategy", "owner review 2026-12-17")
    released = _point(gw)
    assert not released.shadow
    assert released.released == "owner review 2026-12-17"
    # harness.toml read back by the harness is the oracle: basis owner at the point's current version (1)
    decisions = runs.load_config(root / "harness.toml").decisions
    release = decisions.shadow_released["footing_fix_strategy"]
    assert (release.basis, release.point_version, release.record) == ("owner", 1, "owner review 2026-12-17")
    gw.return_to_shadow("footing_fix_strategy")
    assert _point(gw).shadow
    assert "footing_fix_strategy" not in runs.load_config(root / "harness.toml").decisions.shadow_released
    with pytest.raises(GatewayError, match="already in shadow"):
        gw.return_to_shadow("footing_fix_strategy")


def test_a_stricter_point_policy_is_written_and_shown_effective(gw: LinkedGateway, root: Path) -> None:
    point = _point(gw)  # footing_fix_strategy: model on, llm off, confidence 0.85, engineer not required
    gw.set_point_policy(replace(point, model=False, min_confidence=0.95, require_engineer=True, timeout_ms_llm=5000))
    effective = _point(gw)
    assert (effective.model, effective.llm, effective.min_confidence, effective.require_engineer) == (
        False,
        False,
        0.95,
        True,
    )
    assert effective.timeout_ms_llm == 5000
    override = runs.load_config(root / "harness.toml").decisions.point_policies["footing_fix_strategy"]
    assert (override.model, override.min_confidence, override.require_engineer, override.timeout_ms_llm) == (
        False,
        0.95,
        True,
        5000,
    )


def test_a_looser_point_policy_is_refused_in_words_and_writes_nothing(gw: LinkedGateway, root: Path) -> None:
    point = _point(gw)
    with pytest.raises(GatewayError, match="loosens llm"):
        gw.set_point_policy(replace(point, llm=True))  # the workflow keeps the language model off
    with pytest.raises(GatewayError, match=r"0\.85"):
        gw.set_point_policy(replace(point, min_confidence=0.5))
    with pytest.raises(GatewayError, match="no decision point"):
        gw.set_point_policy(replace(point, point="ghost"))
    assert "point_policies" not in runs.load_config(root / "harness.toml").decisions.model_dump(exclude_none=True) or (
        "footing_fix_strategy" not in runs.load_config(root / "harness.toml").decisions.point_policies
    )


def test_a_looser_override_in_the_file_is_not_shown(gw: LinkedGateway, root: Path) -> None:
    # A hand-written looser override is ignored in the effective policy the screen shows (the engine warns).
    text = (root / "harness.toml").read_text(encoding="utf-8")
    (root / "harness.toml").write_text(
        text + "\n[decisions.point_policies.footing_fix_strategy]\nllm = true\nmin_confidence = 0.9\n",
        encoding="utf-8",
    )
    point = _point(gw)
    assert point.llm is False  # turning the tier on is looser: not applied
    assert point.min_confidence == 0.9  # raising the threshold is stricter: applied


def test_a_server_that_attaches_to_a_running_program_says_so_before_the_test(gw: LinkedGateway, root: Path) -> None:
    section = load_servers_config(root / "harness.toml").servers["csi"]
    refusal = server_probe.attach_refusal(section)
    assert refusal == server_probe.ATTACH_REFUSAL  # a CSI section attaches (the harness's rule is the oracle)
    [entry] = [s for s in gw.servers() if s.name == "csi"]
    assert entry.test_note == refusal
    with pytest.raises(GatewayError, match=r"cannot be tested from here"):
        gw.test_server("csi")


# ---- no credential from harness.toml reaches the interface (reviewer's finding 1) -----------------------------------

HIDDEN_VALUE = "hidden-value-shown-nowhere"
HIDDEN_TOML = TOML.replace(
    'args = ["--disable-script"]',
    f'args = ["--disable-script", "--api-key={HIDDEN_VALUE}", "--token", "{HIDDEN_VALUE}", "https://u:{HIDDEN_VALUE}@host.invalid/x"]\n'
    f'env = {{ ALPHA = "{HIDDEN_VALUE}", PLAIN = "{HIDDEN_VALUE}" }}',
)


@pytest.fixture
def hidden_root(tmp_path: Path) -> Path:
    folder = tmp_path / "sws"
    folder.mkdir()
    (folder / "harness.toml").write_text(HIDDEN_TOML, encoding="utf-8")
    return folder


def test_env_values_and_credential_args_never_reach_a_server_entry(hidden_root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(hidden_root)}, credentials=store)
    [entry] = gw.servers()
    assert entry.env == {}  # names only: every value of harness.toml may be a credential
    assert set(entry.env_set) == {"ALPHA", "PLAIN"}
    assert (entry.args, entry.arg_count) == ((), 5)  # no argument value in a listed entry, only how many
    assert HIDDEN_VALUE not in repr(entry)
    assert HIDDEN_VALUE not in repr(gw.server("csi"))
    assert HIDDEN_VALUE not in repr(gw.settings())


def test_saving_the_editor_unchanged_keeps_every_stored_value_byte_identical(
    hidden_root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(hidden_root)}, credentials=store)
    before = load_servers_config(hidden_root / "harness.toml").servers["csi"]
    [entry] = gw.servers()
    draft = ServerDraft(
        name=entry.name,
        transport=entry.transport,
        command=entry.command,
        args=(),  # never revealed in this editor
        env=dict.fromkeys(entry.env_set, ""),  # as shown: names only
        keep_env=entry.env_set,
        keep_args=True,
        toolsets=entry.toolsets,
        program=entry.program,
    )
    gw.save_server(draft, new=False)
    after = load_servers_config(hidden_root / "harness.toml").servers["csi"]
    assert dict(after.env) == dict(before.env)
    assert after.args == before.args


def test_a_retyped_value_replaces_only_that_variable(hidden_root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(hidden_root)}, credentials=store)
    [entry] = gw.servers()
    draft = ServerDraft(
        name=entry.name,
        transport=entry.transport,
        command=entry.command,
        args=(),
        env={"ALPHA": "", "PLAIN": "new"},
        keep_env=("ALPHA",),
        keep_args=True,
        toolsets=entry.toolsets,
    )
    gw.save_server(draft, new=False)
    after = load_servers_config(hidden_root / "harness.toml").servers["csi"]
    assert dict(after.env) == {"ALPHA": HIDDEN_VALUE, "PLAIN": "new"}


async def test_the_server_editor_shows_names_only_and_its_save_keeps_the_values(
    hidden_root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(hidden_root)}, credentials=store)
    before = (hidden_root / "harness.toml").read_text(encoding="utf-8")
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors/csi")
        field = user.find(marker="server-env").elements.pop()
        assert isinstance(field, ValueElement)
        assert HIDDEN_VALUE not in str(field.value)
        await user.should_not_see(marker="server-args")  # arguments are shown only on request
        user.find(marker="server-save").click()
        await user.should_not_see("refused")
    after = load_servers_config(hidden_root / "harness.toml").servers["csi"]
    assert dict(after.env) == {"ALPHA": HIDDEN_VALUE, "PLAIN": HIDDEN_VALUE}
    assert after.args == load_servers_config_text(before).servers["csi"].args
    assert HIDDEN_VALUE in before


def load_servers_config_text(text: str) -> ServersConfig:
    return servers_config(tomllib.loads(text))


async def test_the_editor_shows_arguments_only_on_request_and_keeps_them(hidden_root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(hidden_root)}, credentials=store)
    before = load_servers_config(hidden_root / "harness.toml").servers["csi"].args
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors/csi")
        await user.should_not_see(marker="server-args")  # nothing of the arguments until the engineer asks
        user.find(marker="server-args-show").click()
        await user.should_see(marker="server-args")
        field = user.find(marker="server-args").elements.pop()
        assert isinstance(field, ValueElement)
        assert HIDDEN_VALUE not in str(field.value)  # this file's arguments all name a credential: still masked
        user.find(marker="server-save").click()
        await user.should_not_see("refused")
    assert load_servers_config(hidden_root / "harness.toml").servers["csi"].args == before
    assert HIDDEN_VALUE not in applog.as_text(applog.memory().entries())


def test_argument_values_stay_out_of_every_view_and_log_before_and_after_a_reveal(
    tmp_path: Path, store: MemoryStore
) -> None:
    folder = tmp_path / "pws"
    folder.mkdir()
    toml = TOML.replace(
        'args = ["--disable-script"]',
        f'args = ["--disable-script", "{HIDDEN_VALUE}", "--header", "Authorization: Bearer {HIDDEN_VALUE}x"]',
    )
    (folder / "harness.toml").write_text(toml, encoding="utf-8")
    gw = LinkedGateway({"ENG_WORKSPACE": str(folder)}, credentials=store)

    def nowhere() -> None:
        for shown in (gw.servers(), gw.server("csi"), gw.settings()):
            assert HIDDEN_VALUE not in repr(shown)
        assert HIDDEN_VALUE not in applog.as_text(applog.memory().entries())
        # lane 7 linked export_settings, so the diagnostics file builds: its settings.json is the export,
        # whose server entries carry no argument value, so nothing hidden reaches it either
        with zipfile.ZipFile(io.BytesIO(diagnostics(gw))) as bundle:
            for name in bundle.namelist():
                assert HIDDEN_VALUE not in bundle.read(name).decode("utf-8", errors="ignore"), name

    nowhere()
    [entry] = gw.servers()
    assert (entry.args, entry.arg_count) == ((), 4)
    revealed = gw.reveal_server_args("csi")  # the engineer pressed show for this one server
    assert revealed[:3] == ("--disable-script", HIDDEN_VALUE, "--header")  # a positional value is shown on request
    assert HIDDEN_VALUE not in revealed[3]  # an argument naming a credential stays masked even then
    nowhere()  # the reveal is held by the editor only: never cached, logged or written


def test_a_save_after_a_reveal_keeps_every_unchanged_argument_byte_identical(
    tmp_path: Path, store: MemoryStore
) -> None:
    folder = tmp_path / "rws"
    folder.mkdir()
    toml = TOML.replace(
        'args = ["--disable-script"]',
        f'args = ["--disable-script", "{HIDDEN_VALUE}", "--header", "Authorization: Bearer {HIDDEN_VALUE}x"]',
    )
    (folder / "harness.toml").write_text(toml, encoding="utf-8")
    gw = LinkedGateway({"ENG_WORKSPACE": str(folder)}, credentials=store)
    before = load_servers_config(folder / "harness.toml").servers["csi"]
    revealed = gw.reveal_server_args("csi")
    [entry] = gw.servers()
    draft = ServerDraft(
        name="csi",
        transport=entry.transport,
        command=entry.command,
        args=revealed,  # as revealed, the masked one included
        args_shown=revealed,
        toolsets=entry.toolsets,
    )
    gw.save_server(draft, new=False)
    assert load_servers_config(folder / "harness.toml").servers["csi"].args == before.args


# ---- the engineer's profile and the default mode (#787) -----------------------------------------------------------


def test_save_profile_writes_the_engineers_name_into_the_engine_section(gw: LinkedGateway, root: Path) -> None:
    gw.save_profile("A Engineer", "")
    assert runs.load_config(root / "harness.toml").engine.engineer == "A Engineer"  # read back by the harness
    assert _engine_table(root).get("engineer") == "A Engineer"
    assert gw.profile().name == "A Engineer"
    assert gw.profile().role == ""


def test_save_profile_refuses_a_role_because_the_harness_keeps_the_name_only(gw: LinkedGateway, root: Path) -> None:
    gw.save_profile("A Engineer", "")
    with pytest.raises(GatewayError, match=r"harness keeps the engineer'?s name only"):
        gw.save_profile("B Engineer", "checker")
    assert gw.profile().name == "A Engineer"  # nothing of the refused save reached the file
    assert runs.load_config(root / "harness.toml").engine.engineer == "A Engineer"


def test_save_profile_with_an_empty_name_removes_the_engineer_key(gw: LinkedGateway, root: Path) -> None:
    gw.save_profile("A Engineer", "")
    gw.save_profile("", "")
    assert runs.load_config(root / "harness.toml").engine.engineer is None
    assert "engineer" not in _engine_table(root)
    assert gw.profile().name == ""


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(PermissionMode.TRIAL, "work_on_copy"), (PermissionMode.PRODUCTION, "approve_each_write")],
)
def test_set_default_mode_writes_the_harness_mode_behind_the_interface_mode(
    gw: LinkedGateway, root: Path, mode: PermissionMode, expected: str
) -> None:
    assert runs.interface_run_settings(mode.value)[0].value == expected  # the harness's own mapping (the oracle)
    gw.set_default_mode(mode)
    assert _raw_default_mode(root) == expected
    assert runs.load_config(root / "harness.toml").engine.default_mode == expected
    assert _view_default_mode_raw(gw.settings()) == ""  # a mode the interface can show needs no raw name


def test_set_default_mode_refuses_the_dry_run(gw: LinkedGateway, root: Path) -> None:
    with pytest.raises(GatewayError, match=r"dry_run"):
        gw.set_default_mode(PermissionMode.DRY_RUN)
    assert _raw_default_mode(root) == ""  # nothing was written


def test_no_interface_mode_ever_writes_autonomous_logged_as_the_default(gw: LinkedGateway, root: Path) -> None:
    for mode in PermissionMode:
        with suppress(GatewayError):  # a refused mode writes nothing; the assertion below is the point either way
            gw.set_default_mode(mode)
        assert _raw_default_mode(root) != "autonomous_logged"
    assert runs.load_config(root / "harness.toml").engine.default_mode != "autonomous_logged"
    before = _raw_default_mode(root)
    gw.save_profile("A Engineer", "")  # saving the profile never changes the default mode either
    assert _raw_default_mode(root) == before
    assert _raw_default_mode(root) != "autonomous_logged"


def test_settings_exposes_an_autonomous_logged_default_by_name_and_reading_changes_nothing(
    tmp_path: Path, store: MemoryStore
) -> None:
    gw, folder = _autonomous_gateway(tmp_path, store)
    before = (folder / "harness.toml").read_bytes()
    assert _view_default_mode_raw(gw.settings()) == "autonomous_logged"
    assert (folder / "harness.toml").read_bytes() == before


async def test_opening_settings_with_an_autonomous_logged_default_leaves_the_file_unchanged(
    tmp_path: Path, store: MemoryStore
) -> None:
    gw, folder = _autonomous_gateway(tmp_path, store)
    before = (folder / "harness.toml").read_bytes()
    assert _view_default_mode_raw(gw.settings()) == "autonomous_logged"
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/settings")
        await user.should_see(marker="default-mode")
    assert (folder / "harness.toml").read_bytes() == before


def test_save_profile_keeps_an_existing_autonomous_logged_default_mode(tmp_path: Path, store: MemoryStore) -> None:
    gw, folder = _autonomous_gateway(tmp_path, store)
    gw.save_profile("A Engineer", "")
    assert _raw_default_mode(folder) == "autonomous_logged"
    assert runs.load_config(folder / "harness.toml").engine.default_mode == "autonomous_logged"
    assert gw.profile().name == "A Engineer"


async def test_the_settings_page_says_the_default_mode_sets_the_permission_mode_only(
    root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/settings")
        await user.should_see(marker="default-mode-note")


async def test_a_linked_server_page_offers_no_control_the_harness_always_refuses(
    root: Path, store: MemoryStore
) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    [entry] = gw.servers()
    assert entry.reviewed_edits_only is True  # tool declarations are reviewed edits, not settings
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors/csi")
        await user.should_see(marker="server-reviewed-note")
        for marker in ("server-pin", "secret-name", "secret-value"):
            await user.should_not_see(marker=marker)


async def test_a_server_path_keeps_its_order_in_a_right_to_left_page(root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    [entry] = gw.servers()
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="ar"))) as user:
        await user.open("/connectors/csi")
        await user.should_see(ltr(entry.command))  # isolated left to right: the leading slash stays first


# ---- gateway capabilities: what the screens may offer ----------------------------------------------------------------


def test_the_demo_gateways_capabilities_offer_every_server_control() -> None:
    capabilities = _capabilities(DemoGateway())
    assert _field(capabilities, "check_all_servers") is True
    assert _field(capabilities, "enable_servers") is True
    assert _field(capabilities, "remote_servers") is True


def test_the_linked_gateways_capabilities_offer_the_enable_switch_only(gw: LinkedGateway) -> None:
    capabilities = _capabilities(gw)
    assert _field(capabilities, "check_all_servers") is True  # lane 18 D5: the safe check-all
    assert _field(capabilities, "enable_servers") is True
    assert _field(capabilities, "remote_servers") is False


async def test_a_linked_app_hides_check_all_but_shows_the_enable_switch(root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    [entry] = gw.servers()
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors")
        await user.should_see(marker="top-check")
        await user.should_see(LABELS["test_all"]["en"])
        await user.should_see(marker=f"enable-{entry.name}")


async def test_a_linked_server_editor_offers_only_the_stdio_transport(root: Path, store: MemoryStore) -> None:
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/connectors/csi")
        await user.should_see(LABELS["server.stdio"]["en"])
        await user.should_not_see(LABELS["server.http"]["en"])
        await user.should_not_see(LABELS["server.sse"]["en"])


async def test_a_demo_server_editor_still_offers_the_remote_transports() -> None:
    demo = DemoGateway()
    entry = demo.servers()[0]
    async with user_simulation(root=build_root(UiContext(gateway=demo, lang="en"))) as user:
        await user.open(f"/connectors/{entry.name}")
        await user.should_see(LABELS["server.http"]["en"])
        await user.should_see(LABELS["server.sse"]["en"])


# ---- lane 7: usage, prices and budget, the team refusal, offline and the settings file ------------------------------


def test_usage_is_recorded_and_empty_when_no_model_was_called(gw: LinkedGateway) -> None:
    """Lane 22: the harness records each model call's tokens, so usage is recorded; with no call it is empty."""
    assert gw.usage() == ()
    with pytest.raises(GatewayError):
        gw.usage(run_id="any-run")  # a named run that does not exist is refused in the harness's words
    assert gw.capabilities().usage_recorded is True
    assert _capabilities(DemoGateway()).usage_recorded is True


async def test_the_usage_screen_counts_recorded_usage_against_the_budget(gw: LinkedGateway) -> None:
    """Lane 22: usage is recorded, so the budget shows what was spent (nothing yet), never 'not recorded'."""
    gw.set_price(Price("model_a", "model-a", 1.0, 2.0, "USD"))
    gw.set_budget(Budget(100.0, BudgetPeriod.MONTH, 0.8, "USD"))
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open("/usage")
        await user.should_not_see("does not record model tokens")
        await user.should_not_see(marker="budget-not-recorded")
        await user.should_see(marker="budget-ok")


def test_prices_and_budget_round_trip_through_the_costs_file(gw: LinkedGateway, root: Path, store: MemoryStore) -> None:
    assert gw.prices() == ()
    assert gw.budget() == Budget()
    gw.set_price(Price("model_a", "typed-model", 1.5, 3.0, "usd"))
    [price] = gw.prices()
    assert (price.provider, price.model, price.input_per_mtok, price.output_per_mtok, price.currency) == (
        "model_a",
        "model-a",  # the provider's own model, as the demo stores it, not the typed one
        1.5,
        3.0,
        "USD",
    )
    gw.set_budget(Budget(50.0, BudgetPeriod.WEEK, 0.75, "USD"))
    costs = root / ".eng-ui" / "costs.json"
    assert costs.is_file()
    assert not (root / ".eng-ui" / "costs.json.tmp").exists()
    again = LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=store)  # a new gateway, the same workspace
    assert again.prices() == gw.prices()
    assert again.budget() == gw.budget()
    again.clear_price("model_a")
    assert again.prices() == ()
    assert json.loads(costs.read_text(encoding="utf-8"))["prices"] == []


@pytest.mark.parametrize(
    ("call", "words"),
    [
        (lambda gw: gw.set_price(Price("model_a", "m", -1.0, 0.0, "USD")), "0 or more per million tokens"),
        (lambda gw: gw.set_price(Price("model_a", "m", 0.0, 0.0, "US")), "three-letter code"),
        (lambda gw: gw.set_price(Price("nope", "m", 0.0, 0.0, "USD")), "no provider nope"),
        (lambda gw: gw.clear_price("nope"), "no provider nope"),
        (lambda gw: gw.set_budget(Budget(0.0)), "more than 0, or none"),
        (lambda gw: gw.set_budget(Budget(-5.0)), "more than 0, or none"),
        (lambda gw: gw.set_budget(Budget(None, BudgetPeriod.MONTH, 0.0)), "warn at: a share above 0"),
        (lambda gw: gw.set_budget(Budget(None, BudgetPeriod.MONTH, 1.5)), "warn at: a share above 0"),
    ],
)
def test_price_and_budget_refusals(gw: LinkedGateway, call: Callable[[LinkedGateway], object], words: str) -> None:
    with pytest.raises(GatewayError, match=words):
        call(gw)


def test_price_and_budget_currencies_must_agree(gw: LinkedGateway) -> None:
    gw.set_price(Price("model_a", "model-a", 1.0, 2.0, "USD"))
    with pytest.raises(GatewayError, match=r"the prices are in USD: set the limit in the same currency"):
        gw.set_budget(Budget(10.0, BudgetPeriod.MONTH, 0.8, "SAR"))
    gw.set_budget(Budget(10.0, BudgetPeriod.MONTH, 0.8, "USD"))
    with pytest.raises(GatewayError, match=r"the budget is in USD: price in the same currency"):
        gw.set_price(Price("model_a", "model-a", 1.0, 2.0, "SAR"))


def test_period_start_is_the_window_ending_now(gw: LinkedGateway) -> None:
    for period, days in PERIOD_DAYS.items():
        before = datetime.now(UTC)
        start = gw.period_start(period)
        after = datetime.now(UTC)
        assert before - timedelta(days=days) <= start <= after - timedelta(days=days)


def test_set_team_accepts_single_and_refuses_executors(gw: LinkedGateway) -> None:
    gw.set_team(TeamPreset.SINGLE, (), review=True)  # a no-op
    gw.set_team(TeamPreset.SINGLE, ("",), review=False)
    with pytest.raises(GatewayError, match=r"phase 1 runs one model: executors are not available yet"):
        gw.set_team(TeamPreset.SINGLE, ("model_a",), review=True)
    with pytest.raises(GatewayError, match=r"phase 1 runs one model: executors are not available yet"):
        gw.set_team(TeamPreset.LEADER_EXECUTOR, ("model_a",), review=True)
    assert gw.team().preset is TeamPreset.SINGLE


def test_set_offline_is_reported_by_connection_and_reconnect(gw: LinkedGateway) -> None:
    assert (gw.connection().state, gw.connection().offline) == (LinkState.CONNECTED, False)
    gw.set_offline(True)
    assert gw.connection().offline is True
    assert gw.reconnect().offline is True
    with pytest.raises(GatewayError, match=r"working offline: only a provider on this computer is reached"):
        gw.test_provider("model_a")  # the one linked method that reaches a network provider
    gw.set_offline(False)
    assert gw.connection().offline is False


def test_export_import_round_trip_without_any_secret(gw: LinkedGateway, store: MemoryStore, tmp_path: Path) -> None:
    gw.set_key("model_a", "test-only-key-value")
    gw.save_profile("A Engineer", "")
    gw.set_price(Price("model_a", "model-a", 1.0, 2.0, "USD"))
    gw.set_budget(Budget(25.0, BudgetPeriod.MONTH, 0.9, "USD"))
    exported = gw.export_settings()
    text = json.dumps(exported)
    assert "test-only-key-value" not in text
    assert exported["prices"] == [
        {"provider": "model_a", "model": "model-a", "input_per_mtok": 1.0, "output_per_mtok": 2.0, "currency": "USD"}
    ]
    other_root = tmp_path / "other"
    other_root.mkdir()
    (other_root / "harness.toml").write_text(TOML, encoding="utf-8")
    other_store = MemoryStore()
    other = LinkedGateway({"ENG_WORKSPACE": str(other_root)}, credentials=other_store)
    changes = other.import_settings(json.loads(text))
    assert "price: model_a" in changes
    assert "spend limit" in changes
    assert other.prices() == gw.prices()
    assert other.budget() == gw.budget()
    assert other.profile().name == "A Engineer"
    assert all(p.key_stored is False for p in other.providers())  # the key was never exported
    assert key_status(store, "model_a_key") == "key present"
    assert key_status(other_store, "model_a_key") == "key absent"


def test_import_surfaces_a_refusal_in_words_not_a_crash(gw: LinkedGateway) -> None:
    data = gw.export_settings()
    data["prices"] = [
        {"provider": "nope", "model": "m", "input_per_mtok": 1.0, "output_per_mtok": 1.0, "currency": "USD"}
    ]
    with pytest.raises(GatewayError, match=r"no provider nope"):
        gw.import_settings(data)


# ---- lane 22 ----
USAGE_SHA = "a" * 64


def _suggestion(tier: int, by: str, tokens: tuple[int, int] | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "tier": tier, "by": by, "outcome": "shadow", "choice": "accept", "latency_ms": 5, "shadow": True,
    }  # fmt: skip
    if tokens is not None:
        entry["input_tokens"], entry["output_tokens"] = tokens
    return entry


def _run_with_a_decision(root: Path) -> str:
    """A run folder whose journal holds one decision with three suggestions, two with the provider's token figures."""
    workspace = resolve_workspace({"ENG_WORKSPACE": str(root)}, default_location_probe())
    clock = FixedClock(int(time.time() * 1000), 1)  # now: inside the usage page's current period
    ids = SeededIdSource(b"usage", clock)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    run_id = f"run_{ids.new_ulid()}"
    run_dir = workspace.root / "runs" / run_id
    run_dir.mkdir(parents=True)
    producer = Provenance(tool="harness", tool_version="1", inputs={}, started_at="2026-01-01T00:00:00.000Z",
                          duration_ms=0)  # fmt: skip
    base = store.put("harness.journal_blob/1", {"value": 0}, producer).result_id
    header: dict[str, Any] = {
        "run_id": run_id, "workflow": "w", "block": {"name": "w", "version": "1", "code_sha256": USAGE_SHA},
        "input_ref": base, "input_sha256": payload_sha256({}), "basis_ref": base, "mode": "work_on_copy",
        "run_class": "trial", "engine_version": __version__, "contract_version": "eng-contract/1",
        "settings_sha256": USAGE_SHA, "servers": [], "always_ask": [], "decision_runtime": {},
    }  # fmt: skip
    writer = JournalWriter(run_dir, store, clock, ids)
    writer.append(EventType.RUN_STARTED, header)
    writer.append(
        EventType.DECISION_MADE,
        {
            "point": "footing_review", "options": ["accept", "reject"], "choice": "accept",
            "decided_by": "engineer:Ada", "confidence": None, "latency_ms": 10, "state_sha256": USAGE_SHA,
            "suggestions": [
                _suggestion(2, "model:remote-decision/vendor/model-x@2026-12", (120, 30)),
                _suggestion(3, "llm:team-llm/vendor/model-y@1", (900, 200)),
                _suggestion(2, "model:silent/m@1", None),  # no figures: not counted, never estimated
            ],
        },
    )  # fmt: skip
    writer.close()
    return run_id


def test_each_model_call_with_figures_is_one_usage_record_per_role(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    run_id = _run_with_a_decision(root)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)})
    records = sorted(gw.usage(run_id=run_id), key=lambda r: r.role)
    assert [(r.role, r.provider, r.model, r.input_tokens, r.output_tokens, r.run_id) for r in records] == [
        ("decision", "remote-decision", "vendor/model-x", 120, 30, run_id),
        ("leader", "team-llm", "vendor/model-y", 900, 200, run_id),
    ]
    assert gw.usage() == tuple(gw.usage(run_id=run_id))  # every run of the workspace: this one
    assert gw.capabilities().usage_recorded is True


async def test_the_run_usage_tab_and_the_usage_page_show_the_recorded_tokens(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    run_id = _run_with_a_decision(root)
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)})
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en"))) as user:
        await user.open(f"/runs/{run_id}")
        await user.should_not_see("does not record model tokens")
        await user.open("/usage")
        await user.should_not_see("does not record model tokens")
        await user.should_see("1,020")  # input tokens over the period: 120 + 900
        await user.should_see("230")  # output tokens: 30 + 200
