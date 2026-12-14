"""Shared helpers for the offline tests. Nothing here touches the network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from socai.config import Config
from socai.llm.base import LLMResult
from socai.llm.fake import FAKE_RESULT
from socai.schema import TriageResult

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "alerts"
BOT_TOKEN = "123456:TEST-SECRET-TOKEN-do-not-log"


def fixture_path(name: str) -> Path:
    return FIXTURES / name


def load_fixture(name: str) -> dict:
    return json.loads(fixture_path(name).read_text())


def make_config(tmp_path: Path, **overrides: str) -> Config:
    """A Config for tests: fake backend, spool and DB inside tmp_path."""
    env = {
        "LLM_BACKEND": "fake",
        "SOC_AI_SPOOL_DIR": str(tmp_path / "spool"),
        "SOC_AI_DB_PATH": str(tmp_path / "state.db"),
        "TELEGRAM_BOT_TOKEN": BOT_TOKEN,
        "TELEGRAM_CHAT_ID": "-1001",
        "TELEGRAM_MIN_INTERVAL_S": "0",
    }
    env.update(overrides)
    return Config.from_env(env)


class FakeClock:
    """A clock the test moves by hand."""

    def __init__(self, start: float = 1_765_358_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True}

    def json(self):
        return self._payload


class FakeTelegramPost:
    """Stands in for requests.post. Set .down = True to simulate an outage."""

    def __init__(self):
        self.down = False
        self.sent: list[str] = []
        self.urls: list[str] = []

    def __call__(self, url, json=None, timeout=None):
        self.urls.append(url)
        if self.down:
            # Like a real requests error, the message contains the URL with the token.
            raise requests.ConnectionError(f"Max retries exceeded with url: {url}")
        self.sent.append(json["text"])
        return FakeResponse()


class ScriptedBackend:
    """A fake AI backend that returns a list of prepared results in order."""

    name = "scripted"

    def __init__(self, results: list):
        self.results = list(results)
        self.calls: list[dict] = []

    def triage(self, alert, feedback=None):
        self.calls.append({"alert_id": alert.get("id"), "feedback": feedback})
        item = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(item, Exception):
            raise item
        return item


def good_result(model: str = "claude-opus-5-5") -> LLMResult:
    return LLMResult(
        result=TriageResult.model_validate(FAKE_RESULT), error=None, input_tokens=1000, output_tokens=200, model=model
    )


def schema_bad_result(model: str = "claude-opus-5-5") -> LLMResult:
    return LLMResult(
        result=None,
        error="AI answer did not match the schema: next_steps: too short",
        schema_error=True,
        input_tokens=1000,
        output_tokens=50,
        model=model,
    )


@pytest.fixture
def clock():
    return FakeClock()
