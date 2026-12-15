"""`ServerManager` construction defaults (lane 7): without a launcher it holds the platform launcher."""

from pathlib import Path

import pytest

from eng_harness.servers import ServerManager, ServersConfig, _session, platform_inspector, platform_launcher


def test_default_launcher_is_the_platform_launcher(tmp_path: Path) -> None:
    """A manager built without `launcher` holds a launcher of the platform factory's type on this platform."""
    manager = ServerManager(ServersConfig(), tmp_path)
    assert type(manager._launcher) is type(platform_launcher(platform_inspector()))


def test_default_launcher_comes_from_the_platform_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without `launcher`, the manager holds exactly the factory's return on every OS."""
    sentinel_inspector = object()
    sentinel_launcher = object()
    seen: list[object] = []

    def _inspector() -> object:
        return sentinel_inspector

    def _launcher(inspector: object) -> object:
        seen.append(inspector)
        return sentinel_launcher

    monkeypatch.setattr(_session, "platform_inspector", _inspector)
    monkeypatch.setattr(_session, "platform_launcher", _launcher)
    manager = ServerManager(ServersConfig(), tmp_path)
    assert manager._launcher is sentinel_launcher
    assert seen == [sentinel_inspector]
