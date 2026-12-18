"""Typed answers for a caller that is not the page: the desktop interface (eng-ui linking item 2).

Purpose: build the `ApprovalAnswer` or `InputAnswer` the engine accepts from what the engineer chose on another
screen, with exactly the checks of the page (spec 0006 4.4.5: `pages._answers.parse`, same messages) and of the
engine (`engine._inputs.check_answer`), so an answer refused on the page is refused here too. Every answer quotes the
hash of what the engineer was shown: `shown_sha256` of an approval, `fields_schema_sha256` of an input request
(`answer_sha256`). An answer quoting another hash is stale and refused, never re-bound (ADR-0027).

Request kinds a gateway meets on its ports:
- `ApprovalPort`: an `ApprovalRequest` whose `kind` is an `eng_harness.ctx.ApprovalKind`: `change_set`, `promotion`,
  `sign_off` (the engineer's sign-off of a run) or `info`. Answer with `approval_answer`.
- `InputPort`: an `InputRequest` of kind `block` (data the workflow asks for; answer with `data_answer`) or a choice of
  kind `engine.in_flight` (a write interrupted by a stop: did it reach the model), `engine.host_state` (the model
  changed outside the run), `engine.escalation` or `engine.decision` (a decision point asks the engineer). Answer a
  choice with `choice_answer`: one option value per question of `fields_schema`.

Units: none. Errors: `AnswerRefusedError` (`stale` true for another hash); nothing is journaled by these functions,
the engine journals the answer it takes.
"""

from collections.abc import Mapping
from http import HTTPStatus

from eng_contract.errors import ContractError
from pydantic import JsonValue

from eng_harness.engine import _inputs
from eng_harness.pages import _answers
from eng_harness.ports import ApprovalAnswer, ApprovalRequest, InputAnswer, InputRequest

_STALE = "the page was shown for another version of this request"


class AnswerRefusedError(Exception):
    """An answer the page or the engine would refuse; `stale` when it quotes another hash than the open request's."""

    def __init__(self, message: str, *, stale: bool = False) -> None:
        super().__init__(message)
        self.stale = stale


def answer_sha256(request: ApprovalRequest | InputRequest) -> str:
    """The hash an answer to `request` quotes: `shown_sha256` of an approval, `fields_schema_sha256` of an input."""
    return _answers.bound_sha256(request)


def approval_answer(
    request: ApprovalRequest, *, shown_sha256: str, approve: bool, by: str, reason: str | None = None,
    rejected_items: Mapping[str, str] | None = None, acknowledged_unreleased: bool = False,
    item_reasons: Mapping[str, str] | None = None,
) -> ApprovalAnswer:  # fmt: skip
    """The engineer's answer to an approval, checked as the page checks a posted form.

    `rejected_items` maps each item the engineer rejects to its own reason (an approval with some items rejected);
    `item_reasons` maps an item the engineer accepts to their written reason, as a sign-off accepts each exception
    (`exc_<n>`) with its own reason (spec 0006 4.4.6, Q24); the item stays accepted and nothing about it changes.
    a rejection of the whole request (`approve` false) needs `reason`. `by` is the engineer's name (trimmed, 1 to 100
    characters, no control character).

    Raises:
        AnswerRefusedError: stale for another `shown_sha256`; otherwise for an invalid name, a rejection without a
            reason, an item that is not the request's, a rejected item without its own reason, or every item rejected
            in an approval.
    """
    form = {
        "shown_sha256": shown_sha256,
        "by": by,
        "decision": "approve" if approve else "reject",
        "reason": reason or "",
    }
    for item, text in (item_reasons or {}).items():
        form[_answers.REASON + item] = text
    for item, text in (rejected_items or {}).items():
        form[_answers.REJECT + item], form[_answers.REASON + item] = "on", text
    if acknowledged_unreleased:
        form["acknowledged_unreleased"] = "on"
    try:
        submission = _answers.parse(request, form)
    except _answers.AnswerError as refused:
        raise AnswerRefusedError(str(refused), stale=refused.status == HTTPStatus.CONFLICT) from None
    answer = submission.answer()
    if not isinstance(answer, ApprovalAnswer):  # `parse` of an approval request gives an approval
        raise AnswerRefusedError("the request is not an approval")
    return answer


def choice_answer(request: InputRequest, *, shown_sha256: str, choices: Mapping[str, str], by: str) -> InputAnswer:
    """The engineer's choice: one option value per question of the request's schema, checked by page and engine.

    Raises:
        AnswerRefusedError: stale for another `fields_schema_sha256`; otherwise for an invalid name, no choice, an
            unknown question or option, a missing question, or a request that takes data, not a choice.
    """
    form = {"shown_sha256": shown_sha256, "by": by} | {_answers.CHOICE + name: value for name, value in choices.items()}
    try:
        answer = _answers.parse(request, form).answer()
    except _answers.AnswerError as refused:
        raise AnswerRefusedError(str(refused), stale=refused.status == HTTPStatus.CONFLICT) from None
    if not isinstance(answer, InputAnswer):
        raise AnswerRefusedError("the request is not an input request")
    _engine_check(request, answer)
    return answer


def data_answer(request: InputRequest, *, shown_sha256: str, values: Mapping[str, JsonValue], by: str) -> InputAnswer:
    """The engineer's values for a data request (kind `block`); the engine validates them against the workflow's model.

    Raises:
        AnswerRefusedError: stale for another `fields_schema_sha256`; otherwise for a request that is a choice, an
            invalid name, or an answer the engine refuses.
    """
    if shown_sha256 != request.fields_schema_sha256:
        raise AnswerRefusedError(_STALE, stale=True)
    if request.kind != "block" or request.fields_schema.get(_inputs.MARKER) != "data":
        raise AnswerRefusedError(f"request {request.request_id} is not a data request: answer it with a choice")
    try:
        name = _answers.engineer_name(by)
    except _answers.AnswerError as refused:
        raise AnswerRefusedError(str(refused)) from None
    answer = InputAnswer(request_id=request.request_id, shown_sha256=shown_sha256, values=dict(values), by=name)
    _engine_check(request, answer)
    return answer


def _engine_check(request: InputRequest, answer: InputAnswer) -> None:
    try:
        _inputs.check_answer(request, answer)
    except ContractError as refused:
        raise AnswerRefusedError(refused.detail.message) from None


__all__ = ["AnswerRefusedError", "answer_sha256", "approval_answer", "choice_answer", "data_answer"]
