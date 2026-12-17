"""A decision model's shadow suggestion reaches the ask card read-only (lane 22, decided for v1): the linked gateway
copies the evidence the engine put on the decision request, labelled with the harness's own label, and nothing else."""

from eng_harness import runs
from eng_harness.ports import InputRequest

from eng_ui.harness_link import _input_fields, _shadow_suggestions

SHADOW = "accept (accept); confidence 0.82; by openrouter"


def _request() -> InputRequest:
    evidence = {"type": "string", "readOnly": True, "x-eng-evidence": True}
    schema = {
        "type": "object",
        "x-eng-input": "choice",
        "properties": {
            "req": {"type": "string", "title": "Review the footing design", "enum": ["accept", "reject"]},
            "req_0": {**evidence, "title": "Counts", "default": "PASSED 3", "maxLength": 8},
            "req_shadow_0": {**evidence, "title": runs.SHADOW_SUGGESTION_LABEL, "default": SHADOW, "maxLength": 50},
        },
        "required": ["req"],
    }
    return InputRequest.model_validate(
        {
            "request_id": "dec_1", "kind": "engine.decision", "title": "Review", "fields_schema": schema,
        }
    )  # fmt: skip


def test_only_the_shadow_suggestions_are_copied_and_they_are_never_a_field() -> None:
    request = _request()
    assert _shadow_suggestions(request) == (SHADOW,)
    fields = _input_fields(request)
    assert [f.name for f in fields] == ["req"]
    assert fields[0].suggested == ""  # nothing is chosen for the engineer
