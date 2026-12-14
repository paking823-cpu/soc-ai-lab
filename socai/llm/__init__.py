"""Pick the AI backend from LLM_BACKEND."""

from __future__ import annotations

from socai.config import Config
from socai.llm.base import LLMBackend, LLMResult


def get_backend(config: Config) -> LLMBackend:
    """Return the backend named by config.llm_backend (claude, ollama or fake)."""
    if config.llm_backend == "claude":
        from socai.llm.claude import ClaudeBackend

        return ClaudeBackend(config)
    if config.llm_backend == "ollama":
        from socai.llm.ollama import OllamaBackend

        return OllamaBackend(config)
    if config.llm_backend == "fake":
        from socai.llm.fake import FakeBackend

        return FakeBackend()
    raise ValueError(f"unknown LLM_BACKEND {config.llm_backend!r}")


__all__ = ["get_backend", "LLMBackend", "LLMResult"]
