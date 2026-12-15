"""Drawing sessions through a profiled server (plan 0022 T9; spec 0022 AC17 to AC19, section 4.10).

`build_ports` over the synthetic generic fake, whose test profile carries the `[session]` table: the
run host port copies or imports a working copy, reads state and units from the status tool, saves a
revision and reopens after a restart, all through the profiled session tools. Units come only from
the engineer: the harness opens with no units argument.
"""

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.envelope import Envelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness import adapters
from eng_harness.adapters import build_ports
from eng_harness.servers import ServersConfig

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"
DXF_BYTES = b"0\nSECTION\n2\nHEADER\n9\n-ACADVER\n1\nAC1032\n0\nENDSEC\n0\nEOF\n"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _config(control: Path, *, max_restarts: int = 3) -> ServersConfig:
    """One generic-mcp section with the single `main` role driving the fake (spec 0022 section 4.3)."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": sys.executable,
                    "args": [str(FAKE / "server.py")],
                    "env": {"GENERIC_MCP_FAKE_CONTROL": str(control)},
                    "client_grace_s": 5,
                    "max_restarts_per_run": max_restarts,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def _build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
    *,
    files: dict[str, Path],
    label: str = "session",
    profile_text: str | None = None,
) -> Any:
    """`build_ports` over the fake section, with the profile lookup pointed at the fake's test profile."""
    text = profile_text if profile_text is not None else (FAKE / "profile.toml").read_text(encoding="utf-8")
    monkeypatch.setattr(adapters, "_generic_profile_text", lambda _name: text, raising=False)
    workspace = Workspace(root=tmp_path / f"ws-{label}", classification=LocationClass.LOCAL)
    return build_ports(
        _config(control), workspace, store, run_dir, clock, ids, lock_dir=tmp_path / "locks", files=files
    )


def _arm(control: Path, fault: str, tool: str) -> None:
    """Arm one fake fault in the control file (tests/fakes/generic_mcp/server.py)."""
    control.write_text(json.dumps({"faults": [{"fault": fault, "tool": tool}], "seed": {}}), encoding="utf-8")


def test_working_copy_opens_copy_with_confirmed_units(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC17: the copy's SHA-256 equals the original's, it opens with no units argument, and the status
    `confirmed_units` is honestly unconfirmed until the engineer confirms units himself."""
    source = tmp_path / "src" / "plan.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(DXF_BYTES)

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, files={"plan": source})
        async with ports:
            folder = tmp_path / "attempt"
            copy_key = await ports.host_port.working_copy("plan", folder)
            assert copy_key == "plan@copy"
            copy_path = ports.host_port.model_files(copy_key)[0]
            assert copy_path.resolve().parent == folder.resolve()
            assert copy_path.read_bytes() == DXF_BYTES
            assert _sha256(copy_path.read_bytes()) == _sha256(source.read_bytes())

            instance = await ports.host_port.locate(copy_key)
            assert instance is not None
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert state.loaded is True
            assert state.fingerprint == _sha256(DXF_BYTES)
            assert state.file_sha256 == _sha256(DXF_BYTES)
            assert state.revision == 0

            # The harness supplied no units at open, so the status reports none confirmed yet.
            before = await ports.host_port.read_units(copy_key, instance.instance_id)
            assert (before.loaded, before.ok, before.present) == (True, False, None)

            # The engineer confirms units through the profiled open tool, under his own call.
            opened = await ports.tool_port.call(
                "test_open_drawing",
                {"path": str(copy_path), "drawing_units": "mm"},
                op_id=ids.new_ulid(),
                model=None,
            )
            assert isinstance(opened, SuccessEnvelope)
            after = await ports.host_port.read_units(copy_key, instance.instance_id)
            assert (after.loaded, after.ok, after.present, after.expected) == (True, True, "mm", "mm")

    anyio.run(body)


def test_import_extension_converts_or_refuses(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC17: an import extension converts through `import_tool` to a `.dxf` working copy that opens;
    with no `import_tool`, or for any other extension, the answer is `NOT_SUPPORTED_BY_VERSION`."""
    dwg = tmp_path / "src" / "plan.dwg"
    dwg.parent.mkdir(parents=True)
    dwg.write_bytes(b"fake-dwg-bytes")
    notes = tmp_path / "src" / "notes.txt"
    notes.write_bytes(b"notes")

    async def refused() -> None:
        profile_text = (
            (FAKE / "profile.toml").read_text(encoding="utf-8").replace('import_tool = "test_import_drawing"\n', "")
        )
        ports = _build(
            monkeypatch,
            tmp_path,
            control,
            store,
            run_dir / "refused",
            ids,
            clock,
            files={"plan": dwg, "notes": notes},
            label="refused",
            profile_text=profile_text,
        )
        async with ports:
            with pytest.raises(ContractError) as no_import:
                await ports.host_port.working_copy("plan", tmp_path / "attempt-refused")
            assert no_import.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION
            with pytest.raises(ContractError) as other_ext:
                await ports.host_port.working_copy("notes", tmp_path / "attempt-notes")
            assert other_ext.value.detail.code is ErrorCode.NOT_SUPPORTED_BY_VERSION

    async def converts() -> None:
        ports = _build(
            monkeypatch,
            tmp_path,
            control,
            store,
            run_dir / "converted",
            ids,
            clock,
            files={"plan": dwg},
            label="converted",
        )
        async with ports:
            folder = tmp_path / "attempt-converted"
            copy_key = await ports.host_port.working_copy("plan", folder)
            copy_path = ports.host_port.model_files(copy_key)[0]
            assert copy_path.suffix == ".dxf"
            assert copy_path.resolve().parent == folder.resolve()
            assert copy_path.read_bytes() == b"fake-dwg-bytes"
            instance = await ports.host_port.locate(copy_key)
            assert instance is not None
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert state.loaded is True
            assert state.fingerprint == _sha256(b"fake-dwg-bytes")

    anyio.run(refused)
    anyio.run(converts)


def test_state_from_status_and_unexpected_reply(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC18: `locate`/`model_state` match the bound `drawing_id` in the status reply (called without
    arguments) with the reported sha256 and revision, `loaded: false` once unlisted, and a reply
    without the documented fields is `HOST_ERROR` (`UNEXPECTED_REPLY`)."""
    source = tmp_path / "src" / "plan.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(DXF_BYTES)

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, files={"plan": source})
        async with ports:
            copy_key = await ports.host_port.working_copy("plan", tmp_path / "attempt")
            instance = await ports.host_port.locate(copy_key)
            assert instance is not None
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert (state.loaded, state.revision, state.fingerprint) == (True, 0, _sha256(DXF_BYTES))

            _arm(control, "bad_status_reply", "test_get_model_status")
            with pytest.raises(ContractError) as bad:
                await ports.host_port.model_state(copy_key, instance.instance_id)
            assert bad.value.detail.code is ErrorCode.HOST_ERROR
            assert bad.value.detail.host_code == "UNEXPECTED_REPLY"

            # The fault fires once; the next status read is whole again.
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert state.loaded is True

            closed = await ports.tool_port.call(
                "test_close_drawing", {"drawing_id": instance.instance_id}, op_id=ids.new_ulid(), model=None
            )
            assert isinstance(closed, SuccessEnvelope)
            gone = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert gone.loaded is False
            units = await ports.host_port.read_units(copy_key, instance.instance_id)
            assert (units.loaded, units.ok, units.present) == (False, True, None)
            assert await ports.host_port.locate(copy_key) is None

    anyio.run(body)


def test_save_as_revision_and_restore_hash_check(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC19: `save` writes the run's revision path (never the source), journaled like the CSI
    revisions, and `restore` reopens it with a hash check; a changed file is `CONFLICT`."""
    source = tmp_path / "src" / "plan.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(DXF_BYTES)

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, files={"plan": source})
        async with ports:
            copy_key = await ports.host_port.working_copy("plan", tmp_path / "attempt")
            copy_path = ports.host_port.model_files(copy_key)[0]

            saved = await ports.host_port.save(copy_key, "revision")
            revision_path = run_dir / "copies" / saved.file_name
            assert revision_path.is_file()
            assert revision_path.resolve() != copy_path.resolve()
            assert revision_path.resolve() != source.resolve()
            assert saved.file_sha256 == _sha256(DXF_BYTES)
            assert hashlib.sha256(revision_path.read_bytes()).hexdigest() == saved.file_sha256
            # The working copy and the source are untouched: the save went to the revision path only.
            assert copy_path.read_bytes() == DXF_BYTES
            assert source.read_bytes() == DXF_BYTES
            book = json.loads((run_dir / "adapter" / "revisions.json").read_text(encoding="utf-8"))
            assert book["snapshots"][saved.file_name] == saved.file_sha256
            ledger = [
                json.loads(line)
                for line in (run_dir / "adapter" / "ops.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            assert any(row["tool"] == "test_save_drawing_as" for row in ledger)

            instance = await ports.host_port.restore(copy_key, saved)
            assert instance is not None
            restored_path = ports.host_port.model_files(copy_key)[0]
            assert hashlib.sha256(restored_path.read_bytes()).hexdigest() == saved.file_sha256
            state = await ports.host_port.model_state(copy_key, instance.instance_id)
            assert state.loaded is True
            assert state.fingerprint == saved.file_sha256

            revision_path.write_bytes(b"tampered after save")
            with pytest.raises(ContractError) as changed:
                await ports.host_port.restore(copy_key, saved)
            assert changed.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def test_reopen_after_restart_checks_hash(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """AC19: after a crash (the session epoch changed) the next use reopens by absolute path with a
    hash check; a file changed in between is `CONFLICT`, never adopted."""
    source = tmp_path / "src" / "plan.dxf"
    source.parent.mkdir(parents=True)
    source.write_bytes(DXF_BYTES)

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, files={"plan": source})
        async with ports:
            copy_key = await ports.host_port.working_copy("plan", tmp_path / "attempt")
            copy_path = ports.host_port.model_files(copy_key)[0]
            first = await ports.host_port.locate(copy_key)
            assert first is not None
            epoch_before = ports.host_port.session_epoch("test")

            _arm(control, "crash_during_call", "test_get_model_status")
            crashed: Envelope = await ports.tool_port.call(
                "test_get_model_status", {}, op_id=ids.new_ulid(), model=None
            )
            assert not isinstance(crashed, SuccessEnvelope)
            assert ports.host_port.session_epoch("test") > epoch_before

            second = await ports.host_port.locate(copy_key)
            assert second is not None
            state = await ports.host_port.model_state(copy_key, second.instance_id)
            assert state.loaded is True
            assert state.fingerprint == _sha256(DXF_BYTES)

            _arm(control, "crash_during_call", "test_get_model_status")
            crashed_again: Envelope = await ports.tool_port.call(
                "test_get_model_status", {}, op_id=ids.new_ulid(), model=None
            )
            assert not isinstance(crashed_again, SuccessEnvelope)
            copy_path.write_bytes(b"changed while the server was down")
            with pytest.raises(ContractError) as changed:
                await ports.host_port.locate(copy_key)
            assert changed.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)


def _fake_calls(control: Path, tool: str) -> list[dict[str, Any]]:
    """The calls the fake recorded for `tool` in its control file (tests/fakes/generic_mcp/server.py)."""
    calls = json.loads(control.read_text(encoding="utf-8")).get("calls", [])
    return [call for call in calls if call["tool"] == tool]


def test_host_port_writes_carry_no_confirm(
    tmp_path: Path,
    control: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: ResultStore,
    run_dir: Path,
    ids: SeededIdSource,
    clock: FixedClock,
) -> None:
    """The host port's own writes send no `confirm`: the import to a fresh `.dxf` and the save-as to the
    fresh revision path carry no `confirm` argument, even though the save-as profile entry declares
    `confirm = "approved"` (no approval is in hand at the host port)."""
    dwg = tmp_path / "src" / "plan.dwg"
    dwg.parent.mkdir(parents=True)
    dwg.write_bytes(b"fake-dwg-bytes")

    async def body() -> None:
        ports = _build(monkeypatch, tmp_path, control, store, run_dir, ids, clock, files={"plan": dwg})
        async with ports:
            copy_key = await ports.host_port.working_copy("plan", tmp_path / "attempt")
            saved = await ports.host_port.save(copy_key, "revision")
            assert saved.file_name

    anyio.run(body)
    (import_call,) = _fake_calls(control, "test_import_drawing")
    assert "confirm" not in import_call["args"]
    (save_call,) = _fake_calls(control, "test_save_drawing_as")
    assert "confirm" not in save_call["args"]
