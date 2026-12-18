"""Machine-level host-instance lock (plan 0002 T7; spec 0002 AC13, AC14, section 4.4.1).

Two `HostLocks` objects in one process stand for two engine processes: the OS lock belongs to the open file, so the
second one is refused exactly as another process would be. A holder that died is simulated by releasing its handles,
which is what the OS does when the process ends.
"""

import logging
import os
from pathlib import Path
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock

from eng_harness.servers._hostlock import (
    _RECORD_READ_ATTEMPTS,
    _RECORD_READ_RETRY_DELAY_S,
    HolderRecord,
    HostLocks,
    _read_record_bytes,
    default_lock_dir,
)
from eng_harness.servers._procinfo import ProcessIdentity

INSTANCE = ProcessIdentity(pid=100, started_at="boot:5000", exe_name="ETABS.exe")
REUSED = ProcessIdentity(pid=100, started_at="boot:9000", exe_name="ETABS.exe")


def _locks(lock_dir: Path, run_id: str, engine_pid: int = 11) -> HostLocks:
    engine = ProcessIdentity(pid=engine_pid, started_at=f"boot:{engine_pid}", exe_name="python")
    return HostLocks(lock_dir, run_id=run_id, engine=engine, clock=FixedClock(1_700_000_000_000))


def test_second_driver_refused(tmp_path: Path) -> None:
    first, second = _locks(tmp_path, "run-A"), _locks(tmp_path, "run-B", engine_pid=12)
    first.acquire("ETABS", INSTANCE)
    with pytest.raises(ContractError) as refused:
        second.acquire("ETABS", INSTANCE)
    assert refused.value.detail.code is ErrorCode.HOST_LOCKED
    assert refused.value.detail.retryable is False
    assert "run-A" in refused.value.detail.message
    assert "run-B" not in refused.value.detail.message
    first.release_all()  # a release frees the instance for the second driver
    second.acquire("ETABS", INSTANCE)


def test_stale_and_pid_reuse(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    dead = _locks(tmp_path, "run-A")
    dead.acquire("ETABS", INSTANCE)
    dead.release_all()  # the holder died: the OS released its lock, the file stays
    taker = _locks(tmp_path, "run-B", engine_pid=12)
    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._hostlock"):
        taker.acquire("ETABS", INSTANCE)
    assert any("run-A" in record.getMessage() and "took over" in record.getMessage() for record in caplog.records)
    holder = taker.holder("ETABS", INSTANCE)
    assert holder is not None
    assert holder.run_id == "run-B"
    # The same pid with another start time is another instance, hence another lock file: no conflict with a live holder.
    other = _locks(tmp_path, "run-C", engine_pid=13)
    other.acquire("ETABS", REUSED)
    assert taker.path("ETABS", INSTANCE) != other.path("ETABS", REUSED)


def test_holder_record_and_file_name(tmp_path: Path) -> None:
    locks = _locks(tmp_path, "run-A")
    assert locks.holder("ETABS", INSTANCE) is None  # no file yet
    locks.acquire("ETABS", INSTANCE)
    assert locks.path("ETABS", INSTANCE) == tmp_path / "host-ETABS-100-boot_5000.lock"
    assert locks.holder("ETABS", INSTANCE) == HolderRecord(
        engine_pid=11, engine_started_at="boot:11", run_id="run-A", acquired_at="2023-11-14T22:13:20.000Z"
    )


def test_acquire_again_is_a_no_op_and_files_stay(tmp_path: Path) -> None:
    locks = _locks(tmp_path, "run-A")
    locks.acquire("ETABS", INSTANCE)
    locks.acquire("ETABS", INSTANCE)  # idempotent for the holder
    locks.release_all()
    locks.release_all()
    assert locks.path("ETABS", INSTANCE).exists()  # lock files are never deleted (spec 4.4.1)
    locks.acquire("ETABS", INSTANCE)  # and can be taken again


def _complete_frame(tmp_path: Path) -> bytes:
    """The framed holder record a live writer leaves, read whole from a real lock file."""
    writer = _locks(tmp_path, "run-A")
    writer.acquire("ETABS", INSTANCE)
    writer.release_all()  # the file stays; releasing lets every platform re-open it for the read
    return writer.path("ETABS", INSTANCE).read_bytes()[1:]


def _scripted_locks(tmp_path: Path, script: list[bytes]) -> tuple[HostLocks, list[float], list[int]]:
    """A `HostLocks` whose record reads follow `script` and whose retry sleeps are recorded, never waited."""
    sleeps: list[float] = []
    reads: list[int] = []
    script_iter = iter(script)

    def read_bytes(path: Path) -> bytes:
        del path
        reads.append(1)
        return next(script_iter)

    engine = ProcessIdentity(pid=12, started_at="boot:12", exe_name="python")
    locks = HostLocks(
        tmp_path,
        run_id="run-B",
        engine=engine,
        clock=FixedClock(1_700_000_000_000),
        read_bytes=read_bytes,
        sleep=sleeps.append,
    )
    return locks, sleeps, reads


def test_live_holder_record_empty_then_complete(tmp_path: Path) -> None:
    complete = _complete_frame(tmp_path)
    locks, sleeps, reads = _scripted_locks(tmp_path, [b"", complete])
    assert locks.holder("ETABS", INSTANCE) == HolderRecord(
        engine_pid=11, engine_started_at="boot:11", run_id="run-A", acquired_at="2023-11-14T22:13:20.000Z"
    )
    assert sleeps == [_RECORD_READ_RETRY_DELAY_S]
    assert len(reads) == 2  # the valid frame stops the re-reads


def test_live_holder_record_torn_then_complete(tmp_path: Path) -> None:
    complete = _complete_frame(tmp_path)
    torn = complete[:10]  # a full header but a partial payload: the length prefix names more bytes
    locks, sleeps, reads = _scripted_locks(tmp_path, [torn, complete])
    assert locks.holder("ETABS", INSTANCE) == HolderRecord(
        engine_pid=11, engine_started_at="boot:11", run_id="run-A", acquired_at="2023-11-14T22:13:20.000Z"
    )
    assert sleeps == [_RECORD_READ_RETRY_DELAY_S]
    assert len(reads) == 2  # the valid frame stops the re-reads


def test_record_still_invalid_after_the_bound(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Plan 0002 T26: 5 attempts, 0.01 s between reads; a changed constant must fail here, not slip past CI mutation.
    assert _RECORD_READ_ATTEMPTS == 5
    assert _RECORD_READ_RETRY_DELAY_S == 0.01
    complete = _complete_frame(tmp_path)
    torn = complete[:10]  # a full header but a partial payload: the length prefix names more bytes
    corrupt = bytes(bytearray(complete[:8]) + bytes([complete[8] ^ 0x01]) + complete[9:])
    locks, sleeps, reads = _scripted_locks(tmp_path, [b"", torn, corrupt, b"", torn])
    caplog.clear()  # _complete_frame's writer acquire on the fresh file still logs its empty-record warning once
    # (a taken lock reads the previous record once, as before B-672); count only the holder call below
    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._hostlock"):
        assert locks.holder("ETABS", INSTANCE) is None
    assert len(reads) == _RECORD_READ_ATTEMPTS
    assert sleeps == [_RECORD_READ_RETRY_DELAY_S] * (_RECORD_READ_ATTEMPTS - 1)
    warnings = [record for record in caplog.records if record.name == "eng_harness.servers._hostlock"]
    assert len(warnings) == 1


def test_missing_lock_file_is_not_re_read(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    sleeps: list[float] = []
    reads: list[int] = []

    def read_bytes(path: Path) -> bytes:
        del path
        reads.append(1)
        raise FileNotFoundError("no lock file yet")

    engine = ProcessIdentity(pid=12, started_at="boot:12", exe_name="python")
    locks = HostLocks(
        tmp_path,
        run_id="run-B",
        engine=engine,
        clock=FixedClock(1_700_000_000_000),
        read_bytes=read_bytes,
        sleep=sleeps.append,
    )
    with caplog.at_level(logging.WARNING, logger="eng_harness.servers._hostlock"):
        assert locks.holder("ETABS", INSTANCE) is None
    assert len(reads) == 1  # a missing file returns at once: nothing to re-read
    assert sleeps == []
    assert [record for record in caplog.records if record.name == "eng_harness.servers._hostlock"] == []


def test_taken_lock_reads_the_previous_record_once(tmp_path: Path) -> None:
    """A taken lock reads the previous record once, with no re-read wait (finding R3)."""
    sleeps: list[float] = []
    reads: list[int] = []

    def read_bytes(path: Path) -> bytes:
        reads.append(1)
        return _read_record_bytes(path)

    def taken_locks(lock_dir: Path, run_id: str, engine_pid: int) -> HostLocks:
        engine = ProcessIdentity(pid=engine_pid, started_at=f"boot:{engine_pid}", exe_name="python")
        return HostLocks(
            lock_dir,
            run_id=run_id,
            engine=engine,
            clock=FixedClock(1_700_000_000_000),
            read_bytes=read_bytes,
            sleep=sleeps.append,
        )

    taken_locks(tmp_path / "fresh", "run-B", 12).acquire("ETABS", INSTANCE)  # brand-new file, empty record
    assert len(reads) == 1
    assert sleeps == []

    dead = _locks(tmp_path, "run-A")
    dead.acquire("ETABS", INSTANCE)
    dead.release_all()  # the holder died: the OS released its lock, a complete record stays
    reads.clear()
    taker = taken_locks(tmp_path, "run-C", 13)
    taker.acquire("ETABS", INSTANCE)
    assert len(reads) == 1
    assert sleeps == []
    holder = taker.holder("ETABS", INSTANCE)
    assert holder is not None
    assert holder.run_id == "run-C"


def test_refusal_without_a_readable_record(tmp_path: Path) -> None:
    # A record torn by a crash reads as `b"not json"` after the lock byte; it is scripted through the
    # read seam because Windows refuses a write to the held lock file (byte 0 is locked there).
    first = _locks(tmp_path, "run-A")
    first.acquire("ETABS", INSTANCE)
    second, _sleeps, _reads = _scripted_locks(tmp_path, [b"not json"] * _RECORD_READ_ATTEMPTS)
    with pytest.raises(ContractError, match="unknown") as refused:
        second.acquire("ETABS", INSTANCE)
    assert refused.value.detail.code is ErrorCode.HOST_LOCKED


def test_default_lock_dir() -> None:
    home = Path("/home/engineer")
    assert default_lock_dir({"XDG_STATE_HOME": "/state"}, home=home, windows=False) == Path("/state/eng/locks")
    assert default_lock_dir({}, home=home, windows=False) == home / ".local" / "state" / "eng" / "locks"
    assert default_lock_dir({"XDG_STATE_HOME": ""}, home=home, windows=False) == home / ".local/state/eng/locks"
    assert default_lock_dir({"LOCALAPPDATA": "/appdata"}, home=home, windows=True) == Path("/appdata/eng/locks")


def test_default_lock_dir_uses_the_session_folder(
    session_host_lock_dir: Any, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Lane 17 concern 1: the session fixture (tests/conftest.py) points the environment at a fresh folder under
    # the session temp dir, so `default_lock_dir(os.environ, ...)` — and every child worker inheriting the
    # environment — stays out of the user's real lock folder, where parallel worktrees' seeded sessions collided.
    lock_dir = default_lock_dir(os.environ, home=Path.home(), windows=os.name == "nt")
    assert lock_dir == session_host_lock_dir.root / "eng" / "locks"
    assert lock_dir.is_relative_to(tmp_path_factory.getbasetemp())
    assert lock_dir != session_host_lock_dir.real_lock_dir
    assert not lock_dir.is_relative_to(session_host_lock_dir.real_lock_dir.parent)
    assert os.environ["LOCALAPPDATA"] == str(session_host_lock_dir.root)
    assert os.environ["XDG_STATE_HOME"] == str(session_host_lock_dir.root)
