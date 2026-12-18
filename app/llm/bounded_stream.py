"""Raw byte limits and explicit close witness shared by S2 and S3."""
from .responses import LLMFailure


class BoundedByteStream:
    def __init__(self, inner, control):
        self.inner, self.control = inner, control
        self.closed = False
        self.attempted = False
        self.assigned = False
        self.total = self.frame = 0
        self.tail = b""

    def __iter__(self):
        iterator = iter(self.inner)
        while True:
            self.control.check()
            try:
                chunk = next(iterator)
            except StopIteration:
                return
            self.control.check()
            if type(chunk) is not bytes:
                raise LLMFailure("invalid_response")
            self.total += len(chunk)
            if self.total > self.control.max_stream_bytes:
                raise LLMFailure("stream_limit")
            for value in chunk:
                self.frame += 1
                if self.frame > self.control.max_frame_bytes:
                    raise LLMFailure("stream_limit")
                self.tail = (self.tail + bytes((value,)))[-4:]
                if self.tail.endswith((b"\n\n", b"\r\r", b"\r\n\r\n")):
                    self.frame = 0
            yield chunk

    def close(self):
        if not self.closed:
            self.attempted = True
            self.inner.close()
            self.closed = True
