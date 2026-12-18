"""Persistent and resolved voice profile models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TypeAlias

JsonScalar: TypeAlias = str | int | float | bool | None
FrozenJson: TypeAlias = JsonScalar | tuple["FrozenJson", ...] | Mapping[str, "FrozenJson"]


def freeze_json(value: object) -> FrozenJson:
    """Return an immutable copy of a JSON-compatible value."""

    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, FrozenJson] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("voice profile object keys must be strings")
            frozen[key] = freeze_json(item)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(item) for item in value)
    raise TypeError("voice profile values must be JSON-compatible")


def thaw_json(value: FrozenJson) -> object:
    """Create a JSON-serializable mutable copy of frozen profile data."""

    if isinstance(value, Mapping):
        return {key: thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw_json(item) for item in value]
    return value


def freeze_mapping(value: Mapping[str, object] | None = None) -> Mapping[str, FrozenJson]:
    frozen = freeze_json(dict(value or {}))
    if not isinstance(frozen, Mapping):  # pragma: no cover - construction invariant
        raise TypeError("expected a mapping")
    return frozen


@dataclass(frozen=True)
class NeutralVoiceProfile:
    """Persistent neutral voice configuration using an asset-root path."""

    reference_audio: str
    preprocessing: Mapping[str, FrozenJson]
    backend_options: Mapping[str, FrozenJson]

    @classmethod
    def create(
        cls,
        reference_audio: str,
        *,
        preprocessing: Mapping[str, object] | None = None,
        backend_options: Mapping[str, object] | None = None,
    ) -> NeutralVoiceProfile:
        return cls(
            reference_audio=reference_audio,
            preprocessing=freeze_mapping(preprocessing),
            backend_options=freeze_mapping(backend_options),
        )

    def to_persistent_dict(self) -> dict[str, object]:
        return {
            "reference_audio": self.reference_audio,
            "preprocessing": thaw_json(self.preprocessing),
            "backend_options": thaw_json(self.backend_options),
        }


@dataclass(frozen=True)
class VoiceProfile:
    """Persistent description of how a character sounds."""

    voice_profile_id: str
    revision: int
    neutral: NeutralVoiceProfile

    def to_persistent_dict(self) -> dict[str, object]:
        return {
            "voice_profile_id": self.voice_profile_id,
            "revision": self.revision,
            "neutral": self.neutral.to_persistent_dict(),
        }


@dataclass(frozen=True)
class ResolvedNeutralVoiceProfile:
    """Runtime-only frozen neutral configuration with a stable local path."""

    reference_audio: Path
    preprocessing: Mapping[str, FrozenJson]
    backend_options: Mapping[str, FrozenJson]

    def effective_settings(self) -> dict[str, object]:
        settings = thaw_json(self.backend_options)
        if not isinstance(settings, dict):  # pragma: no cover - model invariant
            raise TypeError("backend options must be an object")
        preprocessing = thaw_json(self.preprocessing)
        if not isinstance(preprocessing, dict):  # pragma: no cover - model invariant
            raise TypeError("preprocessing must be an object")
        settings.update(preprocessing)
        return settings


@dataclass(frozen=True)
class ResolvedVoiceProfile:
    """Immutable runtime snapshot of one VoiceProfile revision."""

    voice_profile_id: str
    revision: int
    neutral: ResolvedNeutralVoiceProfile
