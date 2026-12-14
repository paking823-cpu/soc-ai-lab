"""Limits that protect the chat and the wallet.

- Dedup: the first alert of a kind is triaged; repeats within the window
  (default 10 min) only add to a counter. When the window ends, one short
  "repeats" message reports the count.
- Token bucket: at most LLM_CALLS_PER_HOUR AI calls per hour (refills smoothly).
- Daily budget: AI spend today (UTC), from real token usage, must stay
  under DAILY_BUDGET_USD.
"""

from __future__ import annotations

from socai.config import Config
from socai.store import RepeatSummary, Store, utc_day

# USD per 1 million tokens: (input, output).
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# Used for any other Claude model (for example a fallback model): the
# highest price we know, so the budget errs on the safe side.
UNKNOWN_CLAUDE_PRICE = (4.00, 20.00)


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Cost of one call. Non-Claude models (Ollama, fake) cost 0."""
    if not model.startswith("claude"):
        return 0.0
    price_in, price_out = UNKNOWN_CLAUDE_PRICE
    for name, prices in PRICES.items():
        if model.startswith(name):
            price_in, price_out = prices
            break
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


class Limiter:
    """Dedup, call rate and budget checks, with state kept in the Store."""

    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store

    def repeat_count(self, key: str, label: str, now: float) -> int:
        """0 if this alert should be triaged, else how many repeats so far."""
        return self.store.dedup_hit(key, now, self.config.dedup_window_s, label)

    def due_summaries(self, now: float) -> list[RepeatSummary]:
        """Ended windows with repeats to report (each reported once)."""
        return self.store.take_due_summaries(now)

    def take_llm_token(self, now: float) -> bool:
        """Token bucket: True and use one token if a call is allowed now."""
        capacity = float(self.config.llm_calls_per_hour)
        if capacity <= 0:
            return False
        tokens = float(self.store.get("bucket_tokens", str(capacity)))
        last = float(self.store.get("bucket_time", str(now)))
        refill = (now - last) * capacity / 3600.0
        tokens = min(capacity, tokens + max(0.0, refill))
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self.store.set("bucket_tokens", repr(tokens))
        self.store.set("bucket_time", repr(now))
        return allowed

    def spent_today(self, now: float) -> float:
        return self.store.spend_on_day(utc_day(now))

    def budget_left(self, now: float) -> bool:
        """True while today's spend is under the daily budget."""
        return self.spent_today(now) < self.config.daily_budget_usd

    def check_llm_allowed(self, now: float) -> str | None:
        """None if an AI call may go ahead, else the reason it may not."""
        if not self.budget_left(now):
            return f"daily AI budget of ${self.config.daily_budget_usd:.2f} reached"
        if not self.take_llm_token(now):
            return f"AI call limit of {self.config.llm_calls_per_hour}/hour reached"
        return None
