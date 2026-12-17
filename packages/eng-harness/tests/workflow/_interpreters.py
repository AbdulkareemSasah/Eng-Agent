"""A second command path for the running interpreter, for the two-section rigs (lane 18).

The configuration allows one build pin per executable path and the two adapters of a two-section run pin
different builds, so the sections need two different commands for the same interpreter. On Windows the
second command is the `pythonw.exe` sibling; elsewhere it is another entry point the venv ships beside
`sys.executable` (`python3.<minor>`, `python3`, `python`), which still runs inside the same venv.
"""

from __future__ import annotations

import sys
from pathlib import Path


def second_interpreter() -> Path:
    """The sibling of `sys.executable` that runs the same interpreter under a different name.

    On Windows that is `pythonw.exe`. Elsewhere it is the first existing of `python3.<minor>`, `python3`,
    `python` beside `sys.executable` whose name differs from it.

    Raises:
        RuntimeError: elsewhere, when no differently named sibling exists.
    """
    executable = Path(sys.executable)
    platform: str = sys.platform  # widened: warn_unreachable must not prune either branch per host
    if platform.startswith("win"):
        return executable.with_name("pythonw.exe")
    minor = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for name in (minor, "python3", "python"):
        if name == executable.name:
            continue
        candidate = executable.with_name(name)
        if candidate.exists():
            return candidate
    raise RuntimeError(
        f"no second interpreter beside {executable}: none of {minor}, python3 or python exists there"
        " under a name different from the running executable"
    )
