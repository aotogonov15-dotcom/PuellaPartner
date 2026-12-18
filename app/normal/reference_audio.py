"""Local reference recordings owned by one normal save folder."""

from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from app.services.trial_wav import inspect_wave


DIRECTORY = "reference_audio"
MAX_BYTES = 24 * 1024 * 1024
MAX_SECONDS = 30


@dataclass(frozen=True)
class ReferenceAudio:
    seconds: float
    sample_rate: int
    channels: int
    identity: tuple = field(repr=False)
    digest: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ReferenceResult:
    outcome: str
    code: str


def inspect_reference(read_at, size):
    if size > MAX_BYTES:
        raise ValueError("reference size")
    wave = inspect_wave(read_at, size)
    if (wave["encoding"] != "PCM" or wave["bits"] != 16
            or wave["frames"] > MAX_SECONDS * wave["sample_rate"]):
        raise ValueError("reference format")
    return wave


def inspect_reference_bytes(raw):
    return inspect_reference(lambda offset, count: raw[offset:offset+count], len(raw))


def _path(root, character_id):
    from .catalog import _valid_id

    if not _valid_id(character_id):
        raise ValueError("character id")
    return root / DIRECTORY / (character_id + ".wav")


def _require_exact_name(path):
    from .backup import _require, _safe

    _safe(path)
    try:
        actual = path.resolve(strict=True)
    except FileNotFoundError:
        return
    _require(actual.name == path.name, "reference_unavailable")


def _write_guard(path):
    return path.with_name("." + path.stem + ".pending")


def read_reference(path, *, confirm=False):
    from .backup import _identity, _require, _safe

    _require_exact_name(path.parent)
    _require_exact_name(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    fingerprint = _identity(before)
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "reference_unavailable")
    with path.open("rb") as file:
        def unchanged(info):
            return _identity(info) == fingerprint and info.st_nlink == 1

        def read_at(offset, count):
            file.seek(offset)
            data = file.read(count)
            _require(len(data) == count, "reference_changed")
            return data

        _require(unchanged(os.fstat(file.fileno())), "reference_changed")
        digest = None
        if confirm:
            _require(before.st_size <= MAX_BYTES, "reference_unavailable")
            raw = file.read(before.st_size + 1)
            _require(len(raw) == before.st_size, "reference_changed")
            wave = inspect_reference_bytes(raw)
            digest = sha256(raw).hexdigest()
        else:
            wave = inspect_reference(read_at, before.st_size)
        _require(unchanged(os.fstat(file.fileno())), "reference_changed")
    _safe(path)
    _require(unchanged(path.lstat()), "reference_changed")
    return ReferenceAudio(wave["frames"] / wave["sample_rate"], wave["sample_rate"],
                          wave["channels"], fingerprint, digest)


def reference_audio(root, character_id, *, confirm=False):
    from .backup import _require

    path = _path(root, character_id)
    _require_exact_name(path.parent)
    _require(not os.path.lexists(_write_guard(path)), "reference_unknown")
    return read_reference(path, confirm=confirm)


def _local_wav(source):
    from .backup import _absolute

    path = Path(source)
    if not path.is_absolute() or path.suffix.lower() != ".wav":
        raise ValueError("select an absolute WAV path")
    if os.name == "nt":
        if (re.fullmatch(r"[A-Za-z]:", path.drive) is None or any(
                part in (".", "..") or ":" in part or part.endswith((" ", "."))
                or PureWindowsPath(part).is_reserved() for part in path.parts[1:])):
            raise ValueError("select a local WAV")
        from ctypes import WinDLL
        if WinDLL("kernel32").GetDriveTypeW(path.anchor) not in (2, 3, 5, 6):
            raise ValueError("select a local WAV")
    return _absolute(path)


def _move_exclusive(source, destination):
    if os.name == "nt":
        os.rename(source, destination)  # Windows refuses any existing destination.
    else:
        os.link(source, destination)
        source.unlink()


def _same_displaced_file(previous, expected):
    info = read_reference(previous, confirm=True)
    return (info is not None and info.identity[:2] == expected.identity[:2]
            and info.digest == expected.digest)


def save_reference(store, character_id, source, expected):
    from .backup import (_Invalid, _destination_same, _marker, _read, _require,
                         _safe, _store_ready, MARKER, MAX_FILE_BYTES)

    publishing = False
    temporary_id = None
    guard_id = None
    try:
        _store_ready(store)
        _require(any(cid == character_id for cid, _, _ in store.characters), "reference_unavailable")
        root = store.target.root
        path = _path(root, character_id)
        raw = _read(_local_wav(source), MAX_BYTES)
        inspect_reference_bytes(raw)
    except Exception:
        return ReferenceResult("rejected", "reference_invalid")

    try:
        parent = path.parent
        _safe(parent)
        root_info = root.stat()
        root_id = root_info.st_dev, root_info.st_ino
        _require(_marker(_read(root / MARKER, MAX_FILE_BYTES)) == store.target.store_id,
                 "reference_unavailable")
        _require(reference_audio(root, character_id, confirm=True) == expected, "reference_changed")
        parent.mkdir(exist_ok=True)
        _safe(parent)
        info = parent.stat()
        parent_id = info.st_dev, info.st_ino
        guard = _write_guard(path)
        _safe(guard)
        _require(not os.path.lexists(guard), "reference_unknown")
        guard.mkdir(exist_ok=False)
        info = guard.stat()
        guard_id = info.st_dev, info.st_ino
        temporary, previous = guard / "incoming.tmp", guard / "previous.wav"
        _safe(temporary)
        with temporary.open("xb") as output:
            info = os.fstat(output.fileno())
            temporary_id = info.st_dev, info.st_ino
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        _require(_read(temporary, MAX_BYTES) == raw, "reference_changed")
        _store_ready(store)
        _destination_same(root, root_id)
        _destination_same(parent, parent_id)
        _destination_same(guard, guard_id)
        _require(_marker(_read(root / MARKER, MAX_FILE_BYTES)) == store.target.store_id,
                 "reference_unavailable")
        _require(read_reference(path, confirm=True) == expected, "reference_changed")
        publishing = True
        if expected is not None:
            # Retain the actual displaced file until both identities are confirmed.
            # Neither move may replace an existing file, even after a stale check.
            _move_exclusive(path, previous)
            _require(_same_displaced_file(previous, expected), "reference_changed")
        _move_exclusive(temporary, path)
        _destination_same(root, root_id)
        _destination_same(parent, parent_id)
        _destination_same(guard, guard_id)
        _require(_read(path, MAX_BYTES) == raw, "reference_changed")
        if expected is not None:
            _require(_same_displaced_file(previous, expected), "reference_changed")
            previous.unlink()
        guard.rmdir()
        return ReferenceResult("complete", "reference_saved")
    except _Invalid as error:
        if not publishing and error.code == "reference_changed":
            return ReferenceResult("rejected", "reference_changed")
        if error.code == "reference_unknown":
            return ReferenceResult("unknown", "reference_unknown")
    except Exception:
        pass
    finally:
        if temporary_id is not None:
            try:
                _destination_same(guard, guard_id)
                _safe(temporary)
                info = temporary.lstat()
                if (info.st_dev, info.st_ino) == temporary_id and info.st_nlink == 1:
                    temporary.unlink()
            except (OSError, ValueError):
                pass
        if guard_id is not None and not publishing:
            try:
                _destination_same(guard, guard_id)
                guard.rmdir()
            except (OSError, ValueError):
                pass
    return ReferenceResult("unknown", "reference_unknown") if publishing else ReferenceResult("rejected", "reference_failed")
