"""Lane 22: a block's task-group failure is escalated by its real cause, not the group's wrapper text."""

from eng_harness.engine._runner import _leaf


def test_a_task_group_failure_is_unwrapped_to_its_first_cause() -> None:
    cause = KeyError("max_axial_strength")
    nested = ExceptionGroup("unhandled errors in a TaskGroup", [ExceptionGroup("inner", [cause])])
    assert _leaf(nested) is cause
    plain = ValueError("x")
    assert _leaf(plain) is plain
