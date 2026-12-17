"""Routed ports over several server sections, unwired (lane 18; docs/build/proposals/multi-server-runs.md).

Small fake sub-ports record every call they receive, so each test can name the one section a routed call reached
and prove the other section was never called.
"""

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import anyio
import pytest
from eng_contract.envelope import Envelope, FailureEnvelope, Provenance, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import Clock, IdSource, new_model_id, new_result_id
from eng_contract.store import LocationClass, ResultStore, Workspace
from pydantic import JsonValue

from eng_harness import adapters
from eng_harness.adapters import build_ports
from eng_harness.adapters._routing import RoutedHostPort, RoutedToolPort, adapter_extensions, route_models
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.ctx import Preview, PreviewItem
from eng_harness.errors import NotImplementedGap
from eng_harness.ports import (
    HostInstance,
    HostLease,
    HostModelState,
    Reconciliation,
    SavedModel,
    ServerCheck,
    ToolInfo,
    UnitsState,
)
from eng_harness.servers import ConfigError, ServersConfig
from eng_harness.servers._config import ServerConfig
from eng_harness.servers._launcher import LaunchedProcess, LaunchSpec
from eng_harness.servers._platform import platform_inspector, platform_launcher

_Obj = Mapping[str, JsonValue]
FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"


def _success(ids: IdSource, clock: Clock, tool: str) -> SuccessEnvelope:
    provenance = Provenance(tool="harness", tool_version="fake", inputs={}, started_at=clock.now(), duration_ms=0)
    return SuccessEnvelope(
        contract="eng-contract/1",
        ok=True,
        result_id=new_result_id(ids),
        kind="harness.run_output/1",
        summary={"tool": tool},
        complete=True,
        provenance=provenance,
    )


class FakeToolPort:
    """A tool port that records its calls and answers from canned results."""

    def __init__(
        self,
        name: str,
        ids: IdSource,
        clock: Clock,
        *,
        reconcile_tools: Sequence[str] = (),
        unreleased: Mapping[str, str] | None = None,
    ) -> None:
        self._name, self._ids, self._clock = name, ids, clock
        self._reconcile_tools = frozenset(reconcile_tools)
        self._unreleased = dict(unreleased or {})
        self.calls: list[tuple[Any, ...]] = []
        self.call_error: BaseException | None = None
        self.call_envelope: Envelope | None = None
        self.reconciliation = Reconciliation(outcome="applied")
        self.read_back_result: Envelope | None = _success(ids, clock, f"{name}-read-back")

    async def describe(self, tool: str) -> ToolInfo:
        self.calls.append(("describe", tool))
        effect: Literal["read", "write"] = "write" if "write" in tool else "read"
        return ToolInfo(name=tool, effect=effect, action="plain", host_key=self._name)

    def unreleased_tools(self) -> Mapping[str, str]:
        self.calls.append(("unreleased_tools",))
        return dict(self._unreleased)

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None, **extra: Any) -> Envelope:
        self.calls.append(("call", tool, args, op_id, model, extra))
        if self.call_error is not None:
            raise self.call_error
        return self.call_envelope if self.call_envelope is not None else _success(self._ids, self._clock, tool)

    def supports_reconcile(self, tool: str) -> bool:
        self.calls.append(("supports_reconcile", tool))
        return tool in self._reconcile_tools

    async def reconcile(self, tool: str, args: _Obj, op_id: str) -> Reconciliation:
        self.calls.append(("reconcile", tool, args, op_id))
        return self.reconciliation

    async def read_back(self, tool: str, args: _Obj) -> Envelope | None:
        self.calls.append(("read_back", tool, args))
        return self.read_back_result

    async def preview(self, tool: str, args: _Obj) -> Preview:
        self.calls.append(("preview", tool, args))
        return Preview(items=(PreviewItem(id=tool, label=tool, refs=()),), diff_ref=None, models=())


class FakeHostPort:
    """A host port that records its calls and answers from canned results."""

    def __init__(self, name: str, ids: IdSource, clock: Clock, *, epoch: int = 0) -> None:
        self._name, self._ids, self._clock = name, ids, clock
        self.epoch = epoch
        self.calls: list[tuple[Any, ...]] = []
        self.acquire_error: BaseException | None = None
        self.instance = HostInstance(
            instance_id=f"{name}-instance", process_started_at=clock.now(), program=name.upper()
        )
        self.started = [self.instance]
        self.state = HostModelState(loaded=False)
        self.units = UnitsState(loaded=True, ok=True, present="SI", expected="SI")

    def _record(self, method: str, *args: Any) -> None:
        self.calls.append((method, *args))

    async def preflight(self, min_builds: Mapping[str, str]) -> list[ServerCheck]:
        self._record("preflight", dict(min_builds))
        return [
            ServerCheck(
                server=self._name,
                build=f"build-{self._name}",
                min_build=f"build-{self._name}",
                fingerprint="fingerprint",
                expected_fingerprint="fingerprint",
                ok=True,
                reason=None,
            )
        ]

    async def acquire(self, host_key: str) -> HostLease:
        self._record("acquire", host_key)
        if self.acquire_error is not None:
            raise self.acquire_error
        return HostLease(host_key=host_key, lease_id=f"{self._name}-lease")

    async def release(self, lease: HostLease) -> None:
        self._record("release", lease)

    def session_epoch(self, host_key: str) -> int:
        self._record("session_epoch", host_key)
        return self.epoch

    async def locate(self, model_key: str) -> HostInstance | None:
        self._record("locate", model_key)
        return self.instance

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        self._record("model_state", model_key, instance_id)
        return self.state

    async def check_model(self, model_key: str) -> Envelope:
        self._record("check_model", model_key)
        return _success(self._ids, self._clock, "check_model")

    async def save(self, model_key: str, role: str) -> SavedModel:
        self._record("save", model_key, role)
        return SavedModel(
            model_id=new_model_id(self._ids),
            revision=3,
            fingerprint="fp3",
            file_sha256="a" * 64,
            file_name=f"{model_key}.edb",
        )

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        self._record("read_units", model_key, instance_id)
        return self.units

    async def working_copy(self, model_key: str, folder: Path) -> str:
        self._record("working_copy", model_key, folder)
        return f"{model_key}@copy"

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        self._record("restore", model_key, saved)
        return self.instance

    def model_files(self, model_key: str) -> tuple[Path, ...]:
        self._record("model_files", model_key)
        return (Path(f"{model_key}.edb"),)

    async def started_instances(self, host_key: str) -> list[HostInstance]:
        self._record("started_instances", host_key)
        return list(self.started)

    async def close_started(self, host_key: str, instances: Sequence[HostInstance]) -> None:
        self._record("close_started", host_key, list(instances))


def _tool_rig(ids: IdSource, clock: Clock) -> tuple[RoutedToolPort, FakeToolPort, FakeToolPort]:
    etabs = FakeToolPort(
        "etabs", ids, clock, reconcile_tools=("etabs_write",), unreleased={"etabs_write": "lane draft"}
    )
    revit = FakeToolPort(
        "revit", ids, clock, reconcile_tools=("revit_write",), unreleased={"revit_write": "lane draft"}
    )
    routed = RoutedToolPort(
        {
            "etabs": (etabs, frozenset({"etabs_read", "etabs_write"})),
            "revit": (revit, frozenset({"revit_read", "revit_write"})),
        }
    )
    return routed, etabs, revit


def _host_rig(ids: IdSource, clock: Clock) -> tuple[RoutedHostPort, FakeHostPort, FakeHostPort]:
    etabs = FakeHostPort("etabs", ids, clock, epoch=7)
    revit = FakeHostPort("revit", ids, clock, epoch=9)
    routed = RoutedHostPort(
        {"etabs": (etabs, "etabs"), "revit": (revit, "revit")},
        {"tower": "etabs", "hall": "revit"},
    )
    return routed, etabs, revit


def test_each_tool_served_only_by_its_section(ids: IdSource, clock: Clock) -> None:
    """Each tool reaches only its own section's port; the unreleased tools are the union."""
    routed, etabs, revit = _tool_rig(ids, clock)

    async def body() -> None:
        assert (await routed.describe("etabs_read")).host_key == "etabs"
        assert (await routed.describe("revit_read")).host_key == "revit"
        read_back = await routed.read_back("etabs_write", {"model": "tower"})
        assert read_back is etabs.read_back_result
        preview = await routed.preview("revit_write", {"model": "hall"})
        assert preview.items[0].id == "revit_write"
        assert routed.supports_reconcile("etabs_write") is True
        assert routed.supports_reconcile("revit_read") is False
        outcome = await routed.reconcile("revit_write", {"model": "hall"}, "op-1")
        assert outcome is revit.reconciliation
        assert routed.unreleased_tools() == {"etabs_write": "lane draft", "revit_write": "lane draft"}
        assert etabs.calls[0] == ("describe", "etabs_read")
        assert ("read_back", "etabs_write", {"model": "tower"}) in etabs.calls
        assert ("describe", "revit_read") in revit.calls
        assert ("reconcile", "revit_write", {"model": "hall"}, "op-1") in revit.calls

    anyio.run(body)
    assert [call[0] for call in etabs.calls] == ["describe", "read_back", "supports_reconcile", "unreleased_tools"]
    assert [call[0] for call in revit.calls] == [
        "describe",
        "preview",
        "supports_reconcile",
        "reconcile",
        "unreleased_tools",
    ]


def test_call_reaches_only_the_serving_section(ids: IdSource, clock: Clock) -> None:
    """A call goes to the one section serving the tool, with its arguments unchanged."""
    routed, etabs, revit = _tool_rig(ids, clock)
    args: dict[str, JsonValue] = {"model": "tower", "value": 3}

    async def body() -> None:
        envelope = await routed.call("etabs_write", args, op_id="op-9", model="tower")
        assert isinstance(envelope, SuccessEnvelope)
        assert envelope.summary == {"tool": "etabs_write"}

    anyio.run(body)
    assert etabs.calls == [("call", "etabs_write", args, "op-9", "tower", {})]
    assert etabs.calls[0][2] is args
    assert revit.calls == []


def test_call_passes_approved_and_every_argument_through(ids: IdSource, clock: Clock) -> None:
    """`approved` and any other extra keyword reach the section's port exactly as given."""
    routed, etabs, revit = _tool_rig(ids, clock)
    args = {"model": "hall"}

    async def body() -> None:
        await routed.call("revit_write", args, op_id="op-2", model="hall", approved=True, trace="t-1")
        await routed.call("revit_write", args, op_id="op-3", model="hall", approved=False)

    anyio.run(body)
    assert revit.calls == [
        ("call", "revit_write", args, "op-2", "hall", {"approved": True, "trace": "t-1"}),
        ("call", "revit_write", args, "op-3", "hall", {"approved": False}),
    ]
    assert etabs.calls == []


def test_unknown_tool_refused_with_nothing_sent(ids: IdSource, clock: Clock) -> None:
    """An unserved tool is `INVALID_ARGUMENT` on `tool` for every method, and no section is called."""
    routed, etabs, revit = _tool_rig(ids, clock)

    async def body() -> None:
        attempts = [
            routed.describe("nope"),
            routed.call("nope", {}, op_id="op-x", model=None),
            routed.preview("nope", {}),
            routed.reconcile("nope", {}, "op-x"),
            routed.read_back("nope", {}),
        ]
        for attempt in attempts:
            with pytest.raises(ContractError) as raised:
                await attempt
            assert raised.value.detail.code is ErrorCode.INVALID_ARGUMENT
            assert raised.value.detail.field == "tool"
        assert routed.supports_reconcile("nope") is False

    anyio.run(body)
    assert etabs.calls == []
    assert revit.calls == []


def test_tool_served_by_two_sections_refused_at_construction(ids: IdSource, clock: Clock) -> None:
    """A tool listed by two sections raises `ValueError` naming the tool and both sections."""
    first = FakeToolPort("etabs", ids, clock)
    second = FakeToolPort("revit", ids, clock)
    with pytest.raises(ValueError, match="shared_tool") as raised:
        RoutedToolPort(
            {
                "etabs": (first, frozenset({"shared_tool", "etabs_read"})),
                "revit": (second, frozenset({"shared_tool", "revit_read"})),
            }
        )
    message = str(raised.value)
    assert "shared_tool" in message
    assert "etabs" in message
    assert "revit" in message


def test_failure_from_one_section_propagates_unchanged(ids: IdSource, clock: Clock) -> None:
    """An exception and a failure envelope come back unchanged, with no call on the other section."""
    routed, etabs, revit = _tool_rig(ids, clock)
    sentinel = RuntimeError("section boom")
    etabs.call_error = sentinel

    async def raising() -> None:
        with pytest.raises(RuntimeError) as raised:
            await routed.call("etabs_write", {}, op_id="op-f", model="tower")
        assert raised.value is sentinel

    anyio.run(raising)
    assert revit.calls == []

    routed, etabs, revit = _tool_rig(ids, clock)
    failure: FailureEnvelope = make_failure(ContractError(ErrorCode.HOST_ERROR, "host said no", retryable=False))
    etabs.call_envelope = failure

    async def failing() -> None:
        envelope = await routed.call("etabs_write", {}, op_id="op-f2", model="tower")
        assert envelope is failure
        assert isinstance(envelope, FailureEnvelope)

    anyio.run(failing)
    assert revit.calls == []


def test_host_keyed_calls_route_by_host_key(ids: IdSource, clock: Clock) -> None:
    """`acquire`, `release`, `session_epoch` and `started_instances` go to the section with the host key."""
    routed, etabs, revit = _host_rig(ids, clock)
    revit_lease = HostLease(host_key="revit", lease_id="revit-lease-1")

    async def body() -> None:
        lease = await routed.acquire("etabs")
        assert lease == HostLease(host_key="etabs", lease_id="etabs-lease")
        await routed.release(revit_lease)
        assert routed.session_epoch("etabs") == 7
        assert routed.session_epoch("revit") == 9
        assert await routed.started_instances("revit") == revit.started

    anyio.run(body)
    assert etabs.calls == [("acquire", "etabs"), ("session_epoch", "etabs")]
    assert revit.calls == [
        ("release", revit_lease),
        ("session_epoch", "revit"),
        ("started_instances", "revit"),
    ]


def test_close_started_reaches_only_the_owning_section(ids: IdSource, clock: Clock) -> None:
    """`close_started("etabs", ...)` reaches the etabs section, never the revit one."""
    routed, etabs, revit = _host_rig(ids, clock)

    async def body() -> None:
        await routed.close_started("etabs", etabs.started)

    anyio.run(body)
    assert etabs.calls == [("close_started", "etabs", etabs.started)]
    assert revit.calls == []


def test_duplicate_host_key_and_unknown_model_section_refused(ids: IdSource, clock: Clock) -> None:
    """Two sections with one `host_key`, or a model routed to no section, are refused at construction."""
    first = FakeHostPort("etabs", ids, clock)
    second = FakeHostPort("revit", ids, clock)
    with pytest.raises(ValueError, match="same-host") as duplicate:
        RoutedHostPort({"etabs": (first, "same-host"), "revit": (second, "same-host")}, {})
    assert "same-host" in str(duplicate.value)
    assert "etabs" in str(duplicate.value)
    assert "revit" in str(duplicate.value)

    with pytest.raises(ValueError, match="tower") as unrouted:
        RoutedHostPort({"etabs": (first, "etabs")}, {"tower": "sap"})
    assert "tower" in str(unrouted.value)
    assert "sap" in str(unrouted.value)


def test_unknown_host_key_refused_with_nothing_sent(ids: IdSource, clock: Clock) -> None:
    """An unknown host key is `NOT_FOUND` on `host_key`, and no section is called."""
    routed, etabs, revit = _host_rig(ids, clock)

    async def body() -> None:
        with pytest.raises(ContractError) as acquired:
            await routed.acquire("sap")
        assert acquired.value.detail.code is ErrorCode.NOT_FOUND
        assert acquired.value.detail.field == "host_key"
        with pytest.raises(ContractError) as released:
            await routed.release(HostLease(host_key="sap", lease_id="sap-lease"))
        assert released.value.detail.code is ErrorCode.NOT_FOUND
        with pytest.raises(ContractError):
            await routed.close_started("sap", [])
        with pytest.raises(ContractError):
            routed.session_epoch("sap")

    anyio.run(body)
    assert etabs.calls == []
    assert revit.calls == []


def test_model_keyed_calls_route_to_the_mapped_section(ids: IdSource, clock: Clock) -> None:
    """Every model-keyed method for a mapped model reaches only its section."""
    routed, etabs, revit = _host_rig(ids, clock)
    saved = SavedModel(
        model_id=new_model_id(ids), revision=1, fingerprint="fp1", file_sha256="b" * 64, file_name="tower.edb"
    )

    async def body() -> None:
        assert await routed.locate("tower") is etabs.instance
        assert await routed.model_state("tower", "etabs-instance") is etabs.state
        assert isinstance(await routed.check_model("tower"), SuccessEnvelope)
        assert (await routed.save("tower", "checkpoint")).file_name == "tower.edb"
        assert await routed.read_units("tower", "etabs-instance") is etabs.units
        assert await routed.working_copy("tower", Path("copies")) == "tower@copy"
        assert await routed.restore("tower", saved) is etabs.instance
        assert routed.model_files("tower") == (Path("tower.edb"),)
        assert await routed.locate("hall") is revit.instance

    anyio.run(body)
    assert [call[0] for call in etabs.calls] == [
        "locate",
        "model_state",
        "check_model",
        "save",
        "read_units",
        "working_copy",
        "restore",
        "model_files",
    ]
    assert revit.calls == [("locate", "hall")]


def test_unmapped_model_raises_gap_with_no_section_called(ids: IdSource, clock: Clock) -> None:
    """An unmapped model is a `NotImplementedGap` naming the model and the proposal; nothing is sent."""
    routed, etabs, revit = _host_rig(ids, clock)
    saved = SavedModel(
        model_id=new_model_id(ids), revision=1, fingerprint="fp1", file_sha256="b" * 64, file_name="mystery.edb"
    )

    async def body() -> None:
        attempts = [
            routed.locate("mystery"),
            routed.model_state("mystery", "i-1"),
            routed.check_model("mystery"),
            routed.save("mystery", "checkpoint"),
            routed.read_units("mystery", "i-1"),
            routed.working_copy("mystery", Path("copies")),
            routed.restore("mystery", saved),
        ]
        for attempt in attempts:
            with pytest.raises(NotImplementedGap) as raised:
                await attempt
            assert "mystery" in raised.value.message
            assert "docs/build/proposals/multi-server-runs.md" in raised.value.message
        with pytest.raises(NotImplementedGap):
            routed.model_files("mystery")

    anyio.run(body)
    assert etabs.calls == []
    assert revit.calls == []


def test_preflight_concatenates_both_sections(ids: IdSource, clock: Clock) -> None:
    """`preflight` calls every section with the same `min_builds` and concatenates in section order."""
    routed, etabs, revit = _host_rig(ids, clock)
    min_builds = {"etabs-mcp": "build-1", "revit-mcp": "build-2"}

    async def body() -> None:
        checks = await routed.preflight(min_builds)
        assert [check.server for check in checks] == ["etabs", "revit"]

    anyio.run(body)
    assert etabs.calls == [("preflight", min_builds)]
    assert revit.calls == [("preflight", min_builds)]


def _two_section_config() -> ServersConfig:
    """Two minimal generic-mcp sections over the Python interpreter (no host program, no launcher)."""

    def section(host_key: str) -> dict[str, Any]:
        return {
            "adapter": "generic-mcp",
            "command": sys.executable,
            "args": [str(FAKE / "server.py")],
            "client_grace_s": 5,
            "max_restarts_per_run": 1,
            "shutdown_grace_s": 5,
            "build": {"version": "0.1.0"},
            "host_key": host_key,
            "profile": "test_fake",
            "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
        }

    return ServersConfig.model_validate({"servers": {"etabs": section("etabs"), "revit": section("revit")}})


def test_two_generic_sections_refused_at_config() -> None:
    """Lane 18 run 2: two sections of one adapter are a `ConfigError` on the later section's `adapter`."""
    with pytest.raises(ConfigError) as raised:
        _two_section_config()
    assert raised.value.key == "servers.revit.adapter"
    assert "two sections of one adapter in one run are not specified" in str(raised.value)


def test_two_generic_sections_one_disabled_are_accepted_at_config() -> None:
    """D2: a switched-off section is left out as if absent, so it cannot make the enabled one a duplicate."""

    def section(host_key: str, **extra: Any) -> dict[str, Any]:
        return {
            "adapter": "generic-mcp",
            "command": sys.executable,
            "args": [str(FAKE / "server.py")],
            "client_grace_s": 5,
            "max_restarts_per_run": 1,
            "shutdown_grace_s": 5,
            "build": {"version": "0.1.0"},
            "host_key": host_key,
            "profile": "test_fake",
            "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
            **extra,
        }

    validated = ServersConfig.model_validate(
        {"servers": {"test": section("test"), "other": section("other", enabled=False)}}
    )
    assert validated.servers["other"].enabled is False
    assert validated.servers["test"].enabled is True


def _one_section_config() -> ServersConfig:
    """One minimal generic-mcp section over the generic fake (the single-section path of `build_ports`)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(FAKE / "server.py")],
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def test_build_ports_single_section_keeps_single_path_types(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lane 18 option A pin: one section returns exactly today's single-path objects, never the routed ports.

    The recorded `ServerManager.call` sequence of a describe and a refused unprofiled call is unchanged
    (nothing sent), and the manager holds only the one section.
    """
    from eng_harness.adapters.generic_mcp._hostport import GenericSessionHostPort

    text = (FAKE / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    workspace = Workspace(root=tmp_path / "ws-build", classification=LocationClass.LOCAL)
    ports = build_ports(_one_section_config(), workspace, store, run_dir, clock, ids, lock_dir=tmp_path / "locks")
    assert type(ports.tool_port) is adapters._LazyGenericToolPort
    assert isinstance(ports.host_port, GenericSessionHostPort)
    assert not isinstance(cast(object, ports.tool_port), RoutedToolPort)
    assert not isinstance(cast(object, ports.host_port), RoutedHostPort)
    assert ports._children == ()
    assert list(ports.servers._config.servers) == ["test"]

    async def body() -> None:
        sent: list[str] = []
        send = ports.servers.call

        async def record(server: str, role: str, name: str, arguments: Any, effect: Any) -> Any:
            sent.append(name)
            return await send(server, role, name, arguments, effect)

        monkeypatch.setattr(ports.servers, "call", record)
        async with ports:
            info = await ports.tool_port.describe("test_list_entities")
            assert (info.name, info.host_key) == ("test_list_entities", "test")
            with pytest.raises(ContractError):
                await ports.tool_port.call("test_delete_everything", {}, op_id="op-x", model=None)
        assert sent == []

    anyio.run(body)


def _one_disabled_section_config() -> ServersConfig:
    """`_one_section_config` with its only section switched off."""
    config = _one_section_config()
    section = config.servers["test"].model_copy(update={"enabled": False})
    return config.model_copy(update={"servers": {"test": section}})


def test_build_ports_leaves_a_disabled_section_out_of_the_run(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2: `enabled = false` is left out as if absent: the enabled section alone wires the run (single path,
    no routed ports), and the manager holds only it."""
    from eng_harness.adapters.generic_mcp._hostport import GenericSessionHostPort

    text = (FAKE / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    config = _one_section_config()
    other = config.servers["test"].model_copy(update={"enabled": False, "host_key": "other"})
    config = config.model_copy(update={"servers": {"test": config.servers["test"], "other": other}})
    workspace = Workspace(root=tmp_path / "ws-build", classification=LocationClass.LOCAL)
    ports = build_ports(
        config, workspace, store, run_dir, clock, ids, lock_dir=tmp_path / "locks", files={"plan": Path("plan.dxf")}
    )
    assert isinstance(ports.host_port, GenericSessionHostPort)
    assert not isinstance(cast(object, ports.tool_port), RoutedToolPort)
    assert list(ports.servers._config.servers) == ["test"]


def test_build_ports_refuses_a_run_whose_models_route_only_to_a_disabled_section(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
) -> None:
    """D2: models routed only to a switched-off section get today's claimed-by-none refusal; with no files
    the refusal names the switch."""
    workspace = Workspace(root=tmp_path / "ws-build", classification=LocationClass.LOCAL)
    with pytest.raises(ConfigError) as unclaimed:
        build_ports(
            _one_disabled_section_config(),
            workspace,
            store,
            run_dir,
            clock,
            ids,
            lock_dir=tmp_path / "locks",
            files={"plan": Path("plan.dxf")},
        )
    assert unclaimed.value.key == "files.plan"
    assert "claimed by 0 server sections (none)" in str(unclaimed.value)
    with pytest.raises(ConfigError, match="no server section is enabled"):
        build_ports(_one_disabled_section_config(), workspace, store, run_dir, clock, ids, lock_dir=tmp_path / "locks")


def _section(adapter: str, product: str = "") -> ServerConfig:
    return cast(ServerConfig, SimpleNamespace(adapter=adapter, product=product))


def test_adapter_extensions_table() -> None:
    """Lane 18: each adapter claims its model extensions; generic-mcp claims its profile's session extensions."""
    assert adapter_extensions("etabs-mcp") == frozenset({".edb"})
    assert adapter_extensions("safe-mcp") == frozenset({".fdb"})
    assert adapter_extensions("sap2000-mcp") == frozenset({".sdb"})
    assert adapter_extensions("revit-mcp") == frozenset({".rvt"})
    assert adapter_extensions("idea-statica-mcp") == frozenset({".ideacon"})
    assert adapter_extensions("sasaah-csi-mcp", "ETABS") == frozenset({".edb"})
    assert adapter_extensions("sasaah-csi-mcp", "SAFE") == frozenset({".fdb"})
    assert adapter_extensions("sasaah-csi-mcp", "SAP2000") == frozenset({".sdb"})
    assert adapter_extensions("sasaah-revit-mcp", "Revit") == frozenset({".rvt"})
    assert adapter_extensions("sasaah-idea-mcp", "IDEA") == frozenset({".ideacon"})
    assert adapter_extensions("generic-mcp") == frozenset()
    profile = load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")
    assert adapter_extensions("generic-mcp", profile=profile) == frozenset({".dxf", ".dwg"})
    assert adapter_extensions("no-such-adapter") == frozenset()


def test_route_models_by_extension_case_insensitively() -> None:
    """Lane 18: the one section claiming a file's extension owns the model, whatever the extension's case."""
    servers = {"etabs_mcp": _section("etabs-mcp", "ETABS"), "safe": _section("safe-mcp", "SAFE")}
    files = {"tower": Path("tower.EDB"), "footing": Path("footing.Fdb")}
    assert route_models(files, servers, {}, {}) == {"tower": "etabs_mcp", "footing": "safe"}


def test_route_models_generic_by_profile_extensions() -> None:
    """Lane 18: a generic-mcp section claims its profile's native and import extensions."""
    profile = load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")
    servers = {"dxf": _section("generic-mcp"), "safe": _section("safe-mcp", "SAFE")}
    routed = route_models({"plan": Path("plan.DXF"), "old": Path("old.dwg")}, servers, {}, {"dxf": profile})
    assert routed == {"plan": "dxf", "old": "dxf"}


def test_route_models_override_wins_over_extension() -> None:
    """Lane 18: `[model_servers]` names the section even when the extension claims another (or none)."""
    servers = {"etabs_mcp": _section("etabs-mcp", "ETABS"), "safe": _section("safe-mcp", "SAFE")}
    routed = route_models(
        {"tower": Path("tower.EDB"), "odd": Path("odd.bin")},
        servers,
        {"tower": "safe", "odd": "etabs_mcp"},
        {},
    )
    assert routed == {"tower": "safe", "odd": "etabs_mcp"}


def test_route_models_zero_or_several_claimants_refused() -> None:
    """Lane 18: no claimant or two claimants is a `ConfigError` on `files.<key>`; nothing is guessed."""
    servers = {"etabs_mcp": _section("etabs-mcp", "ETABS"), "csi": _section("sasaah-csi-mcp", "ETABS")}
    with pytest.raises(ConfigError) as unclaimed:
        route_models({"mystery": Path("mystery.xyz")}, servers, {}, {})
    assert unclaimed.value.key == "files.mystery"
    with pytest.raises(ConfigError) as ambiguous:
        route_models({"tower": Path("tower.edb")}, servers, {}, {})
    assert ambiguous.value.key == "files.tower"
    assert "etabs_mcp" in str(ambiguous.value)
    assert "csi" in str(ambiguous.value)
    with pytest.raises(ConfigError) as unknown_override:
        route_models({"tower": Path("tower.edb")}, servers, {"tower": "sap"}, {})
    assert unknown_override.value.key == "files.tower"


def test_routed_preflight_refuses_ambiguous_min_builds_before_any_child(ids: IdSource, clock: Clock) -> None:
    """Blocker 4: with `servers=...`, an ambiguous `min_builds` key is refused with zero child calls.

    The key `etabs_mcp` matches section `etabs_mcp` (a safe-mcp section) by name and section
    `other` (an etabs-mcp section) by adapter, under `-`/`_` normalization.
    """
    first = FakeHostPort("safe", ids, clock)
    second = FakeHostPort("etabs", ids, clock)
    servers = {"etabs_mcp": _section("safe-mcp", "SAFE"), "other": _section("etabs-mcp", "ETABS")}
    routed = RoutedHostPort(
        {"etabs_mcp": (first, "safe"), "other": (second, "etabs")},
        {},
        servers=servers,
    )

    async def body() -> None:
        with pytest.raises(ConfigError) as raised:
            await routed.preflight({"etabs_mcp": "1"})
        assert raised.value.key == "min_server_builds.etabs_mcp"

    anyio.run(body)
    assert first.calls == []
    assert second.calls == []


class RecordingLauncher:
    """The platform launcher that remembers every process it started, in order."""

    def __init__(self) -> None:
        self.started: list[LaunchedProcess] = []
        self.specs: list[LaunchSpec] = []
        self._inner = platform_launcher(platform_inspector())

    def start(self, spec: LaunchSpec) -> LaunchedProcess:
        """Start `spec` through the platform launcher and record the result."""
        process = self._inner.start(spec)
        self.started.append(process)
        self.specs.append(spec)
        return process


def _ambiguous_min_builds_config(tmp_path: Path, model_servers: Mapping[str, str] | None = None) -> ServersConfig:
    """Section `etabs_mcp` (adapter safe-mcp) beside section `other` (adapter etabs-mcp), so the
    `min_builds` key `etabs_mcp` matches both sections. Mirrors the multi-section workflow fakes'
    section shapes (safe-mcp carries `--include-unverified`; both pins carry a non-empty version)."""
    pin = {"server_commit": "9" * 40, "uv_lock_sha256": "8" * 64, "version": "0.1.0"}
    safe_section: dict[str, Any] = {
        "adapter": "safe-mcp",
        "command": sys.executable,
        "args": [
            str(FAKE.parent / "safe_mcp" / "server.py"),
            "--toolsets",
            "core,read,file,define,edit,loads,analysis,results,tables",
            "--host-mode",
            "launch",
            "--timeout-fast",
            "5",
            "--timeout-normal",
            "30",
            "--timeout-long",
            "60",
            "--include-unverified",
            "--workspace",
            str(tmp_path),
            "--plans-dir",
            str(tmp_path),
        ],
        "audit_log": False,
        "client_grace_s": 5,
        "build": pin,
        "host_key": "safe",
        "product": "SAFE",
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }
    etabs_section: dict[str, Any] = {
        "adapter": "etabs-mcp",
        "command": sys.executable,
        "args": [
            str(FAKE.parent / "etabs_mcp" / "server.py"),
            "--timeout-fast",
            "10",
            "--timeout-normal",
            "60",
            "--timeout-long",
            "7200",
            "--toolsets",
            "core,read,results,file,define,edit,loads,analysis,tables,host_design",
            "--host-mode",
            "attach",
            "--host-instance",
            "4242",
        ],
        "audit_log": False,
        "client_grace_s": 5,
        "build": pin,
        "host_key": "etabs",
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }
    return ServersConfig.model_validate(
        {
            "servers": {"etabs_mcp": safe_section, "other": etabs_section},
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
            "model_servers": dict(model_servers or {}),
        }
    )


def test_build_ports_preflight_refuses_ambiguous_min_builds_before_any_child(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
) -> None:
    """Blocker 4 through the real `build_ports`: a `min_builds` key matching two sections is a
    `ConfigError` on `min_server_builds.etabs_mcp` before any child host port is called (each
    child's single-section manager would never see the ambiguity on its own). No child `preflight`
    is stubbed: the refusal must happen in the routed port, with zero server launches."""
    workspace = Workspace(root=tmp_path / "ws-ambiguous", classification=LocationClass.LOCAL)
    launcher = RecordingLauncher()
    ports = build_ports(
        _ambiguous_min_builds_config(tmp_path),
        workspace,
        store,
        run_dir,
        clock,
        ids,
        launcher=launcher,
        lock_dir=tmp_path / "locks",
        files={},
    )
    assert isinstance(ports.host_port, RoutedHostPort)

    async def body() -> None:
        async with ports:
            with pytest.raises(ConfigError) as raised:
                await ports.host_port.preflight({"etabs_mcp": "1"})
            assert raised.value.key == "min_server_builds.etabs_mcp"

    anyio.run(body)
    assert launcher.started == []


def test_route_models_copy_key_falls_back_to_base_model_server() -> None:
    """Observation 2: a `tower@copy` key matches `[model_servers]` under its base name `tower`.

    The base override wins over the extension claimant (`etabs_mcp` claims `.edb`, the override
    names `safe`), and an explicit `tower@copy` entry still wins over the base entry.
    """
    servers = {"etabs_mcp": _section("etabs-mcp", "ETABS"), "safe": _section("safe-mcp", "SAFE")}
    routed = route_models({"tower@copy": Path("tower.edb")}, servers, {"tower": "safe"}, {})
    assert routed == {"tower@copy": "safe"}
    explicit = route_models(
        {"tower@copy": Path("tower.edb")},
        servers,
        {"tower@copy": "etabs_mcp", "tower": "safe"},
        {},
    )
    assert explicit == {"tower@copy": "etabs_mcp"}


def test_multi_ports_copy_key_never_synthesizes_double_copy(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
) -> None:
    """Observation 2 in `_multi_ports`: an explicit `tower@copy` file key is preserved as-is and
    never synthesizes a `tower@copy@copy` model route."""
    workspace = Workspace(root=tmp_path / "ws-copy", classification=LocationClass.LOCAL)
    ports = build_ports(
        _ambiguous_min_builds_config(tmp_path, model_servers={"tower": "other"}),
        workspace,
        store,
        run_dir,
        clock,
        ids,
        lock_dir=tmp_path / "locks",
        files={"tower@copy": Path("tower.edb")},
    )
    assert isinstance(ports.host_port, RoutedHostPort)
    model_sections = ports.host_port._model_sections
    assert model_sections == {"tower@copy": "other"}
    assert "tower@copy@copy" not in model_sections


def test_multi_ports_explicit_copy_override_wins_over_synthesized_default(
    tmp_path: Path,
    store: ResultStore,
    run_dir: Path,
    clock: Clock,
    ids: IdSource,
) -> None:
    """Observation 2 in `_multi_ports`: with both `tower` and an explicit `tower@copy` in `files`,
    the synthesized `tower@copy` default (from `tower`) must not overwrite the explicit
    `[model_servers]` routing of `tower@copy`."""
    workspace = Workspace(root=tmp_path / "ws-copy-override", classification=LocationClass.LOCAL)
    ports = build_ports(
        _ambiguous_min_builds_config(tmp_path, model_servers={"tower": "other", "tower@copy": "etabs_mcp"}),
        workspace,
        store,
        run_dir,
        clock,
        ids,
        lock_dir=tmp_path / "locks",
        files={"tower": Path("tower.edb"), "tower@copy": Path("tower.edb")},
    )
    assert isinstance(ports.host_port, RoutedHostPort)
    assert ports.host_port._model_sections == {"tower": "other", "tower@copy": "etabs_mcp"}
    assert "tower@copy@copy" not in ports.host_port._model_sections
    assert ports.host_port.model_files("tower") == (Path("tower.edb").resolve(),)
    assert ports.host_port.model_files("tower@copy") == (Path("tower.edb").resolve(),)
    with pytest.raises(NotImplementedGap):
        ports.host_port.model_files("tower@copy@copy")
