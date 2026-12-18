"""Normal HTTP resources. Only an explicitly supplied operator guard permits live I/O.

The default guard is CLOSED. GUI consent alone cannot open this build's network
boundary. A later approved test supplies a bounded guard; no trial issuer exists.
"""
from app.llm.http_client import HttpResponsesClient
from app.llm.http_transport import ControlledHTTPTransport
from app.llm.responses import LLMFailure
from app.s5.credentials import WindowsUserSessionCredentials
from app.s5.network import WitnessedNativeBackend


def require_live_approval():
    raise LLMFailure("not_authorized")


class Runtime:
    def __init__(self, *, guard=require_live_approval, registry_factory=None, backend_factory=None):
        self.guard,self.registry_factory=guard,registry_factory
        self.backend_factory=backend_factory

    def require(self):
        self.guard()

    def source(self, guard):
        self.require()
        return WindowsUserSessionCredentials(guard,registry_factory=self.registry_factory)

    def backend(self, request, control):
        self.require()
        control.check()
        return WitnessedNativeBackend() if self.backend_factory is None else self.backend_factory(request,control)


class NormalTransport(ControlledHTTPTransport):
    def assert_streams_closed(self):
        super().assert_streams_closed()
        check=getattr(self.backend.inner,"assert_resources_closed",None)
        if callable(check):
            check()

    @property
    def closed(self):
        if not super().closed:
            return False
        try:
            self.assert_streams_closed()
        except Exception:
            return False
        return True


class _ObservedStream:
    def __init__(self,inner,collector):
        self.inner,self.collector=inner,collector
    def __iter__(self):
        for event in self.inner:
            self.collector.observe(event)
            yield event
    def close(self):
        self.inner.close()
    def retry_close(self):
        self.inner.retry_close()


class OwnedClient(HttpResponsesClient):
    def __init__(self,options,*,credential_source,transport_factory,collector):
        super().__init__(options,credential_source=credential_source,transport_factory=transport_factory)
        self.collector=collector

    def create(self,**payload):
        return _ObservedStream(super().create(**payload),self.collector)

    def _close(self,retry):
        pending=False
        source=self.credential_source
        try:
            super()._close(retry)
        except Exception:
            pending=True
        try:
            source.retry_close() if retry else source.close()
        except Exception:
            pending=True
        if pending or source.pending_close:
            raise RuntimeError("normal_http_or_credential_close_unconfirmed") from None
