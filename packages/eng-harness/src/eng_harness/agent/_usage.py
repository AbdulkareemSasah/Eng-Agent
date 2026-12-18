"""The project's record of the conversation layer's model calls (lane 22, decided for v1, owner may change).

Purpose: every model call the conversation makes (a turn, a run's reply, a run setup proposal) appends one line to
`<project>/.eng/usage.jsonl` with the provider, the model and the token counts exactly as the provider reported them
(input, output, cache read, cache write). A call that reported no figures is not recorded; nothing is estimated and
no price is kept here (prices are the engineer's own entries in the app). Decision points keep theirs in the run
journal, as before.
Units: tokens. Errors: none raised; an unreadable line is skipped when read.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from eng_harness.agent._readers import ENG_DIR

_FILE = "usage.jsonl"
_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


@dataclass(frozen=True)
class UsageEntry:
    """One model call: when, what made it (`turn`, `run_reply`, `proposal`), for which conversation turn or run."""

    at: str
    kind: str
    ref: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


def record_usage(folder: Path | None, kind: str, ref: str, usage: Mapping[str, object]) -> None:
    """Append one call's figures to the project's ledger; nothing when there are no figures or no folder."""
    if folder is None or not usage:
        return
    line = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "kind": kind,
        "ref": ref,
        **{k: usage.get(k) for k in ("provider", "model")},
        **{
            k: int(str(usage.get(k) or 0))
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        },
    }
    path = folder / ENG_DIR / _FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")


def usage(folder: Path) -> list[UsageEntry]:
    """The project's recorded model calls, oldest first."""
    path = folder / ENG_DIR / _FILE
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            data = json.loads(line)
            found.append(UsageEntry(**{k: data[k] for k in UsageEntry.__dataclass_fields__ if k in data}))
        except ValueError, TypeError, KeyError:
            continue
    return found
