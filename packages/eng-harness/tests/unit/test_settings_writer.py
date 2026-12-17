"""`eng_harness.settings`: the harness.toml writers of the setup pages (lane 22 item 4; ADR-0009).

Each condition of the writer is pinned here: validation by the harness's own models, the read-back comparison that
keeps every other section as it was, refusal when the file changed on disk, the `.orig` and `.bak` copies, the atomic
replace, the refusal of values the writer does not handle and of server secrets, and non-ASCII paths.
"""

import datetime
import math
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from eng_harness import settings
from eng_harness._toml import TomlValueError, dumps
from eng_harness.cli._config import load_config
from eng_harness.decisions._policy import DecisionPolicy, ShadowRelease

ORIGINAL = """# The engineer's own file, with comments.
[engine]
engineer = "Ada"  # who signs

[progress]
heartbeat_s = 5  # seconds between heartbeat lines

[page]
open_browser = false

[project_lane.tool_a]
record = "gap-1"

[decisions]
max_options = 16
"""

DECISION: dict[str, Any] = {
    "base_url": "https://endpoint.example.test/v1",
    "model": "m",
    "model_version": "1",
    "request_timeout_ms": 1500,
    "key_ref": "decision_key",
}

# Built from parts, as tests/unit/cli/test_decision_wiring.py does, so no literal credential assignment is committed.
FORBIDDEN_FIELD = "_".join(("api", "key"))
SENTINEL = "-".join(("never", "written", "value"))


def _server(name: str = "test") -> dict[str, Any]:
    return {
        "adapter": "generic-mcp", "command": sys.executable, "args": ["server.py"], "env": {"MODE": "fake"},
        "client_grace_s": 5, "max_restarts_per_run": 1, "shutdown_grace_s": 5, "build": {"version": "0.1.0"},
        "host_key": name, "profile": "test_fake",
        "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
    }  # fmt: skip


def _file(folder: Path, text: str = ORIGINAL) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "harness.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _sections(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_a_server_is_written_validated_and_every_other_section_kept(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    before = _sections(path)
    after = settings.save_server(settings.read_settings(path), "test", _server())
    written = _sections(path)
    assert written["servers"] == {"test": _server()}
    assert {k: v for k, v in written.items() if k != "servers"} == before  # nothing else changed or dropped
    assert after.data == written
    assert load_config(path).servers["test"]["adapter"] == "generic-mcp"  # the harness reads its own result
    assert path.read_text(encoding="utf-8").startswith(settings.MARKER)


def test_a_server_can_be_switched_off_and_on_by_removing_the_key(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _server())
    off = settings.save_server_enabled(settings.read_settings(path), "test", False)
    assert _sections(path)["servers"]["test"]["enabled"] is False  # the switch is in the engineer's file
    assert off.data["servers"]["test"]["enabled"] is False
    assert load_config(path).servers["test"]["enabled"] is False  # the harness reads its own result
    assert (path.with_name("harness.toml.bak")).is_file()  # kept as for every other setting
    settings.save_server_enabled(settings.read_settings(path), "test", True)
    assert "enabled" not in _sections(path)["servers"]["test"]  # on is the default: no `enabled = true` written
    with pytest.raises(settings.SettingsRefusedError, match="no server section"):
        settings.save_server_enabled(settings.read_settings(path), "nope", False)
    with pytest.raises(settings.SettingsRefusedError, match="enabled"):
        settings.save_server(settings.read_settings(path), "test", _server() | {"enabled": "false"})


_ETABS_TOML = """
[servers.etabs_mcp]
adapter = "etabs-mcp"
command = "/opt/etabs-mcp"
args = ["serve", "--toolsets", "core,read", "--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]
audit_log = false
client_grace_s = 15
host_key = "etabs_mcp"

[servers.etabs_mcp.build]
server_commit = "0000000000000000000000000000000000000000"
uv_lock_sha256 = "1111111111111111111111111111111111111111111111111111111111111111"
version = "1.2"

[servers.etabs_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""

_REVIT_MCP_TOML = """
[servers.revit_mcp]
adapter = "revit-mcp"
command = "/opt/revit-mcp"
args = ["--timeout-fast", "10", "--timeout-normal", "60", "--timeout-long", "7200"]
toolsets = ["core", "read"]
audit_log = false
checkout = "/opt/revit-mcp-checkout"
client_grace_s = 15
host_key = "revit_mcp"

[servers.revit_mcp.build]
server_commit = "0000000000000000000000000000000000000000"
uv_lock_sha256 = "1111111111111111111111111111111111111111111111111111111111111111"
version = "1.2"

[servers.revit_mcp.roles.main]
classes = ["session", "call", "long"]
call_timeout_s = 30
"""


def test_toolsets_are_written_into_the_etabs_args_and_core_always_stays(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws", _ETABS_TOML)
    settings.save_server_toolsets(settings.read_settings(path), "etabs_mcp", ["loads", "read"])
    args = load_config(path).servers["etabs_mcp"]["args"]
    assert "core,loads,read" in args  # core first, although the choice did not name it
    assert args[args.index("--toolsets") + 1] == "core,loads,read"
    with pytest.raises(settings.SettingsRefusedError, match="plans"):
        settings.save_server_toolsets(settings.read_settings(path), "etabs_mcp", ["core", "plans"])
    assert load_config(path).servers["etabs_mcp"]["args"] == args  # the refusal wrote nothing


def test_toolsets_are_written_into_the_toolsets_field_of_a_field_adapter(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws", _REVIT_MCP_TOML)
    settings.save_server_toolsets(settings.read_settings(path), "revit_mcp", ["structure_read"])
    assert load_config(path).servers["revit_mcp"]["toolsets"] == ["core", "structure_read"]


def test_toolsets_of_a_server_without_them_are_refused_in_words(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _server())  # generic-mcp, no --toolsets in args
    with pytest.raises(settings.SettingsRefusedError, match="has no toolsets setting"):
        settings.save_server_toolsets(settings.read_settings(path), "test", ["read"])
    with pytest.raises(settings.SettingsRefusedError, match="no server section"):
        settings.save_server_toolsets(settings.read_settings(path), "nope", ["read"])


def test_the_engineers_file_is_kept_once_as_orig_and_each_previous_file_as_bak(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    first = settings.save_server(settings.read_settings(path), "test", _server())
    orig, bak = path.with_name("harness.toml.orig"), path.with_name("harness.toml.bak")
    assert orig.read_text(encoding="utf-8") == ORIGINAL  # the comments survive here
    assert bak.read_text(encoding="utf-8") == ORIGINAL
    written_once = path.read_text(encoding="utf-8")
    settings.save_local_only(first, True)
    assert orig.read_text(encoding="utf-8") == ORIGINAL  # never overwritten afterwards
    assert bak.read_text(encoding="utf-8") == written_once  # the rolling copy is the previous file
    assert _sections(path)["decisions"] == {"max_options": 16, "local_only": True}


def test_a_file_changed_on_disk_since_it_was_read_is_refused_and_left_alone(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.read_settings(path)
    path.write_text(ORIGINAL + "\n[calc]\nmax_items = 5\n", encoding="utf-8")
    changed = path.read_bytes()
    with pytest.raises(settings.SettingsConflictError):
        settings.save_server(current, "test", _server())
    assert path.read_bytes() == changed
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml"]


def test_an_invalid_result_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    bad = _server() | {"adapter": "no-such-adapter"}
    with pytest.raises(settings.SettingsRefusedError):
        settings.save_server(settings.read_settings(path), "test", bad)
    with pytest.raises(settings.SettingsRefusedError) as refused:
        settings.save_provider(settings.read_settings(path), "decision", DECISION | {FORBIDDEN_FIELD: SENTINEL})
    assert SENTINEL not in str(refused.value)
    assert path.read_text(encoding="utf-8") == ORIGINAL
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml"]  # no copy, no temporary file


def test_a_file_with_an_unknown_section_is_refused_as_the_harness_refuses_it(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws", ORIGINAL + "\n[someone_elses]\nx = 1\n")
    with pytest.raises(settings.SettingsRefusedError, match="someone_elses: unknown section"):
        settings.save_local_only(settings.read_settings(path), True)
    assert "someone_elses" in path.read_text(encoding="utf-8")


def test_server_secrets_are_refused_never_written_and_not_named(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    with pytest.raises(settings.SettingsRefusedError) as refused:
        settings.save_server(settings.read_settings(path), "test", _server(), secret_env=("API_TOKEN_VALUE_NAME",))
    assert "save_server_secret_name" in str(refused.value)
    assert "API_TOKEN_VALUE_NAME" not in str(refused.value)
    assert path.read_text(encoding="utf-8") == ORIGINAL


def test_a_secret_name_is_recorded_and_removed_without_any_value(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.save_server(settings.read_settings(path), "test", _server())
    current = settings.save_server_secret_name(current, "test", "LICENSE_TOKEN")
    section = _sections(path)["servers"]["test"]
    assert section["secret_env"] == ["LICENSE_TOKEN"]  # the name only: the value lives in the credential store
    assert SENTINEL not in path.read_text(encoding="utf-8")
    current = settings.save_server_secret_name(current, "test", "LICENSE_TOKEN")  # naming it again changes nothing
    assert _sections(path)["servers"]["test"]["secret_env"] == ["LICENSE_TOKEN"]
    current = settings.save_server_secret_name(current, "test", "OTHER_TOKEN")
    assert _sections(path)["servers"]["test"]["secret_env"] == ["LICENSE_TOKEN", "OTHER_TOKEN"]
    settings.remove_server_secret_name(current, "test", "LICENSE_TOKEN")
    assert _sections(path)["servers"]["test"]["secret_env"] == ["OTHER_TOKEN"]
    settings.remove_server_secret_name(settings.read_settings(path), "test", "OTHER_TOKEN")
    assert "secret_env" not in _sections(path)["servers"]["test"]  # the last removal drops the key
    with pytest.raises(settings.SettingsRefusedError, match="not a secret variable"):
        settings.remove_server_secret_name(settings.read_settings(path), "test", "OTHER_TOKEN")
    with pytest.raises(settings.SettingsRefusedError, match="no server section"):
        settings.save_server_secret_name(settings.read_settings(path), "nope", "LICENSE_TOKEN")


def test_a_secret_name_that_is_already_plain_env_is_refused(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _server())  # env carries MODE
    with pytest.raises(settings.SettingsRefusedError, match="either plain or secret"):
        settings.save_server_secret_name(settings.read_settings(path), "test", "MODE")
    with pytest.raises(settings.SettingsRefusedError, match="not a valid variable name"):
        settings.save_server_secret_name(settings.read_settings(path), "test", "bad name")
    assert "secret_env" not in _sections(path)["servers"]["test"]


def test_a_fingerprint_pin_is_written_and_validated(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.save_server(settings.read_settings(path), "test", _server())
    pin = "f" * 64
    settings.save_server_fingerprint_pin(current, "test", pin)
    assert _sections(path)["servers"]["test"]["tool_fingerprint_pin"] == pin
    assert load_config(path).servers["test"]["tool_fingerprint_pin"] == pin  # the harness reads its own result
    with pytest.raises(settings.SettingsRefusedError, match="SHA-256 hex digest"):
        settings.save_server_fingerprint_pin(settings.read_settings(path), "test", "not-a-fingerprint")
    with pytest.raises(settings.SettingsRefusedError, match="no server section"):
        settings.save_server_fingerprint_pin(settings.read_settings(path), "nope", pin)


def test_providers_are_written_and_removed_with_their_key_ref_only(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.save_provider(settings.read_settings(path), "decision", DECISION)
    assert _sections(path)["providers"] == {"decision": DECISION}
    assert "key_ref" in path.read_text(encoding="utf-8")
    settings.remove_provider(current, "decision")
    assert "providers" not in _sections(path)
    with pytest.raises(settings.SettingsRefusedError):
        settings.remove_provider(settings.read_settings(path), "llm")


def test_model_servers_round_trip_and_name_a_real_section(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    current = settings.save_server(settings.read_settings(path), "test", _server())
    current = settings.save_model_servers(current, {"frame.EDB": "test"})
    assert _sections(path)["model_servers"] == {"frame.EDB": "test"}
    with pytest.raises(settings.SettingsRefusedError):
        settings.save_model_servers(current, {"frame.EDB": "missing"})
    with pytest.raises(settings.SettingsRefusedError):
        settings.remove_server(current, "test")  # [model_servers] still names it
    current = settings.save_model_servers(current, {})
    settings.remove_server(current, "test")
    assert "servers" not in _sections(path)
    assert "model_servers" not in _sections(path)


def test_a_shadow_release_is_written_read_back_and_removed(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    written = settings.save_shadow_release(settings.read_settings(path), "pick_action", 2, " owner review ")
    release = load_config(path).decisions.shadow_released["pick_action"]  # the harness reads its own result
    assert release == ShadowRelease(point_version=2, basis="owner", record="owner review")
    assert written.data["decisions"]["shadow_released"] == {
        "pick_action": {"point_version": 2, "basis": "owner", "record": "owner review"}
    }
    settings.remove_shadow_release(settings.read_settings(path), "pick_action")
    assert _sections(path)["decisions"] == {"max_options": 16}  # return to shadow removes only the release
    with pytest.raises(settings.SettingsRefusedError, match="already in shadow"):
        settings.remove_shadow_release(settings.read_settings(path), "pick_action")


def test_a_blank_release_record_is_refused_in_words_and_nothing_is_written(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    with pytest.raises(settings.SettingsRefusedError, match="write why this point may leave shadow mode"):
        settings.save_shadow_release(settings.read_settings(path), "pick_action", 1, "  ")
    assert path.read_text(encoding="utf-8") == ORIGINAL


def test_a_stricter_point_policy_is_written_and_a_looser_one_refused(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    base = DecisionPolicy(model=True, llm=False, min_confidence=0.9, require_engineer=False)
    current = settings.save_point_policy(
        settings.read_settings(path),
        "pick_action",
        {"model": False, "min_confidence": 0.95, "require_engineer": True, "timeout_ms_llm": 5000},
        base,
    )
    override = load_config(path).decisions.point_policies["pick_action"]  # read back by the harness
    assert (override.model, override.llm, override.min_confidence, override.require_engineer) == (
        False,
        None,
        0.95,
        True,
    )
    assert (override.timeout_ms_model, override.timeout_ms_llm) == (None, 5000)
    with pytest.raises(settings.SettingsRefusedError, match="loosens llm"):
        settings.save_point_policy(current, "pick_action", {"llm": True}, base)
    with pytest.raises(settings.SettingsRefusedError, match="loosens min_confidence"):
        settings.save_point_policy(current, "pick_action", {"min_confidence": 0.85}, base)
    with pytest.raises(settings.SettingsRefusedError, match="invalid point policy override"):
        settings.save_point_policy(current, "pick_action", {"min_confidence": 0.5}, base)
    assert load_config(path).decisions.point_policies["pick_action"].min_confidence == 0.95  # refusals wrote nothing
    settings.save_point_policy(settings.read_settings(path), "pick_action", {}, base)
    assert "point_policies" not in _sections(path)["decisions"]  # an empty override removes the entry


def test_a_non_ascii_path_and_a_missing_file(tmp_path: Path) -> None:
    folder = tmp_path / "مشروع" / "كود"
    folder.mkdir(parents=True)
    path = folder / "harness.toml"
    current = settings.read_settings(path)
    assert (current.data, current.sha256) == ({}, "")
    settings.save_server(current, "اختبار", _server("اختبار"))
    assert _sections(path)["servers"] == {"اختبار": _server("اختبار")}
    assert not path.with_name("harness.toml.orig").exists()  # there was no engineer's file to keep


def test_the_replace_is_atomic_and_leaves_no_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path / "ws")
    replaced: list[tuple[str, str]] = []
    real = os.replace

    def spy(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replaced.append((Path(src).name, Path(dst).name))
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    settings.save_local_only(settings.read_settings(path), True)
    # the kept copy arrives by an exclusive hard link (never over a file), the others by os.replace
    assert [dst for _, dst in replaced] == ["harness.toml.bak", "harness.toml"]
    assert all(src.endswith(".tmp") and src.startswith(".") for src, _ in replaced)
    assert sorted(p.name for p in path.parent.iterdir()) == ["harness.toml", "harness.toml.bak", "harness.toml.orig"]


@pytest.mark.parametrize(
    "value",
    [None, datetime.date(2026, 1, 1), math.inf, math.nan, [1, "a"], [{"a": 1}], b"bytes", object()],
)
def test_the_writer_refuses_values_it_does_not_handle(value: object) -> None:
    with pytest.raises(TomlValueError):
        dumps({"section": {"key": value}})


def test_the_writer_round_trips_the_values_it_handles() -> None:
    data: dict[str, Any] = {
        "a": {"text": 'quote " back \\ tab \t new\nline \x01 عربي', "n": -3, "x": 0.1, "on": True, "empty": []},
        "b": {"c": {"list": ["x", "y"], "nums": [1, 2]}, "dotted.key": "v"},
        "empty_table": {},
    }
    assert tomllib.loads(dumps(data)) == data


def test_each_file_is_flushed_to_disk_before_it_replaces_the_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _file(tmp_path / "ws")
    events: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        events.append(f"replace {Path(dst).name}")
        real_replace(src, dst)

    real_link = os.link

    def link(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        events.append(f"link {Path(dst).name}")
        real_link(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "link", link)
    settings.save_local_only(settings.read_settings(path), True)
    assert events == [
        "fsync", "link harness.toml.orig", "fsync", "replace harness.toml.bak", "fsync", "replace harness.toml",
    ]  # fmt: skip


def test_every_hand_written_file_is_kept_whole_and_no_copy_is_overwritten(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_local_only(settings.read_settings(path), True)  # first hand-written file: .orig
    second = ORIGINAL.replace("# who signs", "# the second hand edit")
    path.write_text(second, encoding="utf-8")  # the engineer edits by hand again (no writer marker)
    current = settings.save_local_only(settings.read_settings(path), False)
    settings.save_local_only(current, True)  # a writer-written file: no new copy
    third = ORIGINAL.replace("# who signs", "# the third hand edit")
    path.write_text(third, encoding="utf-8")
    settings.save_local_only(settings.read_settings(path), False)
    folder = path.parent
    assert folder.joinpath("harness.toml.orig").read_text(encoding="utf-8") == ORIGINAL
    assert folder.joinpath("harness.toml.orig.2").read_text(encoding="utf-8") == second
    assert folder.joinpath("harness.toml.orig.3").read_text(encoding="utf-8") == third
    assert sorted(p.name for p in folder.iterdir()) == [
        "harness.toml", "harness.toml.bak", "harness.toml.orig", "harness.toml.orig.2", "harness.toml.orig.3",
    ]  # fmt: skip


def test_a_kept_copy_created_meanwhile_is_never_overwritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that appears at the chosen copy name just before the copy is made moves the copy to the next name."""
    path = _file(tmp_path / "ws")
    intruder = path.with_name("harness.toml.orig")
    real_link = os.link

    def link(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst) == intruder and not intruder.exists():
            intruder.write_text("created meanwhile", encoding="utf-8")  # appears a moment before the copy
        real_link(src, dst)

    monkeypatch.setattr(os, "link", link)
    settings.save_local_only(settings.read_settings(path), True)
    assert intruder.read_text(encoding="utf-8") == "created meanwhile"
    assert path.with_name("harness.toml.orig.2").read_text(encoding="utf-8") == ORIGINAL


def test_a_kept_copy_is_made_where_hard_links_are_not_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without hard links (FAT, exFAT, some shares) the copy falls back to an exclusive create, never over a file."""
    path = _file(tmp_path / "ws")
    path.with_name("harness.toml.orig").write_text("an earlier copy", encoding="utf-8")

    def no_links(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError(1, "hard links are not supported on this file system")

    monkeypatch.setattr(os, "link", no_links)
    settings.save_local_only(settings.read_settings(path), True)
    assert path.with_name("harness.toml.orig").read_text(encoding="utf-8") == "an earlier copy"
    assert path.with_name("harness.toml.orig.2").read_text(encoding="utf-8") == ORIGINAL
    assert not [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def _dxf_server() -> dict[str, Any]:
    section = _server()
    section["profile"] = "dxf_mcp"
    section["build"] = {"version": "0.1.0"}
    return section


def test_a_new_tool_can_be_declared_on_a_generic_section(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _dxf_server())
    settings.save_server_declared_tool(settings.read_settings(path), "test", "dxf_own_read", "read", "never")
    written = _sections(path)
    assert written["servers"]["test"]["declared_tools"] == {"dxf_own_read": {"effect": "read", "confirm": "never"}}


def test_a_stricter_declaration_of_a_profiled_tool_is_written(tmp_path: Path) -> None:
    # dxf_get_server_info is profiled read (confirm never); write/approved only tightens it.
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _dxf_server())
    settings.save_server_declared_tool(settings.read_settings(path), "test", "dxf_get_server_info", "write", "approved")
    assert _sections(path)["servers"]["test"]["declared_tools"] == {
        "dxf_get_server_info": {"effect": "write", "confirm": "approved"}
    }


def test_a_looser_declaration_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    # dxf_delete_entities is profiled write/approved; read/never loosens it on both axes.
    path = _file(tmp_path / "ws")
    settings.save_server(settings.read_settings(path), "test", _dxf_server())
    before = path.read_text(encoding="utf-8")
    with pytest.raises(settings.SettingsRefusedError, match="only make it stricter"):
        settings.save_server_declared_tool(settings.read_settings(path), "test", "dxf_delete_entities", "read", "never")
    assert path.read_text(encoding="utf-8") == before


def test_a_declaration_on_a_non_generic_section_is_refused(tmp_path: Path) -> None:
    path = _file(tmp_path / "ws")
    section = _server()
    section["adapter"] = "etabs-mcp"
    section["product"] = "ETABS"
    section.pop("profile")
    section["audit_log"] = False
    section["args"] = ["--toolsets", "core", "--timeout-fast", "1", "--timeout-normal", "1", "--timeout-long", "1"]
    section["build"] = {"version": "0.1.0", "server_commit": "0" * 40, "uv_lock_sha256": "1" * 64}
    settings.save_server(settings.read_settings(path), "test", section)
    with pytest.raises(settings.SettingsRefusedError, match="packaged and reviewed"):
        settings.save_server_declared_tool(settings.read_settings(path), "test", "etabs_own", "read", "never")
