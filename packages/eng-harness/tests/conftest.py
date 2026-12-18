"""Shared fixtures of the eng-harness tests: deterministic clock and ids, a result store, a run folder, and a
host-lock folder of the session's own (lane 17 concern 1)."""

import ipaddress
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

START_MS = 1_767_225_600_000  # 2026-01-01T00:00:00.000Z


@pytest.fixture
def clock() -> FixedClock:
    """A clock that advances by one millisecond per reading."""
    return FixedClock(START_MS, 1)


@pytest.fixture
def ids(clock: FixedClock) -> SeededIdSource:
    """A seeded id source."""
    return SeededIdSource(b"harness", clock)


@pytest.fixture
def store(tmp_path: Path, ids: SeededIdSource) -> ResultStore:
    """A result store in a temporary workspace that knows the harness kinds."""
    from eng_harness._kinds import HARNESS_KINDS  # imported late so tests that need no store run without it

    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    return ResultStore(workspace, HARNESS_KINDS, ids, FixedClock(START_MS, 1))


@pytest.fixture
def run_dir(tmp_path: Path, ids: SeededIdSource) -> Path:
    """An empty run folder `runs/run_<ULID>`."""
    path = tmp_path / "runs" / f"run_{ids.new_ulid()}"
    path.mkdir(parents=True)
    return path


class SessionHostLockDir(NamedTuple):
    """The session host-lock folder and the real lock folder it replaces (lane 17 concern 1)."""

    root: Path
    real_lock_dir: Path


@pytest.fixture(scope="session", autouse=True)
def session_host_lock_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SessionHostLockDir]:
    """Point `LOCALAPPDATA` and `XDG_STATE_HOME` at a fresh folder under the session temp dir for the whole session.

    `default_lock_dir` reads those variables, so every `HostLocks`/`build_ports` without an explicit `lock_dir` —
    including child worker processes, which inherit the environment — lands in the session folder instead of the
    user's real lock folder, where two worktrees' seeded test sessions could collide. The original values are
    restored afterwards; a test that passes `lock_dir` or sets either variable itself overrides this.
    """
    from eng_harness.servers._hostlock import default_lock_dir  # imported late, as in `store` above

    real_lock_dir = default_lock_dir(os.environ, home=Path.home(), windows=os.name == "nt")
    root = tmp_path_factory.mktemp("host-locks")
    saved = {name: os.environ.get(name) for name in ("LOCALAPPDATA", "XDG_STATE_HOME")}
    os.environ["LOCALAPPDATA"] = str(root)
    os.environ["XDG_STATE_HOME"] = str(root)
    try:
        yield SessionHostLockDir(root=root, real_lock_dir=real_lock_dir)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _refuse_non_loopback(original: Any) -> Any:
    def guarded(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            try:
                loopback = str(host).lower() == "localhost" or ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise OSError("connection to a non-loopback address refused by the test network guard")
        return original(self, address)

    return guarded


@pytest.fixture(autouse=True)
def _network_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec 0009 AC36: refuse non-loopback connections and PydanticAI model requests in every test."""
    monkeypatch.setattr(socket.socket, "connect", _refuse_non_loopback(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse_non_loopback(socket.socket.connect_ex))
    from pydantic_ai import models

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
