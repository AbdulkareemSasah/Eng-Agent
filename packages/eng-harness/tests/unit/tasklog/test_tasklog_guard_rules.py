"""Rule-level tests of the task-log guard (plan 0015 T2 mutation cover; spec 0015 AC4-AC7, §4.4).

Each test pins one exact behaviour of `eng_harness.tasklog._guard` so that a mutated copy fails: refusal
field and rule, withheld text and markers, redaction offsets and hashes, the scanned fields of every record
kind, overlap handling, the nested detail field, and clean records coming back unchanged. Secret samples are
built from parts (as in `test_tasklog_guard.py`), so no committed line matches a gate secret rule.
"""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

import eng_harness.tasklog._guard as guard_module
from eng_harness.tasklog._guard import GuardRefusalError, guard_record
from eng_harness.tasklog._guard import __all__ as guard_all
from eng_harness.tasklog._records import (
    DidInstead,
    Handoff,
    Narration,
    NotFound,
    NotFoundDetail,
    OwnerWords,
    Problem,
    Redaction,
    RunAttached,
    RunFact,
    RunRefused,
    Searched,
    TaskClosed,
    TaskOpened,
    TaskRecord,
    WithheldAfter,
)

_TESTS = Path(__file__).resolve().parents[2]  # packages/eng-harness/tests
_VECTORS_PATH = _TESTS / "data" / "tasklog" / "secret_vectors.json"
_TASK_ID = "task_01KDVDNA00EEHMW00B9ZA4ZDSH"
_NEED_ID = "need_01KDVDNA00EEHMW00B9ZA4ZDSH_1"
_RUN_ID = "run_01KDVDNA01NEDC4EXH1ZACT2K2"
_AT = "2026-11-14T10:00:00Z"
_ZERO_SHA = "0" * 64
_ZERO_COMMIT = "0" * 40
_AGENT = "agent:test-tool"
_DEV_SESSION = "dev-session:test"
_HARNESS = "harness"
_BEFORE = "note "
_AFTER = " end"
_RECORDS = TypeAdapter(TaskRecord)


def _load_vectors() -> list[dict[str, Any]]:
    """The guard's vector file: gate samples split into parts (joined at run time, never as literals)."""
    raw: Any = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    vectors = raw["vectors"]
    assert isinstance(vectors, list)
    for vector in vectors:
        assert isinstance(vector, dict)
        assert isinstance(vector["id"], str)
        assert isinstance(vector["rule"], str)
        assert isinstance(vector["parts"], list)
        for part in vector["parts"]:
            assert isinstance(part, str)
    return vectors


_VECTORS = _load_vectors()


def _vector(vector_id: str) -> tuple[str, str]:
    """The (rule, joined sample) of one vector."""
    matches = [vector for vector in _VECTORS if vector["id"] == vector_id]
    assert len(matches) == 1
    found = matches[0]
    return found["rule"], "".join(found["parts"])


def _common(kind: str, by: str) -> dict[str, Any]:
    """The common record fields of spec 0015 §4.3."""
    return {
        "schema": "harness.tasklog_record/1",
        "task_id": _TASK_ID,
        "seq": 1,
        "at": _AT,
        "kind": kind,
        "by": by,
        "policy": "full",
        "redactions": [],
        "prev_sha256": _ZERO_SHA,
    }


def _owner_words(
    text: str,
    gloss_en: str | None = None,
    by: str = _AGENT,
    redactions: list[Redaction] | None = None,
) -> OwnerWords:
    """An owner_words record whose text_sha256 is the SHA-256 of the input bytes (spec 0015 §4.3)."""
    payload = _common("owner_words", by) | {
        "role": "request",
        "lang": "ar",
        "text": text,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "gloss_en": gloss_en,
        "redactions": [] if redactions is None else [entry.model_dump() for entry in redactions],
    }
    record = _RECORDS.validate_python(payload)
    assert isinstance(record, OwnerWords)
    return record


def _task_opened(title_en: str = "clean title", by: str = _AGENT) -> TaskOpened:
    """A task_opened record carrying `title_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("task_opened", by)
        | {
            "title_en": title_en,
            "agent": {"tool": "test-tool"},
            "session": {"place": "local"},
            "repo_commit": _ZERO_COMMIT,
            "integration_branch": "build/v1",
            "harness_version": "0.1.0",
        }
    )
    assert isinstance(record, TaskOpened)
    return record


def _narration(text_en: str = "clean narration", by: str = _AGENT) -> Narration:
    """A narration record carrying `text_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(_common("narration", by) | {"text_en": text_en})
    assert isinstance(record, Narration)
    return record


def _searched(for_en: str = "clean search", detail_en: str = "clean detail", by: str = _AGENT) -> Searched:
    """A searched record carrying `for_en` and `detail_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("searched", by)
        | {
            "for_en": for_en,
            "where": "specs",
            "result": "found",
            "detail_en": detail_en,
            "refs": [],
            "catalog": "available",
        }
    )
    assert isinstance(record, Searched)
    return record


def _detail(message_en: str | None = None) -> NotFoundDetail:
    """A nested detail with fixed location fields and the given message (spec 0015 §4.3)."""
    return NotFoundDetail(kind="workflow", field="steps", step_path="a.b", message_en=message_en)


def _not_found(
    need_en: str = "clean need",
    by: str = _AGENT,
    detail: NotFoundDetail | None = None,
) -> NotFound:
    """A not_found record carrying `need_en` and the nested `detail` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("not_found", by)
        | {
            "need_id": _NEED_ID,
            "category": "no_workflow",
            "need_en": need_en,
            "evidence": ["#1"],
            "detail": None if detail is None else detail.model_dump(),
            "blocking": False,
        }
    )
    assert isinstance(record, NotFound)
    return record


def _did_instead(text_en: str = "clean instead", by: str = _AGENT) -> DidInstead:
    """A did_instead record carrying `text_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(_common("did_instead", by) | {"way": "nothing", "text_en": text_en, "refs": []})
    assert isinstance(record, DidInstead)
    return record


def _problem(text_en: str = "clean problem", by: str = _AGENT) -> Problem:
    """A problem record carrying `text_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(_common("problem", by) | {"text_en": text_en, "evidence": ["#1"]})
    assert isinstance(record, Problem)
    return record


def _handoff(
    done_en: str = "clean done",
    left_en: str = "clean left",
    why_en: str = "clean why",
    by: str = _AGENT,
) -> Handoff:
    """A handoff record carrying `done_en`, `left_en` and `why_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("handoff", by) | {"to": "owner", "done_en": done_en, "left_en": left_en, "why_en": why_en}
    )
    assert isinstance(record, Handoff)
    return record


def _run_refused(message_en: str = "clean message", by: str = _AGENT) -> RunRefused:
    """A run_refused record carrying `message_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("run_refused", by)
        | {
            "workflow": "test-flow",
            "exit_code": 4,
            "code": "TLX001",
            "missing": [],
            "message_en": message_en,
        }
    )
    assert isinstance(record, RunRefused)
    return record


def _run_attached(
    by: str = _AGENT,
    workflow: str = "test-flow",
    status: str = "COMPLETED",
    report: str = "clean report",
) -> RunAttached:
    """A run_attached record: no free-text field, so nothing is scanned (spec 0015 §4.3, §4.4)."""
    record = _RECORDS.validate_python(
        _common("run_attached", by)
        | {
            "run_id": _RUN_ID,
            "workflow": workflow,
            "status": status,
            "event_count": 2,
            "last_seq": 2,
            "chain_sha256": _ZERO_SHA,
            "report": report,
            "unreleased_tools": {},
            "timings": {"machine_ms": 3, "waiting_ms": 0, "resumes": 0},
            "model_files": [],
        }
    )
    assert isinstance(record, RunAttached)
    return record


def _run_fact(
    summary_en: str = "clean summary",
    reason: str | None = None,
    owner_text: str | None = None,
    by: str = _AGENT,
) -> RunFact:
    """A run_fact record carrying `summary_en`, `reason` and `owner_text` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("run_fact", by)
        | {
            "run_id": _RUN_ID,
            "journal_seq": 3,
            "event": "step_failed",
            "summary_en": summary_en,
            "reason": reason,
            "owner_text": owner_text,
        }
    )
    assert isinstance(record, RunFact)
    return record


def _task_closed(summary_en: str = "clean summary", next_en: str | None = None, by: str = _AGENT) -> TaskClosed:
    """A task_closed record carrying `summary_en` and `next_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("task_closed", by) | {"status": "DONE", "summary_en": summary_en, "open_needs": [], "next_en": next_en}
    )
    assert isinstance(record, TaskClosed)
    return record


def _withheld_after(reason_en: str = "clean reason", by: str = _AGENT) -> WithheldAfter:
    """A withheld_after record carrying `reason_en` (spec 0015 §4.3)."""
    record = _RECORDS.validate_python(
        _common("withheld_after", by)
        | {
            "target_seq": 1,
            "field": "text",
            "rule": "github-token",
            "span_sha256": _ZERO_SHA,
            "line_sha256_before": _ZERO_SHA,
            "reason_en": reason_en,
        }
    )
    assert isinstance(record, WithheldAfter)
    return record


def _marker(rule: str, span: str) -> str:
    """The expected marker: the rule and the 12-digit fingerprint of the span (spec 0015 §4.4)."""
    return f"<withheld:{rule}:{hashlib.sha256(span.encode('utf-8')).hexdigest()[:12]}>"


def _gh_token(body: str = "a" * 36) -> str:
    """A github-token sample joined from parts (never one literal)."""
    return "gh" + "p_" + body


def _fine_grained(body: str = "11AAAA_bbbb") -> str:
    """A github-fine-grained-token sample joined from parts."""
    return "github" + "_pat_" + body


def _aws_key(body: str = "ABCDEFGH12345678") -> str:
    """An aws-access-key-id sample joined from parts."""
    return "AK" + "IA" + body


def _google_key(body: str = "a" * 35) -> str:
    """A google-api-key sample joined from parts."""
    return "AI" + "za" + body


def _slack_token(letter: str = "b", body: str = "1234-abcd") -> str:
    """A slack-token sample joined from parts."""
    return "xo" + "x" + letter + "-" + body


def _anthropic_key(body: str = "api03-abcdef") -> str:
    """An anthropic-key sample joined from parts."""
    return "sk-" + "ant-" + body


def _pem_block(middle: str = "RSA ") -> str:
    """A private-key sample joined from parts."""
    return "-----BEGIN " + middle + "PRIVATE KEY-----"


def _assign(label: str, sep: str = " = ", quote: str = '"', core: str = "hunter22") -> str:
    """A credential-assignment sample: label, separator and quoted core joined from parts."""
    return label + sep + quote + core + quote


def _posix_path(user: str = "alice", rest: str = "work") -> str:
    """A posix personal-path sample joined from parts; the span ends before `rest`."""
    return "/ho" + "me/" + user + "/" + rest


def _mac_path(user: str = "alice", rest: str = "work") -> str:
    """A mac personal-path sample joined from parts; the span ends before `rest`."""
    return "/Us" + "ers/" + user + "/" + rest


def _win_path(user: str = "alice", drive: str = "C:") -> str:
    """A windows personal-path sample joined from parts; the span is the whole sample."""
    return drive + "\\Us" + "ers\\" + user


_PASS = "pass" + "word"
_SEC = "sec" + "ret"
_TOK = "tok" + "en"
_API_KEY = "api" + "_key"


def _tie_sample() -> str:
    """One span matching two rules at offset 0: a token body ending in `token`, then an assignment tail."""
    label_tail = "tok" + "en"
    return "gh" + "p_" + "A" * 30 + label_tail + "A" + ' = "' + "12345678" + '"'


def test_guard_constants_exact() -> None:
    """The guard's literals: fingerprint digits, `by` value, nested field, user name, exports (§4.4)."""
    assert guard_module.FINGERPRINT_DIGITS == 12
    assert guard_module._HARNESS_BY == "harness"
    assert guard_module._DETAIL_FIELD == "detail.message_en"
    assert guard_module._USER_NAME == r"[A-Za-z0-9._-]+"
    assert guard_all == ["GuardRefusalError", "guard_record"]


def test_guard_rule_table_exact() -> None:
    """The guard's rule names, order, pattern sources and flags match the gate's (spec 0015 §2, §4.4)."""
    names = [rule for rule, _ in guard_module._RULES]
    assert names == [
        "github-token",
        "github-fine-grained-token",
        "aws-access-key-id",
        "google-api-key",
        "slack-token",
        "anthropic-key",
        "private-key",
        "credential-assignment",
        "personal-path",
    ]
    patterns = [pattern.pattern for _, pattern in guard_module._RULES]
    assert patterns == [
        r"ghp_[A-Za-z0-9]{36}",
        r"github_pat_[A-Za-z0-9_]+",
        r"AKIA[0-9A-Z]{16}",
        r"AIza[0-9A-Za-z_-]{35}",
        r"xox[abprs]-[A-Za-z0-9-]+",
        r"sk-ant-[A-Za-z0-9_-]+",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\w*(?:password|secret|token|api_key)\w*[\"']?\s*[:=]\s*([\"'])[^\"'\r\n]{8,}\1",
        r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/",
    ]
    for index, (_, pattern) in enumerate(guard_module._RULES):
        if names[index] == "credential-assignment":
            assert pattern.flags & re.IGNORECASE != 0
        else:
            assert pattern.flags & re.IGNORECASE == 0


def test_refusal_error_names_field_and_rule_exact() -> None:
    """The refusal names field then rule with `: `, and carries both as attributes (spec 0015 §4.4, §6)."""
    first = GuardRefusalError("text_en", "github-token")
    assert first.field == "text_en"
    assert first.rule == "github-token"
    assert str(first) == "text_en: github-token"
    second = GuardRefusalError("detail.message_en", "personal-path")
    assert second.field == "detail.message_en"
    assert second.rule == "personal-path"
    assert str(second) == "detail.message_en: personal-path"


def test_refuse_earliest_match_wins_first_rule_early() -> None:
    """The earliest span wins when the first rule matches before the last rule (spec 0015 §4.4)."""
    token = _gh_token()
    path = _posix_path()
    text = f"{_BEFORE}{token} middle {path}{_AFTER}"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_narration(text))
    assert caught.value.field == "text_en"
    assert caught.value.rule == "github-token"
    assert str(caught.value) == "text_en: github-token"
    assert token not in str(caught.value)


def test_refuse_earliest_match_wins_last_rule_early() -> None:
    """The earliest span wins even when it belongs to the last rule (spec 0015 §4.4)."""
    path = _posix_path()
    key = _aws_key()
    text = f"{_BEFORE}{path} middle {key}{_AFTER}"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_narration(text))
    assert caught.value.field == "text_en"
    assert caught.value.rule == "personal-path"
    assert path not in str(caught.value)


def test_refuse_tie_keeps_gate_rule_order() -> None:
    """A same-offset tie keeps rule order: github-token beats credential-assignment (spec 0015 §4.4)."""
    sample = _tie_sample()
    assert sample.startswith("ghp_")
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_narration(f"{_BEFORE}{sample}{_AFTER}"))
    assert caught.value.field == "text_en"
    assert caught.value.rule == "github-token"


def test_refuse_each_vector_rule() -> None:
    """Every vector sample is refused in an agent field with its rule, never echoed (§4.4, AC7)."""
    for vector in _VECTORS:
        vector_id = vector["id"]
        assert isinstance(vector_id, str)
        rule, sample = _vector(vector_id)
        with pytest.raises(GuardRefusalError) as caught:
            guard_record(_narration(f"noted {sample} today"))
        assert caught.value.field == "text_en", vector_id
        assert caught.value.rule == rule, vector_id
        assert sample not in str(caught.value), vector_id


def test_withhold_each_vector_rule() -> None:
    """Every vector sample is withheld from owner text with a marker and one entry (§4.4, AC7)."""
    for vector in _VECTORS:
        vector_id = vector["id"]
        assert isinstance(vector_id, str)
        rule, sample = _vector(vector_id)
        text = f"please handle {sample} now"
        guarded = guard_record(_owner_words(text))
        assert isinstance(guarded, OwnerWords), vector_id
        assert len(guarded.redactions) == 1, vector_id
        assert guarded.redactions[0].rule == rule, vector_id
        assert sample not in guarded.text, vector_id
        assert f"<withheld:{rule}:" in guarded.text, vector_id


def test_withhold_single_span_exact() -> None:
    """One span: exact text, marker, offsets and hash; the original hash is kept (spec 0015 §4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    start = len(_BEFORE)
    end = start + len(sample)
    assert text[start:end] == sample
    assert guarded.text == f"{_BEFORE}{_marker(rule, sample)}{_AFTER}"
    assert guarded.text_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert guarded.redactions == [
        Redaction(
            field="text",
            rule=rule,
            start=start,
            end=end,
            span_sha256=hashlib.sha256(sample.encode("utf-8")).hexdigest(),
        )
    ]


def test_withhold_marker_fingerprint_is_12_hex() -> None:
    """The marker is `<withheld:rule:fp12>`: exactly 12 lowercase hex digits of the span hash (§4.4)."""
    sample = _aws_key()
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    digest = hashlib.sha256(sample.encode("utf-8")).hexdigest()
    assert guarded.text == f"{_BEFORE}<withheld:aws-access-key-id:{digest[:12]}>{_AFTER}"
    match = re.fullmatch(r"<withheld:([a-z-]+):([0-9a-f]{12})>", guarded.text[len(_BEFORE) : -len(_AFTER)])
    assert match is not None
    assert match.group(1) == "aws-access-key-id"
    assert match.group(2) == digest[:12]
    assert len(match.group(2)) == 12


def test_withhold_two_spans_sorted_by_position() -> None:
    """Two spans out of rule order are rebuilt in position order with original offsets (§4.4)."""
    path_sample = _posix_path()
    path_span = path_sample.removesuffix("work")
    token = _gh_token()
    middle = " middle "
    text = f"{_BEFORE}{path_sample}{middle}{token}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    path_start = len(_BEFORE)
    path_end = path_start + len(path_span)
    token_start = path_start + len(path_sample) + len(middle)
    token_end = token_start + len(token)
    assert text[path_start:path_end] == path_span
    assert text[token_start:token_end] == token
    assert guarded.text == (
        f"{_BEFORE}{_marker('personal-path', path_span)}work{middle}{_marker('github-token', token)}{_AFTER}"
    )
    assert guarded.redactions == [
        Redaction(
            field="text",
            rule="personal-path",
            start=path_start,
            end=path_end,
            span_sha256=hashlib.sha256(path_span.encode("utf-8")).hexdigest(),
        ),
        Redaction(
            field="text",
            rule="github-token",
            start=token_start,
            end=token_end,
            span_sha256=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        ),
    ]


def test_withhold_same_secret_twice_offsets_original() -> None:
    """Repeated spans each get an entry with offsets in the original text, not the rebuilt one (§4.4)."""
    sample = _slack_token()
    middle = " then "
    text = f"{_BEFORE}{sample}{middle}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    first = len(_BEFORE)
    second = first + len(sample) + len(middle)
    assert text[first : first + len(sample)] == sample
    assert text[second : second + len(sample)] == sample
    marked = _marker("slack-token", sample)
    assert guarded.text == f"{_BEFORE}{marked}{middle}{marked}{_AFTER}"
    assert [entry.start for entry in guarded.redactions] == [first, second]
    assert [entry.end for entry in guarded.redactions] == [first + len(sample), second + len(sample)]
    assert [entry.rule for entry in guarded.redactions] == ["slack-token", "slack-token"]


def test_withhold_overlapped_span_skipped() -> None:
    """A span inside an earlier one is skipped: the assignment wins, the inner token adds nothing (§4.4)."""
    sample = _assign(_PASS, core=_gh_token())
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    start = len(_BEFORE)
    end = start + len(sample)
    assert text[start:end] == sample
    assert guarded.text == f"{_BEFORE}{_marker('credential-assignment', sample)}{_AFTER}"
    assert len(guarded.redactions) == 1
    assert guarded.redactions[0].rule == "credential-assignment"
    assert guarded.redactions[0].start == start
    assert guarded.redactions[0].end == end


def test_withhold_adjacent_spans_both_kept() -> None:
    """Spans that touch (end == start) are both withheld: only true overlap is skipped (§4.4)."""
    first_sample = _gh_token("a" * 36)
    second_sample = _gh_token("b" * 36)
    text = f"{_BEFORE}{first_sample}{second_sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    first = len(_BEFORE)
    joint = first + len(first_sample)
    end = joint + len(second_sample)
    assert text[first:joint] == first_sample
    assert text[joint:end] == second_sample
    assert guarded.text == (
        f"{_BEFORE}{_marker('github-token', first_sample)}{_marker('github-token', second_sample)}{_AFTER}"
    )
    assert len(guarded.redactions) == 2


def test_withhold_secret_at_start_and_end() -> None:
    """Spans at offset 0 and at the very end keep empty surroundings and exact offsets (§4.4)."""
    head = _aws_key()
    tail = _google_key()
    text = f"{head} middle {tail}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    assert text[: len(head)] == head
    assert text[len(text) - len(tail) :] == tail
    assert guarded.text == f"{_marker('aws-access-key-id', head)} middle {_marker('google-api-key', tail)}"
    assert [entry.start for entry in guarded.redactions] == [0, len(head) + len(" middle ")]
    assert [entry.end for entry in guarded.redactions] == [len(head), len(text)]


def test_withhold_only_secret() -> None:
    """Text that is exactly one span becomes exactly its marker, offsets 0..len (§4.4)."""
    sample = _anthropic_key()
    guarded = guard_record(_owner_words(sample))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == _marker("anthropic-key", sample)
    assert guarded.redactions == [
        Redaction(
            field="text",
            rule="anthropic-key",
            start=0,
            end=len(sample),
            span_sha256=hashlib.sha256(sample.encode("utf-8")).hexdigest(),
        )
    ]


def test_withhold_empty_text_unchanged() -> None:
    """Empty owner text has no span and comes back as the same object (spec 0015 §4.4)."""
    record = _owner_words("")
    assert guard_record(record) is record


def test_withhold_preserves_existing_redactions_first() -> None:
    """New entries are appended after the record's existing redactions (spec 0015 §4.3, §4.4)."""
    old = Redaction(field="text", rule="aws-access-key-id", start=3, end=9, span_sha256=_ZERO_SHA)
    sample = _gh_token()
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text, redactions=[old]))
    assert isinstance(guarded, OwnerWords)
    start = len(_BEFORE)
    assert guarded.redactions[0] == old
    assert len(guarded.redactions) == 2
    assert guarded.redactions[1].rule == "github-token"
    assert guarded.redactions[1].start == start
    assert guarded.redactions[1].end == start + len(sample)


def test_owner_gloss_dirty_refused() -> None:
    """Owner `gloss_en` is agent text: a hit is refused naming the field and rule (spec 0015 §4.4)."""
    rule, sample = _vector("aws")
    assert rule == "aws-access-key-id"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_owner_words("clean owner words", gloss_en=f"noted {sample} today"))
    assert caught.value.field == "gloss_en"
    assert caught.value.rule == rule
    assert sample not in str(caught.value)


def test_owner_gloss_dirty_refused_before_text() -> None:
    """A dirty gloss is refused even when the owner text is dirty too: refuse runs first (§4.4)."""
    rule, sample = _vector("google")
    assert rule == "google-api-key"
    text_rule, text_sample = _vector("slack")
    assert text_rule == "slack-token"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_owner_words(f"handle {text_sample} now", gloss_en=f"noted {sample} today"))
    assert caught.value.field == "gloss_en"
    assert caught.value.rule == rule


def test_owner_text_withheld_gloss_untouched() -> None:
    """Withholding the owner text leaves a clean gloss byte-identical (spec 0015 §4.4)."""
    rule, sample = _vector("anthropic")
    assert rule == "anthropic-key"
    gloss = "a clean English gloss"
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text, gloss_en=gloss))
    assert isinstance(guarded, OwnerWords)
    assert guarded.gloss_en == gloss
    assert guarded.text == f"{_BEFORE}{_marker(rule, sample)}{_AFTER}"


def test_owner_by_harness_still_owner_path() -> None:
    """Owner words with `by == harness` take the owner path: text withheld, hash kept (§4.4)."""
    rule, sample = _vector("pem")
    assert rule == "private-key"
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text, by=_HARNESS))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == f"{_BEFORE}{_marker(rule, sample)}{_AFTER}"
    assert guarded.text_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert len(guarded.redactions) == 1


def test_owner_clean_returns_same_object() -> None:
    """Clean owner words, with or without a gloss, come back as the same object (§4.4)."""
    plain = _owner_words("clean owner words")
    assert guard_record(plain) is plain
    glossed = _owner_words("clean owner words", gloss_en="clean gloss")
    assert guard_record(glossed) is glossed


def test_agent_each_field_refused() -> None:
    """Every agent free-text field is refused with its field name and rule (spec 0015 §4.3, §4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    dirty = f"noted {sample} today"
    cases: list[tuple[str, TaskRecord, str]] = [
        ("task_opened", _task_opened(title_en=dirty), "title_en"),
        ("owner_words", _owner_words("clean owner words", gloss_en=dirty), "gloss_en"),
        ("narration", _narration(dirty), "text_en"),
        ("searched-for", _searched(for_en=dirty), "for_en"),
        ("searched-detail", _searched(detail_en=dirty), "detail_en"),
        ("not_found", _not_found(need_en=dirty), "need_en"),
        ("did_instead", _did_instead(dirty), "text_en"),
        ("problem", _problem(dirty), "text_en"),
        ("handoff-done", _handoff(done_en=dirty), "done_en"),
        ("handoff-left", _handoff(left_en=dirty), "left_en"),
        ("handoff-why", _handoff(why_en=dirty), "why_en"),
        ("run_refused", _run_refused(message_en=dirty), "message_en"),
        ("run_fact-summary", _run_fact(summary_en=dirty), "summary_en"),
        ("run_fact-reason", _run_fact(reason=dirty), "reason"),
        ("run_fact-owner", _run_fact(owner_text=dirty), "owner_text"),
        ("task_closed-summary", _task_closed(summary_en=dirty), "summary_en"),
        ("task_closed-next", _task_closed(next_en=dirty), "next_en"),
        ("withheld_after", _withheld_after(reason_en=dirty), "reason_en"),
    ]
    assert len(cases) == 18
    for label, record, field in cases:
        with pytest.raises(GuardRefusalError) as caught:
            guard_record(record)
        assert caught.value.field == field, label
        assert caught.value.rule == rule, label
        assert sample not in str(caught.value), label


def test_agent_first_dirty_field_wins() -> None:
    """With several dirty fields the refusal names the first in check order (spec 0015 §4.4)."""
    gh_rule, token = _vector("github-token")
    assert gh_rule == "github-token"
    aws_rule, aws = _vector("aws")
    assert aws_rule == "aws-access-key-id"
    slack_rule, slack = _vector("slack")
    assert slack_rule == "slack-token"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_searched(for_en=f"a {token} b", detail_en=f"a {aws} b"))
    assert caught.value.field == "for_en"
    assert caught.value.rule == gh_rule
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_handoff(done_en=f"a {token} b", left_en=f"a {aws} b", why_en=f"a {slack} b"))
    assert caught.value.field == "done_en"
    assert caught.value.rule == gh_rule
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_run_fact(summary_en=f"a {token} b", reason=f"a {aws} b", owner_text=f"a {slack} b"))
    assert caught.value.field == "summary_en"
    assert caught.value.rule == gh_rule
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_task_closed(summary_en=f"a {token} b", next_en=f"a {aws} b"))
    assert caught.value.field == "summary_en"
    assert caught.value.rule == gh_rule


def test_agent_none_fields_skipped() -> None:
    """A None field is skipped, not a stop: dirt after it is still refused (spec 0015 §4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_run_fact(summary_en="clean summary", reason=None, owner_text=f"a {sample} b"))
    assert caught.value.field == "owner_text"
    assert caught.value.rule == rule
    clean = _task_closed(summary_en="clean summary", next_en=None)
    assert guard_record(clean) is clean


def test_agent_run_attached_ignores_non_text_fields() -> None:
    """run_attached has no free-text field: samples in report fields come back unchanged (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    record = _run_attached(report=f"report {sample} here", workflow=f"flow {sample}", status=f"odd {sample}")
    assert guard_record(record) is record


def test_agent_dev_session_refused() -> None:
    """Only `by == harness` is withheld: a dev-session record is refused like an agent one (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_narration(f"noted {sample} today", by=_DEV_SESSION))
    assert caught.value.field == "text_en"
    assert caught.value.rule == rule


def test_agent_clean_returns_same_object() -> None:
    """A clean agent record comes back as the same object (spec 0015 §4.4)."""
    record = _narration("clean narration")
    assert guard_record(record) is record


def test_agent_harness_same_text_diverge() -> None:
    """The same dirty text is refused for the agent and withheld for the harness (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    text = f"{_BEFORE}{sample}{_AFTER}"
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(_narration(text))
    assert caught.value.rule == rule
    guarded = guard_record(_narration(text, by=_HARNESS))
    assert isinstance(guarded, Narration)
    assert guarded.text_en == f"{_BEFORE}{_marker(rule, sample)}{_AFTER}"
    assert len(guarded.redactions) == 1
    assert guarded.redactions[0].field == "text_en"


def test_agent_nested_detail_dirty_refused() -> None:
    """A hit in `not_found.detail.message_en` is refused naming `detail.message_en` (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    message = f"at {sample} here"
    record = _not_found(need_en="clean need", detail=_detail(message_en=message))
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(record)
    assert caught.value.field == "detail.message_en"
    assert caught.value.rule == rule
    assert sample not in str(caught.value)
    assert message not in str(caught.value)


def test_agent_nested_none_detail_unchanged() -> None:
    """A clean need with no detail comes back as the same object (spec 0015 §4.4)."""
    record = _not_found(need_en="clean need", detail=None)
    assert guard_record(record) is record


def test_agent_nested_none_message_unchanged() -> None:
    """A clean need with a messageless detail comes back as the same object (§4.4)."""
    record = _not_found(need_en="clean need", detail=_detail(message_en=None))
    assert guard_record(record) is record


def test_agent_nested_clean_message_need_dirty_refused() -> None:
    """The top-level field is checked before the nested message: need wins (§4.4)."""
    need_rule, need_sample = _vector("github-token")
    assert need_rule == "github-token"
    aws_rule, aws = _vector("aws")
    assert aws_rule == "aws-access-key-id"
    record = _not_found(need_en=f"a {need_sample} b", detail=_detail(message_en=f"a {aws} b"))
    with pytest.raises(GuardRefusalError) as caught:
        guard_record(record)
    assert caught.value.field == "need_en"
    assert caught.value.rule == need_rule


def test_harness_nested_detail_dirty_withheld() -> None:
    """A harness hit in the nested message is withheld; location fields stay put (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    message = f"{_BEFORE}{sample}{_AFTER}"
    record = _not_found(need_en="clean need", by=_HARNESS, detail=_detail(message_en=message))
    guarded = guard_record(record)
    assert isinstance(guarded, NotFound)
    assert guarded.detail is not None
    assert guarded.detail.kind == "workflow"
    assert guarded.detail.field == "steps"
    assert guarded.detail.step_path == "a.b"
    assert guarded.detail.message_en == f"{_BEFORE}{_marker(rule, sample)}{_AFTER}"
    assert guarded.need_en == "clean need"
    assert len(guarded.redactions) == 1
    assert guarded.redactions[0].field == "detail.message_en"
    assert guarded.redactions[0].rule == rule
    assert guarded.redactions[0].start == len(_BEFORE)
    assert guarded.redactions[0].end == len(_BEFORE) + len(sample)


def test_harness_nested_none_message_unchanged() -> None:
    """A harness need with a messageless detail is skipped, not withheld from None (§4.4)."""
    record = _not_found(need_en="clean need", by=_HARNESS, detail=_detail(message_en=None))
    assert guard_record(record) is record


def test_harness_nested_both_dirty() -> None:
    """A harness need and nested message both dirty: both withheld, need entry first (§4.4)."""
    need_rule, need_sample = _vector("github-token")
    assert need_rule == "github-token"
    aws_rule, aws = _vector("aws")
    assert aws_rule == "aws-access-key-id"
    message = f"{_BEFORE}{aws}{_AFTER}"
    record = _not_found(need_en=f"see {need_sample} here", by=_HARNESS, detail=_detail(message_en=message))
    guarded = guard_record(record)
    assert isinstance(guarded, NotFound)
    assert guarded.need_en == f"see {_marker(need_rule, need_sample)} here"
    assert guarded.detail is not None
    assert guarded.detail.message_en == f"{_BEFORE}{_marker(aws_rule, aws)}{_AFTER}"
    assert [entry.field for entry in guarded.redactions] == ["need_en", "detail.message_en"]
    assert [entry.rule for entry in guarded.redactions] == [need_rule, aws_rule]


def test_harness_each_field_withheld() -> None:
    """Every harness free-text field is withheld with an entry naming the field (§4.3, §4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    dirty = f"noted {sample} today"
    marked = f"noted {_marker(rule, sample)} today"
    start = len("noted ")
    end = start + len(sample)
    cases: list[tuple[str, TaskRecord, list[str]]] = [
        ("task_opened", _task_opened(title_en=dirty, by=_HARNESS), ["title_en"]),
        ("narration", _narration(dirty, by=_HARNESS), ["text_en"]),
        ("searched", _searched(for_en=dirty, detail_en=dirty, by=_HARNESS), ["for_en", "detail_en"]),
        ("not_found", _not_found(need_en=dirty, by=_HARNESS), ["need_en"]),
        ("did_instead", _did_instead(dirty, by=_HARNESS), ["text_en"]),
        ("problem", _problem(dirty, by=_HARNESS), ["text_en"]),
        (
            "handoff",
            _handoff(done_en=dirty, left_en=dirty, why_en=dirty, by=_HARNESS),
            ["done_en", "left_en", "why_en"],
        ),
        ("run_refused", _run_refused(message_en=dirty, by=_HARNESS), ["message_en"]),
        (
            "run_fact",
            _run_fact(summary_en=dirty, reason=dirty, owner_text=dirty, by=_HARNESS),
            ["summary_en", "reason", "owner_text"],
        ),
        ("task_closed", _task_closed(summary_en=dirty, next_en=dirty, by=_HARNESS), ["summary_en", "next_en"]),
        ("withheld_after", _withheld_after(reason_en=dirty, by=_HARNESS), ["reason_en"]),
    ]
    assert len(cases) == 11
    for label, record, fields in cases:
        guarded = guard_record(record)
        assert [entry.field for entry in guarded.redactions] == fields, label
        assert [entry.rule for entry in guarded.redactions] == [rule] * len(fields), label
        for entry in guarded.redactions:
            assert entry.start == start, label
            assert entry.end == end, label
        dumped = guarded.model_dump(by_alias=True)
        for field in fields:
            assert dumped[field] == marked, label


def test_harness_none_fields_skipped() -> None:
    """A harness None field is skipped, not a stop: dirt after it is withheld (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    record = _run_fact(summary_en="clean summary", reason=None, owner_text=f"a {sample} b", by=_HARNESS)
    guarded = guard_record(record)
    assert isinstance(guarded, RunFact)
    assert guarded.summary_en == "clean summary"
    assert guarded.reason is None
    assert guarded.owner_text == f"a {_marker(rule, sample)} b"
    assert len(guarded.redactions) == 1
    assert guarded.redactions[0].field == "owner_text"


def test_harness_run_attached_ignores_non_text_fields() -> None:
    """A harness run_attached has no free-text field either: it comes back unchanged (§4.4)."""
    rule, sample = _vector("github-token")
    assert rule == "github-token"
    record = _run_attached(by=_HARNESS, report=f"report {sample} here")
    assert guard_record(record) is record


def test_harness_clean_returns_same_object() -> None:
    """A clean harness record comes back as the same object (spec 0015 §4.4)."""
    record = _narration("clean narration", by=_HARNESS)
    assert guard_record(record) is record


def test_clean_records_unchanged_identity() -> None:
    """Clean records of every kind come back as the same object, agent or harness (§4.4)."""
    builders: list[tuple[str, Callable[[str], TaskRecord]]] = [
        ("task_opened", lambda by: _task_opened(by=by)),
        ("owner_words", lambda by: _owner_words("clean owner words", by=by)),
        ("narration", lambda by: _narration(by=by)),
        ("searched", lambda by: _searched(by=by)),
        ("not_found", lambda by: _not_found(by=by)),
        ("did_instead", lambda by: _did_instead(by=by)),
        ("problem", lambda by: _problem(by=by)),
        ("handoff", lambda by: _handoff(by=by)),
        ("run_refused", lambda by: _run_refused(by=by)),
        ("run_attached", lambda by: _run_attached(by=by)),
        ("run_fact", lambda by: _run_fact(by=by)),
        ("task_closed", lambda by: _task_closed(by=by)),
        ("withheld_after", lambda by: _withheld_after(by=by)),
    ]
    assert len(builders) == 13
    for label, make in builders:
        for by in (_AGENT, _HARNESS):
            record = make(by)
            assert guard_record(record) is record, f"{label} {by}"


def test_rule_github_token() -> None:
    """github-token: the prefix plus 36 alnum; shorter, broken or uppercased shapes stay clean (§4.4)."""
    sample = _gh_token()
    text = f"{_BEFORE}{sample}{_AFTER}"
    guarded = guard_record(_owner_words(text))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == f"{_BEFORE}{_marker('github-token', sample)}{_AFTER}"
    assert len(guarded.redactions) == 1
    assert guarded.redactions[0].rule == "github-token"
    long_sample = _gh_token("a" * 37)
    long_guarded = guard_record(_owner_words(f"{_BEFORE}{long_sample}{_AFTER}"))
    assert isinstance(long_guarded, OwnerWords)
    assert long_guarded.text == f"{_BEFORE}{_marker('github-token', long_sample[:40])}a{_AFTER}"
    assert long_guarded.redactions[0].end == len(_BEFORE) + 40
    for index, clean in enumerate((_gh_token("a" * 35), "GH" + "P_" + "a" * 36, _gh_token("a" * 35 + "!"))):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_github_fine_grained_token() -> None:
    """github-fine-grained-token: the prefix plus 1 or more word chars (§4.4)."""
    for body in ("x", "11AAAA_bbbb"):
        sample = _fine_grained(body)
        text = f"{_BEFORE}{sample}{_AFTER}"
        guarded = guard_record(_owner_words(text))
        assert isinstance(guarded, OwnerWords)
        assert guarded.text == f"{_BEFORE}{_marker('github-fine-grained-token', sample)}{_AFTER}"
        assert len(guarded.redactions) == 1
    for index, clean in enumerate((_fine_grained(""), "github" + "_pat" + "x")):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_aws_access_key_id() -> None:
    """aws-access-key-id: `AKIA` plus 16 uppercase-or-digit chars (§4.4)."""
    sample = _aws_key()
    guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == f"{_BEFORE}{_marker('aws-access-key-id', sample)}{_AFTER}"
    for index, clean in enumerate((_aws_key("ABCDEFGH1234567"), _aws_key("abcdefgh12345678"))):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_google_api_key() -> None:
    """google-api-key: the prefix plus 35 chars; 34 stay clean (§4.4)."""
    sample = _google_key("_" * 17 + "-" * 18)
    guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == f"{_BEFORE}{_marker('google-api-key', sample)}{_AFTER}"
    record = _owner_words(f"{_BEFORE}{_google_key('a' * 34)}{_AFTER}")
    assert guard_record(record) is record


def test_rule_slack_token() -> None:
    """slack-token: the stem plus a/b/p/r/s, `-`, and a body; other letters stay clean (§4.4)."""
    for letter in "abprs":
        sample = _slack_token(letter=letter)
        guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
        assert isinstance(guarded, OwnerWords)
        assert guarded.text == f"{_BEFORE}{_marker('slack-token', sample)}{_AFTER}", letter
    cleans = (_slack_token(letter="c"), _slack_token(letter="x"), _slack_token(body=""), "XOX" + "B-abcd")
    for index, clean in enumerate(cleans):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_anthropic_key() -> None:
    """anthropic-key: the prefix plus a body; empty or underscored shapes stay clean (§4.4)."""
    sample = _anthropic_key()
    guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
    assert isinstance(guarded, OwnerWords)
    assert guarded.text == f"{_BEFORE}{_marker('anthropic-key', sample)}{_AFTER}"
    assert len(guarded.redactions) == 1
    for index, clean in enumerate((_anthropic_key(""), "sk_" + "ant-x")):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_private_key() -> None:
    """private-key: a BEGIN line naming PRIVATE KEY; other BEGIN lines stay clean (§4.4)."""
    for middle in ("", "RSA ", "EC ", "OPENSSH "):
        sample = _pem_block(middle)
        guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
        assert isinstance(guarded, OwnerWords)
        assert guarded.text == f"{_BEFORE}{_marker('private-key', sample)}{_AFTER}", middle
        assert len(guarded.redactions) == 1, middle
    for index, clean in enumerate(("-----BEGIN " + "CERT" + "IFICATE-----", _pem_block("rsa "))):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_credential_assignment() -> None:
    """credential-assignment: each keyword with `=`/`:` and a quoted 8-plus core, any case (§4.4)."""
    positives = [
        _assign(_PASS),
        _assign(_SEC, sep=":", quote="'", core="abcdefgh"),
        _assign(_TOK, sep=": ", core="12345678"),
        _assign(_API_KEY, sep="=", quote="'", core="x" * 24),
        _assign("PASS" + "WORD"),
        _assign("my_pass" + "word"),
        _assign(_TOK + "2"),
    ]
    for index, sample in enumerate(positives):
        guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
        assert isinstance(guarded, OwnerWords), index
        assert guarded.text == f"{_BEFORE}{_marker('credential-assignment', sample)}{_AFTER}", index
        assert len(guarded.redactions) == 1, index
        assert guarded.redactions[0].start == len(_BEFORE), index
    negatives = [
        _assign(_PASS, core="hunter2"),
        _PASS + " = " + "hunter22x",
        _PASS + " = 'hunter22" + '"',
        "nothing to hide here",
    ]
    for index, clean in enumerate(negatives):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index


def test_rule_personal_path() -> None:
    """personal-path: posix, mac and windows shapes; placeholders and slashless stay clean (§4.4)."""
    posix = _posix_path()
    posix_span = posix.removesuffix("work")
    mac = _mac_path()
    mac_span = mac.removesuffix("work")
    windows = _win_path()
    flavored = (("posix", posix, posix_span), ("mac", mac, mac_span), ("windows", windows, windows))
    for label, sample, span in flavored:
        guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
        assert isinstance(guarded, OwnerWords), label
        rest = sample.removeprefix(span)
        assert guarded.text == f"{_BEFORE}{_marker('personal-path', span)}{rest}{_AFTER}", label
        assert len(guarded.redactions) == 1, label
        assert guarded.redactions[0].start == len(_BEFORE), label
        assert guarded.redactions[0].end == len(_BEFORE) + len(span), label
    for drive in ("C:", "c:", "D:"):
        sample = _win_path(user="bob", drive=drive)
        guarded = guard_record(_owner_words(f"{_BEFORE}{sample}{_AFTER}"))
        assert isinstance(guarded, OwnerWords), drive
        assert guarded.text == f"{_BEFORE}{_marker('personal-path', sample)}{_AFTER}", drive
    one = _posix_path(user="b", rest="")
    one_guarded = guard_record(_owner_words(f"{_BEFORE}{one}{_AFTER}"))
    assert isinstance(one_guarded, OwnerWords)
    assert one_guarded.text == f"{_BEFORE}{_marker('personal-path', one)}{_AFTER}"
    docs = _win_path() + "\\Docs"
    docs_guarded = guard_record(_owner_words(f"{_BEFORE}{docs}{_AFTER}"))
    assert isinstance(docs_guarded, OwnerWords)
    assert docs_guarded.text == f"{_BEFORE}{_marker('personal-path', _win_path())}\\Docs{_AFTER}"
    for index, clean in enumerate(("/ho" + "me/<" + "name>/work", "/ho" + "me/" + "alice", "/Us" + "ers/" + "alice")):
        record = _owner_words(f"{_BEFORE}{clean}{_AFTER}")
        assert guard_record(record) is record, index
    empty_user = _posix_path(user="")
    empty_record = _owner_words(f"{_BEFORE}{empty_user}{_AFTER}")
    assert guard_record(empty_record) is empty_record
