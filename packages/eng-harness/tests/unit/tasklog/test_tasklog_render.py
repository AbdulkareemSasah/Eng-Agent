"""STORY.md rendering: determinism and fenced owner words with the gloss (plan 0015 T6; spec 0015 AC20, §4.9)."""

import hashlib
from importlib import import_module
from types import ModuleType
from typing import Any

from pydantic import TypeAdapter

from eng_harness.tasklog._records import TaskRecord

_TASK_ID = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_NEED_ID = "need_01KDVDNA00EEHMW00B9ZA4ZDSH_1"
_AT = "2026-11-14T10:00:00Z"
_ZERO_SHA = "0" * 64
_AGENT = "agent:test-tool"
_RECORDS = TypeAdapter(TaskRecord)
_ARABIC = "من فضلك ابن النموذج من الرسومات"
_FENCED_TEXT = "Run `make` then ````` now\n<i>raw</i> and *markdown*\n" + _ARABIC
_GLOSS = "Build the model from the drawings."


def _render_module() -> ModuleType:
    """Import eng_harness.tasklog._render dynamically so pytest collects tests before implementation exists."""
    return import_module("eng_harness.tasklog._render")


def _sha(data: bytes) -> str:
    """The SHA-256 of `data` as lowercase hex (spec 0015 §4.3: the `*_sha256` fields)."""
    return hashlib.sha256(data).hexdigest()


def _payload(kind: str, by: str, seq: int, prev: str, **fields: Any) -> dict[str, Any]:
    """One task-record payload: the common fields of spec 0015 §4.3 plus the kind's fields."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": _TASK_ID,
        "seq": seq,
        "at": _AT,
        "kind": kind,
        "by": by,
        "policy": "full",
        "redactions": [],
        "prev_sha256": prev,
        **fields,
    }


def _records() -> list[TaskRecord]:
    """A complete small task: opened, the request, a narration, a missing need and closed (spec 0015 §4.3)."""
    rows = [
        _payload(
            "task_opened",
            _AGENT,
            1,
            _ZERO_SHA,
            title_en="Build the model from the drawings.",
            agent={"tool": "test-tool"},
            session={"place": "local"},
            repo_commit=_sha(b"repo")[:40],
            integration_branch="build/v1",
            harness_version="0.1.0-test",
        ),
        _payload(
            "owner_words",
            _AGENT,
            2,
            "a" * 64,
            role="request",
            lang="ar",
            text=_FENCED_TEXT,
            text_sha256=_sha(_FENCED_TEXT.encode("utf-8")),
            gloss_en=_GLOSS,
        ),
        _payload("narration", _AGENT, 3, "b" * 64, text_en="The drawings were read."),
        _payload(
            "not_found",
            _AGENT,
            4,
            "c" * 64,
            need_id=_NEED_ID,
            category="no_workflow",
            need_en="One workflow from drawings to a model.",
            evidence=["#3"],
            blocking=True,
        ),
        _payload(
            "task_closed",
            _AGENT,
            5,
            "d" * 64,
            status="BLOCKED",
            summary_en="The model was not built.",
            open_needs=[_NEED_ID],
        ),
    ]
    return [_RECORDS.validate_python(row) for row in rows]


def test_render_deterministic() -> None:
    """The same records render to byte-identical STORY.md: LF, UTF-8 without BOM (AC20)."""
    render_story = _render_module().render_story
    first = render_story(_records())
    second = render_story(_records())
    assert first.encode("utf-8") == second.encode("utf-8")
    raw = first.encode("utf-8")
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    assert raw.endswith(b"\n")


def test_render_fenced_words_and_gloss() -> None:
    """Owner words are fenced verbatim with a fence longer than any backtick run; the gloss is labelled (AC20)."""
    out = _render_module().render_story(_records())
    longest_run = 5
    fence = "`" * (longest_run + 1)
    assert f"{fence}text\n{_FENCED_TEXT}\n{fence}\n" in out
    assert "Language: ar" in out
    assert f"Agent's gloss: {_GLOSS}" in out
    assert "<html" not in out.lower()
