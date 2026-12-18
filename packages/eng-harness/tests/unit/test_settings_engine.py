"""`eng_harness.settings.save_engineer` and `save_default_mode`: the `[engine]` writers of the setup pages (lane 22).

The same rules as every writer of the module (ADR-0009, Proposed): validated by `HarnessConfig`, refused when the file
changed since it was read, the engineer's file kept as `.orig` and the previous one as `.bak`, and every other section
and key left as it was. An unknown permission mode is refused and nothing is written.
"""

import tomllib
from pathlib import Path
from typing import Any

import pytest

from eng_harness import settings
from eng_harness.cli._config import load_config

ORIGINAL = """# The engineer's own file, with comments.
[engine]
engineer = "Ada"  # who signs
max_attempts_cap = 7

[progress]
heartbeat_s = 5  # seconds between heartbeat lines

[decisions]
max_options = 16
"""


def _file(folder: Path, text: str = ORIGINAL) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _sections(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _without_engine(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if key != "engine"}


def test_the_engineer_is_written_and_every_other_key_and_section_kept(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    before = _sections(path)
    after = settings.save_engineer(settings.read_settings(path), "Grace")
    written = _sections(path)
    assert written["engine"] == {"engineer": "Grace", "max_attempts_cap": 7}
    assert _without_engine(written) == _without_engine(before)
    assert after.data == written
    assert load_config(path).engine.engineer == "Grace"  # the harness reads its own result
    assert path.with_name("harness.toml.orig").read_text(encoding="utf-8") == ORIGINAL
    assert path.with_name("harness.toml.bak").read_text(encoding="utf-8") == ORIGINAL


def test_none_removes_the_engineer_and_an_empty_engine_table_is_not_kept(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_engineer(settings.read_settings(path), None)
    assert _sections(path)["engine"] == {"max_attempts_cap": 7}
    assert load_config(path).engine.engineer is None
    only_engineer = _file(tmp_path / "ws2", '[engine]\nengineer = "Ada"\n')
    settings.save_engineer(settings.read_settings(only_engineer), None)
    assert "engine" not in _sections(only_engineer)


@pytest.mark.parametrize("engineer", ["", "x" * 101])
def test_an_engineer_name_the_harness_refuses_is_refused_and_nothing_is_written(tmp_path: Path, engineer: str) -> None:
    path = _file(tmp_path / "ws")
    with pytest.raises(settings.SettingsRefusedError):
        settings.save_engineer(settings.read_settings(path), engineer)
    assert path.read_text(encoding="utf-8") == ORIGINAL
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml"]


@pytest.mark.parametrize("mode", ["work_on_copy", "approve_each_write", "autonomous_logged"])
def test_each_mode_the_engine_section_accepts_is_written_and_the_engineer_kept(tmp_path: Path, mode: str) -> None:
    path = _file(tmp_path / "ws")
    before = _sections(path)
    settings.save_default_mode(settings.read_settings(path), mode)
    written = _sections(path)
    assert written["engine"] == {"engineer": "Ada", "max_attempts_cap": 7, "default_mode": mode}
    assert _without_engine(written) == _without_engine(before)
    assert load_config(path).engine.default_mode == mode


@pytest.mark.parametrize("mode", ["dry_run", "trial", "production", "Work_On_Copy", "", 1, None])
def test_an_unknown_mode_is_refused_and_nothing_is_written(tmp_path: Path, mode: Any) -> None:
    path = _file(tmp_path / "ws")
    with pytest.raises(settings.SettingsRefusedError):
        settings.save_default_mode(settings.read_settings(path), mode)
    assert path.read_text(encoding="utf-8") == ORIGINAL
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml"]  # no copy, no temporary file


def test_both_writers_refuse_a_file_changed_since_it_was_read(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.read_settings(path)
    path.write_text(ORIGINAL.replace("Ada", "Edited"), encoding="utf-8")
    changed = path.read_bytes()
    with pytest.raises(settings.SettingsConflictError):
        settings.save_engineer(current, "Grace")
    with pytest.raises(settings.SettingsConflictError):
        settings.save_default_mode(current, "approve_each_write")
    assert path.read_bytes() == changed
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml"]


def test_a_second_write_keeps_the_original_once_and_the_previous_file_as_bak(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    first = settings.save_engineer(settings.read_settings(path), "Grace")
    written_once = path.read_text(encoding="utf-8")
    settings.save_default_mode(first, "approve_each_write")
    assert path.with_name("harness.toml.orig").read_text(encoding="utf-8") == ORIGINAL
    assert path.with_name("harness.toml.bak").read_text(encoding="utf-8") == written_once
    assert _sections(path)["engine"] == {
        "engineer": "Grace",
        "max_attempts_cap": 7,
        "default_mode": "approve_each_write",
    }
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml", "harness.toml.bak", "harness.toml.orig"]
