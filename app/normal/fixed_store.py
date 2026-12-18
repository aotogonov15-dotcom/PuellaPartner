"""Validate the on-disk identity of each desktop edition before opening its store."""
import os
import stat

from app.services.store_exclusive import canonical_database_path

from .reference_audio import DIRECTORY as REFERENCE_DIRECTORY
from .startup import default_startup_path
from .storage import NormalTarget


def _inside_store(path):
    return any(os.path.lexists(parent / "normal-chat.json") for parent in path.parents)


def check_destination(path, settings):
    selected = canonical_database_path(path)
    ordinary_settings = canonical_database_path(settings)
    if (selected.is_relative_to(ordinary_settings) or ordinary_settings.is_relative_to(selected)
            or _inside_store(selected)):
        raise ValueError("character_lab_destination_overlap")


def prepare_partner_target():
    root = default_startup_path().parent.with_name("PuellaPartnerDesktop") / "chat"
    return prepare_fixed_target(root, "partner-desktop.id")


def prepare_fixed_target(root, marker_name):
    database = root / "conversations" / "conversations.sqlite3"
    if canonical_database_path(database) != database:
        raise ValueError("character_lab_path_alias")
    if _inside_store(root):
        raise ValueError("character_lab_store_overlap")
    root.parent.mkdir(parents=True, exist_ok=True)
    marker = root / marker_name
    if not os.path.lexists(root):
        target = NormalTarget.prepare(root, create=True)
        with marker.open("xb") as stream:
            stream.write(target.store_id.encode("ascii") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        return target

    for name in ("characters", "audio", "usage", REFERENCE_DIRECTORY):
        directory = root / name
        if os.path.lexists(directory) and (canonical_database_path(directory) != directory or not directory.is_dir()):
            raise ValueError("character_lab_path_alias")
    files = (marker, root / "normal-chat.json", root / "settings.json", root / "settings.json.lock",
             root / "selection.json", database,
             *(database.with_name(database.name + suffix) for suffix in ("-wal", "-shm", "-journal")))
    for path in files:
        if not os.path.lexists(path):
            continue
        metadata = path.lstat()
        if (canonical_database_path(path) != path
                or not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1):
            raise ValueError("character_lab_file_alias")
    if not marker.is_file():
        raise ValueError("character_lab_store_unidentified")
    target = NormalTarget.prepare(root)
    with marker.open("rb") as stream:
        if stream.read(34) != target.store_id.encode("ascii") + b"\n":
            raise ValueError("character_lab_store_unidentified")
    return target
