"""Deferred reuse of the exact Windows User key; no discovery or live grant.

Only the guarded caller may acquire a value.  Import/construction never reads
registry/environment/files, and this module never persists or logs a key.
"""
from threading import Lock

from app.llm.credentials import MemoryCredential
from app.llm.responses import LLMFailure

WINDOWS_USER_SOURCE = "windows-user-environment:OPENAI_API_KEY"


def _native_registry():
    # Called only after the supplied authorization guard has returned normally.
    import winreg
    return winreg


class WindowsUserSessionCredentials:
    """One exact source read and at most two independent memory credentials.

    A failed read is final. A failed close remains owned and is retried only by
    explicit retry_close(), never by another acquisition or ordinary close().
    Python/Windows/HTTP copies cannot be promised to have been zeroized.
    """
    __slots__ = ("_guard", "_registry_factory", "_lock", "_registry", "_handle",
                 "_buffer", "_read_attempted", "_issued", "_sealed", "_closed",
                 "_close_failed")

    def __init__(self, guard, *, registry_factory=None):
        if not callable(guard) or (registry_factory is not None and not callable(registry_factory)):
            raise LLMFailure("not_authorized")
        self._guard = guard
        self._registry_factory = _native_registry if registry_factory is None else registry_factory
        self._lock = Lock()
        self._registry = self._handle = None
        self._buffer = bytearray()
        self._read_attempted, self._issued = False, 0
        self._sealed, self._closed, self._close_failed = False, False, False

    def __repr__(self):
        return "WindowsUserSessionCredentials(<redacted>)"

    __str__ = __repr__

    @property
    def closed(self):
        with self._lock:
            return self._closed

    @property
    def pending_close(self):
        with self._lock:
            return self._handle is not None

    def _clear_buffer(self):
        self._buffer[:] = b"\x00" * len(self._buffer)
        self._buffer.clear()

    def _close_handle(self):
        if self._handle is None:
            return
        try:
            self._registry.CloseKey(self._handle)
        except BaseException:
            self._close_failed = True
            raise LLMFailure("provider") from None
        # Retain the exact handle and registry until CloseKey returns normally.
        self._handle = self._registry = None
        self._close_failed = False

    def _load(self):
        self._read_attempted = True  # Non-refundable even if acquisition fails.
        candidate = bytearray()
        value = None
        try:
            self._registry = self._registry_factory()
            self._handle = self._registry.OpenKey(
                self._registry.HKEY_CURRENT_USER, "Environment", 0,
                self._registry.KEY_QUERY_VALUE)
            value, kind = self._registry.QueryValueEx(self._handle, "OPENAI_API_KEY")
            if type(kind) is not int or kind != self._registry.REG_SZ:
                raise ValueError()
            checked = MemoryCredential(value)
            try:
                candidate = bytearray(value.encode("ascii"))
            finally:
                checked.clear()
            value = None
            self._close_handle()  # No value is published before normal close.
            self._buffer = candidate
            candidate = bytearray()
        except BaseException:
            self._sealed = True
            self._clear_buffer()
            candidate[:] = b"\x00" * len(candidate)
            candidate.clear()
            value = None
            if self._handle is not None and not self._close_failed:
                try:
                    self._close_handle()
                except BaseException:
                    pass  # The exact failed handle remains visible as pending.
            if self._handle is None:
                self._registry = None
            raise LLMFailure("provider" if self._close_failed else "authentication") from None

    def __call__(self):
        with self._lock:
            if self._sealed or self._closed or self._issued >= 2:
                raise LLMFailure("authentication")
            try:
                self._guard()
            except BaseException:
                self._sealed = True
                self._clear_buffer()
                raise LLMFailure("not_authorized") from None
            if not self._read_attempted:
                self._load()
            # Healthy shared source stays in memory for the second HTTP client.
            credential = MemoryCredential(self._buffer.decode("ascii"))
            self._issued += 1
            return credential

    def _close(self, *, retry):
        self._sealed = True
        self._clear_buffer()
        if self._handle is not None:
            if self._close_failed and not retry:
                raise LLMFailure("provider")
            self._close_handle()
        self._closed = True

    def close(self):
        with self._lock:
            self._close(retry=False)

    def retry_close(self):
        with self._lock:
            self._close(retry=True)