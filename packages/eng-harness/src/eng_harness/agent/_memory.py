"""The project memory in `<project>/.eng/memory.json`, kept by the harness (lane 22, decided for v1, owner may change).

Purpose: what the project is; the facts the engineer stated, each an exact quote of their message with the turn and
time; the files and what each is; the decisions and approvals; what was done, with its run id and recorded result
(from the journal only); and the conversation's turns. Compaction rule for long conversations: the newest
`KEEP_TURNS` turns stay whole; older turns become one line each (`turn n: <the engineer's words, cut> -> <what was
understood>`) in `earlier`; facts and decisions are never shortened or dropped.
Units: times are UTC ISO 8601. Errors: none raised; an unreadable memory file is set aside and a new one started.
"""

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from eng_harness.agent._readers import ENG_DIR

KEEP_TURNS = 12
_LINE = 160
_VERSION = 1


@dataclass(frozen=True)
class Quoted:
    """An exact quote from the engineer's message, with the turn and time it was said."""

    text: str
    turn: int
    at: str


@dataclass(frozen=True)
class Done:
    """Something done in the project, as its run's journal records it."""

    what: str
    run_id: str
    result: str
    at: str


@dataclass(frozen=True)
class Turn:
    """One exchange: what the engineer wrote and what the harness understood and answered."""

    turn: int
    text: str
    understood: str
    result: str


@dataclass(frozen=True)
class ProjectMemory:
    """The project's memory; read-only to callers, kept by `converse`."""

    project: str = ""
    facts: tuple[Quoted, ...] = ()
    decisions: tuple[Quoted, ...] = ()
    files: dict[str, str] = field(default_factory=dict)  # index path -> what the file is
    done: tuple[Done, ...] = ()
    turns: tuple[Turn, ...] = ()
    earlier: tuple[str, ...] = ()  # compacted older turns, one line each

    @property
    def next_turn(self) -> int:
        last = max((t.turn for t in self.turns), default=0)
        return max(last, len(self.earlier)) + 1


def memory_path(folder: Path) -> Path:
    return folder / ENG_DIR / "memory.json"


def load_memory(folder: Path) -> ProjectMemory:
    """The project's memory; an empty one when there is none yet, and a damaged file is set aside, not lost."""
    path = memory_path(folder)
    if not path.is_file():
        return ProjectMemory()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ProjectMemory(
            project=str(data.get("project", "")),
            facts=tuple(Quoted(**q) for q in data.get("facts", [])),
            decisions=tuple(Quoted(**q) for q in data.get("decisions", [])),
            files={str(k): str(v) for k, v in data.get("files", {}).items()},
            done=tuple(Done(**d) for d in data.get("done", [])),
            turns=tuple(Turn(**t) for t in data.get("turns", [])),
            earlier=tuple(str(line) for line in data.get("earlier", [])),
        )
    except ValueError, TypeError, AttributeError:
        path.replace(path.with_name(f"memory.unreadable-{uuid.uuid4().hex[:8]}.json"))
        return ProjectMemory()


def save_memory(folder: Path, memory: ProjectMemory) -> Path:
    """Write the memory atomically (a temporary file, then a replace); returns its path."""
    path = memory_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".memory.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps({"version": _VERSION, **asdict(memory)}, ensure_ascii=False, indent=1), "utf-8")
    os.replace(temporary, path)
    return path


def compacted(memory: ProjectMemory) -> ProjectMemory:
    """The memory with turns beyond `KEEP_TURNS` folded into `earlier`; facts and decisions kept exactly."""
    if len(memory.turns) <= KEEP_TURNS:
        return memory
    old, kept = memory.turns[:-KEEP_TURNS], memory.turns[-KEEP_TURNS:]
    lines = tuple(f"turn {t.turn}: {_cut(t.text)} -> {_cut(t.understood)}" for t in old)
    return ProjectMemory(
        project=memory.project, facts=memory.facts, decisions=memory.decisions, files=memory.files,
        done=memory.done, turns=kept, earlier=memory.earlier + lines,
    )  # fmt: skip


def _cut(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _LINE else flat[: _LINE - 3] + "..."


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
