"""Deterministic Fake producer. It owns no GUI or DB references."""
from dataclasses import dataclass
from queue import Queue
from threading import Event, Thread
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.llm.structured_reply import ActingCue


@dataclass(frozen=True)
class GenerationEvent:
    generation: str
    kind: str
    text: str = ""
    code: str = ""
    speech: tuple[str, ...] | None = None
    acting: tuple["ActingCue", ...] = ()


class FakeGeneration:
    def __init__(self, request):
        self.request = request
        self.events = Queue()
        self.cancel = Event()
        self._thread = Thread(target=self._run, name="PuellaS1Fake", daemon=False)
        self._thread.start()

    def _reply(self):
        return self.request.character_name + '：\n「受け取りました。一緒に考えていきましょう。」'

    def _run(self):
        try:
            text = self._reply()
            parts = [text[i:i + 4] for i in range(0, len(text), 4)]
            for part in parts:
                if self.cancel.wait(0.04):
                    return
                self.events.put(GenerationEvent(self.request.generation, "delta", part))
            self.events.put(GenerationEvent(self.request.generation, "final", text))
        except Exception:
            self.events.put(GenerationEvent(self.request.generation, "failed"))
        finally:
            self.events.put(GenerationEvent(self.request.generation, "finished"))

    def stop(self):
        self.cancel.set()

    @property
    def physically_finished(self):
        self._thread.join(0)
        return not self._thread.is_alive()
