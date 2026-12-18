"""Immutable messages crossing the GUI/storage/Fake boundaries."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from time import time_ns
from uuid import uuid4

from app.models.llm_settings import LLMSettings

MAX_TEXT_BYTES = 32768
CHARACTERS = (("s1-akari", "あかり", "穏やかに話す合成キャラクター"),
              ("s1-hikari", "ひかり", "明るく話す合成キャラクター"))


def identifier():
    return uuid4().hex


def now_us():
    return time_ns() // 1000


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Conversation:
    id: str
    character_id: str
    title: str
    next_seq: int


@dataclass(frozen=True)
class Turn:
    id: str
    seq: int
    status: str
    user: str
    assistant: str | None


@dataclass(frozen=True)
class Snapshot:
    conversations: tuple[Conversation, ...]
    selected: str
    turns: tuple[Turn, ...]
    warning: str = ""
    history: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Request:
    generation: str
    conversation_id: str
    character_id: str
    character_name: str
    persona: str
    user: str
    history: tuple[tuple[str, str], ...]
    provider: str = "fake"
    max_output_bytes: int = MAX_TEXT_BYTES
    llm_settings: LLMSettings = field(default_factory=LLMSettings)
    memory_context: str = ""
    structured_reply: bool = False
    lab_acting: bool = False


@dataclass(frozen=True)
class InitialWrite:
    store_id: str
    conversation_id: str
    character_id: str
    turn_id: str  # Stable initial operation ID, persisted in the v2 primary key.
    seq: int
    user: str
    accepted_at: int
    persona_hash: str
    context_hash: str


@dataclass(frozen=True)
class TerminalWrite:
    initial: InitialWrite
    op_id: str
    status: str
    text: str | None
    reason: str | None
    terminal_at: int


@dataclass(frozen=True)
class WriteResult:
    outcome: str  # committed / absent / conflict / pending
    code: str = ""


class StoreProblem(RuntimeError):
    """Only a body-free diagnostic code crosses the storage boundary."""
