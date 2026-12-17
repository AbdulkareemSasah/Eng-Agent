"""Unit tests of `workflow._interpreters.second_interpreter`: the Windows sibling and the POSIX fallback."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from workflow._interpreters import second_interpreter


def _fake_bin(tmp_path: Path, *names: str) -> Path:
    """A temporary `bin` folder holding the named (empty) sibling entry points."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        (bin_dir / name).touch()
    return bin_dir


def _minor_name() -> str:
    return f"python{sys.version_info.major}.{sys.version_info.minor}"


def test_windows_branch_returns_pythonw_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows the second command is the `pythonw.exe` sibling of the running interpreter."""
    bin_dir = _fake_bin(tmp_path, "python.exe", "pythonw.exe")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python.exe"))
    assert second_interpreter() == bin_dir / "pythonw.exe"


def test_posix_branch_prefers_the_minor_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Elsewhere `python3.<minor>` wins over `python3` and `python` when the runner is `python`."""
    minor = _minor_name()
    bin_dir = _fake_bin(tmp_path, "python", "python3", minor)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    assert second_interpreter() == bin_dir / minor


def test_posix_branch_skips_the_running_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Elsewhere the sibling must differ from the running executable, so `python3.<minor>` falls to `python3`."""
    minor = _minor_name()
    bin_dir = _fake_bin(tmp_path, "python3", minor)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(bin_dir / minor))
    assert second_interpreter() == bin_dir / "python3"


def test_posix_branch_falls_back_to_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Elsewhere `python` is the last resort when neither `python3.<minor>` nor `python3` qualifies."""
    minor = _minor_name()
    bin_dir = _fake_bin(tmp_path, "python", minor)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(bin_dir / minor))
    assert second_interpreter() == bin_dir / "python"


def test_posix_branch_raises_without_a_differently_named_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Elsewhere, with only the running name beside it, the helper raises instead of skipping."""
    bin_dir = _fake_bin(tmp_path, "python3")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python3"))
    with pytest.raises(RuntimeError, match="no second interpreter"):
        second_interpreter()
