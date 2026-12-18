"""Character profile model used to shape AI replies."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class VoiceConfig:
    """Optional text-to-speech settings for a character."""

    enabled: bool
    reference_audio: str
    settings: dict[str, Any]

    def resolve_reference_audio(self, project_root: Path) -> Path:
        """Resolve the configured private audio path from the project root."""

        resolved_root = project_root.resolve(strict=False)
        resolved_reference = (resolved_root / self.reference_audio).resolve(strict=False)
        if not resolved_reference.is_relative_to(resolved_root):
            raise ValueError("参照音声はproject root配下に配置してください。")
        return resolved_reference

    def to_persistent_dict(self) -> dict[str, Any]:
        """Serialize only the legacy product configuration."""

        return {
            "enabled": self.enabled,
            "reference_audio": self.reference_audio,
            "settings": deepcopy(self.settings),
        }


@dataclass(frozen=True)
class CharacterLoraCompatibility:
    """Public compatibility constraints for one character LoRA asset."""

    backend: str
    base_model_id: str

    def to_persistent_dict(self) -> dict[str, str]:
        return {
            "backend": self.backend,
            "base_model_id": self.base_model_id,
        }


@dataclass(frozen=True)
class CharacterLoraConfig:
    """Persistent character LoRA intent, without backend implementation details."""

    asset: str
    compatibility: CharacterLoraCompatibility

    def to_persistent_dict(self) -> dict[str, object]:
        return {
            "asset": self.asset,
            "compatibility": self.compatibility.to_persistent_dict(),
        }


@dataclass(frozen=True)
class CharacterProfile:
    """In-app representation of a character's response profile."""

    character_id: str
    display_name: str
    first_person: str
    personality: list[str]
    speaking_style: list[str]
    relationship: str
    response_rules: list[str]
    voice: VoiceConfig | None = None
    voice_profile_id: str | None = None
    character_lora: CharacterLoraConfig | None = None
    user_address: str = ""
    summary: str = ""
    conversation_traits: str = ""
    dialogue_examples: str = ""
    world_setting: str = ""
    backstory: str = ""
    other_relationships: str = ""
    timeline: str = ""
    detailed_prompt: str = ""

    def build_instructions(self) -> str:
        """Build OpenAI instructions from this character profile."""
        sections = [
            "あなたはPuella Partnerのキャラクターとして応答してください。",
            f"キャラクター名: {self.display_name}",
            f"一人称: {self.first_person}",
            f"ユーザーとの関係: {self.relationship}",
            self._format_list("性格", self.personality),
            self._format_list("話し方", self.speaking_style),
            self._format_list("返答ルール", self.response_rules),
        ]
        sections.extend(f"{title}:\n{getattr(self, key)}" for key, title in PROFILE_TEXT_FIELDS.items()
                        if getattr(self, key))
        return "\n\n".join(section for section in sections if section)

    def to_persistent_dict(self) -> dict[str, object]:
        """Serialize product data while excluding every runtime/session identity."""

        data: dict[str, object] = {
            "character_id": self.character_id,
            "display_name": self.display_name,
            "first_person": self.first_person,
            "personality": list(self.personality),
            "speaking_style": list(self.speaking_style),
            "relationship": self.relationship,
            "response_rules": list(self.response_rules),
        }
        if self.voice_profile_id is not None:
            data["voice_profile_id"] = self.voice_profile_id
        if self.character_lora is not None:
            data["character_lora"] = self.character_lora.to_persistent_dict()
        else:
            data["character_lora"] = None
        if self.voice is not None:
            # Transitional read/write support. New profiles should use
            # voice_profile_id and config/voices instead.
            data["voice"] = self.voice.to_persistent_dict()
        data.update({key: getattr(self, key) for key in PROFILE_TEXT_FIELDS if getattr(self, key)})
        return data

    @staticmethod
    def _format_list(title: str, values: list[str]) -> str:
        if not values:
            return ""

        items = "\n".join(f"- {value}" for value in values)
        return f"{title}:\n{items}"


# Optional, additive JSON fields. Existing files need no migration.
PROFILE_TEXT_FIELDS = {
    "user_address": "ユーザーの呼び方",
    "summary": "基本プロフィール・概要",
    "conversation_traits": "感情表現・会話の特徴",
    "dialogue_examples": "セリフ例",
    "world_setting": "世界観・背景",
    "backstory": "生い立ち",
    "other_relationships": "他の登場人物との関係",
    "timeline": "時間軸・独自設定",
    "detailed_prompt": "詳細プロンプト（原文）",
}
