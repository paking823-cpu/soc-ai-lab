"""Settings for the worker, read from environment variables.

Secrets (API key, bot token) come only from the environment. They are
hidden from repr() so they never end up in logs or tracebacks by accident.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

VALID_BACKENDS = ("claude", "ollama", "fake")
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ConfigError(Exception):
    """Raised when settings are missing or wrong. The message names the variable."""


@dataclass(frozen=True)
class Config:
    """All settings in one place. Build it with Config.from_env()."""

    llm_backend: str
    llm_model: str
    llm_effort: str
    llm_timeout_s: float
    llm_max_tokens: int
    llm_fallbacks: bool
    ollama_host: str
    ollama_model: str
    spool_dir: str
    db_path: str
    dedup_window_s: int
    llm_calls_per_hour: int
    daily_budget_usd: float
    done_retention_days: int
    poll_interval_s: float
    telegram_chat_id: str
    telegram_min_interval_s: float
    # Secrets: repr=False keeps them out of printed objects.
    anthropic_api_key: str = field(default="", repr=False)
    telegram_bot_token: str = field(default="", repr=False)

    @property
    def telegram_configured(self) -> bool:
        """True when both Telegram settings are present."""
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, require_telegram: bool = True) -> "Config":
        """Read settings from env (default: os.environ).

        Raises ConfigError naming every missing or bad variable.
        """
        env = os.environ if env is None else env
        problems: list[str] = []

        def get(name: str, default: str = "") -> str:
            return (env.get(name) or default).strip()

        def number(name: str, default: str, kind=float):
            raw = get(name, default)
            try:
                value = kind(raw)
            except ValueError:
                problems.append(f"{name} must be a number (got {raw!r})")
                return kind(default)
            if value < 0:
                problems.append(f"{name} must not be negative")
            return value

        backend = get("LLM_BACKEND", "claude").lower()
        if backend not in VALID_BACKENDS:
            problems.append(f"LLM_BACKEND must be one of claude, ollama (got {backend!r})")

        effort = get("LLM_EFFORT", "low").lower()
        if effort not in VALID_EFFORTS:
            problems.append(f"LLM_EFFORT must be one of {', '.join(VALID_EFFORTS)} (got {effort!r})")

        api_key = get("ANTHROPIC_API_KEY")
        if backend == "claude" and not api_key:
            problems.append("ANTHROPIC_API_KEY is missing (needed when LLM_BACKEND=claude)")

        ollama_model = get("OLLAMA_MODEL")
        if backend == "ollama" and not ollama_model:
            problems.append("OLLAMA_MODEL is missing (needed when LLM_BACKEND=ollama)")

        token = get("TELEGRAM_BOT_TOKEN")
        chat_id = get("TELEGRAM_CHAT_ID")
        if require_telegram:
            if not token:
                problems.append("TELEGRAM_BOT_TOKEN is missing")
            if not chat_id:
                problems.append("TELEGRAM_CHAT_ID is missing")

        config = cls(
            llm_backend=backend,
            llm_model=get("LLM_MODEL", "claude-opus-5-5"),
            llm_effort=effort,
            llm_timeout_s=number("LLM_TIMEOUT_S", "60"),
            llm_max_tokens=number("LLM_MAX_TOKENS", "8000", int),
            llm_fallbacks=get("LLM_FALLBACKS", "true").lower() not in ("0", "false", "no", "off"),
            ollama_host=get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/"),
            ollama_model=ollama_model,
            spool_dir=get("SOC_AI_SPOOL_DIR", "/var/spool/soc-ai"),
            db_path=get("SOC_AI_DB_PATH", "/var/lib/soc-ai/state.db"),
            dedup_window_s=number("DEDUP_WINDOW_S", "600", int),
            llm_calls_per_hour=number("LLM_CALLS_PER_HOUR", "60", int),
            daily_budget_usd=number("DAILY_BUDGET_USD", "2.0"),
            done_retention_days=number("DONE_RETENTION_DAYS", "7", int),
            poll_interval_s=number("POLL_INTERVAL_S", "1"),
            telegram_chat_id=chat_id,
            telegram_min_interval_s=number("TELEGRAM_MIN_INTERVAL_S", "1.0"),
            anthropic_api_key=api_key,
            telegram_bot_token=token,
        )
        if problems:
            raise ConfigError("Settings problem: " + "; ".join(problems))
        return config
