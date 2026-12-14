"""Telegram splitting, secret hygiene, config errors, cost, spool pruning."""

from __future__ import annotations

import logging
import os

import pytest

from conftest import BOT_TOKEN, FakeTelegramPost, ScriptedBackend, good_result, load_fixture, make_config
from socai.alert import extract
from socai.config import Config, ConfigError
from socai.format import fallback_message, triage_message
from socai.notify.telegram import TELEGRAM_LIMIT, TelegramNotifier, split_text, utf16_len
from socai.ratelimit import cost_usd
from socai.spool import Spool
from socai.store import Store


# ---- message length -------------------------------------------------------------
@pytest.mark.parametrize("size", [10, 4096, 4097, 9000, 50000])
def test_split_never_over_limit(size):
    text = ("line of text " * 10 + "\n") * (size // 131 + 1)
    parts = split_text(text[:size])
    assert parts
    assert all(utf16_len(p) <= TELEGRAM_LIMIT for p in parts)


def test_split_counts_emoji_twice():
    parts = split_text("\U0001F600" * 3000)
    assert all(utf16_len(p) <= TELEGRAM_LIMIT for p in parts)


def test_split_without_newlines():
    parts = split_text("x" * 10000)
    assert all(len(p) <= TELEGRAM_LIMIT for p in parts)
    assert "".join(parts) == "x" * 10000


def test_huge_text_is_truncated():
    parts = split_text("y" * 100000)
    assert len(parts) == 4
    assert parts[-1].endswith("[message truncated]")


def test_huge_ai_answer_message_stays_under_limit(tmp_path):
    result = good_result()
    result.result.summary = "S" * 20000
    info = extract(load_fixture("win_4625_bruteforce.json"))
    text = triage_message(info, result, 0.01, "low")
    store = Store(tmp_path / "s.db")
    post = FakeTelegramPost()
    TelegramNotifier(BOT_TOKEN, "1", store, min_interval_s=0, post=post, sleep=lambda s: None).send(text)
    assert post.sent and all(utf16_len(p) <= TELEGRAM_LIMIT for p in post.sent)


def test_plain_text_no_parse_mode(tmp_path):
    seen = {}

    def post(url, json=None, timeout=None):
        seen.update(json)
        from conftest import FakeResponse

        return FakeResponse()

    TelegramNotifier(BOT_TOKEN, "1", Store(tmp_path / "s.db"), min_interval_s=0, post=post).send("hi <b>x</b>")
    assert "parse_mode" not in seen
    assert seen["text"] == "hi <b>x</b>"


# ---- secrets never in logs --------------------------------------------------------
def test_bot_token_never_logged(tmp_path, clock, caplog):
    from socai.spool import Spool as S
    from socai.worker import Worker

    config = make_config(tmp_path)
    spool = S(config.spool_dir)
    spool.ensure()
    store = Store(config.db_path)
    post = FakeTelegramPost()
    post.down = True  # the fake error text contains the URL with the token
    notifier = TelegramNotifier(BOT_TOKEN, "-1001", store, min_interval_s=0, post=post, sleep=lambda s: None, clock=clock)
    worker = Worker(config, spool, store, ScriptedBackend([good_result()]), notifier, clock=clock)
    (spool.folder("incoming") / "a.json").write_text('{"id": "1", "rule": {"id": "5712", "level": 10}}')
    with caplog.at_level(logging.DEBUG):
        worker.run_once()
        clock.advance(1000)
        post.down = False
        worker.run_once()
    assert caplog.text  # something was logged
    assert BOT_TOKEN not in caplog.text
    assert BOT_TOKEN not in repr(notifier)
    assert BOT_TOKEN not in repr(config)


def test_fallback_message_uses_only_alert_fields():
    info = extract(load_fixture("sysmon_powershell_encoded.json"))
    text = fallback_message(info, "AI timed out after 60 s")
    assert text.startswith("AI triage unavailable: AI timed out after 60 s")
    assert "T1059.001" in text and "92057" in text and "powershell.exe" in text


# ---- config -----------------------------------------------------------------------
def test_missing_vars_are_named():
    with pytest.raises(ConfigError) as error:
        Config.from_env({"LLM_BACKEND": "claude"})
    message = str(error.value)
    assert "ANTHROPIC_API_KEY" in message
    assert "TELEGRAM_BOT_TOKEN" in message
    assert "TELEGRAM_CHAT_ID" in message


def test_ollama_needs_model():
    with pytest.raises(ConfigError, match="OLLAMA_MODEL"):
        Config.from_env({"LLM_BACKEND": "ollama"}, require_telegram=False)


def test_bad_values_are_named():
    with pytest.raises(ConfigError) as error:
        Config.from_env({"LLM_BACKEND": "gpt", "LLM_EFFORT": "huge", "DEDUP_WINDOW_S": "ten"}, require_telegram=False)
    message = str(error.value)
    assert "LLM_BACKEND" in message and "LLM_EFFORT" in message and "DEDUP_WINDOW_S" in message


def test_repr_hides_secrets():
    config = Config.from_env(
        {"ANTHROPIC_API_KEY": "sk-ant-SUPERSECRET", "TELEGRAM_BOT_TOKEN": BOT_TOKEN, "TELEGRAM_CHAT_ID": "1"}
    )
    assert "SUPERSECRET" not in repr(config)
    assert BOT_TOKEN not in repr(config)
    assert config.anthropic_api_key == "sk-ant-SUPERSECRET"


def test_defaults():
    config = Config.from_env({"ANTHROPIC_API_KEY": "k"}, require_telegram=False)
    assert config.llm_model == "claude-opus-5-5"
    assert config.llm_effort == "low"
    assert config.llm_timeout_s == 60
    assert config.dedup_window_s == 600
    assert config.llm_fallbacks is True


# ---- cost ------------------------------------------------------------------------
def test_cost_table():
    assert cost_usd("claude-opus-5-5", 1_000_000, 1_000_000) == pytest.approx(24.0)
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000) == pytest.approx(12.0)
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert cost_usd("claude-opus-4-8", 1_000_000, 0) == pytest.approx(4.0)  # unknown: priced high
    assert cost_usd("llama3.1:8b", 10**9, 10**9) == 0
    assert cost_usd("fake", 5, 5) == 0


# ---- spool pruning ---------------------------------------------------------------
def test_prune_done(tmp_path):
    spool = Spool(tmp_path)
    spool.ensure()
    old = spool.folder("done") / "old.json"
    new = spool.folder("done") / "new.json"
    old.write_text("{}")
    new.write_text("{}")
    os.utime(old, (1_000_000, 1_000_000))
    assert spool.prune_done(7) == 1
    assert not old.exists() and new.exists()
