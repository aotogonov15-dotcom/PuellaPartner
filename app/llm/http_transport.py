"""HTTPX/httpcore wire transport with an explicitly supplied network backend.

No default socket backend or credential lookup. The application live gate owns
whether a real backend may be supplied. Close evidence is kept below the pool's
premature CLOSED flags and retained until an explicit retry succeeds.
"""
from contextlib import contextmanager
import math
import ssl
from time import monotonic

import certifi
import httpcore
import httpx

from .responses import LLMFailure


@contextmanager
def _mapped_errors():
    try:
        yield
    except LLMFailure:
        raise
    except httpcore.TimeoutException as error:
        target = {
            httpcore.ConnectTimeout: httpx.ConnectTimeout,
            httpcore.ReadTimeout: httpx.ReadTimeout,
            httpcore.WriteTimeout: httpx.WriteTimeout,
            httpcore.PoolTimeout: httpx.PoolTimeout,
        }.get(type(error), httpx.TimeoutException)
        raise target("http_transport_timeout") from None
    except httpcore.NetworkError as error:
        target = {
            httpcore.ConnectError: httpx.ConnectError,
            httpcore.ReadError: httpx.ReadError,
            httpcore.WriteError: httpx.WriteError,
        }.get(type(error), httpx.NetworkError)
        raise target("http_transport_connection") from None
    except httpcore.ProtocolError:
        raise httpx.RemoteProtocolError("http_transport_protocol") from None


def _bounded_timeout(control, timeout):
    control.check()
    remaining = control.deadline - monotonic()
    if remaining <= 0:
        raise LLMFailure("timeout")
    if timeout is None:
        return remaining
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise LLMFailure("invalid_response")
    return min(float(timeout), remaining)


class _NetworkStream(httpcore.NetworkStream):
    def __init__(self, inner, owner):
        self.inner, self.owner = inner, owner
        self.closed = False
        self.attempted = False

    def read(self, max_bytes, timeout=None):
        bounded = _bounded_timeout(self.owner.control, timeout)
        value = self.inner.read(max_bytes, timeout=bounded)
        self.owner.control.check()
        if type(value) is not bytes or len(value) > max_bytes:
            raise LLMFailure("invalid_response")
        return value

    def write(self, buffer, timeout=None):
        bounded = _bounded_timeout(self.owner.control, timeout)
        self.inner.write(buffer, timeout=bounded)
        self.owner.control.check()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        bounded = _bounded_timeout(self.owner.control, timeout)
        inner = self.inner.start_tls(ssl_context, server_hostname=server_hostname, timeout=bounded)
        # Retain the returned stream before any cancellation/deadline check.
        wrapped = self.owner.register(inner)
        self.owner.control.check()
        return wrapped

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)

    def close(self):
        if self.closed:
            return
        if self.attempted:
            raise RuntimeError("network_close_unconfirmed")
        self.attempted = True
        try:
            self.inner.close()
        except Exception:
            raise RuntimeError("network_close_unconfirmed") from None
        self.closed = True

    def retry_close(self):
        if not self.closed:
            self.attempted = True
            try:
                self.inner.close()
            except Exception:
                raise RuntimeError("network_close_unconfirmed") from None
            self.closed = True


class _Backend(httpcore.NetworkBackend):
    def __init__(self, inner, control, host, port):
        self.inner, self.control = inner, control
        self.host, self.port = host, port
        self.streams = []

    def register(self, inner):
        for stream in self.streams:
            if stream.inner is inner:
                return stream
        if not isinstance(inner, httpcore.NetworkStream):
            raise LLMFailure("invalid_response")
        wrapped = _NetworkStream(inner, self)
        self.streams.append(wrapped)
        return wrapped

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host != self.host or port != self.port or local_address is not None:
            raise LLMFailure("not_authorized")
        bounded = _bounded_timeout(self.control, timeout)
        inner = self.inner.connect_tcp(host, port, timeout=bounded,
                                       local_address=None, socket_options=socket_options)
        wrapped = self.register(inner)
        self.control.check()
        return wrapped

    def connect_unix_socket(self, *args, **kwargs):
        raise LLMFailure("not_authorized")

    def sleep(self, seconds):
        raise LLMFailure("not_authorized")  # Transport retries are forbidden.


class _ResponseStream(httpx.SyncByteStream):
    def __init__(self, stream, owner):
        self.inner, self.owner = stream, owner
        self.iterator = None

    def __iter__(self):
        # Keep the core iterator alive until explicit close. A yield-from would
        # forward GeneratorExit.close implicitly and could leak a cleanup error
        # from a discarded higher-level SSE generator into sys.unraisablehook.
        self.iterator = iter(self.inner)
        with _mapped_errors():
            for chunk in self.iterator:
                yield chunk

    def close(self):
        pending = False
        # Set core stream closed flags by explicitly closing the response before
        # unwinding its iterator. If close fails, witnesses retain that failure;
        # a later GeneratorExit then cannot repeat lower cleanup during GC.
        try:
            self.inner.close()
        except Exception:
            pending = True
        if self.iterator is not None:
            try:
                self.iterator.close()
            except Exception:
                pending = True
        pending = self.owner._close_streams() or pending
        if pending:
            raise RuntimeError("http_stream_close_unconfirmed") from None
        self.owner.assert_streams_closed()


class ControlledHTTPTransport(httpx.BaseTransport):
    """One fixed-endpoint HTTP/1.1 request; only supplied backend can do I/O."""
    _endpoint = ("https", "api.openai.com", 443, b"/v1/responses")

    def __init__(self, control, backend):
        if backend is None:
            raise LLMFailure("not_authorized")
        self.control = control
        scheme, host, port, _ = self._endpoint
        self.backend = _Backend(backend, control, host, port)
        self._pool_closed = False
        self._close_started = False
        self._requests = 0
        # create_default_context can consult SSLKEYLOGFILE. Explicit context and
        # bundled certifi CA loading avoid environment-dependent TLS settings.
        context = None
        if scheme == "https":
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(cafile=certifi.where())
        self._pool = httpcore.ConnectionPool(
            ssl_context=context, max_connections=1, max_keepalive_connections=0,
            http1=True, http2=False, retries=0, proxy=None,
            network_backend=self.backend,
        )

    @property
    def closed(self):
        return self._pool_closed and all(stream.closed for stream in self.backend.streams)

    def handle_request(self, request):
        self.control.check()
        url = request.url
        scheme, host, port, path = self._endpoint
        actual_port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        if (self._close_started or self._requests or request.method != "POST"
                or (url.scheme, url.host, actual_port, url.raw_path) != (scheme, host, port, path)
                or url.username or url.password or url.fragment):
            raise LLMFailure("not_authorized")
        self._requests += 1
        if not isinstance(request.stream, httpx.SyncByteStream):
            raise LLMFailure("invalid_response")
        timeouts = request.extensions.get("timeout", {})
        if type(timeouts) is not dict:
            raise LLMFailure("invalid_response")
        extensions = {"timeout": {name: _bounded_timeout(self.control, timeouts.get(name))
                                   for name in ("connect", "read", "write", "pool")}}
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(scheme=url.raw_scheme, host=url.raw_host, port=url.port, target=url.raw_path),
            headers=request.headers.raw, content=request.stream, extensions=extensions,
        )
        with _mapped_errors():
            response = self._pool.handle_request(core_request)
        self.control.check()
        return httpx.Response(response.status, headers=response.headers,
                              stream=_ResponseStream(response.stream, self), extensions=response.extensions)

    def assert_streams_closed(self):
        if any(not stream.closed for stream in self.backend.streams):
            raise RuntimeError("network_close_unconfirmed")

    def _close_streams(self):
        pending = False
        for stream in reversed(self.backend.streams):
            try:
                stream.close()
            except Exception:
                pending = True
        return pending

    def close(self):
        self._close_started = True
        pending = False
        if not self._pool_closed:
            try:
                self._pool.close()
                self._pool_closed = True
            except Exception:
                pending = True
        # Pool.close drops its connection list before closing; keep independent
        # witnesses even when the pool or HTTP/1 stream has forgotten a failure.
        for stream in reversed(self.backend.streams):
            try:
                stream.close()
            except Exception:
                pending = True
        if pending or not self.closed:
            raise RuntimeError("http_close_unconfirmed") from None

    def retry_close(self):
        self._close_started = True
        pending = False
        for stream in reversed(self.backend.streams):
            try:
                stream.retry_close()
            except Exception:
                pending = True
        try:
            self._pool.close()
            self._pool_closed = True
        except Exception:
            pending = True
        if pending or not self.closed:
            raise RuntimeError("http_close_unconfirmed") from None
