"""Explicit Responses HTTP processing. The actual-network factory stays CLOSED."""
import json
import math

from .bounded_stream import BoundedByteStream
from .credentials import MemoryCredential
from .log_privacy import PrivateTransportLogs
from .responses import ClientOptions, LLMFailure
from .sse import iter_events
from .structured_reply import has_fixed_format

ENDPOINT = "https://api.openai.com/v1/responses"
MAX_REQUEST_BYTES = 8388608


def live_http_client_factory(options, *, credential_source=None):
    # No environment/credential/backend/HTTP-client access before a future grant.
    raise LLMFailure("not_authorized")


def _validate_options(options):
    if (type(options) is not ClientOptions or options.base_url != "https://api.openai.com/v1"
            or type(options.max_retries) is not int or options.max_retries != 0
            or options.trust_env is not False or options.follow_redirects is not False
            or type(options.structured_reply) is not bool
            or type(options.lab_acting) is not bool or options.lab_acting and not options.structured_reply
            or type(options.timeout_seconds) not in (int, float)
            or not math.isfinite(options.timeout_seconds) or not .01 <= options.timeout_seconds <= 600):
        raise LLMFailure("not_authorized")


def _body(payload, timeout, *, structured_reply=False, lab_acting=False):
    allowed = {"model", "instructions", "input", "stream", "store", "background",
               "truncation", "max_output_tokens", "tools", "tool_choice",
               "parallel_tool_calls", "timeout", "reasoning", "text", "service_tier"}
    required = allowed - {"reasoning", "text", "service_tier"}
    if (not required <= payload.keys() <= allowed or payload.get("timeout") != timeout
            or ("text" in payload) != structured_reply
            or payload.get("stream") is not True or payload.get("store") is not False
            or payload.get("background") is not False or payload.get("truncation") != "disabled"
            or payload.get("tools") != [] or payload.get("tool_choice") != "none"
            or payload.get("parallel_tool_calls") is not False
            or payload.get("service_tier", "default") != "default"):
        raise LLMFailure("input_limit")
    try:
        if "text" in payload and not has_fixed_format(payload["text"], lab_acting=lab_acting):
            raise LLMFailure("input_limit")
        data = json.dumps({key: value for key, value in payload.items() if key != "timeout"},
                          ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise LLMFailure("input_limit") from None
    if len(data) > MAX_REQUEST_BYTES:
        raise LLMFailure("input_limit")
    return data


class _ResponseBytes:
    def __init__(self, response):
        self.response = response

    def __iter__(self):
        return self.response.iter_raw()

    def close(self):
        self.response.close()


class _HttpStream:
    def __init__(self, response, transport, control, *, include_done=False):
        self.response, self.transport, self.control = response, transport, control
        self.include_done = include_done
        self.raw = BoundedByteStream(_ResponseBytes(response), control)
        self.iterator = None

    def __iter__(self):
        self.iterator = self._events()
        return self.iterator

    def _events(self):
        import httpx
        try:
            yield from iter_events(iter(self.raw), max_frame_bytes=self.control.max_frame_bytes,
                                   include_done=self.include_done)
        except httpx.TimeoutException:
            raise LLMFailure("timeout") from None
        except httpx.TransportError:
            raise LLMFailure("connection") from None

    def close(self):
        if self.iterator is not None:
            self.iterator.close()
        self.raw.close()
        self.transport.assert_streams_closed()

    def retry_close(self):
        self.transport.retry_close()
        self.close()


class HttpResponsesClient:
    def __init__(self, options, *, credential_source, transport_factory):
        # Resource allocation happens only after the generation worker owns us.
        _validate_options(options)
        self.responses = self
        self.options = options
        self.credential_source, self.transport_factory = credential_source, transport_factory
        self.control = self.transport = self.http = self.response = self.stream = None
        self.credential = self.request = None
        self.used = False
        self.private_logs = PrivateTransportLogs()

    def bind_control(self, control):
        self.control = control

    def _begin_request(self):
        if self.control is None or self.used:
            raise LLMFailure("invalid_response")
        self.used = True
        self.control.check()

    def create(self, **payload):
        self._begin_request()
        body = _body(payload, self.options.timeout_seconds, structured_reply=self.options.structured_reply,
                     lab_acting=self.options.lab_acting)
        try:
            self.credential = self.credential_source()
        except Exception:
            raise LLMFailure("authentication") from None
        if type(self.credential) is not MemoryCredential:
            raise LLMFailure("authentication")
        return self._send(ENDPOINT, body)

    def _send(self, endpoint, body, *, include_done=False):
        import httpx
        from .http_transport import ControlledHTTPTransport
        self.control.check()
        self.private_logs.start()
        try:
            self.transport = self.transport_factory(self.control, self.options.timeout_seconds)
            if not isinstance(self.transport, ControlledHTTPTransport):
                raise LLMFailure("not_authorized")
            self.http = httpx.Client(transport=self.transport, trust_env=False,
                                     follow_redirects=False, timeout=self.options.timeout_seconds)
            headers = {"Accept": "text/event-stream", "Accept-Encoding": "identity",
                       "Content-Type": "application/json", "User-Agent": "Puella-Partner-S3"}
            if self.credential is not None:
                headers["Authorization"] = self.credential.authorization_header()
            self.request = self.http.build_request("POST", endpoint, content=body, headers=headers)
            self.control.check()
            self.response = self.http.send(self.request, stream=True)
            status = self.response.status_code
            if status != 200:
                code = ("authentication" if status in (401, 403) else
                        "rate_limit" if status == 429 else "server" if status >= 500 else "provider")
                raise LLMFailure(code)
            if self.response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise LLMFailure("invalid_response")
            content_type = self.response.headers.get("content-type", "").lower()
            if content_type.split(";", 1)[0].strip() != "text/event-stream":
                raise LLMFailure("invalid_response")
            for parameter in content_type.split(";")[1:]:
                name, _, value = parameter.strip().partition("=")
                if name == "charset" and value.strip('"') not in ("utf-8", "utf8"):
                    raise LLMFailure("invalid_response")
            self.stream = _HttpStream(self.response, self.transport, self.control, include_done=include_done)
            return self.stream
        except LLMFailure:
            raise
        except httpx.TimeoutException:
            raise LLMFailure("timeout") from None
        except httpx.TransportError:
            raise LLMFailure("connection") from None
        except Exception:
            raise LLMFailure("provider") from None

    def _scrub(self):
        if type(self.credential) is MemoryCredential:
            self.credential.clear()
        self.credential = None
        if self.request is not None:
            # A single, non-retried request: these headers will never be reused.
            self.request.headers.pop("Authorization", None)

    def _close(self, retry):
        try:
            if retry and self.transport is not None:
                if self.stream is not None:
                    # Returned stream owns lower-network retry. Do not retry the
                    # same resource again as the client's turn in one action.
                    self.transport.assert_streams_closed()
                self.transport.retry_close()
            if self.stream is None and self.response is not None:
                self.response.close()
            if self.http is not None:
                self.http.close()
            elif self.transport is not None:
                self.transport.close()
            if self.transport is not None and not self.transport.closed:
                raise RuntimeError("http_resources_unconfirmed")
        finally:
            self._scrub()
        self.private_logs.close()

    def close(self):
        self._close(False)

    def retry_close(self):
        self._close(True)
