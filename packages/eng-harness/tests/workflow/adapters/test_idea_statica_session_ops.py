"""IDEA StatiCa working copy and path guards (plan 0020 T6; spec 0020 AC4, section 4.10)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ModelStateStore, Workspace

from eng_harness.adapters._identity import IdentityStore
from eng_harness.adapters.idea_statica_mcp._session_ops import (
    file_sha256,
    make_working_copy,
    new_out_path,
    require_inside_run,
    server_path,
)

_START = 1_700_000_000_000


def _identity(tmp_path: Path) -> IdentityStore:
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    clock = FixedClock(_START)
    return IdentityStore(
        workspace=workspace,
        states=ModelStateStore(workspace, clock),
        ids=SeededIdSource(b"idea-statica-session", clock),
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_working_copy_hash(tmp_path: Path) -> None:
    """AC4: the copy lands in the run folder with the original's hash and a derived identity."""
    run_dir = tmp_path / "run"
    original = tmp_path / "joint.ideaCon"
    original.write_bytes(b"synthetic ideaCon bytes (test fixture, not a model)")
    identity = _identity(tmp_path)
    original_resolution = identity.resolve(original)

    dest, resolution = make_working_copy(identity, original, run_dir / "copies", run_dir)

    assert dest.resolve().is_relative_to(run_dir.resolve())
    assert file_sha256(dest) == _sha(original) == _sha(dest)
    assert resolution.derived_from == original_resolution.model_id
    assert resolution.model_id != original_resolution.model_id
    # A second copy to the same folder is refused, never overwritten.
    with pytest.raises(ContractError) as caught:
        make_working_copy(identity, original, run_dir / "copies", run_dir)
    assert caught.value.detail.code is ErrorCode.CONFLICT


def test_out_path_new_and_distinct(tmp_path: Path) -> None:
    """AC4: `out_path` is a new file inside the run folder, distinct from `path`, every time."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    path = run_dir / "a.ideaCon"
    path.write_bytes(
        b"{}",
    )

    out = new_out_path(path, run_dir)
    assert out.resolve() != path.resolve()
    assert out.resolve().is_relative_to(run_dir.resolve())
    assert not out.exists()

    out.write_bytes(b"{}")
    again = new_out_path(path, run_dir)
    assert again.resolve() != path.resolve()
    assert again.resolve() != out.resolve()
    assert not again.exists()


def test_no_path_outside_run_folder(tmp_path: Path) -> None:
    """AC4: every path passed to the server lies inside the run folder."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    inside = run_dir / "copies" / "joint.ideaCon"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"{}")
    assert require_inside_run(inside, run_dir) == inside.resolve()
    assert server_path(inside, run_dir) == str(inside.resolve())

    outside = tmp_path / "elsewhere" / "joint.ideaCon"
    outside.parent.mkdir()
    outside.write_bytes(b"{}")
    with pytest.raises(ContractError) as caught:
        require_inside_run(outside, run_dir)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "path"
    with pytest.raises(ContractError) as caught_server:
        server_path(outside, run_dir)
    assert caught_server.value.detail.code is ErrorCode.INVALID_ARGUMENT
    # The working-copy source may live outside (the engineer's file); the copy may not.
    identity = _identity(tmp_path)
    with pytest.raises(ContractError) as caught_copy:
        make_working_copy(identity, outside, tmp_path / "elsewhere-copy", run_dir)
    assert caught_copy.value.detail.code is ErrorCode.INVALID_ARGUMENT
