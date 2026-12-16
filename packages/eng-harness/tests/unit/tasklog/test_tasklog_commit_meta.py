"""Raw-commit parsing behind `commit_meta` (spec 0015 4.10, spec 0006 AC58).

`commit_meta` reads the raw commit object instead of a git pretty format, so the parser is
tested directly: multi-line subjects, names with spaces and unicode, and malformed headers.
"""

import subprocess
from pathlib import Path

import pytest

from eng_harness.tasklog import _git as gitmod

_AUTHOR = "A U Thor <author@example.com> 1700000000 +0300"
_COMMITTER = "eng-agent task log <tasklog@localhost> 1700003600 +0300"


def _raw(message: str, author: str = _AUTHOR, committer: str = _COMMITTER) -> str:
    return f"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor {author}\ncommitter {committer}\n\n{message}"


def test_multi_line_subject_joins_first_paragraph() -> None:
    meta = gitmod._parse_raw_commit(_raw("line one\nline two\n\nbody text\n"))
    assert meta == (
        "A U Thor",
        "author@example.com",
        "eng-agent task log",
        "tasklog@localhost",
        "line one line two",
        1700003600,
    )


def test_single_line_subject_excludes_body() -> None:
    meta = gitmod._parse_raw_commit(_raw("single subject\n\nbody\nmore body\n"))
    assert meta is not None
    assert meta[4] == "single subject"


def test_subject_skips_leading_blank_lines() -> None:
    meta = gitmod._parse_raw_commit(_raw("\n\nactual subject\nmore of it\n\nbody\n"))
    assert meta is not None
    assert meta[4] == "actual subject more of it"


def test_name_with_spaces_and_unicode() -> None:
    meta = gitmod._parse_raw_commit(
        _raw(
            "subject\n",
            author="José María García Márquez <jose@example.com> 1700000001 -0500",
            committer="Łukasz Żółwik <lukasz@example.com> 1700003601 +0100",
        )
    )
    assert meta == (
        "José María García Márquez",
        "jose@example.com",
        "Łukasz Żółwik",
        "lukasz@example.com",
        "subject",
        1700003601,
    )


@pytest.mark.parametrize(
    "raw",
    [
        # author header without the angle-bracketed email
        _raw("subject\n", author="A U Thor author@example.com 1700000000 +0300"),
        # non-integer committer epoch
        _raw("subject\n", committer="eng-agent task log <tasklog@localhost> soon +0300"),
        # committer epoch without its timezone
        _raw("subject\n", committer="eng-agent task log <tasklog@localhost> 1700003600"),
        # committer header missing altogether
        "tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor A U Thor <a@e.c> 1 +0300\n\nsubject\n",
        # no blank line between headers and message
        "tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor A U Thor <a@e.c> 1 +0300\n"
        "committer C O Mitter <c@e.c> 2 +0300\nsubject\n",
    ],
)
def test_malformed_headers_return_none(raw: str) -> None:
    assert gitmod._parse_raw_commit(raw) is None


def test_commit_meta_reads_the_raw_commit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_run(worktree: Path, *args: str, identity: bool = False) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=_raw("one\ntwo\n\nbody\n"), stderr="")

    monkeypatch.setattr(gitmod, "_run_git", fake_run)
    meta = gitmod.commit_meta(tmp_path, "abc123")
    assert calls == [("cat-file", "commit", "abc123")]
    assert meta is not None
    assert meta[4] == "one two"
    assert meta[5] == 1700003600


def test_commit_meta_none_when_git_cannot_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_run(worktree: Path, *args: str, identity: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=args, returncode=128, stdout="", stderr="fatal")

    monkeypatch.setattr(gitmod, "_run_git", fake_run)
    assert gitmod.commit_meta(tmp_path, "missing") is None
