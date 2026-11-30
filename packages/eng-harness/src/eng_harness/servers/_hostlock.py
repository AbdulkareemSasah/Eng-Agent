"""Machine-level host-instance lock (plan 0002 T7; spec 0002 AC13, AC14, section 4.4.1).

One lock file per host instance, keyed by program, pid and start time, in a folder shared by every workspace of the
machine. An opaque-key form (`acquire_key`) keys by program and a caller-supplied key string (for example a hash of a
pipe name when the host reports no process id; spec 0011 §4.12) — the module never names a product. The lock is an
exclusive non-blocking OS lock on byte 0 (`_runlock._try_lock`: `fcntl.flock`, `msvcrt.locking`) held until release or
process exit; the OS frees it when the holder dies, so stale locks need no cleanup. The holder record is a
length-prefixed frame with a CRC-32 checksum from byte 1 on (byte 0 stays free for the Windows byte-range lock,
which would otherwise stop other processes reading the record). A reader validates the frame and re-reads it,
waiting briefly between reads, while it is incomplete (a live holder's in-progress write); a frame still invalid
after the bound reads as unreadable, like a crashed writer's torn record. Lock files are never deleted. No units
are involved.
"""

import hashlib
import json
import logging
import os
import re
import struct
import time
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import Clock
from pydantic import BaseModel, ConfigDict

from eng_harness._runlock import _try_lock
from eng_harness.servers._procinfo import ProcessIdentity

logger = logging.getLogger(__name__)
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")  # characters kept out of a file name (a Linux start time holds ":")
_RECORD_AT = 1  # the holder record starts after the lock byte
_RECORD_HEADER = struct.Struct(">II")  # payload length in bytes, then its CRC-32 (spec 0002 AC54, section 4.4.1)
# Bounded re-reads of a live holder's incomplete frame: software timing, not engineering values (plan 0002 T26).
_RECORD_READ_ATTEMPTS = 5
_RECORD_READ_RETRY_DELAY_S = 0.01


class HolderRecord(BaseModel):
    """Who holds (or last held) the lock of an instance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    engine_pid: int
    engine_started_at: str
    run_id: str
    acquired_at: str


def _read_record_bytes(path: Path) -> bytes:
    """The holder-record bytes of `path`, read from after the lock byte (readers take no lock)."""
    with path.open("rb") as handle:
        handle.seek(_RECORD_AT)
        return handle.read()


def _decode_record(raw: bytes) -> HolderRecord:
    """The record in a framed `raw` read; raises `ValueError` when the frame is empty, torn or corrupt."""
    if len(raw) < _RECORD_HEADER.size:
        raise ValueError(f"empty or short record frame: {len(raw)} bytes")
    length, checksum = _RECORD_HEADER.unpack_from(raw)
    payload = raw[_RECORD_HEADER.size : _RECORD_HEADER.size + length]
    if len(payload) < length:
        raise ValueError(f"torn record frame: header names {length} payload bytes, read {len(payload)}")
    if zlib.crc32(payload) != checksum:
        raise ValueError("record frame checksum mismatch")
    return HolderRecord.model_validate_json(payload)


def default_lock_dir(env: Mapping[str, str], *, home: Path, windows: bool) -> Path:
    """The lock folder: `eng/locks` under `LOCALAPPDATA` (Windows), else under `XDG_STATE_HOME` or `~/.local/state`."""
    if windows:
        return Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local") / "eng" / "locks"
    return Path(env.get("XDG_STATE_HOME") or home / ".local" / "state") / "eng" / "locks"


class HostLocks:
    """The locks one engine process holds on host instances."""

    def __init__(
        self,
        lock_dir: Path,
        *,
        run_id: str,
        engine: ProcessIdentity,
        clock: Clock,
        read_bytes: Callable[[Path], bytes] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """Locks go in `lock_dir`; `engine` and `run_id` identify this driver in the holder record.

        `read_bytes` (default: the bytes after the lock byte) and `sleep` (default: `time.sleep`) are the seam
        the bounded record re-read uses; tests script them to return an empty or torn frame, then a complete one.
        """
        self._dir, self._run_id, self._engine, self._clock = lock_dir, run_id, engine, clock
        self._held: dict[Path, int] = {}
        self._read_bytes = read_bytes if read_bytes is not None else _read_record_bytes
        self._sleep = sleep if sleep is not None else time.sleep

    def path(self, program: str, instance: ProcessIdentity) -> Path:
        """The lock file of `instance`; another start time of the same pid is another file."""
        name = "-".join(_UNSAFE.sub("_", part) for part in (program, str(instance.pid), instance.started_at))
        return self._dir / f"host-{name}.lock"

    def key_path(self, program: str, key: str) -> Path:
        """The lock file for an opaque `key` (for example a hash of a pipe name); product-neutral."""
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        name = "-".join(_UNSAFE.sub("_", part) for part in (program, digest))
        return self._dir / f"host-{name}.lock"

    def holder(self, program: str, instance: ProcessIdentity) -> HolderRecord | None:
        """The record in the lock file, or None when there is no file or no readable record."""
        return self._holder_at(self.path(program, instance))

    def holder_key(self, program: str, key: str) -> HolderRecord | None:
        """The record for an opaque-key lock, or None when there is no file or no readable record."""
        return self._holder_at(self.key_path(program, key))

    def acquire(self, program: str, instance: ProcessIdentity) -> None:
        """Lock `instance` for this engine; a no-op when it already does.

        Raises:
            ContractError: `HOST_LOCKED` naming the holder's run, when another live engine holds it (never retried).
        """
        self._acquire(
            self.path(program, instance),
            takeover=f"took over the lock of {program} pid {instance.pid} from run %s (dead)",
        )

    def acquire_key(self, program: str, key: str) -> None:
        """Lock the opaque `key` for this engine; a no-op when it already does (`HOST_LOCKED` otherwise)."""
        self._acquire(
            self.key_path(program, key),
            takeover=f"took over the keyed lock of {program} from run %s (dead)",
        )

    def release_all(self) -> None:
        """Release every lock this object holds; the files stay. Idempotent."""
        for fd in self._held.values():
            _try_lock(fd, lock=False)
            os.close(fd)
        self._held.clear()

    def _holder_at(self, path: Path, *, attempts: int = _RECORD_READ_ATTEMPTS) -> HolderRecord | None:
        last_error: ValueError | None = None
        for attempt in range(attempts):
            try:
                raw = self._read_bytes(path)
            except FileNotFoundError:
                return None
            try:
                return _decode_record(raw)
            except ValueError as error:  # an empty or torn frame of a live writer; re-read within the bound
                last_error = error
                if attempt < attempts - 1:
                    self._sleep(_RECORD_READ_RETRY_DELAY_S)
        logger.warning("lock file %s holds no readable record: %s", path.name, last_error)
        return None

    def _acquire(self, path: Path, *, takeover: str) -> None:
        if path in self._held:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        locked = _try_lock(fd)
        # Read after the attempt: a refused lock may face a live writer's in-progress record (bounded
        # re-read), while a taken lock's previous record is final (one read, no wait).
        previous = self._holder_at(path, attempts=1 if locked else _RECORD_READ_ATTEMPTS)
        if not locked:
            os.close(fd)
            run = "unknown" if previous is None else previous.run_id
            raise ContractError(ErrorCode.HOST_LOCKED, f"host instance driven by run {run}")
        if previous is not None:  # the OS released the lock of a holder that died
            logger.warning(takeover, previous.run_id)
        record = HolderRecord(
            engine_pid=self._engine.pid,
            engine_started_at=self._engine.started_at,
            run_id=self._run_id,
            acquired_at=self._clock.now(),
        )
        payload = json.dumps(record.model_dump(), sort_keys=True).encode("utf-8")
        frame = _RECORD_HEADER.pack(len(payload), zlib.crc32(payload)) + payload
        os.lseek(fd, _RECORD_AT, os.SEEK_SET)
        os.write(fd, frame)
        os.ftruncate(fd, _RECORD_AT + len(frame))
        self._held[path] = fd
