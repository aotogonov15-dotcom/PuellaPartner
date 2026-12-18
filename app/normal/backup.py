"""通常保存先のバージョン付きバックアップ。実API・外部assetには触れない。

完了印はbackupのmanifest、復元先のnormal markerを最後に公開する。
失敗時の新規directoryは証拠として残し、既存保存先の上書きや削除をしない。
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
from time import time_ns
from types import SimpleNamespace
from uuid import uuid4

from app.services import conversation_schema_v2 as schema
from app.services.character_profile_loader import CharacterProfileLoader
from app.services.store_exclusive import canonical_database_path
from app.s1.model import CHARACTERS
from .catalog import MAX_FILE_BYTES, _decode, _valid_id
from .reference_audio import DIRECTORY as REFERENCES, MAX_BYTES as MAX_REFERENCE_BYTES, inspect_reference_bytes
from .memory import MEMORY_DDL, MemoryStoreMixin
from .conversations import CONVERSATION_DDL, extension_ddl, verify_conversations
from .metering import UsageLedger
from .settings import AppSettings


FORMAT = "puella-normal-backup"
VERSION = 1
REFERENCE_VERSION = 2
MAX_FILES = 100000
MAX_DATABASE_BYTES = 2 * 1024 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
EXCLUDED = ("generated_audio_cache", "external_models_and_reference_audio", "credentials",
            "temporary_and_lock_files", "legacy_and_sandbox_data")
DATABASE = "conversations/conversations.sqlite3"
MARKER = "normal-chat.json"
_FIXED = {DATABASE, MARKER, "settings.json", "selection.json"}
_DIRECTORIES = {"conversations", "characters", "usage"}


@dataclass(frozen=True)
class BackupResult:
    outcome: str
    code: str
    path: Path | None = None
    reference_count: int = 0


class _Invalid(ValueError):
    def __init__(self, code="backup_invalid"):
        self.code = code
        super().__init__(code)


def _require(condition, code="backup_invalid"):
    if not condition:
        raise _Invalid(code)


def _absolute(path):
    absolute = Path(os.path.abspath(path))
    _safe(absolute)
    return canonical_database_path(absolute)


def _safe(path):
    """No symlink/reparse component, including missing destination ancestors."""
    for current in (path, *path.parents):
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                 "backup_unsafe_path")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(path, limit):
    _safe(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "backup_file_invalid")
    _require(before.st_size <= limit, "backup_size_limit")
    with path.open("rb") as file:
        _require(_identity(os.fstat(file.fileno())) == _identity(before), "backup_source_changed")
        raw = file.read(limit + 1)
        _require(len(raw) <= limit and _identity(os.fstat(file.fileno())) == _identity(before),
                 "backup_source_changed")
    _safe(path)
    _require(_identity(path.lstat()) == _identity(before), "backup_source_changed")
    return raw


def _digest(path, limit):
    _safe(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "backup_file_invalid")
    _require(before.st_size <= limit, "backup_size_limit")
    digest, count = sha256(), 0
    with path.open("rb") as file:
        _require(_identity(os.fstat(file.fileno())) == _identity(before), "backup_source_changed")
        while block := file.read(1024 * 1024):
            count += len(block)
            _require(count <= limit, "backup_size_limit")
            digest.update(block)
        _require(_identity(os.fstat(file.fileno())) == _identity(before), "backup_source_changed")
    _safe(path)
    _require(_identity(path.lstat()) == _identity(before) and count == before.st_size,
             "backup_source_changed")
    return {"size": count, "sha256": digest.hexdigest()}


def _write(path, raw):
    _safe(path)
    with path.open("xb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    _require(_read(path, len(raw)) == raw, "backup_publication_unknown")


def _publish(path, raw):
    temporary = path.with_name("." + path.name + "." + uuid4().hex + ".tmp")
    _write(temporary, raw)
    _safe(path)
    _require(not os.path.lexists(path), "backup_destination_changed")
    if os.name == "nt":
        # Windows rename fails if the destination already exists.
        os.rename(temporary, path)
    else:
        # POSIX rename replaces existing files. link instead provides no-clobber.
        os.link(temporary, path)
        temporary.unlink()
    _require(_read(path, len(raw)) == raw, "backup_publication_unknown")


def _copy(source, destination, expected):
    """Streaming copy validates the same bytes against the preflight digest."""
    _safe(source)
    _safe(destination)
    before = source.lstat()
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size == expected["size"],
             "backup_source_changed")
    digest, count = sha256(), 0
    with source.open("rb") as incoming, destination.open("xb") as outgoing:
        _require(_identity(os.fstat(incoming.fileno())) == _identity(before), "backup_source_changed")
        while block := incoming.read(min(1024 * 1024, expected["size"] - count + 1)):
            count += len(block)
            _require(count <= expected["size"], "backup_source_changed")
            digest.update(block)
            outgoing.write(block)
        _require(_identity(os.fstat(incoming.fileno())) == _identity(before), "backup_source_changed")
        outgoing.flush()
        os.fsync(outgoing.fileno())
    _safe(source)
    _require(_identity(source.lstat()) == _identity(before)
             and {"size": count, "sha256": digest.hexdigest()} == expected, "backup_source_changed")
    _require(_digest(destination, expected["size"]) == expected, "backup_copy_unconfirmed")


def _limit(name):
    if name.startswith(REFERENCES + "/"):
        return MAX_REFERENCE_BYTES
    return MAX_DATABASE_BYTES if name == DATABASE else 32768 if name.startswith("usage/") else MAX_FILE_BYTES


def _allowed(name, *, include_references=False):
    if type(name) is not str or "\\" in name or ":" in name:
        return False
    parts = PurePosixPath(name).parts
    if not parts or str(PurePosixPath(name)) != name or any(part in (".", "..") for part in parts):
        return False
    if name in _FIXED:
        return True
    if include_references and len(parts) == 2 and parts[0] == REFERENCES and parts[1].endswith(".wav"):
        return _valid_id(parts[1][:-4])
    if len(parts) != 2 or parts[0] not in ("characters", "usage") or not parts[1].endswith(".json"):
        return False
    stem = parts[1][:-5]
    return _valid_id(stem) if parts[0] == "characters" else re.fullmatch("[0-9a-f]{32}", stem) is not None


def _data_files(root, *, strict, require_marker=True, include_references=False):
    _safe(root)
    _require(root.is_dir(), "backup_file_invalid")
    found, folded = [], set()
    def add(name):
        _require(_allowed(name, include_references=include_references)
                 and name.casefold() not in folded, "backup_file_invalid")
        folded.add(name.casefold())
        found.append(name)
        _require(len(found) <= MAX_FILES, "backup_size_limit")
    for entry in root.iterdir():
        name = entry.name
        if include_references and name.casefold() == REFERENCES:
            _require(name == REFERENCES, "backup_reference_invalid")
        if name in _DIRECTORIES or (include_references and name == REFERENCES):
            _safe(entry)
            _require(entry.is_dir(), "backup_file_invalid")
            for item in entry.iterdir():
                if name == REFERENCES and item.name.casefold().endswith(".pending"):
                    raise _Invalid("backup_reference_unconfirmed")
                child = name + "/" + item.name
                suffix = ".wav" if name == REFERENCES else ".json"
                if strict or name == "conversations" or item.suffix.lower() == suffix:
                    if not strict and name == "conversations" and item.name != "conversations.sqlite3":
                        # A sidecar is never a portable snapshot.
                        _require(item.name not in ("conversations.sqlite3-wal", "conversations.sqlite3-shm",
                                                  "conversations.sqlite3-journal"), "backup_sidecar_present")
                        continue
                    add(child)
        elif strict or name in _FIXED:
            add(name)
    _require(({DATABASE, MARKER} if require_marker else {DATABASE}) <= set(found), "backup_incomplete")
    return tuple(sorted(found))


def _records(root, names):
    records, total = {}, 0
    for name in names:
        record = _digest(root / name, _limit(name))
        total += record["size"]
        _require(total <= MAX_TOTAL_BYTES, "backup_size_limit")
        records[name] = record
    return records


def _marker(raw):
    value = _decode(raw)
    _require(set(value) == {"type", "version", "store_id"} and value["type"] == "puella-normal-chat"
             and type(value["version"]) is int and value["version"] == 1
             and type(value["store_id"]) is str and re.fullmatch("[0-9a-f]{32}", value["store_id"]) is not None,
             "backup_store_identity")
    return value["store_id"]


class _MemoryProbe:
    """Reuse memory domain checks without an owner, migration or write method."""
    _ready = lambda self: None
    hook = staticmethod(lambda *_: None)
    _check_memory_schema = MemoryStoreMixin._check_memory_schema
    _check_character = MemoryStoreMixin._check_character
    _load_notes = MemoryStoreMixin._load_notes

    def __init__(self, connection, store_id):
        self.connection = connection
        self.target = SimpleNamespace(store_id=store_id)


def _validate_data(root, names, *, marker_raw=None):
    """Never opens NormalStore: legacy normal DBs remain memory-free here."""
    store_id = _marker(_read(root / MARKER, MAX_FILE_BYTES) if marker_raw is None else marker_raw)
    database = root / DATABASE
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not os.path.lexists(str(database) + suffix), "backup_sidecar_present")
    header = _read_header(database)
    _require(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\x01\x01"
             and int.from_bytes(header[60:64], "big") == 2, "backup_database_unsupported")
    connection = sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=1)
    try:
        known = extension_ddl(connection, MEMORY_DDL)
        extension_names = set(known) & MEMORY_DDL.keys()
        schema.verify(connection, store_id, read_only=True, additional_ddl=known)
        if set(CONVERSATION_DDL) <= known.keys():
            verify_conversations(connection, store_id)
        _require(connection.execute("SELECT 1 FROM turns WHERE status='PENDING' LIMIT 1").fetchone() is None,
                 "backup_pending_turn")
        if extension_names:
            probe = _MemoryProbe(connection, store_id)
            probe._check_memory_schema()
            for (character_id,) in connection.execute(
                    "SELECT DISTINCT CASE WHEN typeof(character_id)='text' AND length(CAST(character_id AS BLOB))<=128 THEN character_id END FROM normal_memory_notes"):
                _require(type(character_id) is str, "backup_memory_invalid")
                probe._load_notes(character_id)
        if "selection.json" in names:
            selection = _decode(_read(root / "selection.json", MAX_FILE_BYTES))
            _require(set(selection) == {"conversation_id"} and type(selection["conversation_id"]) is str
                     and re.fullmatch("[0-9a-f]{32}", selection["conversation_id"]) is not None
                     and connection.execute("SELECT 1 FROM conversations WHERE conversation_id=? AND state='LIVE'",
                                            (selection["conversation_id"],)).fetchone() is not None,
                     "backup_selection_invalid")
    finally:
        connection.close()
    if "settings.json" in names:
        settings = _decode(_read(root / "settings.json", MAX_FILE_BYTES))
        try:
            AppSettings.from_record(settings)
        except (TypeError, ValueError):
            raise _Invalid("backup_settings_invalid") from None
    _validate_reference_bindings(root, names, _validate_profiles(root, names))
    for name in names:
        if name.startswith("usage/"):
            # _parse is pure; UsageLedger() would mkdir and interrupt pending receipts.
            raw = _read(root / name, 32768)
            _decode(raw)  # Also reject NaN/Infinity and duplicate keys.
            UsageLedger._parse(raw, PurePosixPath(name).stem)
    return store_id


def _validate_profiles(root, names, records=None):
    folded = {cid.casefold(): cid for cid, _, _ in CHARACTERS}
    for name in names:
        if name.startswith("characters/"):
            raw = _read(root / name, MAX_FILE_BYTES)
            if records is not None:
                _require({"size": len(raw), "sha256": sha256(raw).hexdigest()} == records[name],
                         "backup_source_changed")
            value = _decode(raw)
            cid = PurePosixPath(name).stem
            _require(value.get("character_id") == cid and folded.get(cid.casefold(), cid) == cid,
                     "backup_profile_invalid")
            profile = CharacterProfileLoader.from_data(value, Path("character.json"))
            profile.build_instructions().encode("utf-8")
            folded[cid.casefold()] = cid
    return set(folded.values())


def _reference_names(names):
    return tuple(name for name in names if name.startswith(REFERENCES + "/"))


def _validate_reference_bindings(root, names, character_ids, records=None):
    for name in _reference_names(names):
        _require(PurePosixPath(name).stem in character_ids, "backup_reference_invalid")
        _reference_payload(root / name, None if records is None else records[name])


def _reference_payload(path, record):
    raw = _read(path, MAX_REFERENCE_BYTES)
    if record is not None:
        _require({"size": len(raw), "sha256": sha256(raw).hexdigest()} == record, "backup_source_changed")
    try:
        inspect_reference_bytes(raw)
    except ValueError:
        raise _Invalid("backup_reference_invalid") from None
    return raw


def _copy_payload(source, destination, name, record):
    if name.startswith(REFERENCES + "/"):
        # Check the same buffer that becomes portable outside the store.
        _write(destination / name, _reference_payload(source / name, record))
    else:
        _copy(source / name, destination / name, record)


def _read_header(database):
    _safe(database)
    info = database.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size >= 100,
             "backup_database_unsupported")
    _require(info.st_size <= MAX_DATABASE_BYTES, "backup_size_limit")
    with database.open("rb") as file:
        _require(_identity(os.fstat(file.fileno())) == _identity(info), "backup_source_changed")
        return file.read(100)


def _verify(source):
    _safe(source)
    _require(source.is_dir(), "backup_incomplete")
    _require({item.name for item in source.iterdir()} == {"manifest.json", "data"}, "backup_incomplete")
    raw = _read(source / "manifest.json", MAX_MANIFEST_BYTES)
    manifest = _decode(raw)
    _require(set(manifest) == {"type", "version", "store_id", "created_at_us", "files", "excluded"}
             and manifest["type"] == FORMAT and type(manifest["version"]) is int
             and manifest["version"] in (VERSION, REFERENCE_VERSION)
             and type(manifest["created_at_us"]) is int and manifest["created_at_us"] > 0
             and manifest["excluded"] == list(EXCLUDED) and type(manifest["files"]) is dict
             and 2 <= len(manifest["files"]) <= MAX_FILES, "backup_manifest_invalid")
    files = manifest["files"]
    include_references = manifest["version"] == REFERENCE_VERSION
    for name, record in files.items():
        _require(_allowed(name, include_references=include_references)
                 and type(record) is dict and set(record) == {"size", "sha256"}
                 and type(record["size"]) is int and 0 <= record["size"] <= _limit(name)
                 and type(record["sha256"]) is str and re.fullmatch("[0-9a-f]{64}", record["sha256"]) is not None,
                 "backup_manifest_invalid")
    names = _data_files(source / "data", strict=True, include_references=include_references)
    _require(set(names) == set(files), "backup_manifest_invalid")
    _require(_records(source / "data", names) == files, "backup_hash_mismatch")
    store_id = _validate_data(source / "data", names)
    _require(manifest["store_id"] == store_id, "backup_store_identity")
    _require(_read(source / "manifest.json", MAX_MANIFEST_BYTES) == raw
             and _data_files(source / "data", strict=True, include_references=include_references) == names
             and _records(source / "data", names) == files, "backup_source_changed")
    return manifest


def verify_backup(source):
    try:
        source = _absolute(source)
        manifest = _verify(source)
        return BackupResult("complete", "backup_verified", source, len(_reference_names(manifest["files"])))
    except _Invalid as error:
        return BackupResult("rejected", error.code)
    except Exception:
        return BackupResult("rejected", "backup_invalid")


def _new_destination(destination, forbidden):
    _safe(destination)
    _require(not os.path.lexists(destination), "backup_destination_exists")
    _require(destination.parent.is_dir(), "backup_destination_parent_missing")
    for source in forbidden:
        # Include case normalization even on case-sensitive test filesystems.
        a, b = str(destination).casefold().rstrip("\\/"), str(_absolute(source)).casefold().rstrip("\\/")
        sep = os.sep
        _require(a != b and not a.startswith(b + sep) and not b.startswith(a + sep), "backup_destination_related")
    destination.mkdir(parents=False, exist_ok=False)
    return destination.stat().st_dev, destination.stat().st_ino


def _destination_same(destination, identity):
    _safe(destination)
    info = destination.stat()
    _require(destination.is_dir() and (info.st_dev, info.st_ino) == identity, "backup_destination_changed")


def _store_ready(store):
    store._ready()
    _require(not store.connection.in_transaction and not store._memory_requires_refresh,
             "backup_source_unsettled")


def _snapshot_database(store, database, expected):
    """Copy the quiescent DELETE-mode DB through one exclusive-create handle.

    The existing storage owner serializes all writes. Its ready fence, no
    active transaction and absent journal/WAL make the committed main file
    the snapshot. Fixed hashes before/during/after copy and read-only domain
    verification reject a writer that ignores that owner.

    Never reopen an empty output with SQLite: path replacement could redirect
    Connection.backup() onto an existing database. VACUUM INTO also touches
    existing output sidecars. Byte copy's open('xb') refuses every existing
    output file atomically, and never opens or deletes output sidecars.
    """
    _store_ready(store)
    _require(store.connection.execute("PRAGMA journal_mode").fetchone() == ("delete",),
             "backup_database_unsupported")
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not os.path.lexists(str(store.target.database) + suffix), "backup_sidecar_present")
    store.hook("backup_before_snapshot", None, store.connection)
    _store_ready(store)
    _copy(store.target.database, database, expected)
    store.hook("backup_after_snapshot", None, store.connection)


def create_backup(store, destination, include_references=False):
    """The existing storage owner keeps the committed source DB quiescent."""
    created, publishing, path = False, False, None
    try:
        _store_ready(store)
        _require(type(include_references) is bool, "backup_manifest_invalid")
        path = _absolute(destination)
        source = _absolute(store.target.root)
        names = _data_files(source, strict=False, include_references=include_references)
        _read_header(source / DATABASE)
        marker = _read(source / MARKER, MAX_FILE_BYTES)
        _require(_marker(marker) == store.target.store_id, "backup_store_identity")
        # Record every source, including DB bytes, before exclusive-create copy.
        auxiliary = tuple(name for name in names if name != DATABASE)
        records = _records(source, names)
        if _reference_names(names):
            _validate_reference_bindings(source, names, _validate_profiles(source, names, records), records)
        _require(store.connection.execute("SELECT 1 FROM turns WHERE status='PENDING' LIMIT 1").fetchone() is None,
                 "backup_pending_turn")
        identity = _new_destination(path, (source,))
        created = True
        data = path / "data"
        data.mkdir()
        for directory in sorted({str(PurePosixPath(name).parent) for name in names} - {"."}):
            (data / directory).mkdir()
        database = data / DATABASE
        _snapshot_database(store, database, records[DATABASE])
        for name in auxiliary:
            _destination_same(path, identity)
            _copy_payload(source, data, name, records[name])
        _validate_data(data, names)
        _require(_data_files(source, strict=False, include_references=include_references) == names
                 and _records(source, names) == records,
                 "backup_source_changed")
        store.hook("backup_before_publish", None, store.connection)
        _store_ready(store)
        _require(_data_files(source, strict=False, include_references=include_references) == names
                 and _records(source, names) == records,
                 "backup_source_changed")
        _destination_same(path, identity)
        _require(_records(data, names) == records, "backup_copy_unconfirmed")
        _require(sum(record["size"] for record in records.values()) <= MAX_TOTAL_BYTES,
                 "backup_size_limit")
        manifest = {"type": FORMAT, "version": REFERENCE_VERSION if include_references else VERSION,
                    "store_id": store.target.store_id,
                    "created_at_us": time_ns() // 1000, "files": records, "excluded": list(EXCLUDED)}
        raw = (json.dumps(manifest, ensure_ascii=True, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        _require(len(raw) <= MAX_MANIFEST_BYTES, "backup_size_limit")
        # Publish a fully written completion record only after all payloads pass.
        publishing = True
        _publish(path / "manifest.json", raw)
        _verify(path)
        store.hook("backup_after_publish", None, store.connection)
        return BackupResult("complete", "backup_complete", path, len(_reference_names(names)))
    except _Invalid as error:
        return BackupResult("unknown" if publishing else "partial" if created else "rejected", error.code, path if created else None)
    except Exception:
        return BackupResult("unknown" if publishing else "partial" if created else "rejected",
                            "backup_publication_unknown" if publishing else "backup_failed", path if created else None)


def restore_backup(source, destination):
    """Restore only to an absent new directory; source is always read-only."""
    created, publishing, path = False, False, None
    try:
        source, path = _absolute(source), _absolute(destination)
        manifest = _verify(source)
        include_references = manifest["version"] == REFERENCE_VERSION
        identity = _new_destination(path, (source,))
        created = True
        files = manifest["files"]
        for directory in sorted({str(PurePosixPath(name).parent) for name in files} - {"."}):
            (path / directory).mkdir()
        for name, record in files.items():
            if name == MARKER:
                continue
            _destination_same(path, identity)
            _copy_payload(source / "data", path, name, record)
        marker = _read(source / "data" / MARKER, MAX_FILE_BYTES)
        _require({"size": len(marker), "sha256": sha256(marker).hexdigest()} == files[MARKER], "backup_source_changed")
        _validate_data(path, files, marker_raw=marker)
        _require(_data_files(path, strict=True, require_marker=False, include_references=include_references)
                 == tuple(sorted(name for name in files if name != MARKER)), "backup_copy_unconfirmed")
        _require(_records(path, tuple(name for name in files if name != MARKER))
                 == {name: record for name, record in files.items() if name != MARKER}, "backup_copy_unconfirmed")
        # Source revalidation includes hashes/content; a changed manifest cannot grant new bytes.
        _require(_verify(source) == manifest, "backup_source_changed")
        _destination_same(path, identity)
        publishing = True
        _publish(path / MARKER, marker)
        _require(_data_files(path, strict=True, include_references=include_references) == tuple(sorted(files))
                 and _records(path, tuple(sorted(files))) == files, "backup_copy_unconfirmed")
        return BackupResult("complete", "restore_complete", path, len(_reference_names(files)))
    except _Invalid as error:
        return BackupResult("unknown" if publishing else "partial" if created else "rejected", error.code, path if created else None)
    except Exception:
        return BackupResult("unknown" if publishing else "partial" if created else "rejected",
                            "restore_publication_unknown" if publishing else "restore_failed", path if created else None)
