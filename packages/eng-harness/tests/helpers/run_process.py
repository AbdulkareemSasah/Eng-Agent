"""The one bounded subprocess runner for eng-harness tests (test code, never shipped).

Callers pass a fixed argv (their own interpreter or a resolved executable), never a shell string;
capture is textual UTF-8. A caller that passes `timeout` gets `subprocess.TimeoutExpired` when the
child is killed at the bound, so a test fails instead of hanging.
"""

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path


def run_process(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `argv` with no shell, captured text output and an optional bound; never raise on exit code."""
    return subprocess.run(  # noqa: S603  # #742: fixed argv from test callers, no shell
        list(argv),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
