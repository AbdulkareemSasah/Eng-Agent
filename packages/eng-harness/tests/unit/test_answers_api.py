"""`eng_harness.answers`: typed answers for a caller without the page (eng-ui linking item 2, lane 22).

Each builder makes the answer the engine accepts, with the same checks as the page (`pages._answers.parse`) and the
engine (`engine._inputs.check_answer`); an answer that names another hash than the request's is refused as stale.
"""

from collections.abc import Callable

import pytest
from eng_contract.ids import FixedClock, SeededIdSource
from pydantic import JsonValue

from eng_harness import answers
from eng_harness.ctx import ApprovalKind
from eng_harness.engine._inputs import Kind, Question, build_request, choice_schema, data_schema
from eng_harness.ports import ApprovalRequest, InputRequest

SHA = "a" * 64
FIELDS: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
}


def _ids() -> SeededIdSource:
    return SeededIdSource(b"answers", FixedClock(1_767_225_600_000, 1))


def _approval(kind: str = ApprovalKind.CHANGE_SET, items: tuple[str, ...] = ("i1", "i2")) -> ApprovalRequest:
    return ApprovalRequest(
        request_id="apr_1", run_id="run_01ARZ3NDEKTSV4RRFFQ69G5FAV", kind=kind, title="Apply the change",
        preview_ref="res_" + "1" * 26, shown_sha256=SHA, binding=(), items=items,
    )  # fmt: skip


def _choice(kind: Kind = "engine.in_flight") -> InputRequest:
    question = Question(name="applied", prompt="Did the write reach the model?", options=("yes", "no", "unknown"))
    return build_request(_ids(), "inp_choice", kind, "A write was interrupted", choice_schema([question]))


def _data() -> InputRequest:
    return build_request(_ids(), "inp_data", "block", "Give the values", data_schema(FIELDS))


def _refused(call: Callable[[], object]) -> answers.AnswerRefusedError:
    with pytest.raises(answers.AnswerRefusedError) as refused:
        call()
    return refused.value


def test_answer_sha256_is_what_an_answer_quotes() -> None:
    assert answers.answer_sha256(_approval()) == SHA
    data = _data()
    assert answers.answer_sha256(data) == data.fields_schema_sha256


def test_approval_answer_approves_and_names_the_engineer() -> None:
    given = answers.approval_answer(_approval(), shown_sha256=SHA, approve=True, by="  Ada  ")
    assert (given.request_id, given.shown_sha256, given.decision, given.by) == ("apr_1", SHA, "approve", "Ada")
    assert (given.rejected_items, dict(given.item_reasons), given.reason) == ((), {}, None)


def test_approval_answer_rejects_with_a_reason_and_items_with_their_own() -> None:
    whole = answers.approval_answer(_approval(), shown_sha256=SHA, approve=False, by="Ada", reason="wrong level")
    assert (whole.decision, whole.reason) == ("reject", "wrong level")
    part = answers.approval_answer(
        _approval(), shown_sha256=SHA, approve=True, by="Ada", rejected_items={"i2": "keep the beam"}
    )
    assert (part.decision, part.rejected_items, dict(part.item_reasons)) == (
        "approve",
        ("i2",),
        {"i2": "keep the beam"},
    )


def test_a_stale_approval_is_refused_as_stale() -> None:
    refused = _refused(lambda: answers.approval_answer(_approval(), shown_sha256="b" * 64, approve=True, by="Ada"))
    assert refused.stale is True
    assert "another version of this request" in str(refused)


@pytest.mark.parametrize(
    ("approve", "by", "rejected", "message"),
    [
        (False, "Ada", {}, "a rejection needs a reason"),
        (True, "", {}, "the name has 1 to 100 characters"),
        (True, "Ada", {"zz": "no"}, "names an item that is not an item of this request"),
        (True, "Ada", {"i1": "a", "i2": "b"}, "every item is rejected: use reject"),
        (True, "Ada", {"i1": " "}, "item i1 is rejected without a reason of its own"),
    ],
)
def test_approval_answers_the_page_would_refuse_are_refused(
    approve: bool, by: str, rejected: dict[str, str], message: str
) -> None:
    refused = _refused(
        lambda: answers.approval_answer(_approval(), shown_sha256=SHA, approve=approve, by=by, rejected_items=rejected)
    )
    assert refused.stale is False
    assert message in str(refused)


def test_sign_off_is_an_approval_of_kind_sign_off() -> None:
    sign = _approval(kind=ApprovalKind.SIGN_OFF, items=())
    given = answers.approval_answer(sign, shown_sha256=SHA, approve=True, by="Ada")
    assert given.decision == "approve"


def test_a_sign_off_accepts_each_exception_with_its_own_reason_and_rejects_nothing() -> None:
    """Spec 0006 4.4.6 (Q24): each exception item is accepted with the engineer's reason; no item is rejected."""
    sign = _approval(kind=ApprovalKind.SIGN_OFF, items=("out_0", "exc_1", "exc_2"))
    reasons = {"exc_1": "accepted: the slab is checked by hand", "exc_2": "accepted: temporary support"}
    given = answers.approval_answer(sign, shown_sha256=SHA, approve=True, by="Ada", item_reasons=reasons)
    assert (given.decision, given.rejected_items, dict(given.item_reasons)) == ("approve", (), reasons)
    refused = _refused(
        lambda: answers.approval_answer(sign, shown_sha256=SHA, approve=True, by="Ada", item_reasons={"exc_9": "x"})
    )
    assert "not an item of this request" in str(refused)  # a reason for an item the sign-off does not hold


KINDS: tuple[Kind, ...] = ("engine.in_flight", "engine.host_state", "engine.escalation", "engine.decision")


@pytest.mark.parametrize("kind", KINDS)
def test_choice_answer_fits_the_engine_and_quotes_the_schema(kind: Kind) -> None:
    request = _choice(kind)
    given = answers.choice_answer(
        request, shown_sha256=request.fields_schema_sha256, choices={"applied": "no"}, by="Ada"
    )
    assert (given.request_id, given.shown_sha256, dict(given.choices or {}), given.values, given.by) == (
        "inp_choice",
        request.fields_schema_sha256,
        {"applied": "no"},
        None,
        "Ada",
    )


def _choice_refused(request: InputRequest, choices: dict[str, str]) -> answers.AnswerRefusedError:
    sha = request.fields_schema_sha256
    return _refused(lambda: answers.choice_answer(request, shown_sha256=sha, choices=choices, by="Ada"))


def test_choice_answers_that_do_not_fit_are_refused() -> None:
    request = _choice()
    assert _refused(lambda: answers.choice_answer(request, shown_sha256=SHA, choices={"applied": "no"}, by="A")).stale
    for choices in ({"applied": "maybe"}, {}, {"applied": "no", "other": "x"}):
        assert _choice_refused(request, choices).stale is False
    assert not _refused(lambda: answers.choice_answer(_data(), shown_sha256=_data().fields_schema_sha256,
                                                      choices={"label": "x"}, by="Ada")).stale  # fmt: skip


def test_data_answer_takes_values_for_a_data_request_only() -> None:
    request = _data()
    sha = request.fields_schema_sha256
    given = answers.data_answer(request, shown_sha256=sha, values={"label": "C1"}, by="Ada")
    assert (dict(given.values or {}), given.choices, given.shown_sha256) == ({"label": "C1"}, None, sha)
    assert _refused(lambda: answers.data_answer(request, shown_sha256=SHA, values={"label": "C1"}, by="Ada")).stale
    choice = _choice()
    refused = _refused(
        lambda: answers.data_answer(choice, shown_sha256=choice.fields_schema_sha256, values={"x": 1}, by="Ada")
    )
    assert refused.stale is False
    assert "is not a data request" in str(refused)
    assert not _refused(lambda: answers.data_answer(request, shown_sha256=sha, values={"label": "C1"}, by="")).stale
