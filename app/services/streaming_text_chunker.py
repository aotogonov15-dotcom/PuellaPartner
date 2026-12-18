"""Lossless, deterministic chunking for streamed assistant text."""

from __future__ import annotations

from dataclasses import dataclass
import unicodedata

import regex


DEFAULT_MIN_CHARS = 12
DEFAULT_SOFT_MAX_CHARS = 60
DEFAULT_HARD_MAX_CHARS = 100

_GRAPHEME_RE = regex.compile(r"\X")
_PRIMARY = frozenset("。！？!?\n")
_SOFT = frozenset("、")
_OPEN_TO_CLOSE = {
    "「": "」",
    "『": "』",
    "（": "）",
    "(": ")",
    "【": "】",
    "[": "]",
    "{": "}",
    "“": "”",
    "‘": "’",
}
_CLOSERS = frozenset(_OPEN_TO_CLOSE.values())


def speakable_count(text: str) -> int:
    """Count the letters, numbers and symbols used for speech chunk boundaries."""
    return sum(unicodedata.category(character)[0] in {"L", "N", "S"} for character in text)


class ChunkingLimitExceeded(ValueError):
    """A single grapheme cannot fit within the absolute hard limit."""


@dataclass(frozen=True)
class TextChunk:
    """One lossless raw span and its separately derived speech form."""

    raw_text: str
    start: int
    end: int
    is_speakable: bool
    speech_text: str | None


class StreamingTextChunker:
    """Incrementally split raw deltas without depending on delta boundaries."""

    def __init__(
        self,
        *,
        min_chars: int = DEFAULT_MIN_CHARS,
        soft_max_chars: int = DEFAULT_SOFT_MAX_CHARS,
        hard_max_chars: int = DEFAULT_HARD_MAX_CHARS,
    ) -> None:
        if not 0 <= min_chars <= soft_max_chars <= hard_max_chars:
            raise ValueError("expected 0 <= min_chars <= soft_max_chars <= hard_max_chars")
        if hard_max_chars < 1:
            raise ValueError("hard_max_chars must be positive")
        self.min_chars = min_chars
        self.soft_max_chars = soft_max_chars
        self.hard_max_chars = hard_max_chars
        self.max_buffer_chars = hard_max_chars * 2
        self._unprocessed = ""
        self._buffer = ""
        self._buffer_start = 0
        self._accepted_length = 0
        self._stack: list[str] = []
        self._candidates: list[int] = []
        self._pending_primary: int | None = None
        self._pending_inner: int | None = None
        self._finished = False
        self._aborted = False

    @property
    def remainder(self) -> str:
        return self._buffer + self._unprocessed

    def feed(self, raw_delta: str) -> list[TextChunk]:
        if not isinstance(raw_delta, str):
            raise TypeError("raw_delta must be str")
        if self._finished or self._aborted:
            if raw_delta:
                raise RuntimeError("cannot feed a finished or aborted chunker")
            return []
        if not raw_delta:
            return []

        output: list[TextChunk] = []
        self._accepted_length += len(raw_delta)
        for character in raw_delta:
            self._unprocessed += character
            clusters = tuple(
                match.group() for match in _GRAPHEME_RE.finditer(self._unprocessed)
            )
            if len(clusters) > 1:
                self._unprocessed = clusters[-1]
                for cluster in clusters[:-1]:
                    output.extend(self._consume(cluster))
            if (
                len(self._unprocessed) > self.hard_max_chars
                or len(self._buffer) + len(self._unprocessed)
                > self.max_buffer_chars
            ):
                self._abort_for_limit()
        return output

    def finish(self) -> list[TextChunk]:
        if self._finished or self._aborted:
            return []
        self._finished = True
        try:
            output: list[TextChunk] = []
            clusters = tuple(
                match.group() for match in _GRAPHEME_RE.finditer(self._unprocessed)
            )
            self._unprocessed = ""
            for cluster in clusters:
                output.extend(self._consume(cluster))
            if self._buffer:
                output.append(self._emit(len(self._buffer)))
            return output
        except Exception:
            self._clear_buffers()
            self._aborted = True
            raise

    def abort(self) -> None:
        if self._finished or self._aborted:
            return
        self._aborted = True
        self._clear_buffers()

    def _clear_buffers(self) -> None:
        self._buffer = ""
        self._unprocessed = ""
        self._candidates.clear()
        self._stack.clear()
        self._pending_primary = None
        self._pending_inner = None

    def _consume(self, cluster: str) -> list[TextChunk]:
        if len(cluster) > self.hard_max_chars:
            self._abort_for_limit()

        output: list[TextChunk] = []
        extends_pending_tail = (
            self._pending_primary is not None and self._is_pending_tail(cluster)
        )
        if self._pending_primary is not None and not extends_pending_tail:
            if speakable_count(self._buffer[: self._pending_primary]) >= self.min_chars:
                output.append(self._emit(self._pending_primary))
            self._pending_primary = None

        if self._buffer and len(self._buffer) + len(cluster) > self.hard_max_chars:
            output.append(self._emit(len(self._buffer)))

        self._buffer += cluster
        for character in cluster:
            self._update_nesting(character)

        position = len(self._buffer)
        last = cluster[-1]
        if extends_pending_tail and self._pending_primary is not None:
            self._pending_primary = position
        if not self._stack:
            if last in _PRIMARY:
                self._pending_primary = position
                self._candidates.append(position)
            elif last in _SOFT or last.isspace():
                self._candidates.append(position)
        elif last in _PRIMARY:
            self._pending_inner = position
        elif self._pending_inner is not None and last not in _CLOSERS and not last.isspace():
            self._pending_inner = None

        if self._pending_inner is not None and not self._stack:
            self._pending_inner = None
            self._pending_primary = position
            self._candidates.append(position)

        if len(self._buffer) >= self.hard_max_chars:
            output.append(self._emit(self._last_grapheme_boundary(self.hard_max_chars)))
        elif len(self._buffer) >= self.soft_max_chars:
            cut = self._soft_cut()
            if cut is not None:
                output.append(self._emit(cut))
        return output

    def _update_nesting(self, character: str) -> None:
        expected = _OPEN_TO_CLOSE.get(character)
        if expected is not None:
            self._stack.append(expected)
            return
        if self._stack and character == self._stack[-1]:
            self._stack.pop()

    def _is_pending_tail(self, cluster: str) -> bool:
        return all(
            character in _PRIMARY
            or character.isspace()
            or (self._stack and character == self._stack[-1])
            for character in cluster
        )

    def _soft_cut(self) -> int | None:
        valid = [
            position
            for position in self._candidates
            if speakable_count(self._buffer[:position]) >= self.min_chars
        ]
        return valid[-1] if valid else None

    def _last_grapheme_boundary(self, limit: int) -> int:
        boundary = 0
        for match in _GRAPHEME_RE.finditer(self._buffer):
            if match.end() > limit:
                break
            boundary = match.end()
        if boundary == 0:
            self._abort_for_limit()
        return boundary

    def _emit(self, cut: int) -> TextChunk:
        raw_text = self._buffer[:cut]
        start = self._buffer_start
        self._buffer = self._buffer[cut:]
        self._buffer_start += cut
        self._candidates = [position - cut for position in self._candidates if position > cut]
        if self._pending_primary is not None:
            self._pending_primary = (
                self._pending_primary - cut if self._pending_primary > cut else None
            )
        if self._pending_inner is not None:
            self._pending_inner = (
                self._pending_inner - cut if self._pending_inner > cut else None
            )
        speakable = speakable_count(raw_text) > 0
        speech_text = raw_text.strip() if speakable else None
        return TextChunk(raw_text, start, start + len(raw_text), speakable, speech_text)

    def _abort_for_limit(self) -> None:
        self.abort()
        raise ChunkingLimitExceeded("a grapheme cluster exceeds hard_max_chars")
