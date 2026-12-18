"""Character profiles in an explicit normal-chat directory.

No AppData lookup, conversation owner, credentials, assets or network access.
Profiles are snapshots: callers receive deep copies and save explicitly.
"""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from PySide6.QtCore import QLockFile

from app.models.character_profile import CharacterProfile, PROFILE_TEXT_FIELDS
from app.services.character_profile_loader import CharacterProfileLoader
from app.s1.model import CHARACTERS

MAX_FILE_BYTES = 8 * 1024 * 1024
_CODES = {"profile_invalid", "profile_unavailable", "namespace_unavailable",
          "save_failed", "save_conflict", "save_unknown"}
_KNOWN = set(CharacterProfileLoader.REQUIRED_KEYS) | set(PROFILE_TEXT_FIELDS) | {
    "voice", "voice_profile_id", "character_lora"}


class CatalogError(ValueError):
    def __init__(self, code="profile_invalid"):
        self.code = code if code in _CODES else "profile_invalid"
        super().__init__(self.code)


def _valid_id(value):
    return (type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value)
            is not None and not value.endswith(".") and
            value.split(".")[0].upper() not in {"CON", "PRN", "AUX", "NUL",
                *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))})


def _safe_path(path):
    for current in (path, *path.parents):
        if current.is_symlink():
            raise CatalogError("namespace_unavailable")
        if current.exists() and getattr(current.stat(), "st_file_attributes", 0) & 0x400:
            raise CatalogError("namespace_unavailable")


def _read(path):
    _safe_path(path)
    if path.stat().st_nlink != 1:
        raise CatalogError("profile_invalid")
    with path.open("rb") as file:
        raw = file.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise CatalogError("profile_invalid")
    return raw


def _decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError()
            result[key] = value
        return result
    def invalid(_value):
        raise ValueError()
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    if type(value) is not dict:
        raise ValueError()
    return value


def _validate(profile):
    if type(profile) is not CharacterProfile or not _valid_id(profile.character_id):
        raise CatalogError("profile_invalid")
    data = deepcopy(profile.to_persistent_dict())
    checked = CharacterProfileLoader.from_data(data, Path("character.json"))
    checked.build_instructions().encode("utf-8")
    return checked, data


def _defaults():
    return {cid: CharacterProfile(cid, name, "私", [persona], ["自然な日本語で話す"],
                "対話相手", ["相手の入力と会話の流れを踏まえて返答する"])
            for cid, name, persona in CHARACTERS}


class Catalog:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self._profiles = {}
        self._revisions = {}
        self._data = {}
        self._blocked = set()
        self._namespace_available = False
        self.errors = ()
        self.reload()

    @property
    def profiles(self):
        return tuple(deepcopy(profile) for cid, profile in self._profiles.items()
                     if cid not in self._blocked)

    @property
    def characters(self):
        return tuple((p.character_id, p.display_name, p.build_instructions()) for p in self.profiles)

    @property
    def unavailable_ids(self):
        return frozenset(self._blocked)

    def get(self, character_id):
        if (not self._namespace_available or character_id in self._blocked
                or character_id not in self._profiles):
            raise CatalogError("profile_unavailable")
        return deepcopy(self._profiles[character_id])

    def reload(self):
        profiles, revisions, data = _defaults(), {}, {}
        blocked, errors, loaded = set(), [], {}
        try:
            _safe_path(self.root)
            if self.root.exists() and not self.root.is_dir():
                raise CatalogError("namespace_unavailable")
            paths = sorted((p for p in self.root.iterdir() if p.suffix.lower() == ".json"),
                           key=lambda p: p.name) if self.root.exists() else []
        except Exception:
            self._profiles, self._revisions, self._data, self._blocked = {}, {}, {}, set()
            self._namespace_available, self.errors = False, ("character_namespace_unavailable",)
            return
        folded = {cid.casefold(): cid for cid in profiles}
        for path in paths:
            stem = path.stem
            claim = None
            try:
                raw = _read(path)
                item = _decode(raw)
                candidate_id = item.get("character_id")
                claim = candidate_id if _valid_id(candidate_id) else None
                if not _valid_id(stem) or claim != stem or path.name != stem + ".json":
                    raise CatalogError("profile_invalid")
                original = folded.get(stem.casefold())
                if original is not None and original != stem:
                    blocked.add(original)
                    raise CatalogError("profile_invalid")
                if stem in loaded:
                    raise CatalogError("profile_invalid")
                profile = CharacterProfileLoader.from_data(item, path)
                profile.build_instructions().encode("utf-8")
                loaded[stem] = profile
                revisions[stem] = sha256(raw).hexdigest()
                data[stem] = item
                folded[stem.casefold()] = stem
            except Exception:
                if _valid_id(stem):
                    blocked.add(stem)
                    matching = folded.get(stem.casefold())
                    if matching is not None:
                        blocked.add(matching)
                if claim is not None:
                    blocked.add(claim)
                    matching = folded.get(claim.casefold())
                    if matching is not None:
                        blocked.add(matching)
                errors.append("character_profile_unavailable")
        profiles.update(loaded)
        self._profiles, self._revisions, self._data = profiles, revisions, data
        self._blocked, self.errors, self._namespace_available = blocked, tuple(errors), True

    def save(self, profile):
        lock, temporary, publishing = None, None, False
        try:
            checked, fields = _validate(profile)
            cid = checked.character_id
            if not self._namespace_available:
                raise CatalogError("namespace_unavailable")
            if cid in self._blocked:
                raise CatalogError("profile_unavailable")
            if any(other != cid and other.casefold() == cid.casefold() for other in self._profiles):
                raise CatalogError("profile_invalid")
            _safe_path(self.root)
            self.root.mkdir(parents=True, exist_ok=True)
            _safe_path(self.root)
            lock = QLockFile(str(self.root / ".catalog.lock"))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                raise CatalogError("save_conflict")
            path = self.root / (cid + ".json")
            try:
                current = _read(path)
                revision = sha256(current).hexdigest()
            except FileNotFoundError:
                revision = None
            except Exception:
                self._blocked.add(cid)
                raise CatalogError("profile_unavailable") from None
            if revision != self._revisions.get(cid):
                self._blocked.add(cid)
                raise CatalogError("save_conflict")
            # Preserve unknown additive fields while replacing all known fields,
            # including optional fields explicitly cleared in the edited profile.
            data = {key: value for key, value in deepcopy(self._data.get(cid, {})).items()
                    if key not in _KNOWN}
            data.update(fields)
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
            if len(raw) > MAX_FILE_BYTES:
                raise CatalogError("profile_invalid")
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".character-", suffix=".tmp",
                                             delete=False) as file:
                temporary = Path(file.name)
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            publishing = True
            os.replace(temporary, path)
            if _read(path) != raw:
                raise CatalogError("save_unknown")
            self._profiles[cid], self._data[cid] = deepcopy(checked), deepcopy(data)
            self._revisions[cid] = sha256(raw).hexdigest()
            return deepcopy(checked)
        except CatalogError as error:
            if publishing:
                if "cid" in locals():
                    self._blocked.add(cid)
                raise CatalogError("save_unknown") from None
            raise error from None
        except Exception:
            if publishing and "cid" in locals():
                self._blocked.add(cid)
            raise CatalogError("save_unknown" if publishing else "save_failed") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    self.errors = (*self.errors, "character_temporary_cleanup_failed")
            if lock is not None and lock.isLocked():
                lock.unlock()
