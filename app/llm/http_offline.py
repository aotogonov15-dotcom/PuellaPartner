"""In-memory network backend exercising the production HTTP stack, no sockets."""
import json
from time import sleep

import httpcore

from .credentials import MemoryCredential
from .http_client import HttpResponsesClient
from .http_transport import ControlledHTTPTransport
from .offline import synthetic_events


class SyntheticNetworkStream(httpcore.NetworkStream):
    def __init__(self, wire, *, delay=.001):
        self._wire = wire
        self._position = 0
        self._delay = delay
        self.closed = False
        self.writes = []

    def read(self, max_bytes, timeout=None):
        if self.closed:
            return b""
        if self._delay:
            sleep(self._delay)
        end = min(len(self._wire), self._position + min(max_bytes, 128))
        part = self._wire[self._position:end]
        self._position = end
        return part

    def write(self, buffer, timeout=None):
        if self.closed:
            raise OSError("synthetic_stream_closed")
        self.writes.append(bytes(buffer))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return self

    def get_extra_info(self, info):
        return None

    def close(self):
        self.closed = True


class SyntheticBackend(httpcore.NetworkBackend):
    """Explicit fixture backend. Never imports or calls socket/network APIs."""
    def __init__(self, text="【OpenAI HTTP形式の模擬返答】\nキャラクター指示・入力・成功履歴を受け取りました。", *, delay=.001):
        events = synthetic_events(text)
        sse = b"".join(("event: " + event["type"] + "\ndata: " +
                         json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n\n").encode("utf-8")
                        for event in events)
        pieces = [sse[offset:offset + 256] for offset in range(0, len(sse), 256)]
        body = b"".join((format(len(piece), "x").encode("ascii") + b"\r\n" + piece + b"\r\n")
                         for piece in pieces) + b"0\r\n\r\n"
        self.wire = (b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                     b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n" + body)
        self.delay = delay
        self.streams = []

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        stream = SyntheticNetworkStream(self.wire, delay=self.delay)
        self.streams.append(stream)
        return stream

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise RuntimeError("synthetic_tcp_only")

    def sleep(self, seconds):
        raise RuntimeError("automatic_retry_prohibited")


def synthetic_client_factory(options):
    return HttpResponsesClient(options,
        credential_source=lambda: MemoryCredential("synthetic-offline-token"),
        transport_factory=lambda control, timeout: ControlledHTTPTransport(control, SyntheticBackend()))
