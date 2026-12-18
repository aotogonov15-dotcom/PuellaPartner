"""One producer thread owns create/read/stream-close/client-close.

Stop only requests cancellation. A blocking read returns under the client's
finite timeout. Neither a timeout nor a close exception proves physical return.
"""
from queue import Full, Queue
from threading import Event, Thread
from time import monotonic

from app.s1.fake import GenerationEvent
from .control import StreamControl
from .responses import (ClientOptions, LLMFailure, ResponseDecoder, build_payload,
                        classify_error, live_client_factory)
from .structured_reply import project_reply


class ResponsesGeneration:
    def __init__(self, request, *, client_factory=live_client_factory):
        self.request = request
        self.events = Queue(maxsize=32)
        self.cancel = Event()
        self._retry = Event()
        self._cleanup_unconfirmed = Event()
        self._resources_closed = Event()
        self._retry_supported = False
        self._factory = client_factory
        self._thread = Thread(target=self._run, name="PuellaResponses", daemon=False)
        self._thread.start()

    def stop(self):
        self.cancel.set()

    @property
    def cleanup_unconfirmed(self):
        return self._cleanup_unconfirmed.is_set()

    @property
    def cleanup_retry_supported(self):
        return self._cleanup_unconfirmed.is_set() and self._retry_supported

    def retry_cleanup(self):
        self._retry.set()

    @property
    def physically_finished(self):
        self._thread.join(0)
        return not self._thread.is_alive() and self._resources_closed.is_set()

    def _publish(self, kind, text="", code="", *, speech=None, acting=()):
        event = GenerationEvent(self.request.generation, kind, text, code, speech, acting)
        while not self.cancel.is_set():
            try:
                self.events.put(event, timeout=.05)
                return
            except Full:
                continue

    def _can_retry_close(self, resource):
        return callable(getattr(resource, "retry_close", None))

    def _close(self, stream, client):
        pending = [value for value in (stream, client) if value is not None]
        retry = False
        while pending:
            failed = []
            for resource in pending:
                try:
                    if retry:
                        retry_close = getattr(resource, "retry_close", None)
                        if not callable(retry_close):
                            raise RuntimeError("no_confirmed_retry_boundary")
                        retry_close()
                    else:
                        resource.close()
                except Exception:
                    failed.append(resource)
            pending = failed
            if pending:
                self._retry_supported = all(self._can_retry_close(resource) for resource in pending)
                self._cleanup_unconfirmed.set()
                self._retry.wait()
                self._retry.clear()
                retry = True
        self._cleanup_unconfirmed.clear()
        self._resources_closed.set()

    def _decoder(self, structured):
        return ResponseDecoder(self.request.max_output_bytes, single_document=structured)

    def _run(self):
        client = stream = None
        started = monotonic()
        try:
            payload = build_payload(self.request)
            if self.cancel.is_set():
                return
            structured = self.request.structured_reply
            options = ClientOptions(self.request.llm_settings.read_timeout_seconds, structured_reply=structured,
                                    lab_acting=self.request.lab_acting)
            client = self._factory(options)
            control = StreamControl(self.cancel, started + self.request.llm_settings.total_timeout_seconds)
            client.bind_control(control)
            if self.cancel.is_set():
                return
            stream = client.responses.create(**payload)
            decoder = self._decoder(structured)
            preview = []
            for event in stream:
                if self.cancel.is_set():
                    return
                if monotonic() - started > self.request.llm_settings.total_timeout_seconds:
                    raise LLMFailure("timeout")
                decoded = decoder.feed(event)
                if decoded is not None:
                    kind, text = decoded
                    if not structured:
                        self._publish(kind, text)
                    elif kind == "delta":
                        preview.append(text)
                    else:
                        reply = project_reply(text, preview="".join(preview) if preview else None,
                                              maximum=decoder.max_output_bytes, lab_acting=self.request.lab_acting)
                        self._publish("final", reply.text, speech=reply.speech, acting=reply.acting)
                    if kind == "final":
                        return
            if not self.cancel.is_set():
                raise LLMFailure("stream_ended")
        except Exception as error:
            if not self.cancel.is_set():
                self._publish("failed", code=classify_error(error))
        finally:
            self._close(stream, client)
