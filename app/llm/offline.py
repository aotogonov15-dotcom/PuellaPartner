"""In-memory Responses client for the S2 GUI. No SDK, keys or network."""
from threading import Event


def synthetic_events(text, *, response_id="resp_offline", item_id="msg_offline", step=4):
    yield {"type": "response.created", "sequence_number": 0,
           "response": {"id": response_id, "status": "in_progress"}}
    sequence = 1
    for offset in range(0, len(text), step):
        yield {"type": "response.output_text.delta", "sequence_number": sequence,
               "item_id": item_id, "output_index": 0, "content_index": 0,
               "delta": text[offset:offset + step]}
        sequence += 1
    yield {"type": "response.completed", "sequence_number": sequence,
           "response": {"id": response_id, "status": "completed", "error": None,
                        "incomplete_details": None, "output": [
                            {"id": item_id, "type": "message", "role": "assistant", "status": "completed",
                             "content": [{"type": "output_text", "text": text, "annotations": []}]}]}}


class OfflineStream:
    def __init__(self, events, control):
        self._events = iter(events)
        self.control = control
        self._closed = Event()

    def __iter__(self):
        return self

    def __next__(self):
        self.control.check()
        if self._closed.wait(.02):
            raise StopIteration()
        return next(self._events)

    def close(self):
        self._closed.set()

    retry_close = close


class OfflineResponsesClient:
    def __init__(self, options):
        self.options = options
        self.responses = self
        self.closed = False

    def bind_control(self, control):
        self.control = control

    def create(self, **payload):
        if self.closed or not payload["stream"] or payload["store"]:
            raise ValueError("offline_contract")
        text = "【OpenAI形式の模擬返答】\n「キャラクター指示、入力、成功履歴を受け取りました。」"
        return OfflineStream(synthetic_events(text), self.control)

    def close(self):
        self.closed = True

    retry_close = close
