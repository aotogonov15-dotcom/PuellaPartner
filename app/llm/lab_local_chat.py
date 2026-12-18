"""The Lab's fixed loopback connection to an already running LM Studio."""
from dataclasses import replace
import json
import socket

import httpcore

from .generation import ResponsesGeneration
from .http_client import HttpResponsesClient, MAX_REQUEST_BYTES
from .http_transport import ControlledHTTPTransport
from .responses import LLMFailure, MAX_STREAM_EVENTS, identity, text_bytes
from .structured_reply import LAB_LOCAL_PROVIDER as MODE, lab_local_response_format

DEFAULT_MODEL = "qwen3.5-9b"
LOCAL_MODELS = {
    DEFAULT_MODEL: "Qwen3.5 9B",
    "gemma-4-12b-it": "Gemma 4 12B IT",
}
_HOST = "127.0.0.1"
_PORT = 1234
_PATH = "/v1/chat/completions"
ENDPOINT = f"http://{_HOST}:{_PORT}{_PATH}"

LAB_GUIDANCE = (
    '\n\n【出力の最終確認】返答は質問に直接、短く答えます。通常の会話では、一続きのセリフをlead一つにまとめ、'
    '描写や二度目の発話が必要な場合だけ他の配列を使います。本文には表示用の「」と『』を入れません。'
    '他者の発言や放送は本人のセリフと分けて、quoted_fromとquoteに出典と原文を置きます。'
    '館内放送を引用して注意する例は、beforeに[{"quoted_from":"館内放送","quote":"まもなく閉館します"}]を置き、'
    'leadのtextには忘れ物がないか見ていこうね。の一文を入れます。'
    '無言でうなずく例は{"before":[{"narration":"ゆっくりとうなずく。"}],'
    '"lead":"silent_on_purpose","continuations":[],"after":[]}です。'
    '描写や引用の項目を置くときは、空白だけの本文を作りません。'
)


def local_settings(settings, model=DEFAULT_MODEL):
    # Leave room for generation in the initial 8K-context configuration.
    # The input byte budget is an estimate, not the server's tokenizer limit.
    if type(model) is not str or model not in LOCAL_MODELS:
        raise ValueError("local_model_unsupported")
    return replace(settings, model=model, reasoning_effort=None,
                   max_input_bytes=min(settings.max_input_bytes, 16384),
                   max_output_tokens=min(settings.max_output_tokens, 1024))


class _LoopbackStream(httpcore.NetworkStream):
    def __init__(self, guard):
        self.guard = guard
        self.sock = None
        self.close_unconfirmed = False

    def read(self, max_bytes, timeout=None):
        self.guard()
        try:
            self.sock.settimeout(timeout)
            return self.sock.recv(max_bytes)
        except TimeoutError:
            raise httpcore.ReadTimeout from None
        except OSError:
            raise httpcore.ReadError from None

    def write(self, buffer, timeout=None):
        if not buffer:
            return
        self.guard()
        try:
            self.sock.settimeout(timeout)
            self.sock.sendall(buffer)
        except TimeoutError:
            raise httpcore.WriteTimeout from None
        except OSError:
            raise httpcore.WriteError from None

    def close(self):
        if self.close_unconfirmed:
            raise RuntimeError("loopback_socket_close_unconfirmed")
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                # Windows Python can discard the socket handle before reporting
                # close failure. A later no-op close cannot confirm its return.
                self.close_unconfirmed = True
                raise RuntimeError("loopback_socket_close_unconfirmed") from None
            self.sock = None


class _LoopbackBackend(httpcore.NetworkBackend):
    def __init__(self, guard):
        self.guard = guard
        self.stream = _LoopbackStream(guard)
        self.construction_unconfirmed = False

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if (host, port) != (_HOST, _PORT) or local_address is not None or self.stream.sock is not None:
            raise LLMFailure("not_authorized")
        self.guard()
        try:
            # Retain the socket before any operation that can fail, including
            # a refused connection to a server that has not been started.
            self.construction_unconfirmed = True
            self.stream.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.construction_unconfirmed = False
            self.stream.sock.settimeout(timeout)
            self.guard()
            self.stream.sock.connect((_HOST, _PORT))
        except TimeoutError:
            raise httpcore.ConnectTimeout from None
        except OSError:
            raise httpcore.ConnectError from None
        return self.stream


class _LoopbackTransport(ControlledHTTPTransport):
    _endpoint = ("http", _HOST, _PORT, _PATH.encode("ascii"))

    def __init__(self, control, guard):
        self._loopback = _LoopbackBackend(guard)
        super().__init__(control, self._loopback)

    @property
    def native_return_unconfirmed(self):
        return self._loopback.construction_unconfirmed or self._loopback.stream.close_unconfirmed

    @property
    def closed(self):
        return super().closed and not self.native_return_unconfirmed and self._loopback.stream.sock is None

    def _close_before_handoff(self):
        if not self.backend.streams:
            self._loopback.stream.close()

    def close(self):
        try:
            self._close_before_handoff()
        finally:
            super().close()

    def retry_close(self):
        try:
            self._close_before_handoff()
        finally:
            super().retry_close()


class _ChatClient(HttpResponsesClient):
    def __init__(self, options, guard, model):
        if type(model) is not str or model not in LOCAL_MODELS:
            raise LLMFailure("not_authorized")
        super().__init__(options, credential_source=None,
                         transport_factory=lambda control, _timeout: _LoopbackTransport(control, guard))
        self.guard = guard
        self.model = model

    def create(self, **payload):
        self._begin_request()
        self.guard()
        if payload["model"] != self.model:
            raise LLMFailure("not_authorized")
        body = dict(model=self.model, stream=True, reasoning_effort="none", temperature=0.3,
                    max_tokens=payload["max_output_tokens"],
                    messages=[{"role": "system", "content": payload["instructions"]}, *payload["input"]])
        if self.options.structured_reply:
            if not self.options.lab_acting:
                raise LLMFailure("input_limit")
            body["response_format"] = lab_local_response_format()
        data = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_REQUEST_BYTES:
            raise LLMFailure("input_limit")
        return self._send(ENDPOINT, data, include_done=True)


class _ChatDecoder:
    def __init__(self, max_output_bytes):
        self.max_output_bytes = max_output_bytes
        self.response_id = None
        self.parts = []
        self.output_bytes = 0
        self.events = 0
        self.stopped = False

    def feed(self, event):
        self.events += 1
        if self.events > MAX_STREAM_EVENTS:
            raise LLMFailure("stream_limit")
        if event is False:  # The complete SSE [DONE] frame.
            if not self.stopped:
                raise LLMFailure("stream_ended")
            text = "".join(self.parts)
            text_bytes(text, maximum=self.max_output_bytes, nonempty=True)
            return "final", text
        if self.stopped or event.get("error") is not None or event.get("object") != "chat.completion.chunk":
            raise LLMFailure("invalid_response")
        response_id = identity(event.get("id"))
        if self.response_id is None:
            self.response_id = response_id
        if response_id != self.response_id:
            raise LLMFailure("invalid_response")
        choices = event.get("choices")
        if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
            raise LLMFailure("invalid_response")
        choice = choices[0]
        index, delta = choice.get("index"), choice.get("delta")
        if type(index) is not int or index != 0 or type(delta) is not dict:
            raise LLMFailure("invalid_response")
        if delta.get("refusal"):
            raise LLMFailure("refused")
        if delta.get("tool_calls") or delta.get("function_call") or delta.get("role") not in (None, "assistant"):
            raise LLMFailure("invalid_response")
        finish = choice.get("finish_reason")
        if finish is not None and finish != "stop":
            raise LLMFailure("incomplete")
        self.stopped = finish == "stop"
        text = delta.get("content")
        if text is None:
            return None
        self.output_bytes += text_bytes(text, maximum=self.max_output_bytes)
        if self.output_bytes > self.max_output_bytes:
            raise LLMFailure("output_limit")
        if text:
            self.parts.append(text)
            return "delta", text
        return None


class LabLocalGeneration(ResponsesGeneration):
    def __init__(self, request, guard):
        model = request.llm_settings.model
        super().__init__(request, client_factory=lambda options: _ChatClient(options, guard, model))

    def _decoder(self, structured):
        return _ChatDecoder(self.request.max_output_bytes)

    def _can_retry_close(self, resource):
        transport = resource.transport
        return super()._can_retry_close(resource) and not (transport and transport.native_return_unconfirmed)
