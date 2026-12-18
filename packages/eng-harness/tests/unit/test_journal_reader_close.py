"""`JournalReader` closes its read-only connection on any failed open (lane 22, review of #773).

The desktop interface lists runs while they start. A reader that fails on its first read must not keep
`journal.sqlite` open until garbage collection: on Windows an open handle stops a starting engine from renaming or
removing the file. The exception is kept alive here (as a caller that logs it would), so only an explicit close frees
the file.
"""

import sqlite3
from pathlib import Path

import pytest

from eng_harness.errors import JournalIntegrityError
from eng_harness.journal import JournalReader
from eng_harness.journal import _reader as reader_module


def _journal(folder: Path) -> Path:
    folder.mkdir()
    path = folder / "journal.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("create table t (x)")
    connection.commit()
    connection.close()
    return path


@pytest.mark.parametrize("error", [sqlite3.InterfaceError("closed"), sqlite3.Error("busy"), OSError("vanished")])
def test_a_failed_open_frees_the_journal_file_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    path = _journal(tmp_path / "run")

    def failing(connection: sqlite3.Connection) -> list[object]:
        raise error

    monkeypatch.setattr(reader_module, "iter_events", failing)
    with pytest.raises(type(error)) as raised:
        JournalReader(path.parent)
    assert raised.value is error  # re-raised unchanged
    moved = path.with_name("moved.sqlite")
    path.rename(moved)  # fails on Windows while the reader's connection is open
    moved.unlink()
    assert not moved.exists()


def test_an_integrity_failure_still_frees_the_file(tmp_path: Path) -> None:
    path = _journal(tmp_path / "run")  # no `meta` table: the reader refuses it
    with pytest.raises(JournalIntegrityError) as raised:
        JournalReader(path.parent)
    assert "no such table" in raised.value.message
    path.unlink()
    assert not path.exists()
