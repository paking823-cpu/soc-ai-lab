"""Send messages to a Telegram chat, with an outbox for when Telegram is down.

- Plain text only: no parse_mode, so alert text cannot inject markup.
- Messages over the limit are split on line breaks (max 4096 per message).
- About one message per second (Telegram's per-chat guidance).
- A message that cannot be sent goes into the SQLite outbox. flush_outbox()
  retries with growing waits. When the outbox empties after a failure, one
  notice says how many messages were delayed.
- The bot token is part of the URL, so we never log URLs or request
  exception texts (they can contain the URL). Only error class names.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import requests

from socai.format import delayed_notice
from socai.store import Store

log = logging.getLogger("socai.telegram")

TELEGRAM_LIMIT = 4096
MAX_PARTS = 4
TRUNCATED = "\n[message truncated]"


def split_text(text: str, limit: int = TELEGRAM_LIMIT, max_parts: int = MAX_PARTS) -> list[str]:
    """Split text into parts of at most `limit` characters, preferring line breaks.

    Telegram counts UTF-16 code units; characters outside the basic plane
    (most emoji) count twice. We count them twice too, to be safe.
    """
    parts: list[str] = []
    rest = text
    while rest and len(parts) < max_parts:
        cut = _fit(rest, limit)
        if cut < len(rest):
            newline = rest.rfind("\n", 0, cut)
            if newline > cut // 2:
                cut = newline + 1
        parts.append(rest[:cut].rstrip("\n") or rest[:cut])
        rest = rest[cut:]
    if rest:
        last = parts[-1]
        keep = _fit(last, limit - len(TRUNCATED))
        parts[-1] = last[:keep] + TRUNCATED
    return parts


def _fit(text: str, limit: int) -> int:
    """How many characters of `text` fit in `limit` UTF-16 code units."""
    used = 0
    for index, char in enumerate(text):
        used += 2 if ord(char) > 0xFFFF else 1
        if used > limit:
            return index
    return len(text)


def utf16_len(text: str) -> int:
    """Length as Telegram counts it."""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


class TelegramNotifier:
    """Sends plain-text messages to one chat."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        store: Store,
        min_interval_s: float = 1.0,
        post: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        timeout_s: float = 10.0,
    ):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.chat_id = chat_id
        self.store = store
        self.min_interval_s = min_interval_s
        self.post = post or requests.post
        self.sleep = sleep
        self.clock = clock
        self.timeout_s = timeout_s
        self._last_send = 0.0

    def __repr__(self) -> str:  # never show the URL (it holds the token)
        return f"TelegramNotifier(chat_id={self.chat_id!r})"

    # ---- low level -----------------------------------------------------
    def _send_one(self, part: str) -> bool:
        """POST one message part. True if Telegram accepted it."""
        wait = self.min_interval_s - (time.monotonic() - self._last_send)
        if wait > 0:
            self.sleep(wait)
        self._last_send = time.monotonic()
        body = {"chat_id": self.chat_id, "text": part, "disable_web_page_preview": True}
        try:
            response = self.post(self._url, json=body, timeout=self.timeout_s)
        except requests.RequestException as e:
            log.warning("telegram send failed: %s", type(e).__name__)
            return False
        if response.status_code != 200:
            log.warning("telegram send failed: HTTP %s", response.status_code)
            return False
        return True

    def _send_parts(self, text: str) -> list[str]:
        """Send all parts of a text. Returns the parts that were NOT sent."""
        parts = split_text(text)
        for index, part in enumerate(parts):
            if not self._send_one(part):
                return parts[index:]
        return []

    # ---- public --------------------------------------------------------
    def send_now(self, text: str) -> bool:
        """Send without using the outbox (for `socai telegram-test`)."""
        return not self._send_parts(text)

    def send(self, text: str) -> bool:
        """Send a message, or queue it in the outbox. True if sent now.

        If older messages are still waiting, this one waits behind them so
        the order in the chat stays right.
        """
        if self.store.outbox_count():
            self.flush_outbox()
        if self.store.outbox_count():
            self._queue([text])
            return False
        unsent = self._send_parts(text)
        if unsent:
            self._queue(unsent)
            return False
        return True

    def _queue(self, parts: list[str]) -> None:
        now = self.clock()
        for part in parts:
            self.store.outbox_add(part, now)
        delayed = int(self.store.get("delayed_count", "0")) + 1
        self.store.set("delayed_count", str(delayed))
        log.info("telegram message queued in outbox (%d waiting)", self.store.outbox_count())

    def flush_outbox(self) -> int:
        """Try to send waiting messages, oldest first. Returns how many were sent.

        Stops at the first failure and waits longer before the next try
        (5 s, 10 s, 20 s ... up to 5 min). When the outbox is empty after
        failures, sends one 'N messages were delayed' notice.
        """
        now = self.clock()
        sent = 0
        for item in self.store.outbox_items():
            if item.next_try > now:
                break
            if self._send_one(item.text):
                self.store.outbox_delete(item.id)
                sent += 1
            else:
                backoff = min(300.0, 5.0 * (2 ** item.attempts))
                self.store.outbox_retry_later(item.id, now + backoff)
                break
        delayed = int(self.store.get("delayed_count", "0"))
        if delayed and not self.store.outbox_count():
            if self._send_one(delayed_notice(delayed)):
                self.store.set("delayed_count", "0")
        return sent


class PrintNotifier:
    """Prints messages instead of sending them (local runs, --print)."""

    def __init__(self, out: Callable[[str], None] = print):
        self.out = out
        self.sent: list[str] = []

    def send(self, text: str) -> bool:
        for part in split_text(text):
            self.sent.append(part)
            self.out(part)
            self.out("-" * 40)
        return True

    def flush_outbox(self) -> int:
        return 0
