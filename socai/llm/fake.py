"""A fake AI backend for demos and tests. It never calls anything.

Select it with LLM_BACKEND=fake. Its messages are clearly labelled FAKE.
"""

from __future__ import annotations

import time

from socai.llm.base import LLMResult
from socai.schema import TriageResult

FAKE_MODEL = "fake"

FAKE_RESULT = {
    "summary": "FAKE BACKEND OUTPUT for demos and tests. This is not a real analysis of the alert.",
    "attack_mapping": [
        {"technique_id": "T1110.001", "name": "Brute Force: Password Guessing", "why": "Fixed demo value."}
    ],
    "suggested_severity": "medium",
    "confidence": "low",
    "evidence": [{"field": "rule.id", "value": "(demo)"}],
    "next_steps": ["This is demo output. Configure a real backend (claude or ollama)."],
    "injection_suspected": False,
}


class FakeBackend:
    """Always returns the same valid TriageResult."""

    name = "fake"

    def triage(self, alert: dict, feedback: str | None = None) -> LLMResult:
        start = time.monotonic()
        result = TriageResult.model_validate(FAKE_RESULT)
        return LLMResult(result=result, error=None, model=FAKE_MODEL, latency_s=time.monotonic() - start)
