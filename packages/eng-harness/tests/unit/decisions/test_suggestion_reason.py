"""The decision model's reason is kept on its suggestion as shadow evidence (lane 22, decided for v1, owner may change):
present only when the model gave one, left out of the record otherwise, so older records read and write as before."""

from eng_harness.decisions._cascade import _model_entry
from eng_harness.decisions._record import Suggestion
from eng_harness.decisions.interfaces import ChoiceAnswer, ProviderInfo

INFO = ProviderInfo(provider="p", model="m", version="1", is_local=True, supports_batch=False)
VALUES = ("accept", "reject")


def test_a_reason_is_kept_on_the_shadow_suggestion() -> None:
    entry = _model_entry(INFO, "accept", ChoiceAnswer(choice="accept", confidence=0.7, reason="All pass."), VALUES,
                         True, 0.9, 12)  # fmt: skip
    assert (entry.outcome, entry.choice, entry.confidence, entry.reason) == ("shadow", "accept", 0.7, "All pass.")
    assert entry.model_dump(mode="json", by_alias=True)["reason"] == "All pass."


def test_no_reason_leaves_the_record_as_before() -> None:
    entry = _model_entry(INFO, "accept", ChoiceAnswer(choice="accept", confidence=0.7), VALUES, True, 0.9, 12)
    assert entry.reason is None
    assert "reason" not in entry.model_dump(mode="json", by_alias=True)


def test_an_older_record_without_a_reason_still_reads() -> None:
    old = {"tier": 2, "by": "model:p/m@1", "outcome": "shadow", "choice": "accept", "confidence": 0.7,
           "latency_ms": 5, "shadow": True}  # fmt: skip
    assert Suggestion.model_validate(old).reason is None


def test_a_bare_confidence_is_still_judged_as_before() -> None:
    entry = _model_entry(INFO, "accept", 0.95, VALUES, False, 0.9, 1)
    assert (entry.outcome, entry.confidence, entry.reason) == ("accepted", 0.95, None)


def test_the_tokens_a_provider_reported_are_kept_on_its_suggestion() -> None:
    answer = ChoiceAnswer(choice="accept", confidence=0.7, input_tokens=120, output_tokens=30)
    entry = _model_entry(INFO, "accept", answer, VALUES, True, 0.9, 12)
    assert (entry.input_tokens, entry.output_tokens) == (120, 30)
    dumped = entry.model_dump(mode="json", by_alias=True)
    assert (dumped["input_tokens"], dumped["output_tokens"]) == (120, 30)
    plain = _model_entry(INFO, "accept", ChoiceAnswer(choice="accept", confidence=0.7), VALUES, True, 0.9, 12)
    assert "input_tokens" not in plain.model_dump(mode="json", by_alias=True)
