"""The reserved `task` option name and the `--task` option of `run`/`resume` (spec 0015 AC36, 4.5.3)."""

import pytest
from pydantic import BaseModel

from eng_harness.cli._options import option_fields, parse_options
from eng_harness.cli._parser import UsageError, build_parser


class _WithTask(BaseModel):
    """An options model with a top-level `task` field, which `--task` owns."""

    task: str = ""
    title: str = ""


def test_generated_option_task_reserved() -> None:
    """Option generation refuses a workflow field named `task` with a usage error naming it (AC36)."""
    with pytest.raises(UsageError, match="task"):
        option_fields(_WithTask)
    with pytest.raises(UsageError, match="task"):
        parse_options(_WithTask, [])

    parser = build_parser()
    run_args, _ = parser.parse_known_args(["run", "some_workflow", "--task", "task_x"])
    assert run_args.task == "task_x"
    resume_args, _ = parser.parse_known_args(["resume", "run_x", "--task", "task_y"])
    assert resume_args.task == "task_y"
    plain_args, _ = parser.parse_known_args(["run", "some_workflow"])
    assert plain_args.task is None
