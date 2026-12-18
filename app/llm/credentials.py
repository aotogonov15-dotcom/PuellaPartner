"""Explicit, memory-only credential ownership; no discovery or persistence."""
from .responses import LLMFailure


class MemoryCredential:
    __slots__ = ("_token",)

    def __init__(self, token):
        if (type(token) is not str or not 1 <= len(token) <= 1024
                or any(not 33 <= ord(char) <= 126 for char in token)):
            raise LLMFailure("authentication")
        self._token = token

    def __repr__(self):
        return "MemoryCredential(<redacted>)"

    __str__ = __repr__

    def authorization_header(self):
        if self._token is None:
            raise LLMFailure("authentication")
        return "Bearer " + self._token

    def clear(self):
        # Drop our reference. Python/HTTP libraries cannot promise zeroization.
        self._token = None
