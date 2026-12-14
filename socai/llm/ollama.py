"""Ollama backend: a local model on the lab network, no cost, no data leaves the lab."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import requests
from pydantic import ValidationError

from socai.config import Config
from socai.llm.base import LLMResult
from socai.llm.claude import validation_feedback
from socai.prompts import SYSTEM_PROMPT, user_message
from socai.schema import TriageResult


class OllamaBackend:
    """Triage alerts with a model served by Ollama (/api/chat)."""

    name = "ollama"

    def __init__(self, config: Config, post: Callable[..., Any] | None = None):
        self.config = config
        self.url = f"{config.ollama_host}/api/chat"
        self.post = post or requests.post
        self.schema = TriageResult.model_json_schema()

    def request_body(self, alert: dict, feedback: str | None = None) -> dict:
        """The JSON body sent to Ollama."""
        return {
            "model": self.config.ollama_model,
            "stream": False,
            "format": self.schema,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_message(alert, feedback)},
            ],
        }

    def triage(self, alert: dict, feedback: str | None = None) -> LLMResult:
        """Send one alert to Ollama. Never raises."""
        start = time.monotonic()
        model = self.config.ollama_model

        def fail(message: str, schema_error: bool = False, data: dict | None = None) -> LLMResult:
            data = data or {}
            return LLMResult(
                result=None,
                error=message,
                schema_error=schema_error,
                model=model,
                input_tokens=int(data.get("prompt_eval_count") or 0),
                output_tokens=int(data.get("eval_count") or 0),
                latency_s=time.monotonic() - start,
            )

        try:
            response = self.post(self.url, json=self.request_body(alert, feedback), timeout=self.config.llm_timeout_s)
        except requests.Timeout:
            return fail(f"Ollama timed out after {self.config.llm_timeout_s:g} s")
        except requests.RequestException as e:
            return fail(f"cannot reach Ollama ({type(e).__name__})")
        if response.status_code != 200:
            return fail(f"Ollama HTTP error ({response.status_code})")
        try:
            data = response.json()
            content = data["message"]["content"]
        except (ValueError, KeyError, TypeError):
            return fail("Ollama reply was not the expected JSON")
        try:
            parsed = json.loads(content)
        except (ValueError, TypeError):
            return fail("AI answer was not valid JSON", schema_error=True, data=data)
        try:
            result = TriageResult.model_validate(parsed)
        except ValidationError as e:
            return fail("AI answer did not match the schema: " + validation_feedback(e), schema_error=True, data=data)
        return LLMResult(
            result=result,
            error=None,
            model=model,
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            latency_s=time.monotonic() - start,
        )
