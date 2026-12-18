"""Inert historical recovery values; never request or provider authority."""
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum
from threading import Event
from uuid import uuid4


class RecoveryAction(str, Enum):
    CHECK = "CHECK"
    CHECK_INTERRUPTION = "CHECK_INTERRUPTION"
    RESTORE = "RESTORE"
    ABANDON = "ABANDON"
    INTERRUPT = "INTERRUPT"
    OPEN_NORMAL = "OPEN_NORMAL"


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    code: str
    store_id: str
    owner_session_id: str
    operation_id: str
    entry_digest: str
    turn_seq: int | None = None
    changed: bool = False
    initial_receipt: object = field(default=None, repr=False)
    terminal_receipt: object = field(default=None, repr=False)


@dataclass(slots=True, eq=False)
class RecoverySubmission:
    owner: object = field(repr=False)
    action: RecoveryAction
    payload: bytes = field(repr=False)
    entry_digest: str
    operation_id: str = field(default_factory=lambda: uuid4().hex)
    future: Future = field(default_factory=Future, repr=False)
    accepted: bool = False
    result: RecoveryResult | None = None
    returned: Event = field(default_factory=Event, repr=False)
    acknowledged: bool = False
    auxiliary: bytes = field(default=b"null", repr=False)
    source_payload: bytes = field(default=b"", repr=False)
    source_authorization: object = field(default=None, repr=False)
    inventory_authorization: object = field(default=None, repr=False)
    store: object = field(default=None, repr=False)
    initial_progress: object = field(default=None, repr=False)
    terminal_progress: object = field(default=None, repr=False)
    proven_nonmaterialization: bool = field(default=False, repr=False)
    shutdown_gate: Event | None = field(default=None, repr=False)


class StartupFailure(str, Enum):
    NONE = "NONE"
    TRANSIENT = "TRANSIENT"
    PERMISSION = "PERMISSION"
    CAPACITY = "CAPACITY"
    CORRUPT = "CORRUPT"
    SCHEMA = "SCHEMA"
    MISSING_DATABASE = "MISSING_DATABASE"
    VERSION = "VERSION"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    UNKNOWN = "UNKNOWN"


class StartupStage(str, Enum):
    RESOLVE = "RESOLVE"
    OWNERSHIP = "OWNERSHIP"
    DISCOVERY = "DISCOVERY"
    VERIFY = "VERIFY"
    OPEN = "OPEN"
    COMPLETE = "COMPLETE"
