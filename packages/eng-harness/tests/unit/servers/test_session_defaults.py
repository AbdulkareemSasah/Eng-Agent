"""`ServerManager` construction defaults (lane 7): without a launcher it holds the platform launcher."""

import os
from pathlib import Path

import pytest

from eng_harness.servers import ServerManager, ServersConfig, platform_inspector, platform_launcher
from eng_harness.servers._procinfo import PosixProcessInspector


def test_default_launcher_is_the_platform_launcher(tmp_path: Path) -> None:
    """A manager built without `launcher` holds a launcher of the platform factory's type on this platform."""
    manager = ServerManager(ServersConfig(), tmp_path)
    assert type(manager._launcher) is type(platform_launcher(platform_inspector()))


@pytest.mark.skipif(os.name != "nt", reason="only Windows has no /proc to touch")
def test_default_construction_does_not_build_the_posix_inspector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows construction must not build `PosixProcessInspector`, which reads `/proc/.../boot_id`."""

    def _refuse(self: PosixProcessInspector) -> None:
        raise AssertionError("construction touched the POSIX inspector (and /proc)")

    monkeypatch.setattr(PosixProcessInspector, "__init__", _refuse)
    manager = ServerManager(ServersConfig(), tmp_path)
    assert type(manager._launcher) is type(platform_launcher(platform_inspector()))
