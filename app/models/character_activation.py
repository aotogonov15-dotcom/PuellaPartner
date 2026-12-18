"""Product-level character activation values.

The values in this module deliberately stop before CharacterSession or TTS
runtime realization.  They freeze the product inputs accepted for one
activation attempt so later callbacks never need to re-read mutable profile
configuration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Callable, Iterator, TypeAlias
from uuid import uuid4

from app.models.character_profile import CharacterProfile
from app.models.character_session import ResolvedCharacterLora
from app.models.voice_profile import (
    ResolvedNeutralVoiceProfile,
    ResolvedVoiceProfile,
    freeze_mapping,
)

if TYPE_CHECKING:
    from app.models.product_speech_start import ProductSpeechStartGate


@dataclass(frozen=True, slots=True)
class ActivationId:
    """Opaque runtime-only identity for one accepted activation attempt."""

    value: str

    @classmethod
    def create(cls) -> ActivationId:
        return cls(uuid4().hex)


class ExactActivationAdmission:
    """One-way, thread-safe start boundary for one exact activation.

    The capability deliberately contains no cleanup ownership.  A successful
    ``try_commit_start`` only proves that this exact capability was still open
    at that linearization point.  Closing it prevents every later start commit
    while already-created work remains owned by its normal lifecycle owner.
    """

    __slots__ = ("_activation_id", "_lock", "_state")

    def __init__(self, activation_id: ActivationId) -> None:
        self._activation_id = activation_id
        self._lock = RLock()
        self._state = "prepared"

    @property
    def activation_id(self) -> ActivationId:
        return self._activation_id

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._state == "open"

    def open(self, activation_id: ActivationId) -> None:
        """Open exactly once before the attempt becomes externally visible."""

        with self._lock:
            if activation_id != self._activation_id:
                raise ValueError("activation admission identity mismatch")
            if self._state != "prepared":
                raise RuntimeError("activation admission cannot be reopened")
            self._state = "open"

    def close(self, activation_id: ActivationId) -> bool:
        """Synchronously and irreversibly reject all future start commits."""

        with self._lock:
            if activation_id != self._activation_id:
                return False
            if self._state == "closed":
                return False
            self._state = "closed"
            return True

    def try_commit_start(
        self,
        activation_id: ActivationId,
        operation_id: str,
    ) -> bool:
        """Linearize one named physical/provider start against ``close``.

        Operation identities are validated but intentionally not retained: the
        request owner already enforces at-most-once dispatch, and retaining
        completed identities here would turn admission into historical state.
        """

        if not isinstance(operation_id, str) or not operation_id.strip():
            return False
        with self._lock:
            return activation_id == self._activation_id and self._state == "open"

    @contextmanager
    def _scoped_start_guard(self, activation_id: ActivationId) -> Iterator[bool]:
        """Internal composed-start leaf; C-C5 public API remains unchanged."""

        with self._lock:
            yield activation_id == self._activation_id and self._state == "open"


class ExactVoiceStartAuthority:
    """Revocable Speech start authority for one immutable activation plan.

    Readiness is observed from the exact Session owner rather than copied here.
    A text-only plan can never bind voice readiness or open.
    """

    __slots__ = (
        "activation_id", "admission", "_permits_voice", "_readiness",
        "_current", "_closed", "_start_gate",
    )

    def __init__(
        self,
        activation_id: ActivationId,
        admission: ExactActivationAdmission,
        *,
        permits_voice: bool,
    ) -> None:
        self.activation_id = activation_id
        self.admission = admission
        self._permits_voice = permits_voice
        self._readiness: Callable[[], bool] | None = None
        self._current: Callable[[], bool] | None = None
        self._closed = False
        self._start_gate: ProductSpeechStartGate | None = None

    @property
    def permits_voice(self) -> bool:
        return self._permits_voice

    def _bind_start_gate(self, gate: ProductSpeechStartGate) -> None:
        self._start_gate = gate

    def bind_current(self, current: Callable[[], bool]) -> None:
        if self._closed or self._current is not None:
            raise RuntimeError("voice current owner cannot be bound")
        self._current = current

    @property
    def has_readiness(self) -> bool:
        return self._readiness is not None

    def bind_readiness(self, readiness: Callable[[], bool]) -> None:
        if not self._permits_voice or self._closed or self._readiness is not None:
            raise RuntimeError("voice readiness cannot be bound")
        self._readiness = readiness

    def close(self) -> None:
        gate = self._start_gate
        if gate is None:
            self._close_locked()
        else:
            with gate.lock:
                self._close_locked()
                gate.revoke_attempt_readiness(self.activation_id)

    def _close_locked(self) -> None:
        self._closed = True
        self._readiness = None
        self._current = None

    @property
    def is_open(self) -> bool:
        readiness = self._readiness
        if self._closed or not self._permits_voice or readiness is None:
            return False
        if not self.admission.is_open:
            return False
        try:
            ready = bool((self._current is None or self._current()) and readiness())
        except Exception:
            return False
        return ready and not self._closed and self.admission.is_open

    def try_commit_start(self, activation_id: ActivationId, operation_id: str) -> bool:
        return bool(
            activation_id == self.activation_id
            and self.is_open
            and self.admission.try_commit_start(activation_id, operation_id)
            and self.is_open
        )


@dataclass(frozen=True, slots=True)
class CharacterActivationPlan:
    """Immutable product inputs captured before an activation is accepted.

    ``voice_profile is None`` explicitly represents a text-only character.
    Voice/profile resolution and compatibility validation remain the
    responsibility of the existing loaders and lifecycle owners.
    """

    character_id: str
    display_name: str
    instructions: str
    voice_profile: ResolvedVoiceProfile | None
    character_lora: ResolvedCharacterLora | None

    def __post_init__(self) -> None:
        if not self.character_id.strip():
            raise ValueError("character_id must not be empty")
        if not self.display_name.strip():
            raise ValueError("display_name must not be empty")
        if self.voice_profile is None and self.character_lora is not None:
            raise ValueError("a text-only activation cannot carry a character LoRA")

        voice_profile = self.voice_profile
        if voice_profile is not None:
            object.__setattr__(
                self,
                "voice_profile",
                ResolvedVoiceProfile(
                    voice_profile_id=voice_profile.voice_profile_id,
                    revision=voice_profile.revision,
                    neutral=ResolvedNeutralVoiceProfile(
                        reference_audio=Path(
                            voice_profile.neutral.reference_audio
                        ),
                        preprocessing=freeze_mapping(
                            voice_profile.neutral.preprocessing
                        ),
                        backend_options=freeze_mapping(
                            voice_profile.neutral.backend_options
                        ),
                    ),
                ),
            )

        character_lora = self.character_lora
        if character_lora is not None:
            object.__setattr__(
                self,
                "character_lora",
                ResolvedCharacterLora(
                    path=Path(character_lora.path),
                    backend=character_lora.backend,
                    base_model_id=character_lora.base_model_id,
                ),
            )

    @classmethod
    def from_resolved_profile(
        cls,
        profile: CharacterProfile,
        *,
        voice_profile: ResolvedVoiceProfile | None,
        character_lora: ResolvedCharacterLora | None = None,
    ) -> CharacterActivationPlan:
        """Freeze an already resolved profile without doing lifecycle work."""

        return cls(
            character_id=profile.character_id,
            display_name=profile.display_name,
            instructions=profile.build_instructions(),
            voice_profile=voice_profile,
            character_lora=character_lora,
        )

    @property
    def is_text_only(self) -> bool:
        return self.voice_profile is None


@dataclass(frozen=True, slots=True)
class ActivationTarget:
    activation_id: ActivationId
    character_id: str
    display_name: str


@dataclass(frozen=True, slots=True)
class CharacterDisplay:
    character_id: str
    display_name: str


@dataclass(frozen=True, slots=True)
class ActivationOperation:
    target: ActivationTarget
    stage: str


@dataclass(frozen=True, slots=True)
class ActivationError:
    code: str
    stage: str
    reason: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class ActivationFailure:
    target: ActivationTarget
    error: ActivationError

    @property
    def activation_id(self) -> ActivationId:
        return self.target.activation_id


class ActivationCleanupStatus(str, Enum):
    """Reported cleanup fact; the coordinator does not perform cleanup."""

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    COMPLETE = "complete"


class ProductActivationState(str, Enum):
    NO_CHARACTER = "no_character"
    ACTIVATING = "activating"
    ACTIVE = "active"
    TEXT_ONLY = "text_only"
    FAILED = "failed"
    SHUTTING_DOWN = "shutting_down"


@dataclass(frozen=True, slots=True)
class NoCharacterSnapshot:
    state: ProductActivationState = field(
        default=ProductActivationState.NO_CHARACTER,
        init=False,
    )


@dataclass(frozen=True, slots=True)
class ActivatingSnapshot:
    target: ActivationTarget
    stage: str
    from_display: CharacterDisplay | None
    state: ProductActivationState = field(
        default=ProductActivationState.ACTIVATING,
        init=False,
    )


@dataclass(frozen=True, slots=True)
class ActiveSnapshot:
    character: ActivationTarget
    state: ProductActivationState = field(
        default=ProductActivationState.ACTIVE,
        init=False,
    )


@dataclass(frozen=True, slots=True)
class TextOnlySnapshot:
    character: ActivationTarget
    state: ProductActivationState = field(
        default=ProductActivationState.TEXT_ONLY,
        init=False,
    )


@dataclass(frozen=True, slots=True)
class FailedSnapshot:
    failure: ActivationFailure
    cleanup_status: ActivationCleanupStatus
    from_display: CharacterDisplay | None
    state: ProductActivationState = field(
        default=ProductActivationState.FAILED,
        init=False,
    )


@dataclass(frozen=True, slots=True)
class ShuttingDownSnapshot:
    state: ProductActivationState = field(
        default=ProductActivationState.SHUTTING_DOWN,
        init=False,
    )


ProductActivationSnapshot: TypeAlias = (
    NoCharacterSnapshot
    | ActivatingSnapshot
    | ActiveSnapshot
    | TextOnlySnapshot
    | FailedSnapshot
    | ShuttingDownSnapshot
)
