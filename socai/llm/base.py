"""What every AI backend must provide."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from socai.schema import TriageResult


@dataclass
class LLMResult:
    """The outcome of one AI call.

    Exactly one of `result` and `error` is set.
    `schema_error` is True when the AI answered but the answer did not fit
    TriageResult; the worker then retries once with the error appended.
    """

    result: TriageResult | None
    error: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    latency_s: float = 0.0
    schema_error: bool = False

    @property
    def ok(self) -> bool:
        return self.result is not None and self.error is None


class LLMBackend(Protocol):
    """An AI backend. `name` is used in logs and messages."""

    name: str

    def triage(self, alert: dict, feedback: str | None = None) -> LLMResult:
        """Triage one alert. Must never raise: errors go in LLMResult.error."""
        ...
