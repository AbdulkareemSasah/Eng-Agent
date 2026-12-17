"""The conversations the engineer had with the app, kept in the app's own data folder.

Purpose: each conversation keeps what was asked (its title is the engineer's first words), the answers given to the
setup questions, and the run it started. Nothing engineering is stored here: the run's own record is the harness's
journal; a conversation only points at it by run id.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

TITLE_CHARS = 60


@dataclass(frozen=True)
class Message:
    role: str  # "engineer" or "app"
    text: str
    at: str  # ISO time
    parts: dict[str, object] | None = None  # an agent reply's parts as given, so the thread draws them in place


@dataclass(frozen=True)
class Conversation:
    conversation_id: str
    title: str
    created_at: str
    messages: tuple[Message, ...] = ()
    answers: dict[str, str] = field(default_factory=dict)
    run_id: str = ""
    project: str = ""  # the project folder it was asked in
    setup: bool = False  # True once the conversation asks for a run: the setup questions show

    @property
    def request(self) -> str:
        """What the engineer asked, all their messages joined, as the model reads it."""
        return "\n".join(m.text for m in self.messages if m.role == "engineer")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def title_of(text: str) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= TITLE_CHARS else one_line[: TITLE_CHARS - 1].rstrip() + "…"


class ConversationStore:
    """Conversations, newest first; kept in ``path`` when given (a JSON file), else in memory only."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._items: dict[str, Conversation] = {}
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                raw = []
            for item in raw if isinstance(raw, list) else []:
                try:
                    msgs = tuple(Message(**m) for m in item.get("messages", []))
                    conv = Conversation(**{**item, "messages": msgs})
                except TypeError:
                    continue
                self._items[conv.conversation_id] = conv

    def all(self) -> list[Conversation]:
        return sorted(self._items.values(), key=lambda c: c.created_at, reverse=True)

    def get(self, conversation_id: str) -> Conversation | None:
        return self._items.get(conversation_id)

    def start(self, text: str, project: str = "") -> Conversation:
        conv = Conversation(
            conversation_id="c" + secrets.token_hex(6),
            title=title_of(text),
            created_at=_now(),
            messages=(Message("engineer", text, _now()),),
            project=project,
        )
        return self._put(conv)

    def add_message(
        self, conversation_id: str, role: str, text: str, parts: dict[str, object] | None = None
    ) -> Conversation:
        conv = self._items[conversation_id]
        return self._put(replace(conv, messages=(*conv.messages, Message(role, text, _now(), parts))))

    def answer(self, conversation_id: str, key: str, value: str) -> Conversation:
        conv = self._items[conversation_id]
        return self._put(replace(conv, answers={**conv.answers, key: value}))

    def set_setup(self, conversation_id: str) -> Conversation:
        return self._put(replace(self._items[conversation_id], setup=True))

    def set_run(self, conversation_id: str, run_id: str) -> Conversation:
        return self._put(replace(self._items[conversation_id], run_id=run_id))

    def _put(self, conv: Conversation) -> Conversation:
        self._items[conv.conversation_id] = conv
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = [asdict(c) for c in self.all()]
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._path)
        return conv
