"""Immutable LLM settings, without credentials or runtime ownership."""
from dataclasses import dataclass
import math
import re


@dataclass(frozen=True)
class LLMSettings:
    model: str = ""
    max_output_tokens: int = 4096
    read_timeout_seconds: float = 30.0
    total_timeout_seconds: float = 120.0
    max_input_bytes: int = 1048576
    reasoning_effort: str | None = None

    def validate(self):
        if type(self.model) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.model):
            raise ValueError("model_required")
        if type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 32768:
            raise ValueError("output_token_limit")
        if type(self.max_input_bytes) is not int or not 1024 <= self.max_input_bytes <= 1048576:
            raise ValueError("input_limit")
        for value in (self.read_timeout_seconds, self.total_timeout_seconds):
            if type(value) not in (int, float) or not math.isfinite(value) or not .01 <= value <= 600:
                raise ValueError("timeout_limit")
        if self.total_timeout_seconds < self.read_timeout_seconds:
            raise ValueError("timeout_order")
        if self.reasoning_effort not in (None, "none", "minimal", "low", "medium", "high", "xhigh"):
            raise ValueError("reasoning_effort")
