"""Session-local permission for the normal GUI, initially CLOSED.

Only explicit GUI enable opens this runtime. No key, client, socket, grant file,
or credential validation is created by construction or activation.
"""
from threading import Lock

import httpcore

from app.llm.responses import LLMFailure
from app.s5.credentials import WindowsUserSessionCredentials
from app.s5.network import WitnessedNativeBackend


def _denied():
    raise LLMFailure("not_authorized")


class SessionRuntime:
    """One normal window's revocable permission; never persisted or shared."""
    def __init__(self, *, registry_factory=None, backend_factory=None):
        if ((registry_factory is not None and not callable(registry_factory))
                or (backend_factory is not None and not callable(backend_factory))):
            raise ValueError("runtime_factory")
        self._lock = Lock()
        self._enabled = False
        self._epoch = 0
        self._registry_factory = registry_factory
        self._backend_factory = backend_factory

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def activate(self):
        with self._lock:
            self._epoch += 1
            self._enabled = True

    def deactivate(self):
        with self._lock:
            if self._enabled:
                self._enabled = False
                self._epoch += 1

    def require(self):
        with self._lock:
            if not self._enabled:
                _denied()

    def _require_epoch(self, epoch):
        with self._lock:
            if not self._enabled or self._epoch != epoch:
                _denied()

    def bind_request(self, gui_guard, cancelled):
        # Capture on the GUI owner after initial save. The worker receives only
        # pure Python epoch/cancel state, not a callback reading Qt objects.
        with self._lock:
            if not self._enabled:
                _denied()
            epoch = self._epoch
        gui_guard()
        self._require_epoch(epoch)

        def check():
            if cancelled.is_set():
                _denied()
            self._require_epoch(epoch)
        check()
        return check

    def source(self, guard):
        guard()
        return _RequestCredentials(guard, self._registry_factory)

    def backend_for(self, request, control, guard):
        guard()
        control.check()
        inner = (WitnessedNativeBackend() if self._backend_factory is None
                 else self._backend_factory(request, control))
        return _GuardedBackend(inner, guard, control)


class _Registry:
    """Recheck immediately before a value read, including after slow OpenKey."""
    def __init__(self, inner, guard):
        self.inner, self.guard = inner, guard
        self.HKEY_CURRENT_USER = inner.HKEY_CURRENT_USER
        self.KEY_QUERY_VALUE = inner.KEY_QUERY_VALUE
        self.REG_SZ = inner.REG_SZ

    def OpenKey(self, *args):
        self.guard()
        # Publish the handle to its existing owner even if disable occurred
        # inside this native call. QueryValueEx rechecks before reading a value.
        return self.inner.OpenKey(*args)

    def QueryValueEx(self, *args):
        self.guard()
        value, kind = self.inner.QueryValueEx(*args)
        try:
            self.guard()
            return value, kind
        finally:
            value = None

    def CloseKey(self, *args):
        # Revocation must never prevent release of a handle already owned.
        return self.inner.CloseKey(*args)


class _RequestCredentials:
    def __init__(self, guard, factory):
        self.guard = guard

        def registry():
            guard()
            if factory is None:
                import winreg
                module = winreg
            else:
                module = factory()
            guard()
            return _Registry(module, guard)
        self.inner = WindowsUserSessionCredentials(guard, registry_factory=registry)

    def __repr__(self):
        return "NormalRequestCredentials(<redacted>)"

    def __call__(self):
        self.guard()
        credential = self.inner()
        try:
            self.guard()
            return credential
        except BaseException:
            credential.clear()
            raise

    @property
    def closed(self):
        return self.inner.closed

    @property
    def pending_close(self):
        return self.inner.pending_close

    def close(self):
        self.inner.close()

    def retry_close(self):
        self.inner.retry_close()


class _GuardedBackend(httpcore.NetworkBackend):
    def __init__(self, inner, guard, control):
        self.inner, self.guard, self.control = inner, guard, control

    @property
    def construction_failed(self):
        return getattr(self.inner, "construction_failed", False)

    def connect_tcp(self, *args, **kwargs):
        self.guard()
        self.control.check()
        # No post-return revocation check here: the transport must first retain
        # the returned resource. Every subsequent I/O rechecks the bound epoch.
        return _GuardedStream(self.inner.connect_tcp(*args, **kwargs), self.guard, self.control)

    def connect_unix_socket(self, *args, **kwargs):
        _denied()

    def sleep(self, seconds):
        _denied()  # No transport retry.

    def assert_resources_closed(self):
        check = getattr(self.inner, "assert_resources_closed", None)
        if callable(check):
            check()


class _GuardedStream(httpcore.NetworkStream):
    def __init__(self, inner, guard, control):
        self.inner, self.guard, self.control = inner, guard, control

    def _check(self):
        self.guard()
        self.control.check()

    def read(self, *args, **kwargs):
        self._check()
        return self.inner.read(*args, **kwargs)

    def write(self, *args, **kwargs):
        self._check()
        return self.inner.write(*args, **kwargs)

    def start_tls(self, *args, **kwargs):
        self._check()
        return _GuardedStream(self.inner.start_tls(*args, **kwargs), self.guard, self.control)

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)

    def close(self):
        self.inner.close()
