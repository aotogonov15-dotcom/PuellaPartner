"""Shared database ownership primitive; importing it has no native or I/O effect.

The acquiring storage thread must keep this owner until every connection has
closed. Abandonment grants ownership; each caller decides how to validate the
store before using it.
"""
from __future__ import annotations

import ctypes
from hashlib import sha256
import os
from pathlib import Path
from threading import Lock, get_ident


class OwnershipError(RuntimeError):
    pass


_local_owner_lock = Lock()
_local_owners: set[str] = set()


def canonical_database_path(database: Path) -> Path:
    """Normalize path spelling without accepting Windows reparse aliases."""
    path = Path(os.path.abspath(database))
    try:
        if os.name == "nt":
            for component in (path, *path.parents):
                try:
                    attributes = component.lstat().st_file_attributes
                except FileNotFoundError:
                    continue
                if attributes & 0x400:
                    raise OwnershipError("reparse alias in managed path")
        resolved = str(path.resolve(strict=False))
        # pathlib may add an extended Win32 prefix only after a long path exists.
        # Existence and caller spelling must never change the registry/mutex key.
        if resolved.startswith("\\\\?\\UNC\\"):
            resolved = "\\\\" + resolved[8:]
        elif resolved.startswith("\\\\?\\"):
            resolved = resolved[4:]
        return Path(resolved)
    except OSError as exc:
        raise OwnershipError("path identity unavailable") from exc


def _kernel32():
    if os.name != "nt":
        raise OwnershipError("Windows owner primitive unavailable")
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError as exc:
        raise OwnershipError("Windows owner primitive unavailable") from exc
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    for method in (kernel.ReleaseMutex, kernel.CloseHandle):
        method.argtypes = (ctypes.c_void_p,)
        method.restype = ctypes.c_int
    return kernel


class ExclusiveOwner:
    """One shared process registry and the historical Windows mutex name."""

    def __init__(self, database: Path) -> None:
        self.database = canonical_database_path(database)
        self.key = str(self.database).casefold()
        self.handle: int | None = None
        self._local_acquired = False
        self._mutex_acquired = False
        self._thread_id: int | None = None
        self._abandoned = False

    @property
    def abandoned(self) -> bool:
        return self._abandoned

    def acquire(self) -> None:
        with _local_owner_lock:
            if self.key in _local_owners:
                raise OwnershipError("store already owned")
            _local_owners.add(self.key)
            self._local_acquired = True
        self._abandoned = False
        try:
            kernel = _kernel32()
            name = "Global\\PuellaPartner.Conversations." + sha256(self.key.encode("utf-8")).hexdigest()
            self.handle = kernel.CreateMutexW(None, 0, name)
            if not self.handle:
                self.handle = None
                raise OwnershipError("native mutex creation failed")
            result = kernel.WaitForSingleObject(self.handle, 0)
            if result not in (0, 0x80):
                raise OwnershipError("exclusive ownership unavailable")
            self._mutex_acquired = True
            self._thread_id = get_ident()
            self._abandoned = result == 0x80
        except BaseException:
            # Failed acquisition has no SQLite resources. If handle close is
            # unconfirmed, retain the registry and handle for release retry.
            self.release()
            raise

    def check(self, *, require_owner_thread: bool = True) -> None:
        with _local_owner_lock:
            registered = self.key in _local_owners
        if (self.handle is None or not self._local_acquired or not registered
                or not self._mutex_acquired or (require_owner_thread and self._thread_id != get_ident())):
            raise OwnershipError("ownership lost or wrong owning thread")

    def release(self) -> None:
        if self.handle is not None:
            kernel = _kernel32()
            if self._mutex_acquired:
                if self._thread_id != get_ident():
                    raise OwnershipError("storage mutex release on wrong thread")
                if not kernel.ReleaseMutex(ctypes.c_void_p(self.handle)):
                    raise OwnershipError("storage mutex release failed")
                self._mutex_acquired = False
            if not kernel.CloseHandle(ctypes.c_void_p(self.handle)):
                raise OwnershipError("storage mutex handle close failed")
            self.handle = None
            self._thread_id = None
        if self._local_acquired:
            with _local_owner_lock:
                _local_owners.discard(self.key)
            self._local_acquired = False
