"""Cancellation and finite raw-SSE budgets, checked before SDK decoding."""
from dataclasses import dataclass
from threading import Event
from time import monotonic

from .responses import LLMFailure


@dataclass(frozen=True)
class StreamControl:
    cancel: Event
    deadline: float
    max_stream_bytes: int = 4194304
    max_frame_bytes: int = 262144

    def check(self):
        if self.cancel.is_set():
            raise LLMFailure("cancelled")
        if monotonic() > self.deadline:
            raise LLMFailure("timeout")
