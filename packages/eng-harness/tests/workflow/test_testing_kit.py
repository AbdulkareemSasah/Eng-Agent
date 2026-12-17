"""The test kit `eng_harness.testing` (ADR-0008, Proposed): each condition of its use is pinned here.

A real engine run over the kit's fakes; the kit workflow never reaches the shipped registry; no other module imports
the kit; a kit run is marked as a test run and is never a production run; the kit starts no process and opens no
network connection; its configuration writer writes one file, with no secret, into the folder it is given.
"""

import ast
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, NoReturn

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import Workspace

from eng_harness import answers, runs, testing
from eng_harness.block import discover
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest

SRC = Path(testing.__file__).resolve().parent
ALL_STEPS = ["approval", "data", "sign_off"]


class _Engineer:
    """Ports that answer through `eng_harness.answers` when `answering`, else leave the run paused."""

    def __init__(self, *, answering: bool) -> None:
        self.answering = answering
        self.shown: dict[str, ApprovalRequest | InputRequest] = {}

    async def present(self, request: ApprovalRequest | InputRequest) -> None:
        self.shown[request.request_id] = request

    async def answer(self, request_id: str, *, wait: bool) -> ApprovalAnswer | InputAnswer | None:
        request = self.shown[request_id]
        if not self.answering:
            return None
        if isinstance(request, ApprovalRequest):
            return answers.approval_answer(request, shown_sha256=request.shown_sha256, approve=True, by="Ada")
        return answers.data_answer(request, shown_sha256=request.fields_schema_sha256, values={"label": "C1"}, by="Ada")


class _Approvals:
    def __init__(self, engineer: _Engineer) -> None:
        self._engineer = engineer

    async def present(self, request: ApprovalRequest) -> None:
        await self._engineer.present(request)

    async def answer(self, request_id: str, *, wait: bool) -> ApprovalAnswer | None:
        given = await self._engineer.answer(request_id, wait=wait)
        return given if isinstance(given, ApprovalAnswer) else None


class _Inputs:
    def __init__(self, engineer: _Engineer) -> None:
        self._engineer = engineer

    async def present(self, request: InputRequest) -> None:
        await self._engineer.present(request)

    async def answer(self, request_id: str, *, wait: bool) -> InputAnswer | None:
        given = await self._engineer.answer(request_id, wait=wait)
        return given if isinstance(given, InputAnswer) else None


def _ports(*, answering: bool) -> runs.EngineerPorts:
    engineer = _Engineer(answering=answering)
    return runs.EngineerPorts(approvals=_Approvals(engineer), inputs=_Inputs(engineer))


def _workspace(tmp_path: Path) -> tuple[runs.HarnessConfig, Workspace]:
    folder = tmp_path / "ws"
    folder.mkdir()
    testing.write_kit_config(folder)
    environ = {"ENG_WORKSPACE": str(folder)}
    workspace = runs.open_workspace(environ)
    return runs.load_config(runs.resolve_config_path(None, environ, workspace.root)), workspace


def _services() -> testing.KitServices:
    clock = FixedClock(1_767_225_600_000, 1)
    return testing.kit_services(clock=clock, ids=SeededIdSource(b"kit", clock))


def _request(steps: list[str], run_class: runs.RunClass = runs.RunClass.TRIAL) -> runs.StartRequest:
    return runs.StartRequest(
        testing.KIT_WORKFLOW, runs.PermissionMode.WORK_ON_COPY, run_class, input={"steps": list(steps)}
    )


def test_a_kit_run_asks_approval_data_and_sign_off_through_the_real_engine(tmp_path: Path) -> None:
    config, workspace = _workspace(tmp_path)
    services: runs.RunServices = _services()
    result = runs.start_run(services, config, workspace, _request(ALL_STEPS), _ports(answering=True), report=False)
    assert result.outcome.status is runs.RunStatus.COMPLETED
    assert result.outcome.output == testing.KitOutput(label="C1")
    with closing(runs.open_journal(workspace, result.outcome.run_id)) as journal:
        view = journal.run()
        asked = [(r.kind, r.resolution is not None) for r in journal.requests()]
    assert dict(view.decision_runtime) == dict(testing.KIT_MARKER)  # marked as a test run in its journal
    assert (view.workflow, view.run_class) == (testing.KIT_WORKFLOW, "trial")
    assert asked == [("change_set", True), ("block", True), ("sign_off", True)]


def test_a_finished_kit_run_names_its_report_path_whether_or_not_a_report_was_built(tmp_path: Path) -> None:
    """`runs.report_path` is the run's report path once the run exists. A kit run asks for its report, but under the
    real engine a workflow with no basis gets no report (spec Q23, interim basis reference): the path is named and no
    file is there. When Q23 is settled the report appears at exactly that path."""
    config, workspace = _workspace(tmp_path)
    warnings: list[str] = []
    result = runs.start_run(
        _services(), config, workspace, _request(ALL_STEPS), _ports(answering=True), warn=warnings.append
    )
    run_id = result.outcome.run_id
    assert result.outcome.status is runs.RunStatus.COMPLETED
    path = runs.report_path(workspace, run_id)
    assert path == runs.run_folder(workspace, run_id) / "report" / "report.html"
    assert (result.report, path.exists()) == (None, False)  # Q23: not built, so no file at the path
    assert [w for w in warnings if w.startswith("the report was not written")]


def test_a_kit_run_pauses_unanswered_and_resumes(tmp_path: Path) -> None:
    config, workspace = _workspace(tmp_path)
    services = _services()
    paused = runs.start_run(services, config, workspace, _request(["approval"]), _ports(answering=False), report=False)
    assert paused.outcome.status is runs.RunStatus.PAUSED
    assert [p.title for p in paused.pending] == ["Test kit: approve the change"]
    done = runs.resume_run(services, config, workspace, paused.outcome.run_id, _ports(answering=True), report=False)
    assert done.outcome.status is runs.RunStatus.COMPLETED


def test_a_kit_run_with_no_step_completes(tmp_path: Path) -> None:
    config, workspace = _workspace(tmp_path)
    result = runs.start_run(_services(), config, workspace, _request([]), _ports(answering=False), report=False)
    assert result.outcome.status is runs.RunStatus.COMPLETED


def test_the_kit_refuses_a_production_run_and_creates_no_run(tmp_path: Path) -> None:
    config, workspace = _workspace(tmp_path)
    with pytest.raises(runs.RunRefusedError) as refused:
        runs.start_run(
            _services(), config, workspace, _request(ALL_STEPS, runs.RunClass.PRODUCTION), _ports(answering=True)
        )
    assert refused.value.kind is runs.RefusalKind.REFUSED
    assert "trial runs only" in str(refused.value)
    assert runs.list_runs(workspace) == []


def test_the_kit_workflow_never_reaches_the_shipped_registry() -> None:
    shipped = {block.name for block in discover().blocks}
    assert testing.KIT_WORKFLOW not in shipped
    assert testing.KIT_WORKFLOW not in [w.name for w in runs.list_workflows(runs.production_services())]
    assert [w.name for w in runs.list_workflows(testing.kit_services())] == [testing.KIT_WORKFLOW]


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_no_module_of_the_harness_imports_the_kit() -> None:
    importers = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "testing.py" and any(name.startswith("eng_harness.testing") for name in _imports(path))
    ]
    assert importers == []


def test_the_kit_module_itself_imports_no_process_socket_http_or_keyring_module() -> None:
    """Only the kit module's own import statements: its dependencies load such modules; see the runtime guard."""
    forbidden = ("subprocess", "socket", "multiprocessing", "http", "urllib", "httpx", "keyring", "asyncio.subprocess")
    used = _imports(SRC / "testing.py")
    assert [name for name in used if name.split(".")[0] in forbidden or name in forbidden] == []


def test_the_kit_host_refuses_every_host_call(tmp_path: Path) -> None:
    _, workspace = _workspace(tmp_path)
    built = testing.kit_services().port_builder(
        runs.load_config(None), workspace, runs.open_store(testing.kit_services(), workspace),
        lambda: tmp_path, testing.kit_services().clock, testing.kit_services().ids, files={}, visible=False,
    )  # fmt: skip
    assert built.tool_port.unreleased_tools() == {}
    with pytest.raises(RuntimeError, match="the test kit has no host program"):
        _ = built.host_port.acquire  # the attribute itself is refused
    with pytest.raises(RuntimeError, match="the test kit has no host program"):
        _ = built.tool_port.call


def test_write_kit_config_writes_one_file_without_secrets_and_never_overwrites(tmp_path: Path) -> None:
    folder = tmp_path / "ws"
    folder.mkdir()
    path = testing.write_kit_config(folder)
    assert [p.name for p in folder.iterdir()] == ["harness.toml"]
    text = path.read_text(encoding="utf-8").lower()
    assert not any(word in text for word in ("key", "secret", "token", "password", "[servers", "[providers"))
    assert runs.load_config(path).engine.engineer == "Test Engineer"
    with pytest.raises(FileExistsError):
        testing.write_kit_config(folder)
    with pytest.raises(NotADirectoryError):
        testing.write_kit_config(tmp_path / "missing")


def test_kit_choice_requests_are_answered_through_eng_harness_answers() -> None:
    request = testing.kit_choice_request("engine.in_flight", options=("applied", "not_applied"))
    assert request.kind == "engine.in_flight"
    given = answers.choice_answer(
        request, shown_sha256=request.fields_schema_sha256, choices={"answer": "not_applied"}, by="Ada"
    )
    assert dict(given.choices or {}) == {"answer": "not_applied"}


def test_a_full_kit_run_starts_no_process_opens_no_socket_and_reads_no_credential_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runtime guard: approval, data, sign-off and an in-flight choice answer with every escape patched to fail.

    A kit run cannot reach an `engine.in_flight` choice (it arises only around a host write), so the choice is the
    kit's built one, answered under the same patches.
    """
    import socket
    import subprocess

    import keyring

    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("the test kit reached a process, a socket or the credential store")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    real_connect = socket.socket.connect

    def connect(self: socket.socket, address: tuple[Any, ...] | str) -> None:
        # Windows asyncio builds its event loop's self-pipe with socket.socketpair, whose fallback connects two
        # loopback sockets it just made; that is the loop itself, not a network. Every other connect is refused.
        if sys._getframe(1).f_code.co_name == "_fallback_socketpair":
            real_connect(self, address)
            return
        refuse()

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(keyring, "get_password", refuse)
    monkeypatch.setattr(keyring, "set_password", refuse)
    config, workspace = _workspace(tmp_path)
    result = runs.start_run(_services(), config, workspace, _request(ALL_STEPS), _ports(answering=True), report=False)
    assert result.outcome.status is runs.RunStatus.COMPLETED
    choice = testing.kit_choice_request("engine.in_flight", options=("applied", "not_applied"))
    answers.choice_answer(choice, shown_sha256=choice.fields_schema_sha256, choices={"answer": "applied"}, by="Ada")


def test_write_kit_config_removes_a_file_the_harness_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(path: Path | None) -> runs.HarnessConfig:
        raise runs.ConfigError("engine", "refused for the test")

    monkeypatch.setattr(testing, "load_config", refused)
    folder = tmp_path / "ws"
    folder.mkdir()
    with pytest.raises(runs.ConfigError):
        testing.write_kit_config(folder)
    assert list(folder.iterdir()) == []
