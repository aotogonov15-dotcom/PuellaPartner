"""Bounded UTF-8 Responses SSE parsing, without SDK/client/environment access."""
import json

from .responses import LLMFailure


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("nonfinite_json")


def _event(lines, *, include_done=False):
    data, event = [], None
    for line in lines:
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "data":
            data.append(value)
        elif name == "event":
            event = value
        # id/retry are deliberately ignored: never reconnect or replay.
    if not data:
        return None
    text = "\n".join(data)
    if text == "[DONE]":
        if include_done and event not in (None, "message"):
            raise LLMFailure("invalid_response")
        return False
    try:
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise LLMFailure("invalid_response") from None
    if type(value) is not dict or (event is not None and event != value.get("type")):
        raise LLMFailure("invalid_response")
    return value


def iter_events(chunks, *, max_frame_bytes=262144, include_done=False):
    line = bytearray()
    lines = []
    frame_size = 0
    previous_cr = False
    first_line = True
    for chunk in chunks:
        if type(chunk) is not bytes:
            raise LLMFailure("invalid_response")
        for byte in chunk:
            if previous_cr and byte == 10:
                previous_cr = False
                continue
            previous_cr = byte == 13
            frame_size += 1
            if frame_size > max_frame_bytes:
                raise LLMFailure("stream_limit")
            if byte not in (10, 13):
                line.append(byte)
                continue
            try:
                text = line.decode("utf-8-sig" if first_line else "utf-8")
            except UnicodeError:
                raise LLMFailure("invalid_response") from None
            first_line = False
            line.clear()
            if text:
                lines.append(text)
            else:
                value = _event(lines, include_done=include_done)
                lines = []
                frame_size = 0
                if value is False:
                    if include_done:
                        yield value
                    return
                if value is not None:
                    yield value
    # A partial data frame is not dispatched at EOF. The owner requires completed.
    if line or lines:
        raise LLMFailure("stream_ended")
