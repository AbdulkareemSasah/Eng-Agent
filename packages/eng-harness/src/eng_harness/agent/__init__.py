"""The harness context layer of the conversation (lane 22, decided for v1, owner may change).

Public surface: `converse` answers one message with an `AgentTurn` (understood, result with sourced values, sources,
needs, files written, next step, files read with their level, what was not read, an optional run proposal); `memory`
reads the project memory the harness keeps in `<project>/.eng/memory.json`; `turns` reads a conversation's journal,
each turn with its assembled context, tool calls and the model's raw reply; `index`, `summary`, `part` and `full`
read project files in levels; `run_reply` says what a run did and found, checked against its records.
The interface renders what these return; it adds nothing and decides nothing.
"""

from pathlib import Path

from eng_harness.agent._errors import MemoryRefusedError, ReadRefusedError
from eng_harness.agent._memory import Done, ProjectMemory, Quoted, Turn, correct_fact, forget_fact, load_memory
from eng_harness.agent._readers import READERS, FileEntry, full, index, part, summary
from eng_harness.agent._run_reply import run_reply
from eng_harness.agent._turn import (
    BUDGET_CHARS,
    INSTRUCTIONS_VERSION,
    AgentTurn,
    TurnRecord,
    converse,
    deliver,
    turns,
    write_draft_file,
)
from eng_harness.agent._usage import UsageEntry, usage


def memory(project_folder: Path) -> ProjectMemory:
    """The project memory as the harness keeps it (read-only)."""
    return load_memory(project_folder)


__all__ = [
    "BUDGET_CHARS",
    "INSTRUCTIONS_VERSION",
    "READERS",
    "AgentTurn",
    "Done",
    "FileEntry",
    "MemoryRefusedError",
    "ProjectMemory",
    "Quoted",
    "ReadRefusedError",
    "Turn",
    "TurnRecord",
    "UsageEntry",
    "converse",
    "correct_fact",
    "deliver",
    "forget_fact",
    "full",
    "index",
    "memory",
    "part",
    "run_reply",
    "summary",
    "turns",
    "usage",
    "write_draft_file",
]
