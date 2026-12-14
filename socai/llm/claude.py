"""Claude backend, using the official Anthropic Python SDK.

How the call is made (following the SDK docs):
- One client with a single timeout (LLM_TIMEOUT_S, default 60 s) and the
  SDK's own retries (max_retries=2). No extra retry loop around the SDK.
- Structured outputs via output_config.format with the JSON schema of
  TriageResult (passed through anthropic.transform_schema, which removes
  constraints the API does not support; we check them ourselves with Pydantic).
  We use messages.create, not messages.parse, so we can check stop_reason
  BEFORE reading the text: parse() would raise on a cut-off answer first.
- output_config.effort is always set (LLM_EFFORT, default low).
- No temperature, no thinking setting (Opus 5.5 always thinks), no prefill,
  no tool_choice.
- Server-side refusal fallbacks are on by default (beta header
  server-side-fallback-2026-07-01, fallbacks="default"), except for Haiku
  models, which have no server-side fallback.
"""

from __future__ import annotations

import time
from typing import Any

import anthropic
from pydantic import ValidationError

from socai.config import Config
from socai.llm.base import LLMResult
from socai.prompts import SYSTEM_PROMPT, user_message
from socai.schema import TriageResult

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def fallbacks_supported(model: str) -> bool:
    """Haiku models have no server-side fallback; every other model does."""
    return "haiku" not in model.lower()


def validation_feedback(error: ValidationError) -> str:
    """Short list of schema problems, without echoing the bad values."""
    parts = []
    for item in error.errors(include_input=False)[:10]:
        location = ".".join(str(p) for p in item.get("loc", ())) or "(root)"
        parts.append(f"{location}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)


class ClaudeBackend:
    """Triage alerts with Claude."""

    name = "claude"

    def __init__(self, config: Config, client: Any = None):
        self.config = config
        self.model = config.llm_model
        self.client = client or anthropic.Anthropic(
            api_key=config.anthropic_api_key,
            timeout=config.llm_timeout_s,
            max_retries=2,
        )
        self.output_schema = anthropic.transform_schema(TriageResult)

    def request_kwargs(self, alert: dict, feedback: str | None = None) -> dict:
        """Everything we pass to client.beta.messages.create (handy for tests)."""
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.config.llm_max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_message(alert, feedback)}],
            "output_config": {
                "effort": self.config.llm_effort,
                "format": {"type": "json_schema", "schema": self.output_schema},
            },
        }
        if self.config.llm_fallbacks and fallbacks_supported(self.model):
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def triage(self, alert: dict, feedback: str | None = None) -> LLMResult:
        """Send one alert to Claude. Never raises; errors are returned in LLMResult."""
        start = time.monotonic()
        try:
            response = self.client.beta.messages.create(**self.request_kwargs(alert, feedback))
        except anthropic.BadRequestError as e:
            return self._error(start, f"AI request rejected (400 {e.type or 'bad request'})")
        except anthropic.AuthenticationError:
            return self._error(start, "AI authentication failed (401): check ANTHROPIC_API_KEY")
        except anthropic.PermissionDeniedError:
            return self._error(start, "AI permission denied (403)")
        except anthropic.NotFoundError:
            return self._error(start, f"AI model not found (404): check LLM_MODEL={self.model}")
        except anthropic.RateLimitError:
            return self._error(start, "AI rate limited (429) after SDK retries")
        except anthropic.APIStatusError as e:
            return self._error(start, f"AI API error ({e.status_code})")
        except anthropic.APITimeoutError:
            return self._error(start, f"AI timed out after {self.config.llm_timeout_s:g} s")
        except anthropic.APIConnectionError:
            return self._error(start, "cannot reach the AI API (network)")
        except Exception as e:  # last resort: the worker must keep going
            return self._error(start, f"unexpected AI client error ({type(e).__name__})")
        return self._read_response(response, start)

    def _read_response(self, response: Any, start: float) -> LLMResult:
        """Check stop_reason first, then validate the JSON text."""
        usage = getattr(response, "usage", None)
        base = {
            "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
            "model": str(getattr(response, "model", "") or self.model),
            "latency_s": time.monotonic() - start,
        }
        stop = getattr(response, "stop_reason", None)
        if stop == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) or "unknown"
            return LLMResult(result=None, error=f"AI refused (category {category})", **base)
        if stop == "max_tokens":
            return LLMResult(result=None, error="AI answer cut off (max_tokens)", **base)
        if stop != "end_turn":
            return LLMResult(result=None, error=f"AI stopped unexpectedly ({stop})", **base)

        text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), None)
        if not text:
            return LLMResult(result=None, error="AI answer had no text", schema_error=True, **base)
        try:
            result = TriageResult.model_validate_json(text)
        except ValidationError as e:
            return LLMResult(
                result=None,
                error="AI answer did not match the schema: " + validation_feedback(e),
                schema_error=True,
                **base,
            )
        return LLMResult(result=result, error=None, **base)

    def _error(self, start: float, message: str) -> LLMResult:
        return LLMResult(result=None, error=message, model=self.model, latency_s=time.monotonic() - start)
