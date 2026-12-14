"""Claude and Ollama backends with the network mocked out."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
import requests

from conftest import FakeResponse, load_fixture, make_config
from socai.llm import get_backend
from socai.llm.claude import FALLBACK_BETA, ClaudeBackend
from socai.llm.fake import FAKE_RESULT, FakeBackend
from socai.llm.ollama import OllamaBackend

ALERT = load_fixture("win_4625_bruteforce.json")
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def claude_config(tmp_path, **extra):
    return make_config(tmp_path, LLM_BACKEND="claude", ANTHROPIC_API_KEY="sk-ant-test-not-real", **extra)


def message(text: str | None, stop_reason: str = "end_turn", model: str = "claude-opus-5-5", category=None):
    content = [] if text is None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category=category) if category else None,
        model=model,
        usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
    )


def backend_with(tmp_path, response=None, error=None, **extra):
    client = MagicMock()
    if error is not None:
        client.beta.messages.create.side_effect = error
    else:
        client.beta.messages.create.return_value = response
    return ClaudeBackend(claude_config(tmp_path, **extra), client=client), client


def status_error(cls, code):
    return cls("boom", response=httpx2.Response(code, request=REQUEST), body=None)


# ---- Claude: good path and request shape ---------------------------------------
def test_claude_good_answer(tmp_path):
    backend, client = backend_with(tmp_path, message(json.dumps(FAKE_RESULT)))
    result = backend.triage(ALERT)
    assert result.ok
    assert result.result.suggested_severity == "medium"
    assert (result.input_tokens, result.output_tokens) == (1200, 300)
    assert result.model == "claude-opus-5-5"
    client.beta.messages.create.assert_called_once()


def test_claude_request_kwargs_opus(tmp_path):
    backend, client = backend_with(tmp_path, message(json.dumps(FAKE_RESULT)))
    backend.triage(ALERT)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_config"]["effort"] == "low"
    assert kwargs["output_config"]["format"]["type"] == "json_schema"
    assert kwargs["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "temperature" not in kwargs
    assert "thinking" not in kwargs
    assert "tool_choice" not in kwargs
    assert kwargs["betas"] == [FALLBACK_BETA]
    assert kwargs["fallbacks"] == "default"
    # No assistant prefill: only one user message.
    assert [m["role"] for m in kwargs["messages"]] == ["user"]


def test_claude_effort_and_model_from_env(tmp_path):
    backend, client = backend_with(
        tmp_path, message(json.dumps(FAKE_RESULT)), LLM_MODEL="claude-sonnet-5-5", LLM_EFFORT="medium"
    )
    backend.triage(ALERT)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["output_config"]["effort"] == "medium"
    assert kwargs["fallbacks"] == "default"


def test_claude_haiku_has_no_fallbacks(tmp_path):
    backend, client = backend_with(tmp_path, message(json.dumps(FAKE_RESULT)), LLM_MODEL="claude-haiku-5-5")
    backend.triage(ALERT)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert "fallbacks" not in kwargs
    assert "betas" not in kwargs


def test_claude_client_uses_timeout_and_sdk_retries(tmp_path):
    backend = ClaudeBackend(claude_config(tmp_path, LLM_TIMEOUT_S="45"))
    assert backend.client.max_retries == 2
    assert backend.client.timeout == 45


# ---- Claude: stop reasons --------------------------------------------------------
def test_claude_refusal_is_error(tmp_path):
    backend, _ = backend_with(tmp_path, message(None, stop_reason="refusal", category="cyber"))
    result = backend.triage(ALERT)
    assert not result.ok
    assert "refused" in result.error and "cyber" in result.error
    assert not result.schema_error
    assert result.input_tokens == 1200  # still counted for cost


def test_claude_refusal_with_partial_text_is_error(tmp_path):
    backend, _ = backend_with(tmp_path, message('{"summary": "half', stop_reason="refusal"))
    result = backend.triage(ALERT)
    assert not result.ok and "refused" in result.error


def test_claude_max_tokens_is_error(tmp_path):
    backend, _ = backend_with(tmp_path, message('{"summary": "cut', stop_reason="max_tokens"))
    result = backend.triage(ALERT)
    assert not result.ok and "max_tokens" in result.error
    assert not result.schema_error


def test_claude_schema_invalid_is_flagged(tmp_path):
    bad = dict(FAKE_RESULT, next_steps=[])
    backend, _ = backend_with(tmp_path, message(json.dumps(bad)))
    result = backend.triage(ALERT)
    assert not result.ok and result.schema_error
    assert "next_steps" in result.error


# ---- Claude: SDK errors never crash ----------------------------------------------
@pytest.mark.parametrize(
    "error, expected",
    [
        (anthropic.APIConnectionError(request=REQUEST), "cannot reach"),
        (anthropic.APITimeoutError(request=REQUEST), "timed out"),
        (status_error(anthropic.RateLimitError, 429), "rate limited"),
        (status_error(anthropic.AuthenticationError, 401), "authentication"),
        (status_error(anthropic.NotFoundError, 404), "not found"),
        (status_error(anthropic.BadRequestError, 400), "rejected"),
        (status_error(anthropic.InternalServerError, 500), "500"),
        (RuntimeError("weird"), "unexpected"),
    ],
)
def test_claude_sdk_errors_become_llm_errors(tmp_path, error, expected):
    backend, _ = backend_with(tmp_path, error=error)
    result = backend.triage(ALERT)
    assert not result.ok
    assert expected in result.error
    assert "sk-ant-test-not-real" not in result.error


# ---- Ollama ---------------------------------------------------------------------
def ollama_backend(tmp_path, post):
    config = make_config(tmp_path, LLM_BACKEND="ollama", OLLAMA_MODEL="llama-test", OLLAMA_HOST="http://ollama.lab:11434")
    return OllamaBackend(config, post=post)


def ollama_reply(content: str) -> FakeResponse:
    return FakeResponse(200, {"message": {"role": "assistant", "content": content}, "prompt_eval_count": 900, "eval_count": 150})


def test_ollama_good_json(tmp_path):
    post = MagicMock(return_value=ollama_reply(json.dumps(FAKE_RESULT)))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert result.ok and result.model == "llama-test"
    assert (result.input_tokens, result.output_tokens) == (900, 150)
    url = post.call_args.args[0]
    body = post.call_args.kwargs["json"]
    assert url == "http://ollama.lab:11434/api/chat"
    assert body["stream"] is False
    assert body["format"]["properties"]["suggested_severity"]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert post.call_args.kwargs["timeout"] == 60


def test_ollama_invalid_json(tmp_path):
    post = MagicMock(return_value=ollama_reply("this is not json"))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert not result.ok and result.schema_error


def test_ollama_schema_invalid_json(tmp_path):
    post = MagicMock(return_value=ollama_reply(json.dumps(dict(FAKE_RESULT, suggested_severity="benign"))))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert not result.ok and result.schema_error and "suggested_severity" in result.error


def test_ollama_timeout(tmp_path):
    post = MagicMock(side_effect=requests.Timeout("slow"))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert not result.ok and "timed out" in result.error and not result.schema_error


def test_ollama_down(tmp_path):
    post = MagicMock(side_effect=requests.ConnectionError("refused"))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert not result.ok and "cannot reach Ollama" in result.error


def test_ollama_http_error(tmp_path):
    post = MagicMock(return_value=FakeResponse(500, {}))
    result = ollama_backend(tmp_path, post).triage(ALERT)
    assert not result.ok and "500" in result.error


# ---- backend selection ------------------------------------------------------------
def test_get_backend_fake(tmp_path):
    assert isinstance(get_backend(make_config(tmp_path)), FakeBackend)


def test_get_backend_claude(tmp_path):
    assert isinstance(get_backend(claude_config(tmp_path)), ClaudeBackend)


# ---- Claude: the real SDK client against a mock HTTP transport ---------------------
def test_claude_wire_request_with_real_sdk(tmp_path):
    """Runs the real anthropic client; only the HTTP transport is fake."""
    seen = {}

    def handler(request):
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        seen["url"] = str(request.url)
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": json.dumps(FAKE_RESULT)}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1500, "output_tokens": 400},
            },
        )

    config = claude_config(tmp_path)
    client = anthropic.Anthropic(
        api_key=config.anthropic_api_key,
        timeout=config.llm_timeout_s,
        max_retries=2,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    result = ClaudeBackend(config, client=client).triage(ALERT)
    assert result.ok, result.error
    assert (result.input_tokens, result.output_tokens) == (1500, 400)
    body = seen["body"]
    assert seen["url"].endswith("/v1/messages")
    assert FALLBACK_BETA in seen["headers"].get("anthropic-beta", "")
    assert body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in body and "thinking" not in body
    assert "betas" not in body


def test_claude_wire_haiku_has_no_beta_header(tmp_path):
    seen = {}

    def handler(request):
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
                "content": [], "stop_reason": "refusal", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 0},
            },
        )

    config = claude_config(tmp_path, LLM_MODEL="claude-haiku-5-5")
    client = anthropic.Anthropic(
        api_key="sk-ant-test-not-real", max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    result = ClaudeBackend(config, client=client).triage(ALERT)
    assert not result.ok and "refused" in result.error
    assert "fallbacks" not in seen["body"]
    assert "server-side-fallback" not in seen["headers"].get("anthropic-beta", "")
