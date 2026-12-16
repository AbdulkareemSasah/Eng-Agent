"""MCP session over the harness process transport (plan 0002 T5; spec 0002 AC8, AC11, AC12, sections 4.3.2 to 4.3.5).

The synthetic Sasaah CSI fake runs as a real process started by the harness launcher. A second, tiny test-double
server (below) serves a paginated tool list, records its arguments and, by environment variables, can ignore the end
of its standard input, exit before the handshake, never answer the handshake, or fail or stall `csi_attach`.
"""

import json
import logging
import os
import signal
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace
from helpers.server_wrapper import server_wrapper

from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.csi import csi_allowlist
from eng_harness.engine._hostsafety import check_servers
from eng_harness.errors import HarnessCode, RunRefused, ToolFailed
from eng_harness.servers import CallEffect, ConfigError, ServerManager, ServersConfig
from eng_harness.servers._buildcheck import BuildExpectation, tool_list_fingerprint
from eng_harness.servers._hostlock import HostLocks
from eng_harness.servers._launcher import JobPolicy, LaunchedProcess, LaunchSpec, ProcessLauncher
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import KILLED_EXIT_CODE, ProcessIdentity

ConfigFactory = Callable[..., ServersConfig]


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


PAGED = """
import json, os, sys, time
import anyio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

json.dump(sys.argv[1:], open("argv.json", "w"))
if os.environ.get("EXIT_FIRST") and not os.path.exists("started.marker"):
    open("started.marker", "w").close()
    sys.exit(3)  # the first start ends before the handshake
if os.environ.get("NO_HANDSHAKE"):
    time.sleep(120)
NAMES = ["tool_%d" % n for n in range(5)]


async def on_list(ctx, params):
    start = int(params.cursor) if params and params.cursor else 0
    tools = [types.Tool(name=n, input_schema={"type": "object"}) for n in NAMES[start : start + 2]]
    more = str(start + 2) if start + 2 < len(NAMES) else None
    return types.ListToolsResult(tools=tools, next_cursor=more)


async def on_call(ctx, params):
    if params.name == "csi_attach":
        mode = os.environ.get("ATTACH")
        if mode == "stall":
            await anyio.sleep(120)
        if mode == "raise":
            raise RuntimeError("attach refused")
        if mode == "error":
            return types.CallToolResult(content=[types.TextContent(type="text", text="{}")], is_error=True)
    return types.CallToolResult(content=[types.TextContent(type="text", text="{}")])


async def main():
    server = Server("paged", on_list_tools=on_list, on_call_tool=on_call)
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())
    if os.environ.get("IGNORE_EOF"):
        open("eof.marker", "w").close()  # the end of the standard input reached the server
        time.sleep(120)


anyio.run(main)
"""


def _paged(tmp_path: Path) -> Path:
    path = tmp_path / "paged_server.py"
    path.write_text(PAGED)
    return path


def _run(
    tmp_path: Path,
    config: ServersConfig,
    launcher: RecordingLauncher,
    body: Callable[[ServerManager], Any],
    check: Mapping[str, BuildExpectation] | None = None,
) -> None:
    async def scenario() -> None:
        async with ServerManager(config, tmp_path / "run", launcher=launcher, check=check) as manager:
            await body(manager)

    anyio.run(scenario)


def _text(result: Any) -> dict[str, Any]:
    assert len(result.content) == 1
    body: dict[str, Any] = json.loads(result.content[0].text)
    return body


def _arm(control: Path, *faults: dict[str, Any]) -> None:
    control.write_text(json.dumps({"faults": list(faults), "seed": {}}))


@pytest.fixture
def launcher() -> RecordingLauncher:
    """A recording platform launcher."""
    return RecordingLauncher()


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LaunchedProcess]:
    """A host-program stand-in in a session of its own, as a host started by the Sasaah server is."""
    spec = LaunchSpec(
        argv=[sys.executable, "-c", "import time; time.sleep(120)"],
        env=dict(os.environ),
        cwd=tmp_path,
        stderr_path=tmp_path / "host.stderr.log",
        job=JobPolicy.SERVER,
    )
    process = platform_launcher(platform_inspector()).start(spec)
    yield process
    process.terminate_job()
    process.wait(10)
    process.close()


def test_start_list_call(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    schemas = json.loads((Path(__file__).resolve().parents[2] / "fakes" / "sasaah_csi" / "schemas.json").read_text())
    expected = {tool["name"] for tool in schemas["tools"]}

    async def body(manager: ServerManager) -> None:
        tools = await manager.list_tools("csi", "main")
        assert {tool.name for tool in tools} == expected
        info = manager.server_info("csi", "main")
        assert info is not None
        assert info.name == "sasaah-csi-fake"
        result = await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        assert result.is_error is False
        assert _text(result)["read_only"] is False

    _run(tmp_path, make_config(), launcher, body)
    assert len(launcher.started) == 1


def test_list_reads_every_page(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    async def body(manager: ServerManager) -> None:
        assert [t.name for t in await manager.list_tools("csi", "main")] == [f"tool_{n}" for n in range(5)]

    _run(tmp_path, make_config(_paged(tmp_path)), launcher, body)


def test_launch_arguments(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.list_tools("csi", "long")

    config = make_config(_paged(tmp_path), call_timeout_s=42)
    _run(tmp_path, config, launcher, body)
    run_dir = tmp_path / "run"
    argv = json.loads((run_dir / "argv.json").read_text())
    audit = run_dir / "servers" / "csi-long-audit.jsonl"
    assert argv == ["--call-timeout-sec", "42", "--audit-log", str(audit)]
    assert launcher.specs[0].stderr_path == run_dir / "servers" / "csi-long.stderr.log"
    assert launcher.specs[0].cwd == run_dir
    assert "SASAAH_CSI_FAKE_CONTROL" in launcher.specs[0].env


def test_crash_restart(
    tmp_path: Path,
    make_config: ConfigFactory,
    launcher: RecordingLauncher,
    control: Path,
    host: LaunchedProcess,
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_attach", {"pid": host.pid, "product": "ETABS"}, CallEffect.WRITE)
        manager.bind_instance("csi", pid=host.pid, product="ETABS")
        before = manager.session_epoch("csi")

        _arm(control, {"fault": "crash_during_call", "tool": "csi_list_points"})
        with pytest.raises(ToolFailed) as read_failure:
            await manager.call("csi", "main", "csi_list_points", {}, CallEffect.READ)
        assert read_failure.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
        assert manager.session_epoch("csi") == before + 1

        # The next call restarts the role and re-attaches to the bound instance by process id.
        status = _text(await manager.call("csi", "main", "csi_status", {}, CallEffect.READ))
        assert status["current_target"] == {"product": "ETABS", "pid": host.pid, "launched": False}
        assert manager.session_epoch("csi") == before + 2
        assert len(launcher.started) == 2

    _run(tmp_path, make_config(max_restarts=2), launcher, body)


def test_crash_during_write_is_unknown_outcome(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher, control: Path
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_attach", {"pid": 4242, "product": "ETABS"}, CallEffect.WRITE)
        _arm(control, {"fault": "crash_during_call", "tool": "csi_add_point"})
        with pytest.raises(ToolFailed) as failure:
            await manager.call("csi", "main", "csi_add_point", {"x": 1, "y": 2, "z": 3}, CallEffect.WRITE)
        assert failure.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME

    _run(tmp_path, make_config(), launcher, body)


def test_restart_limit(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher, control: Path) -> None:
    async def crash(manager: ServerManager) -> None:
        _arm(control, {"fault": "crash_during_call", "tool": "csi_list_points"})
        with pytest.raises(ToolFailed):
            await manager.call("csi", "main", "csi_list_points", {}, CallEffect.READ)

    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        await crash(manager)
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)  # the one restart
        await crash(manager)
        with pytest.raises(ToolFailed) as failure:  # beyond max_restarts_per_run: nothing is started, nothing sent
            await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        assert failure.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
        assert len(launcher.started) == 2

    _run(tmp_path, make_config(max_restarts=1), launcher, body)


def test_crash_between_calls_restarts_before_next_call(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        before = manager.session_epoch("csi")
        launcher.started[0].terminate_job()  # Windows has no SIGKILL; ending the job is the crash
        assert launcher.started[0].wait(10) is not None
        result = await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        assert result.is_error is False
        assert manager.session_epoch("csi") == before + 2

    _run(tmp_path, make_config(), launcher, body)


def test_backstop_timeout_restarts_role(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher, control: Path
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_attach", {"pid": 4242, "product": "ETABS"}, CallEffect.WRITE)
        before = manager.session_epoch("csi")
        _arm(control, {"fault": "slow_analysis", "tool": "csi_run_analysis", "seconds": 30})
        # The backstop (10 s call timeout + 2 s grace) is the behavior under test and the fake sleeps 30 s, so a loaded
        # machine can only make this test slower, not wrong; the assertions do not read a clock. The budget also
        # bounds the restart handshake that follows, which a cold interpreter start must fit inside.
        with pytest.raises(ToolFailed) as failure:
            await manager.call("csi", "main", "csi_run_analysis", {"confirm": True}, CallEffect.WRITE)
        assert failure.value.detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
        assert manager.session_epoch("csi") == before + 1
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)  # a new process serves it
        assert len(launcher.started) == 2

    _run(tmp_path, make_config(call_timeout_s=10, client_grace_s=2), launcher, body)


def test_unknown_server_and_role(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    async def body(manager: ServerManager) -> None:
        for server, role in (("nope", "main"), ("csi", "nope")):
            with pytest.raises(KeyError):
                await manager.call(server, role, "csi_status", {}, CallEffect.READ)

    _run(tmp_path, make_config(), launcher, body)


def test_shutdown_leaves_hosts(
    tmp_path: Path,
    make_config: ConfigFactory,
    launcher: RecordingLauncher,
    host: LaunchedProcess,
) -> None:
    inspector = platform_inspector()
    host_identity = inspector.identity(host.pid)
    assert host_identity is not None

    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_attach", {"pid": host.pid, "product": "ETABS"}, CallEffect.WRITE)
        await manager.call("csi", "long", "csi_status", {}, CallEffect.READ)

    _run(tmp_path, make_config(), launcher, body)
    assert len(launcher.started) == 2
    for process in launcher.started:
        assert process.wait(10) == 0  # each server ended on its own when its session closed
        assert process.job_members() == []
    assert inspector.alive(host_identity)  # no host instance is ended by the shutdown


def test_shutdown_terminates_job_after_grace(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)

    config = make_config(_paged(tmp_path), shutdown_grace_s=1, env={"IGNORE_EOF": "1"})
    _run(tmp_path, config, launcher, body)
    # Order of events, not elapsed time: the server saw the end of its input (the session closed first), ignored it, and
    # only then did the manager end the job.
    assert (tmp_path / "run" / "eof.marker").exists()
    process = launcher.started[0]
    # POSIX reports the kill as -SIGKILL; a Windows job ended by TerminateJobObject exits KILLED_EXIT_CODE (1).
    assert process.wait(10) == (-signal.SIGKILL if sys.platform != "win32" else KILLED_EXIT_CODE)
    assert process.job_members() == []


def _fails_as_not_connected(manager: ServerManager) -> Callable[[], Any]:
    async def attempt() -> None:
        with pytest.raises(ToolFailed) as failure:
            await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        assert failure.value.detail.code is ErrorCode.HOST_NOT_CONNECTED

    return attempt


def test_server_exiting_before_handshake_is_not_connected(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await _fails_as_not_connected(manager)()  # a typed error, not an ExceptionGroup of the task group
        assert manager.server_info("csi", "main") is None
        result = await manager.call("csi", "main", "tool_0", {}, CallEffect.READ)  # the manager stays usable
        assert result.is_error is False
        assert len(launcher.started) == 2

    _run(tmp_path, make_config(_paged(tmp_path), env={"EXIT_FIRST": "1"}), launcher, body)


def test_failing_start_uses_up_a_restart(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        attempt = _fails_as_not_connected(manager)
        await attempt()  # the start
        await attempt()  # beyond max_restarts_per_run: refused, nothing started

    config = make_config(_paged(tmp_path), max_restarts=0, env={"EXIT_FIRST": "1"})
    _run(tmp_path, config, launcher, body)
    assert len(launcher.started) == 1  # the second call hit the restart limit and started nothing


def test_missing_program_is_not_connected(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await _fails_as_not_connected(manager)()
        assert launcher.started == []

    _run(tmp_path, make_config(command=str(tmp_path / "no-such-program")), launcher, body)


def test_handshake_timeout_is_not_connected(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await _fails_as_not_connected(manager)()  # the server never answers; the backstop (4 s) bounds the handshake
        stuck = launcher.started[0]
        assert stuck.wait(10) is not None  # the stuck process was ended, whatever the load delays the end by
        assert stuck.job_members() == []

    # The backstop is the behavior under test and the server never answers, so a larger bound only costs time (P-54).
    config = make_config(_paged(tmp_path), call_timeout_s=3, client_grace_s=1, env={"NO_HANDSHAKE": "1"})
    _run(tmp_path, config, launcher, body)


@pytest.mark.parametrize(
    ("mode", "call_timeout_s", "client_grace_s"),
    # The backstop bounds the handshake as well as the attach. An attach that fails at once leaves the backstop
    # unused, so it is generous and a slow start of the server cannot let the handshake time out first. Only the
    # stalled attach waits for the backstop: 10 s, about five times what a loaded start of the server took (P-54).
    [("error", 30, 30), ("raise", 30, 30), ("stall", 8, 2)],
)
def test_attach_failure_marks_role_down(
    tmp_path: Path,
    make_config: ConfigFactory,
    launcher: RecordingLauncher,
    mode: str,
    call_timeout_s: int,
    client_grace_s: int,
) -> None:
    async def body(manager: ServerManager) -> None:
        manager.bind_instance("csi", pid=4242, product="ETABS")
        before = manager.session_epoch("csi")
        await _fails_as_not_connected(manager)()
        assert manager.server_info("csi", "main") is None  # the role is down, not half-attached
        assert manager.session_epoch("csi") == before + 1
        assert launcher.started[0].job_members() == []

    config = make_config(
        _paged(tmp_path), call_timeout_s=call_timeout_s, client_grace_s=client_grace_s, env={"ATTACH": mode}
    )
    _run(tmp_path, config, launcher, body)


def test_launch_arguments_without_audit_log(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.list_tools("csi", "main")

    _run(tmp_path, make_config(_paged(tmp_path), call_timeout_s=42, audit_log=False), launcher, body)
    assert json.loads((tmp_path / "run" / "argv.json").read_text()) == ["--call-timeout-sec", "42"]


def _checks(*, wrong_fingerprint: bool = False) -> dict[str, BuildExpectation]:
    """The build check of the CSI allowlist for server `csi`; the fingerprint can be made wrong on purpose."""
    expected = csi_allowlist().for_product("ETABS").build_expectation()
    return {"csi": replace(expected, tool_fingerprint="0" * 64) if wrong_fingerprint else expected}


def test_restart_repeats_build_check(
    tmp_path: Path,
    make_config: ConfigFactory,
    launcher: RecordingLauncher,
    control: Path,
    host: LaunchedProcess,
) -> None:
    """AC11: a role's first start runs no check; its restart runs it before the re-attach (a wrong pin shows it)."""

    async def body(manager: ServerManager) -> None:
        # The first start is not checked, although the pinned fingerprint is wrong.
        await manager.call("csi", "main", "csi_attach", {"pid": host.pid, "product": "ETABS"}, CallEffect.WRITE)
        manager.bind_instance("csi", pid=host.pid, product="ETABS")
        _arm(control, {"fault": "crash_during_call", "tool": "csi_list_points"})
        with pytest.raises(ToolFailed):
            await manager.call("csi", "main", "csi_list_points", {}, CallEffect.READ)
        with pytest.raises(ToolFailed) as failure:  # the restart finds the build wrong and does not re-attach
            await manager.call("csi", "main", "csi_status", {}, CallEffect.READ)
        assert failure.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
        assert "build check" in failure.value.detail.message
        assert "fingerprint" in failure.value.detail.message
        assert manager.server_info("csi", "main") is None  # the role is down
        assert len(launcher.started) == 2
        assert launcher.started[1].job_members() == []

    _run(tmp_path, make_config(max_restarts=2), launcher, body, _checks(wrong_fingerprint=True))


def test_restart_with_matching_build_reattaches(
    tmp_path: Path,
    make_config: ConfigFactory,
    launcher: RecordingLauncher,
    control: Path,
    host: LaunchedProcess,
) -> None:
    async def body(manager: ServerManager) -> None:
        await manager.call("csi", "main", "csi_attach", {"pid": host.pid, "product": "ETABS"}, CallEffect.WRITE)
        manager.bind_instance("csi", pid=host.pid, product="ETABS")
        _arm(control, {"fault": "crash_during_call", "tool": "csi_list_points"})
        with pytest.raises(ToolFailed):
            await manager.call("csi", "main", "csi_list_points", {}, CallEffect.READ)
        status = _text(await manager.call("csi", "main", "csi_status", {}, CallEffect.READ))
        assert status["current_target"] == {"product": "ETABS", "pid": host.pid, "launched": False}
        assert len(launcher.started) == 2

    _run(tmp_path, make_config(max_restarts=2), launcher, body, _checks())


def test_preflight_over_the_csi_fake(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    config = make_config()
    commit = config.servers["csi"].build.sasaah_commit
    exe = config.servers["csi"].build.exe_sha256
    assert commit is not None  # the CSI pin always names both (spec 0002 section 4.2)
    assert exe is not None

    async def body(manager: ServerManager) -> None:
        [check] = await manager.preflight({"csi": commit})
        assert check.reason is None
        assert check.ok is True
        assert (check.server, check.build, check.min_build) == ("csi", f"{commit[:12]}+{exe[:12]}", commit)
        assert check.fingerprint == check.expected_fingerprint == csi_allowlist().for_product("ETABS").tool_fingerprint

    _run(tmp_path, config, launcher, body, _checks())


def test_preflight_records_the_full_tool_list_fingerprint(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher, caplog: pytest.LogCaptureFixture
) -> None:
    """Spec 0002 4.3.4 item 4: the fingerprint of every listed tool is recorded for diagnosis."""
    config = make_config()
    logged: list[str] = []

    async def body(manager: ServerManager) -> None:
        await manager.preflight({})
        listed = await manager.list_tools("csi", "main")
        logged.append(tool_list_fingerprint({tool.name: tool.input_schema for tool in listed}))

    with caplog.at_level(logging.INFO, logger="eng_harness.servers._session"):
        _run(tmp_path, config, launcher, body, _checks())
    assert any(logged[0] in record.getMessage() for record in caplog.records)


def test_preflight_reports_each_failure(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        [check] = await manager.preflight({"csi": "e" * 40})  # a minimum that is not a tested build
        assert check.ok is False
        assert check.reason is not None
        assert "minimum" in check.reason

    _run(tmp_path, make_config(), launcher, body, _checks())


def test_preflight_without_a_check_is_not_ok(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        [check] = await manager.preflight({})
        assert check.ok is False
        assert check.reason is not None
        assert "no build check" in check.reason
        assert launcher.started == []  # nothing is started to say so

    _run(tmp_path, make_config(), launcher, body)


def test_preflight_wrong_fingerprint(tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher) -> None:
    async def body(manager: ServerManager) -> None:
        [check] = await manager.preflight({})
        assert check.ok is False
        assert check.reason is not None
        assert "fingerprint" in check.reason
        assert check.fingerprint != check.expected_fingerprint

    _run(tmp_path, make_config(), launcher, body, _checks(wrong_fingerprint=True))


def test_preflight_of_a_server_that_cannot_start(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    async def body(manager: ServerManager) -> None:
        [check] = await manager.preflight({})
        assert check.ok is False
        assert check.reason is not None
        assert "cannot start" in check.reason

    _run(tmp_path, make_config(command=str(tmp_path / "no-such-program")), launcher, body, _checks())


def test_build_mismatch_stops_run(tmp_path: Path) -> None:
    """AC9: preflight uses the real build check, refusing before the run is journaled or any model opens."""
    from fakes.sasaah_csi.wiring import config, rig

    from eng_harness.errors import HarnessCode, RunRefused

    r = rig(tmp_path)
    cfg = config(r.control)
    section = cfg.servers["csi"]
    wrong = section.model_copy(update={"build": section.build.model_copy(update={"exe_sha256": "0" * 64})})
    cfg = cfg.model_copy(update={"servers": {"csi": wrong}})

    async def body() -> None:
        async with r.ports(config=cfg) as p:
            with pytest.raises(RunRefused) as refused:
                await r.engine(p).start(r.request())
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert not (r.run_dir / "journal.sqlite").exists()
            assert r.calls("csi_open_model") == []

    anyio.run(body)


def test_idea_launcher_receives_no_audit_log(tmp_path: Path, launcher: RecordingLauncher) -> None:
    """Spec 0014 AC1: Sasaah ignores unknown arguments, so the argv the launcher receives must carry no audit log.

    The section is the IDEA one (`audit_log = false`, one role `main`); a wrapper program stands in for the server
    executable and starts the paged double, which records the arguments it was started with.
    """
    from eng_harness.servers import ServerConfig

    wrapper = server_wrapper(tmp_path, "sasaah-idea-mcp", _paged(tmp_path), {})
    section = ServerConfig.model_validate(
        {
            "adapter": "sasaah-idea-mcp",
            "command": str(wrapper),
            "args": ["--disable-script"],
            "route": "rest",
            "service_url": "http://127.0.0.1:5000",
            "audit_log": False,
            "client_grace_s": 5,
            "shutdown_grace_s": 5,
            "build": {"sasaah_commit": "a" * 40, "exe_sha256": "b" * 64},
            "host_key": "idea",
            "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 42}},
        }
    )

    async def body(manager: ServerManager) -> None:
        assert len(await manager.list_tools("idea", "main")) == 5

    _run(tmp_path, ServersConfig(servers={"idea": section}), launcher, body)
    expected = ["--disable-script", "--call-timeout-sec", "42", "--service-url", "http://127.0.0.1:5000"]
    assert json.loads((tmp_path / "run" / "argv.json").read_text()) == expected
    assert launcher.specs[0].argv == [str(wrapper), *expected]
    assert not any("audit" in item for item in launcher.specs[0].argv)
    assert not (tmp_path / "run" / "servers" / "idea-main-audit.jsonl").exists()


def test_idea_statica_launcher_receives_argv(tmp_path: Path, launcher: RecordingLauncher) -> None:
    """Plan 0020 T1 (spec 0020 section 4.2): the launcher starts idea-statica-mcp with the argv it builds from the
    section: the toolsets, the route as host mode, the service URL and host instance, the timeouts from args, the run
    folder and the launcher constants. A wrapper program stands in for the server executable (the paged double)."""
    wrapper = server_wrapper(tmp_path, "idea-statica-mcp", _paged(tmp_path), {})
    # The raw section is validated once, by ServersConfig, as the etabs-mcp and safe-mcp tests do: a normalized
    # ServerConfig instance passed back in is validated again, and its standalone pin is then refused.
    config = ServersConfig.model_validate(
        {
            "servers": {
                "idea": {
                    "adapter": "idea-statica-mcp",
                    "command": str(wrapper),
                    "args": ["--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"],
                    "route": "rest",
                    "service_url": "http://127.0.0.1:5000",
                    "host_instance": "24.1",
                    "toolsets": ["core", "file", "read", "edit", "link", "analysis", "results", "define"],
                    "audit_log": False,
                    "client_grace_s": 5,
                    "shutdown_grace_s": 5,
                    "build": {"server_commit": "a" * 40, "uv_lock_sha256": "b" * 64, "version": "0.1.0"},
                    "host_key": "idea",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 42}},
                }
            }
        }
    )

    async def body(manager: ServerManager) -> None:
        assert len(await manager.list_tools("idea", "main")) == 5

    _run(tmp_path, config, launcher, body)
    expected = [
        "--toolsets",
        "core,file,read,edit,link,analysis,results,define",
        "--host-mode",
        "rest",
        "--host-instance",
        "24.1",
        "--service-url",
        "http://127.0.0.1:5000",
        "--timeout-fast",
        "10",
        "--timeout-normal",
        "60",
        "--timeout-long",
        "7200",
        "--workspace",
        str(tmp_path / "run"),
        "--log-level",
        "warning",
        "--include-unverified",
    ]
    assert json.loads((tmp_path / "run" / "argv.json").read_text()) == expected
    assert launcher.specs[0].argv == [str(wrapper), *expected]


def test_safe_build_mismatch_stops_run(tmp_path: Path) -> None:
    """Spec 0008 AC4: a SAFE build/fingerprint mismatch stops the run before journaling or any model open."""
    from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
    from fakes.sasaah_csi.wiring import config, pause, rig

    from eng_harness.basis import StoreBasisPort
    from eng_harness.block import Registry
    from eng_harness.engine import Engine, EnginePorts, EngineSettings
    from eng_harness.errors import HarnessCode, RunRefused
    from eng_harness.ports import RunClass
    from eng_harness.servers import HostProgramConfig

    r = rig(tmp_path)
    r.control.write_text(json.dumps({"faults": [], "seed": {}, "product": "SAFE"}))
    schemas_path = Path(__file__).resolve().parents[2] / "fakes" / "sasaah_csi" / "schemas.json"
    bad_server = tmp_path / "bad_safe_server.py"
    bad_server.write_text(
        "\n".join(
            [
                "import json",
                "from pathlib import Path",
                "import anyio",
                "from mcp import types",
                "from mcp.server import Server",
                "from mcp.server.stdio import stdio_server",
                f"TOOLS = json.loads(Path({str(schemas_path)!r}).read_text())['tools']",
                "async def on_list(ctx, params):",
                "    items = [",
                "        types.Tool(",
                "            name=t['name'],",
                "            input_schema={'type': 'object', 'properties': {'tampered': {'type': 'string'}}}",
                "            if t['name'] == 'csi_results_base_reactions' else t['input_schema'],",
                "        )",
                "        for t in TOOLS",
                "    ]",
                "    return types.ListToolsResult(tools=items)",
                "async def on_call(ctx, params):",
                "    body = {'read_only': False, 'script_enabled': False, 'instances': [], 'current_target': None}",
                "    return types.CallToolResult(content=[types.TextContent(type='text', text=json.dumps(body))])",
                "async def main():",
                "    server = Server('sasaah-csi-fake', on_list_tools=on_list, on_call_tool=on_call)",
                "    async with stdio_server() as (rd, wr):",
                "        await server.run(rd, wr, server.create_initialization_options())",
                "anyio.run(main)",
            ]
        )
    )
    cfg = config(r.control)
    base = cfg.servers["csi"]
    safe_section = base.model_copy(
        update={
            "product": "SAFE",
            "host_key": "csi_safe",
            "args": (str(bad_server), "--disable-script"),
        }
    )
    cfg = cfg.model_copy(
        update={
            "servers": {"csi_safe": safe_section},
            "host_programs": {"safe": HostProgramConfig(executables=("SAFE.exe",))},
        }
    )
    flow = replace(pause, min_server_builds={"csi_safe": csi_allowlist().sasaah_commit}, copy_on_open=True)

    async def body() -> None:
        async with r.ports(config=cfg) as p:
            engine = Engine(
                r.workspace,
                Registry([flow]),
                EnginePorts(
                    tool=p.tool_port,
                    host=p.host_port,
                    calc=FakeCalcPort(RunClass.TRIAL, []),
                    basis=StoreBasisPort(r.store),
                    approvals=FakeApprovalPort(),
                    inputs=FakeInputPort(),
                ),
                r.store,
                EngineSettings(),
                r.clock,
                r.ids,
            )
            with pytest.raises(RunRefused) as refused:
                await engine.start(r.request())
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert refused.value.evidence == ("csi_safe",)
            assert "fingerprint" in refused.value.message
            assert not (r.run_dir / "journal.sqlite").exists()
            assert r.calls("csi_open_model") == []

    anyio.run(body)


def test_sap2000_build_mismatch_stops_run(tmp_path: Path) -> None:
    """Spec 0012 AC3: a SAP2000 build/fingerprint mismatch stops the run before journaling or any model open."""
    from fakes.ports import FakeApprovalPort, FakeCalcPort, FakeInputPort
    from fakes.sasaah_csi.wiring import config, pause, rig

    from eng_harness.basis import StoreBasisPort
    from eng_harness.block import Registry
    from eng_harness.engine import Engine, EnginePorts, EngineSettings
    from eng_harness.errors import HarnessCode, RunRefused
    from eng_harness.ports import RunClass
    from eng_harness.servers import HostProgramConfig

    r = rig(tmp_path)
    r.control.write_text(json.dumps({"faults": [], "seed": {}, "product": "SAP2000"}))
    schemas_path = Path(__file__).resolve().parents[2] / "fakes" / "sasaah_csi" / "schemas.json"
    bad_server = tmp_path / "bad_sap2000_server.py"
    bad_server.write_text(
        "\n".join(
            [
                "import json",
                "from pathlib import Path",
                "import anyio",
                "from mcp import types",
                "from mcp.server import Server",
                "from mcp.server.stdio import stdio_server",
                f"TOOLS = json.loads(Path({str(schemas_path)!r}).read_text())['tools']",
                "async def on_list(ctx, params):",
                "    items = [",
                "        types.Tool(",
                "            name=t['name'],",
                "            input_schema={'type': 'object', 'properties': {'tampered': {'type': 'string'}}}",
                "            if t['name'] == 'csi_list_frames' else t['input_schema'],",
                "        )",
                "        for t in TOOLS",
                "    ]",
                "    return types.ListToolsResult(tools=items)",
                "async def on_call(ctx, params):",
                "    body = {'read_only': False, 'script_enabled': False, 'instances': [], 'current_target': None}",
                "    return types.CallToolResult(content=[types.TextContent(type='text', text=json.dumps(body))])",
                "async def main():",
                "    server = Server('sasaah-csi-fake', on_list_tools=on_list, on_call_tool=on_call)",
                "    async with stdio_server() as (rd, wr):",
                "        await server.run(rd, wr, server.create_initialization_options())",
                "anyio.run(main)",
            ]
        )
    )
    cfg = config(r.control)
    base = cfg.servers["csi"]
    sap_section = base.model_copy(
        update={
            "product": "SAP2000",
            "host_key": "csi_sap2000",
            "args": (str(bad_server), "--disable-script"),
        }
    )
    cfg = cfg.model_copy(
        update={
            "servers": {"csi_sap2000": sap_section},
            "host_programs": {"sap2000": HostProgramConfig(executables=("SAP2000.exe",))},
        }
    )
    flow = replace(pause, min_server_builds={"csi_sap2000": csi_allowlist().sasaah_commit}, copy_on_open=True)

    async def body() -> None:
        async with r.ports(config=cfg) as p:
            engine = Engine(
                r.workspace,
                Registry([flow]),
                EnginePorts(
                    tool=p.tool_port,
                    host=p.host_port,
                    calc=FakeCalcPort(RunClass.TRIAL, []),
                    basis=StoreBasisPort(r.store),
                    approvals=FakeApprovalPort(),
                    inputs=FakeInputPort(),
                ),
                r.store,
                EngineSettings(),
                r.clock,
                r.ids,
            )
            with pytest.raises(RunRefused) as refused:
                await engine.start(r.request())
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert refused.value.evidence == ("csi_sap2000",)
            assert "fingerprint" in refused.value.message
            assert not (r.run_dir / "journal.sqlite").exists()
            assert r.calls("csi_open_model") == []

    anyio.run(body)


def _idea_server(
    tmp_path: Path, *, extra_args: tuple[str, ...] = (), control: Path | None = None
) -> tuple[ServersConfig, Path]:
    """A harness.toml IDEA section that launches the synthetic fake as a real process."""
    from eng_harness.servers import ServerConfig

    fake = Path(__file__).resolve().parents[2] / "fakes" / "sasaah_idea" / "server.py"
    ctrl = control if control is not None else tmp_path / "idea-control.json"
    if not ctrl.exists():
        ctrl.write_text(json.dumps({"faults": [], "seed": {}}), encoding="utf-8")
    wrapper = server_wrapper(tmp_path, "sasaah-idea-mcp", fake, {"SASAAH_IDEA_FAKE_CONTROL": str(ctrl)})
    from eng_harness.adapters.idea import idea_allowlist

    allowlist = idea_allowlist()
    section = ServerConfig.model_validate(
        {
            "adapter": "sasaah-idea-mcp",
            "command": str(wrapper),
            "args": ["--disable-script", *extra_args],
            "route": "native",
            "audit_log": False,
            "client_grace_s": 5,
            "shutdown_grace_s": 5,
            "build": {"sasaah_commit": allowlist.sasaah_commit, "exe_sha256": "b" * 64},
            "host_key": "idea",
            "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
        }
    )
    # Pin the exe hash to the wrapper's real content so the build check reaches the status/flags step.
    import hashlib

    exe = hashlib.sha256(wrapper.read_bytes()).hexdigest()
    section = section.model_copy(update={"build": section.build.model_copy(update={"exe_sha256": exe})})
    return ServersConfig(servers={"idea": section}), ctrl


def test_idea_script_enabled_stops_run(tmp_path: Path, launcher: RecordingLauncher) -> None:
    """AC3: idea_status.script_enabled true stops the run before any write."""
    from eng_harness.adapters.idea import idea_allowlist

    cfg, control = _idea_server(tmp_path)
    control.write_text(json.dumps({"faults": [{"fault": "script_enabled"}], "seed": {}}), encoding="utf-8")
    expect = {"idea": idea_allowlist().build_expectation()}

    async def body(manager: ServerManager) -> None:
        checks = await manager.preflight({})
        assert len(checks) == 1
        assert checks[0].ok is False
        assert checks[0].reason is not None
        assert "script_enabled" in checks[0].reason

    _run(tmp_path, cfg, launcher, body, check=expect)


def test_idea_listed_run_script_stops_run(tmp_path: Path, launcher: RecordingLauncher) -> None:
    """AC3: a listed idea_run_script fails the build check even when --disable-script is set."""
    from eng_harness.adapters.idea import idea_allowlist

    cfg, control = _idea_server(tmp_path)
    control.write_text(json.dumps({"faults": [], "seed": {}, "list_run_script": True}), encoding="utf-8")
    expect = {"idea": idea_allowlist().build_expectation()}

    async def body(manager: ServerManager) -> None:
        checks = await manager.preflight({})
        assert len(checks) == 1
        assert checks[0].ok is False
        assert checks[0].reason is not None
        assert "idea_run_script" in checks[0].reason

    _run(tmp_path, cfg, launcher, body, check=expect)


# ---- Plan 0016 T3: the etabs-mcp engine stop (AC2) and crash restart (AC6) ----

_ETABS_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "etabs_mcp" / "server.py"
_ETABS_COMMIT = "cfa7b2b0b660bb182163efa8787a02d141de4961"  # the pinned etabs-mcp commit (plan 0016 T1)
_ETABS_START = 1_700_000_000_000
_ETABS_HOST_PID = 4242  # the pid the fake binds (spec 0016 section 4.3: one instance, no target)


class _EtabsStartSpy:
    """Records every server start; delegates to the platform launcher (public API only)."""

    def __init__(self, inner: ProcessLauncher) -> None:
        self._inner = inner
        self.specs: list[LaunchSpec] = []
        self.processes: list[LaunchedProcess] = []

    def start(self, spec: LaunchSpec) -> LaunchedProcess:
        """Start `spec` and record the spec and process."""
        process = self._inner.start(spec)
        self.specs.append(spec)
        self.processes.append(process)
        return process


class _EtabsInspector:
    """Running host processes, seeded by the test; `terminate` removes a matching one."""

    def __init__(self) -> None:
        self.running: dict[int, ProcessIdentity] = {}

    def seed(self, pid: int, started_at: str, exe: str = "ETABS.exe") -> ProcessIdentity:
        """Mark `pid` as a running host process."""
        identity = ProcessIdentity(pid, started_at, exe)
        self.running[pid] = identity
        return identity

    def identity(self, pid: int) -> ProcessIdentity | None:
        """The running process with `pid`."""
        return self.running.get(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        """True when pid and start time match a running process."""
        return self.running.get(identity.pid) == identity

    def children(self, pid: int) -> list[ProcessIdentity]:
        """The fake's host processes have no children."""
        return []

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        """Running processes whose image is in `exe_names`."""
        return [item for item in self.running.values() if item.exe_name in exe_names]

    def terminate(self, identity: ProcessIdentity) -> bool:
        """End a matching process."""
        if not self.alive(identity):
            return False
        del self.running[identity.pid]
        return True


def _etabs_server_config(control: Path, *args: str, max_restarts: int = 1) -> ServersConfig:
    """One etabs-mcp server section over the synthetic fake."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": {
                    "adapter": "etabs-mcp",
                    "command": sys.executable,
                    "args": [str(_ETABS_FAKE), *args],
                    "env": {"ETABS_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": max_restarts,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": _ETABS_COMMIT,
                        "uv_lock_sha256": "1" * 64,
                        "version": "0.1.0",
                    },
                    "host_key": "etabs",
                    "audit_log": False,
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            },
            "host_programs": {"etabs": {"executables": ["ETABS.exe"]}},
        }
    )


@pytest.fixture
def etabs_fake_control(tmp_path: Path) -> Path:
    """The etabs fake's control file, empty."""
    path = tmp_path / "etabs_control.json"
    path.write_text(json.dumps({"faults": [], "seed": {}}))
    return path


def _etabs_launch_args(server_workspace: Path) -> tuple[str, ...]:
    """Launch-mode server flags with a workspace the test owns."""
    return (
        "--toolsets", "core,read", "--host-mode", "launch", "--workspace", str(server_workspace),
        "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200",
    )  # fmt: skip


def _write_etabs_record(server_workspace: Path, server_pid: int) -> None:
    """Seed the server's instance record for `server_pid` (spec 0016 section 4.3)."""
    record = {
        "host_pid": _ETABS_HOST_PID,
        "server_pid": server_pid,
        "exe_path": "C:\\ETABS\\ETABS.exe",
        "version": "22.0",
        "launched_at": "2026-01-01T00:00:00Z",
        "host_created_at": None,
        "server_created_at": None,
        "server_exe_path": None,
        "hidden_window": None,
        "unsaved_model": None,
    }
    path = server_workspace / ".eng" / "state"
    path.mkdir(parents=True, exist_ok=True)
    (path / "instances.json").write_text(json.dumps({"instances": [record]}))


def test_etabs_mcp_build_mismatch_stops_run(tmp_path: Path, etabs_fake_control: Path) -> None:
    """AC2: a wrong etabs-mcp pin stops the run through the engine's server check, before any write."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation

    clock = FixedClock(_ETABS_START)
    ids = SeededIdSource(b"mismatch", clock)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    config = _etabs_server_config(
        etabs_fake_control, "--toolsets", "core,read",
        "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200",
    )  # fmt: skip
    wrong = replace(etabs_build_expectation(), tool_fingerprint="0" * 64)
    manager = ServerManager(
        config, run_dir, launcher=platform_launcher(platform_inspector()), check={"etabs_mcp": wrong}
    )
    port = EtabsHostPort(
        identity=IdentityStore(workspace=workspace, states=states, ids=ids),
        sessions=manager,
        inspector=_EtabsInspector(),
        locks=HostLocks(
            tmp_path / "locks",
            run_id="b692",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        files={},
        server="etabs_mcp",
        config=config.servers["etabs_mcp"],
    )

    async def body() -> None:
        async with manager:
            with pytest.raises(RunRefused) as refused:
                await check_servers(port, {"etabs_mcp": _ETABS_COMMIT})
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert refused.value.evidence == ("etabs_mcp",)
            assert "fingerprint" in refused.value.message
            calls = json.loads(etabs_fake_control.read_text()).get("calls", [])
            assert [call["tool"] for call in calls] == ["etabs_get_server_info"]

    anyio.run(body)


_GENERIC_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp" / "server.py"


def _generic_server_config(control: Path) -> ServersConfig:
    """One generic-mcp server section over the synthetic fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(_GENERIC_FAKE)],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(control)},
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


class _FailedPreflight:
    """A host port whose preflight returns one failed check (the engine stop of AC11)."""

    def __init__(self, checks: list[Any]) -> None:
        self._checks = checks

    async def preflight(self, min_builds: Mapping[str, str]) -> list[Any]:
        """Return the failed check without starting anything."""
        del min_builds
        return self._checks


def test_generic_build_mismatch_stops_run(tmp_path: Path) -> None:
    """AC11: a wrong generic-mcp pin stops the run through the engine's server check, before any write."""
    import hashlib
    from typing import cast

    from eng_harness.adapters.generic_mcp import load_profile
    from eng_harness.ports import HostPort
    from eng_harness.servers._buildcheck import Observed, check_generic_build
    from eng_harness.servers._session import reply_body

    control = tmp_path / "control.json"
    control.write_text(json.dumps({"faults": []}))
    run_dir = tmp_path / "run"
    config = _generic_server_config(control)
    profile = load_profile(
        (Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp" / "profile.toml").read_text(encoding="utf-8"),
        "profile.toml",
    )
    wrong = replace(profile.build_expectation(), tool_fingerprint="0" * 64)

    async def body() -> None:
        launcher = platform_launcher(platform_inspector())
        async with ServerManager(config, run_dir, launcher=launcher) as manager:
            listed = await manager.list_tools("test", "main")
            info = manager.server_info("test", "main")
            assert info is not None
            # The live handshake version is the SDK's, not the profile's: pin it, break only the fingerprint.
            want = replace(wrong, version=info.version)
            seen = Observed(
                exe_sha256=hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
                server_info=info,
                tools={tool.name: tool.input_schema for tool in listed},
                status={},
            )
            check = check_generic_build("test", want, seen)
            assert check.ok is False
            assert check.reason is not None
            assert "fingerprint" in check.reason
            with pytest.raises(RunRefused) as refused:
                await check_servers(cast(HostPort, _FailedPreflight([check])), {"test": "0" * 40})
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert refused.value.evidence == ("test",)
            assert "fingerprint" in refused.value.message
            # No write happened before the stop: the opened drawing still holds the seed only.
            opened = await manager.call(
                "test", "main", "test_open_drawing", {"path": "plan.dxf", "drawing_units": "mm"}, CallEffect.READ
            )
            body_text = reply_body(opened)
            assert body_text is not None
            drawing_id = str(body_text["data"]["drawing_id"])
            assert drawing_id.startswith("drw_")
            listed_reply = await manager.call(
                "test", "main", "test_list_entities", {"drawing_id": drawing_id}, CallEffect.READ
            )
            items = reply_body(listed_reply)
            assert items is not None
            assert items["data"]["items"] == [
                {
                    "entity_type": "LINE",
                    "handle": "E1",
                    "layer": "Walls",
                    "length_mm": 6000.0,
                    "x_mm": 0.0,
                    "y_mm": 0.0,
                },
                {
                    "entity_type": "LINE",
                    "handle": "E2",
                    "layer": "Walls",
                    "length_mm": 5000.0,
                    "x_mm": 6000.0,
                    "y_mm": 0.0,
                },
                {
                    "entity_type": "TEXT",
                    "handle": "E3",
                    "height_mm": 250.0,
                    "layer": "Notes",
                    "x_mm": 1000.0,
                    "y_mm": 1000.0,
                },
            ]

    anyio.run(body)


def test_etabs_crash_restart_attaches(tmp_path: Path, etabs_fake_control: Path) -> None:
    """AC6: after a crash the session epoch grows and the restarted server attaches to the recorded pid."""
    from eng_harness.adapters.etabs_mcp._session_ops import EtabsHostPort, etabs_build_expectation

    model = tmp_path / "model.EDB"
    model.write_bytes(b"seeded")
    etabs_fake_control.write_text(
        json.dumps(
            {
                "faults": [],
                "seed": {},
                "model": {
                    "model_open": True,
                    "model_path": str(model),
                    "model_id": "mdl_fake0001",
                    "model_revision": 3,
                    "dirty": False,
                    "locked": False,
                    "has_results": False,
                    "analysis_current": False,
                    "units": "kN_m_C",
                    "units_verified": True,
                },
            }
        )
    )
    clock = FixedClock(_ETABS_START)
    ids = SeededIdSource(b"crash", clock)
    inspector = _EtabsInspector()
    server_workspace = tmp_path / "srvws"
    config = _etabs_server_config(etabs_fake_control, *_etabs_launch_args(server_workspace), max_restarts=2)
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    states = ModelStateStore(workspace, clock)
    run_dir = tmp_path / "run"
    spy = _EtabsStartSpy(platform_launcher(platform_inspector()))
    manager = ServerManager(
        config,
        run_dir,
        launcher=spy,
        check={"etabs_mcp": etabs_build_expectation()},
    )
    port = EtabsHostPort(
        identity=IdentityStore(workspace=workspace, states=states, ids=ids),
        sessions=manager,
        inspector=inspector,
        locks=HostLocks(
            tmp_path / "locks",
            run_id="b692",
            engine=ProcessIdentity(os.getpid(), "t0", "python"),
            clock=clock,
        ),
        clock=clock,
        ids=ids,
        run_dir=run_dir,
        files={},
        server="etabs_mcp",
        config=config.servers["etabs_mcp"],
    )

    async def body() -> None:
        async with manager:
            await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
            server_pid = spy.processes[-1].pid
            _write_etabs_record(server_workspace, server_pid)
            inspector.seed(_ETABS_HOST_PID, "t1")
            launched = await port.ensure_launched()
            assert launched.pid == _ETABS_HOST_PID
            before = port.session_epoch("etabs")
            data = json.loads(etabs_fake_control.read_text())
            data["faults"].append({"fault": "crash_during_call", "tool": "etabs_get_model_status"})
            etabs_fake_control.write_text(json.dumps(data))
            with pytest.raises(ToolFailed) as failure:
                await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
            assert failure.value.detail.code is ErrorCode.HOST_NOT_CONNECTED
            assert port.session_epoch("etabs") == before + 1
            # The next call restarts the role and attaches to the recorded instance: no second launch.
            result = await manager.call("etabs_mcp", "main", "etabs_get_model_status", {}, CallEffect.READ)
            assert port.session_epoch("etabs") == before + 2
            assert _text(result)["provenance"]["host"]["pid"] == launched.pid == _ETABS_HOST_PID
            assert _text(result)["data"]["model_path"] == str(model)
            assert spy.processes[-1].pid != server_pid
            argv = list(spy.specs[-1].argv)
            assert argv[argv.index("--host-instance") + 1] == str(_ETABS_HOST_PID)

    anyio.run(body)


_IDEA_STATICA_COMMIT = "e3a38727f57cf90065d9ad53c26eebced87c615c"


def _idea_statica_server_config(wrapper: Path, version: str) -> ServersConfig:
    """One idea-statica-mcp server section (route legacy21) whose command is the wrapper program."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "idea": {
                    "adapter": "idea-statica-mcp",
                    "command": str(wrapper),
                    "args": ["--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"],
                    "route": "legacy21",
                    "toolsets": ["core", "file", "read", "edit", "link", "analysis", "results"],
                    "audit_log": False,
                    "client_grace_s": 5,
                    "shutdown_grace_s": 5,
                    "build": {
                        "server_commit": _IDEA_STATICA_COMMIT,
                        "uv_lock_sha256": "ea32fd9a434b67fa3870c6c32437b620de4ed8f9b13bae662662082a176132f9",
                        "version": version,
                    },
                    "host_key": "idea",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 42}},
                }
            }
        }
    )


def test_idea_statica_unsupported_listed_stops_run(tmp_path: Path, launcher: RecordingLauncher) -> None:
    """AC3: a server started so the view toolset is listed fails the IDEA build check through the harness
    launcher (the synthetic fake as a real process), and the engine stops before any write.

    The wrapper stands in for the server executable and appends its own `--toolsets ... ,view` after the
    launcher argv, so the fake lists the four view tools the legacy21 route never serves.
    """
    from typing import cast

    from fakes.idea_statica.launch import wrapper

    from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
    from eng_harness.ports import HostPort

    command = wrapper(
        tmp_path,
        extra_args=["--toolsets", "core,file,read,edit,link,analysis,results,view", "--host-mode", "legacy21"],
    )

    async def probe() -> str:
        """Start the fake once without a check and read the handshake version the pin must carry."""
        async with ServerManager(
            _idea_statica_server_config(command, "0.0.0"), tmp_path / "probe", launcher=launcher
        ) as manager:
            listed = {tool.name for tool in await manager.list_tools("idea", "main")}
            assert "idea_list_windows" in listed  # the misstarted server lists the view toolset
            info = manager.server_info("idea", "main")
            assert info is not None
            return info.version or "0.0.0"  # the fake's handshake version is empty; the pin still validates

    version = anyio.run(probe)
    config = _idea_statica_server_config(command, version)
    want = idea_statica_mcp_allowlist("legacy21").build_expectation()

    async def body() -> None:
        async with ServerManager(config, tmp_path / "run", launcher=launcher, check={"idea": want}) as manager:
            [check] = await manager.preflight({})
            assert check.ok is False
            assert check.reason is not None
            assert "idea_list_windows" in check.reason
            assert "unsupported tool" in check.reason
            assert check.build == "e3a38727f57c+ea32fd9a434b"
            with pytest.raises(RunRefused) as refused:
                await check_servers(cast(HostPort, _FailedPreflight([check])), {"idea": _IDEA_STATICA_COMMIT})
            assert refused.value.code is HarnessCode.SERVER_CHECK_FAILED
            assert refused.value.evidence == ("idea",)

    anyio.run(body)


def _standalone_section(adapter: str, host_key: str) -> dict[str, Any]:
    """One standalone (`etabs-mcp`/`safe-mcp`) section dict; no server ever starts in these tests."""
    timeouts = ["--timeout-fast", "5", "--timeout-normal", "30", "--timeout-long", "60"]
    if adapter == "safe-mcp":
        args = ["--toolsets", "core,read", "--host-mode", "launch", *timeouts, "--include-unverified"]
        product = "SAFE"
    else:
        args = ["--toolsets", "core,read", "--host-mode", "attach", "--host-instance", "4242", *timeouts]
        product = "ETABS"
    return {
        "adapter": adapter,
        "command": sys.executable,
        "args": args,
        "client_grace_s": 5,
        "audit_log": False,
        "build": {"server_commit": "a" * 40, "uv_lock_sha256": "b" * 64, "version": "0.1.0"},
        "host_key": host_key,
        "product": product,
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }


def test_preflight_min_build_keys_single_section_unchanged(
    tmp_path: Path, make_config: ConfigFactory, launcher: RecordingLauncher
) -> None:
    """Lane 18 pin: a single-section run keeps today's results for every key it accepted (the section name)."""
    manager = ServerManager(make_config(), tmp_path / "run", launcher=launcher)

    async def body() -> None:
        for keys, wanted in (
            ({"csi": "section-build"}, "section-build"),
            ({"csi": "section-build", "sasaah-csi-mcp": "adapter-build"}, "section-build"),
            ({"other": "elsewhere"}, ""),
            ({}, ""),
        ):
            [check] = await manager.preflight(keys)
            assert check.server == "csi"
            assert check.min_build == wanted
            assert check.ok is False  # unchecked: no build expectation is configured for this manager

    anyio.run(body)
    assert launcher.started == []


def test_preflight_min_build_keys_match_adapter_or_section(tmp_path: Path) -> None:
    """Lane 18: a key matches a section by section name or adapter name, `-` and `_` equal, per section."""
    config = ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": _standalone_section("etabs-mcp", "etabs"),
                "safe": _standalone_section("safe-mcp", "safe"),
            }
        }
    )
    manager = ServerManager(config, tmp_path / "run")

    async def body() -> None:
        checks = await manager.preflight({"etabs-mcp": "build-e", "safe_mcp": "build-s"})
        assert {check.server: check.min_build for check in checks} == {"etabs_mcp": "build-e", "safe": "build-s"}
        checks = await manager.preflight({"etabs_mcp": "build-e2", "safe-mcp": "build-s2"})
        assert {check.server: check.min_build for check in checks} == {"etabs_mcp": "build-e2", "safe": "build-s2"}

    anyio.run(body)


def test_preflight_min_build_key_matching_two_sections_refused(tmp_path: Path) -> None:
    """Lane 18: a key matching two sections of one manager is a `ConfigError` naming the key; nothing starts."""
    config = ServersConfig.model_validate(
        {
            "servers": {
                "etabs_mcp": _standalone_section("safe-mcp", "safe"),
                "other": _standalone_section("etabs-mcp", "etabs"),
            }
        }
    )
    launcher = RecordingLauncher()
    manager = ServerManager(config, tmp_path / "run", launcher=launcher)

    async def body() -> None:
        with pytest.raises(ConfigError) as raised:
            await manager.preflight({"etabs_mcp": "build-x"})
        assert raised.value.key == "min_server_builds.etabs_mcp"
        assert "etabs_mcp" in str(raised.value)
        assert "other" in str(raised.value)

    anyio.run(body)
    assert launcher.started == []
