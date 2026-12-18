"""Runtime-only character session model."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from app.models.voice_profile import ResolvedNeutralVoiceProfile

if TYPE_CHECKING:
    from app.services.tts_service import PreparedVoiceBinding


class CharacterSessionState(str, Enum):
    INITIALIZING = "initializing"
    ACTIVE = "active"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"


class CharacterPreloadAttemptPhase(str, Enum):
    """Ownership phase for the one preload attempt that initializes a session."""

    RESERVED = "reserved"
    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    MATERIALIZED = "materialized"


@dataclass(frozen=True)
class ResolvedCharacterLora:
    path: Path
    backend: str
    base_model_id: str


@dataclass(frozen=True)
class CharacterSessionSpec:
    """Immutable configuration frozen for one initialization attempt."""

    character_session_id: str
    character_id: str
    voice_profile_id: str
    voice_profile_revision: int
    neutral: ResolvedNeutralVoiceProfile
    character_lora: ResolvedCharacterLora | None

    @classmethod
    def create(
        cls,
        *,
        character_id: str,
        voice_profile_id: str,
        voice_profile_revision: int,
        neutral: ResolvedNeutralVoiceProfile,
        character_lora: ResolvedCharacterLora | None = None,
    ) -> CharacterSessionSpec:
        return cls(
            character_session_id=uuid4().hex,
            character_id=character_id,
            voice_profile_id=voice_profile_id,
            voice_profile_revision=voice_profile_revision,
            neutral=neutral,
            character_lora=character_lora,
        )


@dataclass(frozen=True)
class CharacterSessionFailure:
    code: str
    stage: str
    reason: str | None = None
    message: str = ""


class CharacterSession:
    """Mutable runtime realization; deliberately has no persistence serializer."""

    __slots__ = (
        "__weakref__",
        "_initialization_begun",
        "_runtime_retirement_complete",
        "_retirement_handoff_complete",
        "_retirement_handoff_in_flight",
        "_targeted_close_in_flight",
        "_terminal_after_retirement",
        "failure",
        "neutral_binding",
        "pending_claim_request_id",
        "preload_attempt_id",
        "preload_attempt_phase",
        "pending_preload_request_id",
        "pending_prepare_request_id",
        "progress_stage",
        "runtime_generation",
        "spec",
        "state",
        "worker_generation",
        "_speech_start_gate",
        "initialization_started_at",
        "initialization_deadline",
        "initialization_completed_at",
        "initialization_phase_times",
        "_initialization_authorized",
    )

    def __init__(self, spec: CharacterSessionSpec) -> None:
        self.spec = spec
        self.state = CharacterSessionState.INITIALIZING
        self.worker_generation: int | None = None
        self.runtime_generation: str | None = None
        self.neutral_binding: PreparedVoiceBinding | None = None
        self.preload_attempt_id: str | None = None
        self.preload_attempt_phase: CharacterPreloadAttemptPhase | None = None
        self.pending_preload_request_id: str | None = None
        self.pending_claim_request_id: str | None = None
        self.pending_prepare_request_id: str | None = None
        self.progress_stage = "session_reserved"
        self.failure: CharacterSessionFailure | None = None
        self._initialization_begun = False
        self._runtime_retirement_complete = False
        self._retirement_handoff_complete = False
        self._retirement_handoff_in_flight = False
        self._targeted_close_in_flight = False
        self._speech_start_gate = None
        self.initialization_started_at = None
        self.initialization_deadline = None
        self.initialization_completed_at = None
        self.initialization_phase_times = {}
        self._initialization_authorized = None
        self._terminal_after_retirement: CharacterSessionState | None = None

    @property
    def character_session_id(self) -> str:
        return self.spec.character_session_id

    @property
    def initialization_begun(self) -> bool:
        return self._initialization_begun

    @property
    def runtime_retirement_complete(self) -> bool:
        """Whether this Session's Runtime ownership is physically settled.

        Logical Session terminalization is independent from this physical fact.
        This becomes true only after authoritative Runtime retirement completes,
        or after the owner proves that no Runtime/preload work exists.
        """

        return self._runtime_retirement_complete

    @property
    def retirement_handoff_complete(self) -> bool:
        """Whether exact Runtime retirement has an independent owner."""

        return self._retirement_handoff_complete

    def mark_retirement_handed_off(self) -> None:
        self._retirement_handoff_complete = True

    @property
    def can_accept_speech(self) -> bool:
        return (
            self.state is CharacterSessionState.ACTIVE
            and self.worker_generation is not None
            and self.runtime_generation is not None
            and self.neutral_binding is not None
        )

    def mark_initialization_begun(self) -> None:
        if self.state is not CharacterSessionState.INITIALIZING:
            raise RuntimeError(f"cannot begin session from {self.state.value}")
        if self._initialization_begun:
            raise RuntimeError("session initialization has already begun")
        self._initialization_begun = True
        self.progress_stage = "session_created"

    def activate(self, binding: PreparedVoiceBinding) -> None:
        if not self.initialization_current():
            raise RuntimeError('Session READY deadline expired')
        if self.state is not CharacterSessionState.INITIALIZING:
            raise RuntimeError(f"cannot activate session from {self.state.value}")
        if self.worker_generation is None or self.runtime_generation is None:
            raise RuntimeError("session runtime has not been realized")
        if binding.worker_generation != self.worker_generation:
            raise RuntimeError("Prepared voice worker generation mismatch")
        if binding.runtime_generation != self.runtime_generation:
            raise RuntimeError("Prepared voice runtime generation mismatch")
        if binding.character_session_id != self.character_session_id:
            raise RuntimeError("Prepared voice character session mismatch")
        if not self.initialization_current():raise RuntimeError('Session initialization authority expired')
        completed_at = time.monotonic()
        if self.initialization_deadline is not None and completed_at >= self.initialization_deadline:
            raise RuntimeError('Session READY deadline expired')
        self.neutral_binding = binding
        self.initialization_completed_at = completed_at
        self.state = CharacterSessionState.ACTIVE
        self.progress_stage = "session_active"

    def initialization_current(self) -> bool:
        # This is a veto from the existing source owner, never launch authority.
        try:
            if self._initialization_authorized is not None and not self._initialization_authorized():return False
        except Exception:return False
        return (self.initialization_completed_at is not None or self.initialization_deadline is None
                or time.monotonic()<self.initialization_deadline)

    def begin_closing(
        self,
        *,
        terminal_state: CharacterSessionState = CharacterSessionState.CLOSED,
    ) -> None:
        gate = self._speech_start_gate
        if gate is not None:
            with gate.lock:
                gate.revoke_session(self)
                self._begin_closing_unlocked(terminal_state=terminal_state)
            return
        self._begin_closing_unlocked(terminal_state=terminal_state)

    def _begin_closing_unlocked(
        self, *, terminal_state: CharacterSessionState
    ) -> None:
        if terminal_state not in {
            CharacterSessionState.CLOSED,
            CharacterSessionState.FAILED,
        }:
            raise ValueError("retirement terminal state must be CLOSED or FAILED")
        if self.state in {CharacterSessionState.CLOSED, CharacterSessionState.FAILED}:
            raise RuntimeError(f"terminal session cannot close from {self.state.value}")
        self.state = CharacterSessionState.CLOSING
        self.progress_stage = "session_closing"
        self._terminal_after_retirement = terminal_state
        self.neutral_binding = None
        self.pending_preload_request_id = None
        self.pending_claim_request_id = None
        self.pending_prepare_request_id = None

    def finish_retirement(self) -> None:
        if self.state is CharacterSessionState.CLOSING:
            self.finish_terminalization()
        elif self.state not in {
            CharacterSessionState.CLOSED,
            CharacterSessionState.FAILED,
        }:
            raise RuntimeError("session is not closing or terminal")
        self.worker_generation = None
        self.runtime_generation = None
        self.neutral_binding = None
        self.preload_attempt_id = None
        self.preload_attempt_phase = None
        self._runtime_retirement_complete = True
        self._retirement_handoff_complete = True

    def finish_terminalization(self) -> None:
        """Finish the logical Session lifecycle without claiming physical cleanup."""

        if self.state is not CharacterSessionState.CLOSING:
            raise RuntimeError("session is not closing")
        terminal = self._terminal_after_retirement or CharacterSessionState.CLOSED
        self.state = terminal
        self.progress_stage = (
            "session_failed"
            if terminal is CharacterSessionState.FAILED
            else "session_closed"
        )
        self._terminal_after_retirement = None

    def fail_without_runtime(self, failure: CharacterSessionFailure) -> None:
        """Fail logically without asserting that physical ownership is absent."""

        gate = self._speech_start_gate
        if gate is not None:
            with gate.lock:
                gate.revoke_session(self)
                self._fail_without_runtime_unlocked(failure)
            return
        self._fail_without_runtime_unlocked(failure)

    def _fail_without_runtime_unlocked(
        self, failure: CharacterSessionFailure
    ) -> None:

        if self.state is not CharacterSessionState.INITIALIZING:
            raise RuntimeError(f"cannot fail session from {self.state.value}")
        self.failure = failure
        self.state = CharacterSessionState.FAILED
        self.progress_stage = "session_failed"
        self.neutral_binding = None
        self.pending_preload_request_id = None
        self.pending_claim_request_id = None
        self.pending_prepare_request_id = None
