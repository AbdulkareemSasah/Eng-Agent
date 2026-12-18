"""The interface's own log: what it did and what went wrong, kept in memory for the logs page and the diagnostics
file. The harness keeps its own journal and logs in the project folder; this is only the interface's side.

Nothing here writes a secret: entries come from the interface's own messages, and a value typed into a secret field
never reaches a log call.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime

LOGGER_NAME = "eng_ui"
CAPACITY = 2000


@dataclass(frozen=True)
class LogEntry:
    at: datetime
    level: str  # DEBUG, INFO, WARNING, ERROR, CRITICAL
    source: str  # the logger name below eng_ui
    message: str


class MemoryLog(logging.Handler):
    """Keeps the last ``CAPACITY`` records."""

    def __init__(self, capacity: int = CAPACITY) -> None:
        super().__init__(logging.DEBUG)
        self._entries: deque[LogEntry] = deque(maxlen=capacity)
        self._guard = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            message += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
        entry = LogEntry(datetime.fromtimestamp(record.created, UTC), record.levelname, record.name, message)
        with self._guard:
            self._entries.append(entry)

    def entries(self) -> tuple[LogEntry, ...]:
        with self._guard:
            return tuple(self._entries)

    def clear(self) -> None:
        with self._guard:
            self._entries.clear()


_HANDLER = MemoryLog()


def install() -> MemoryLog:
    """Attach the memory log to the interface's logger once."""
    logger = logging.getLogger(LOGGER_NAME)
    if _HANDLER not in logger.handlers:
        logger.addHandler(_HANDLER)
    logger.setLevel(logging.INFO)
    return _HANDLER


def logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


def memory() -> MemoryLog:
    return _HANDLER


def as_text(entries: tuple[LogEntry, ...]) -> str:
    return "\n".join(f"{e.at:%Y-%m-%d %H:%M:%S} {e.level:<8} {e.source}: {e.message}" for e in entries)
