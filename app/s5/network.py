"""Conservative ownership witnesses around native pre-return construction.

httpcore can allocate/transfer sockets before returning a stream. If that call
raises, the exact resource is unavailable to us: GC is not close evidence.
Such uncertainty is sticky; no retry/timeout can manufacture physical return.
"""
import httpcore


class NativeConstructionUnconfirmed(RuntimeError):
    def __init__(self):
        super().__init__("native_construction_resources_unconfirmed")


class WitnessedNativeBackend(httpcore.NetworkBackend):
    def __init__(self, *, inner=None):
        self.inner = httpcore.SyncBackend() if inner is None else inner
        self.streams = []
        self.construction_unconfirmed = False
        self.construction_failed = False

    def _construct(self, operation):
        previous = self.construction_unconfirmed
        self.construction_unconfirmed = True
        # Keep the uncertainty set unless both return AND witness retention succeed.
        try:
            inner = operation()
            wrapped = _NativeStream(inner, self)
            self.streams.append(wrapped)
        except BaseException:
            self.construction_failed = True
            raise
        self.construction_unconfirmed = previous
        return wrapped

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return self._construct(lambda: self.inner.connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options))

    def connect_unix_socket(self, *args, **kwargs):
        raise RuntimeError("native_tcp_only")

    def sleep(self, seconds):
        raise RuntimeError("automatic_retry_prohibited")

    def assert_resources_closed(self):
        if self.construction_unconfirmed:
            raise NativeConstructionUnconfirmed()
        if any(not stream.closed for stream in self.streams):
            raise RuntimeError("native_stream_close_unconfirmed")


class _NativeStream(httpcore.NetworkStream):
    def __init__(self, inner, owner):
        self.inner, self.owner, self.closed = inner, owner, False

    def read(self, max_bytes, timeout=None):
        return self.inner.read(max_bytes, timeout=timeout)

    def write(self, buffer, timeout=None):
        return self.inner.write(buffer, timeout=timeout)

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return self.owner._construct(lambda: self.inner.start_tls(
            ssl_context, server_hostname=server_hostname, timeout=timeout))

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)

    def close(self):
        self.inner.close()
        self.closed = True
