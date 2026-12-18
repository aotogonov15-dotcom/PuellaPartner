"""Optional application startup choices; never credentials or runtime authority."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from PySide6.QtCore import QLockFile, QStandardPaths
from app.services.store_exclusive import OwnershipError, canonical_database_path
from .catalog import _decode, _valid_id


DESTINATIONS = {
    "home": "ホーム",
    "last_character_main": "前回キャラクターのメイン会話",
    "last_conversation": "前回開いた会話",
    "character_selection": "キャラクター選択",
}
MAX_STARTUP_BYTES = 16384


@dataclass(frozen=True)
class RecentTarget:
    root: str
    store_id: str


@dataclass(frozen=True)
class LastConversation:
    character_id: str
    conversation_id: str


class StartupStateError(ValueError):
    pass


def default_startup_path():
    directory = QStandardPaths.writableLocation(QStandardPaths.GenericConfigLocation)
    if not directory:
        raise StartupStateError("startup_location_unavailable")
    return Path(directory) / "PuellaPartner" / "startup.json"


def _read_state(path):
    # Keep bounded parser input while retaining a full revision for explicit
    # replacement of an oversized, invalid convenience file.
    raw = bytearray()
    revision = sha256()
    with path.open("rb") as source:
        while block := source.read(65536):
            revision.update(block)
            remaining = MAX_STARTUP_BYTES + 1 - len(raw)
            if remaining > 0:
                raw.extend(block[:remaining])
    return bytes(raw), revision.hexdigest()


class StartupPreferences:
    """Optional, global navigation hints outside every conversation namespace.

    Invalid or concurrently changed state is never silently replaced. A remembered
    path or conversation grants no permission to send or activate any backend.
    """
    def __init__(self, path):
        self.path = Path(path)
        self.recent = None
        self.destination = "home"
        self.last = None
        self.warning = ""
        self._revision = None
        self.available = True
        try:
            canonical_database_path(self.path)
            canonical_database_path(Path(str(self.path) + ".lock"))
        except OwnershipError:
            self.available = False
            self.warning = "startup_location_unavailable"
            return
        try:
            raw, self._revision = _read_state(self.path)
        except FileNotFoundError:
            return
        except OSError:
            self.warning = "startup_unreadable"
            return
        try:
            if len(raw) > MAX_STARTUP_BYTES:
                raise ValueError()
            record = _decode(raw)
            version = record.get("schema")
            if version == "puella-startup-v1":
                if set(record) != {"schema", "recent"}:
                    raise ValueError()
            elif version == "puella-startup-v2":
                if (set(record) != {"schema", "recent", "destination", "last"}
                        or type(record["destination"]) is not str
                        or record["destination"] not in DESTINATIONS):
                    raise ValueError()
            else:
                raise ValueError()
            recent = None
            if record["recent"] is not None:
                value = record["recent"]
                if type(value) is not dict or set(value) != {"root", "store_id"}:
                    raise ValueError()
                recent = self._checked(value["root"], value["store_id"])
            last = None
            if version == "puella-startup-v2" and record["last"] is not None:
                value = record["last"]
                if recent is None or type(value) is not dict or set(value) != {"character_id", "conversation_id"}:
                    raise ValueError()
                last = self._checked_last(value["character_id"], value["conversation_id"])
            self.recent, self.last = recent, last
            self.destination = record["destination"] if version == "puella-startup-v2" else "home"
        except Exception:
            self.recent, self.last, self.destination = None, None, "home"
            self.warning = "startup_invalid_preserved"

    def reload(self):
        # Explicit read-only observation, including after an uncertain publication.
        self.__init__(self.path)
        return self

    @staticmethod
    def _checked(root, store_id):
        if (type(root) is not str or not root or len(root) > 4096
                or any(ord(char) < 32 for char in root) or not Path(root).is_absolute()
                or type(store_id) is not str or re.fullmatch("[0-9a-f]{32}", store_id) is None):
            raise StartupStateError("startup_invalid")
        return RecentTarget(root, store_id)

    @staticmethod
    def _checked_last(character_id, conversation_id):
        if (not _valid_id(character_id) or type(conversation_id) is not str
                or re.fullmatch("[0-9a-f]{32}", conversation_id) is None):
            raise StartupStateError("startup_last_invalid")
        return LastConversation(character_id, conversation_id)

    def check_target(self, root):
        if not self.available:
            return
        selected = canonical_database_path(Path(root))
        # Both fixed names remain reserved even before the first settings write.
        for reserved in (self.path, Path(str(self.path) + ".lock")):
            startup = canonical_database_path(reserved)
            if (selected == startup or selected.is_relative_to(startup)
                    or startup.is_relative_to(selected)):
                raise StartupStateError("startup_target_related")

    def remember(self, target):
        self.check_target(target.root)
        recent = self._checked(str(target.root), target.store_id)
        self._write(recent, destination=self.destination,
                    last=self.last if recent == self.recent else None)

    def remember_conversation(self, target, character_id, conversation_id):
        self.check_target(target.root)
        recent = self._checked(str(target.root), target.store_id)
        last = self._checked_last(character_id, conversation_id)
        self._write(recent, destination=self.destination, last=last)

    def set_destination(self, destination):
        if type(destination) is not str or destination not in DESTINATIONS:
            raise StartupStateError("startup_destination_invalid")
        self._write(self.recent, destination=destination, last=self.last)

    def forget(self):
        self._write(None, destination=self.destination, last=None, replace_invalid=True)

    def _write(self, recent, *, destination, last, replace_invalid=False):
        if not self.available:
            raise StartupStateError("startup_location_unavailable")
        if self.warning and not replace_invalid:
            raise StartupStateError("startup_invalid_preserved")
        if type(destination) is not str or destination not in DESTINATIONS:
            raise StartupStateError("startup_destination_invalid")
        if last is not None and recent is None:
            raise StartupStateError("startup_last_invalid")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise StartupStateError("startup_busy")
        temporary = self.path.with_name("." + os.urandom(12).hex() + ".startup.tmp")
        try:
            try:
                _, actual = _read_state(self.path)
            except FileNotFoundError:
                actual = None
            if actual != self._revision:
                raise StartupStateError("startup_changed")
            record = {"schema": "puella-startup-v2",
                      "recent": None if recent is None else {"root": recent.root, "store_id": recent.store_id},
                      "destination": destination,
                      "last": None if last is None else {"character_id": last.character_id,
                                                        "conversation_id": last.conversation_id}}
            raw = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            with temporary.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.path)
            checked, revision = _read_state(self.path)
            if checked != raw:
                raise StartupStateError("startup_publication_unknown")
            self.recent, self.destination, self.last = recent, destination, last
            self.warning, self._revision = "", revision
        except OSError:
            raise StartupStateError("startup_save_unconfirmed") from None
        finally:
            try:
                temporary.unlink(missing_ok=True)
            finally:
                lock.unlock()


def remember_when_ready(controller, preferences):
    """Remember the opened store, not a home/selection view's conversation."""
    def ready():
        if controller.closing or controller.state == "closed":
            controller.changed.disconnect(ready)
            return
        if controller.state != "idle" or controller.snapshot is None:
            return
        controller.changed.disconnect(ready)
        try:
            preferences.remember(controller.storage.target)
        except Exception:
            controller.notice = (controller.notice + "\n" if controller.notice else "") + (
                "次回起動用の保存先を記録できませんでした。会話データはそのまま使えます。"
                "次回は「別の保存先を開く」から選んでください。")
            controller.changed.emit()
    controller.changed.connect(ready)
    ready()
