"""Load and validate character profile JSON files."""

from __future__ import annotations

import json
from json import JSONDecodeError
from pathlib import Path
from typing import Any

from app.models.character_profile import (
    CharacterLoraCompatibility,
    CharacterLoraConfig,
    CharacterProfile,
    PROFILE_TEXT_FIELDS,
    VoiceConfig,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHARACTER_PROFILE_PATH = PROJECT_ROOT / "config" / "characters" / "character.json"


class CharacterProfileError(Exception):
    """Raised when a character profile cannot be loaded."""


class CharacterProfileLoader:
    """Load a character profile from JSON."""

    REQUIRED_KEYS = (
        "character_id",
        "display_name",
        "first_person",
        "personality",
        "speaking_style",
        "relationship",
        "response_rules",
    )
    REQUIRED_TEXT_KEYS = ("character_id", "display_name", "first_person")
    LIST_KEYS = ("personality", "speaking_style", "response_rules")

    @classmethod
    def load(cls, path: Path | str = DEFAULT_CHARACTER_PROFILE_PATH) -> CharacterProfile:
        profile_path = Path(path)
        data = cls._read_json(profile_path)
        return cls.from_data(data, profile_path)

    @classmethod
    def from_data(cls, data: dict[str, Any], path: Path | str) -> CharacterProfile:
        """Validate/build the same snapshot used for namespace discovery."""
        profile_path = Path(path)
        cls._validate(data, profile_path)
        return CharacterProfile(
            character_id=data["character_id"],
            display_name=data["display_name"],
            first_person=data["first_person"],
            personality=list(data["personality"]),
            speaking_style=list(data["speaking_style"]),
            relationship=data["relationship"],
            response_rules=list(data["response_rules"]),
            voice=cls._build_voice_config(data.get("voice"), profile_path),
            voice_profile_id=cls._build_voice_profile_id(
                data.get("voice_profile_id"), profile_path
            ),
            character_lora=cls._build_character_lora(
                data.get("character_lora"), profile_path
            ),
            **{key: data.get(key, "") for key in PROFILE_TEXT_FIELDS},
        )

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            with path.open("r", encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError as exc:
            raise CharacterProfileError(
                f"キャラクター設定ファイルが見つかりません: {path}"
            ) from exc
        except JSONDecodeError as exc:
            raise CharacterProfileError(
                f"キャラクター設定ファイルのJSON形式が正しくありません: {path}"
            ) from exc
        except OSError as exc:
            raise CharacterProfileError(
                f"キャラクター設定ファイルを読み込めませんでした: {path}"
            ) from exc

        if not isinstance(data, dict):
            raise CharacterProfileError(
                f"キャラクター設定ファイルのルートはオブジェクトにしてください: {path}"
            )
        return data

    @classmethod
    def _validate(cls, data: dict[str, Any], path: Path) -> None:
        for key in cls.REQUIRED_KEYS:
            if key not in data:
                raise CharacterProfileError(
                    f"キャラクター設定ファイルに必須項目がありません: {key} ({path})"
                )

        for key in cls.REQUIRED_TEXT_KEYS:
            value = data[key]
            if not isinstance(value, str) or not value.strip():
                raise CharacterProfileError(
                    f"キャラクター設定項目は空でない文字列にしてください: {key} ({path})"
                )

        if not isinstance(data["relationship"], str):
            raise CharacterProfileError(
                f"キャラクター設定項目は文字列にしてください: relationship ({path})"
            )

        for key in cls.LIST_KEYS:
            value = data[key]
            if not isinstance(value, list):
                raise CharacterProfileError(
                    f"キャラクター設定項目は文字列の配列にしてください: {key} ({path})"
                )
            if not all(isinstance(item, str) for item in value):
                raise CharacterProfileError(
                    f"キャラクター設定項目は文字列の配列にしてください: {key} ({path})"
                )

        cls._validate_voice(data.get("voice"), path)
        for key in PROFILE_TEXT_FIELDS:
            if not isinstance(data.get(key, ""), str):
                raise CharacterProfileError(f"キャラクター設定項目は文字列にしてください: {key} ({path})")
        cls._validate_voice_profile_id(data.get("voice_profile_id"), path)
        cls._validate_character_lora(data.get("character_lora"), path)

    @staticmethod
    def _validate_voice_profile_id(value: Any, path: Path) -> None:
        if value is None:
            return
        if not isinstance(value, str) or not value.strip():
            raise CharacterProfileError(
                f"voice_profile_idは空でない文字列にしてください: {path}"
            )

    @staticmethod
    def _validate_character_lora(value: Any, path: Path) -> None:
        if value is None:
            return
        if not isinstance(value, dict) or set(value) != {"asset", "compatibility"}:
            raise CharacterProfileError(
                f"character_loraはassetとcompatibilityを持つobjectにしてください: {path}"
            )
        asset = value.get("asset")
        if not isinstance(asset, str) or not asset.strip():
            raise CharacterProfileError(
                f"character_lora.assetは空でない文字列にしてください: {path}"
            )
        compatibility = value.get("compatibility")
        if not isinstance(compatibility, dict) or set(compatibility) != {
            "backend",
            "base_model_id",
        }:
            raise CharacterProfileError(
                "character_lora.compatibilityはbackendとbase_model_idを持つ"
                f"objectにしてください: {path}"
            )
        if not all(
            isinstance(compatibility.get(key), str)
            and bool(compatibility.get(key).strip())
            for key in ("backend", "base_model_id")
        ):
            raise CharacterProfileError(
                "character_lora compatibility値は空でない文字列にしてください: "
                f"{path}"
            )

    @staticmethod
    def _validate_voice(value: Any, path: Path) -> None:
        if value is None:
            return
        if not isinstance(value, dict):
            raise CharacterProfileError(
                f"キャラクター音声設定はオブジェクトにしてください: voice ({path})"
            )

        enabled = value.get("enabled")
        if not isinstance(enabled, bool):
            raise CharacterProfileError(
                f"キャラクター音声設定はbooleanにしてください: voice.enabled ({path})"
            )

        reference_audio = value.get("reference_audio", "")
        if not isinstance(reference_audio, str):
            raise CharacterProfileError(
                "キャラクター音声設定は文字列にしてください: "
                f"voice.reference_audio ({path})"
            )
        if enabled and not reference_audio.strip():
            raise CharacterProfileError(
                "有効なキャラクター音声には参照音声を指定してください: "
                f"voice.reference_audio ({path})"
            )
        reference_path = Path(reference_audio)
        if reference_audio and (
            reference_path.is_absolute()
            or bool(reference_path.anchor)
            or bool(reference_path.drive)
            or bool(reference_path.root)
        ):
            raise CharacterProfileError(
                "参照音声はproject root基準の相対pathにしてください: "
                f"voice.reference_audio ({path})"
            )
        if ".." in reference_path.parts:
            raise CharacterProfileError(
                "参照音声はproject root外を参照できません: "
                f"voice.reference_audio ({path})"
            )

        settings = value.get("settings", {})
        if not isinstance(settings, dict):
            raise CharacterProfileError(
                f"キャラクター音声設定はオブジェクトにしてください: voice.settings ({path})"
            )

    @staticmethod
    def _build_voice_config(value: Any, path: Path) -> VoiceConfig | None:
        if value is None:
            return None
        if not isinstance(value, dict):  # validated above; keeps type narrowing explicit
            raise CharacterProfileError(
                f"キャラクター音声設定はオブジェクトにしてください: voice ({path})"
            )
        return VoiceConfig(
            enabled=value["enabled"],
            reference_audio=value.get("reference_audio", "").strip(),
            settings=dict(value.get("settings", {})),
        )

    @staticmethod
    def _build_voice_profile_id(value: Any, path: Path) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):  # validated above
            raise CharacterProfileError(f"voice_profile_idが不正です: {path}")
        return value.strip()

    @staticmethod
    def _build_character_lora(value: Any, path: Path) -> CharacterLoraConfig | None:
        if value is None:
            return None
        if not isinstance(value, dict):  # validated above
            raise CharacterProfileError(f"character_loraが不正です: {path}")
        compatibility = value.get("compatibility")
        if not isinstance(compatibility, dict):  # validated above
            raise CharacterProfileError(
                f"character_lora.compatibilityが不正です: {path}"
            )
        return CharacterLoraConfig(
            asset=value["asset"].strip(),
            compatibility=CharacterLoraCompatibility(
                backend=compatibility["backend"].strip(),
                base_model_id=compatibility["base_model_id"].strip(),
            ),
        )


def load_character_profile(path: Path | str = DEFAULT_CHARACTER_PROFILE_PATH) -> CharacterProfile:
    """Load a character profile from JSON."""
    return CharacterProfileLoader.load(path)
