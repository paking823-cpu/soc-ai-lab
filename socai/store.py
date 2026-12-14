"""SQLite state: dedup windows, AI usage and cost, Telegram outbox, small key/values."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS dedup (
    key TEXT PRIMARY KEY,
    window_start REAL NOT NULL,
    window_end REAL NOT NULL,
    repeats INTEGER NOT NULL DEFAULT 0,
    summarized INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    day TEXT NOT NULL,
    alert_id TEXT,
    model TEXT,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_day ON usage(day);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    text TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass
class OutboxItem:
    """One Telegram message waiting to be sent."""

    id: int
    text: str
    attempts: int
    next_try: float


@dataclass
class RepeatSummary:
    """A dedup window that ended with repeats to report."""

    key: str
    label: str
    repeats: int
    window_start: float
    window_end: float


def utc_day(ts: float) -> str:
    """The UTC date (YYYY-MM-DD) of a timestamp. Budgets reset at 00:00 UTC."""
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class Store:
    """All database access goes through this class."""

    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ---- dedup ---------------------------------------------------------
    def dedup_hit(self, key: str, now: float, window_s: int, label: str) -> int:
        """Record one alert for `key`.

        Returns 0 if this alert opens a new window (it should be triaged),
        or the repeat count so far if it falls inside an open window.
        """
        row = self.db.execute("SELECT * FROM dedup WHERE key=?", (key,)).fetchone()
        if row is None or now >= row["window_end"]:
            self.db.execute(
                "INSERT OR REPLACE INTO dedup(key, window_start, window_end, repeats, summarized, label)"
                " VALUES (?, ?, ?, 0, 0, ?)",
                (key, now, now + window_s, label),
            )
            return 0
        self.db.execute("UPDATE dedup SET repeats = repeats + 1 WHERE key=?", (key,))
        return row["repeats"] + 1

    def take_due_summaries(self, now: float) -> list[RepeatSummary]:
        """Windows that have ended with repeats not yet reported. Marks them reported."""
        rows = self.db.execute(
            "SELECT * FROM dedup WHERE window_end <= ? AND repeats > 0 AND summarized = 0 ORDER BY window_end",
            (now,),
        ).fetchall()
        for row in rows:
            self.db.execute("UPDATE dedup SET summarized = 1 WHERE key=?", (row["key"],))
        # Old closed windows are no longer needed.
        self.db.execute("DELETE FROM dedup WHERE window_end < ? AND (repeats = 0 OR summarized = 1)", (now - 86400,))
        return [
            RepeatSummary(r["key"], r["label"], r["repeats"], r["window_start"], r["window_end"]) for r in rows
        ]

    # ---- usage / cost --------------------------------------------------
    def add_usage(self, now: float, alert_id: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
        """Save the tokens and cost of one AI call."""
        self.db.execute(
            "INSERT INTO usage(ts, day, alert_id, model, input_tokens, output_tokens, cost_usd) VALUES (?,?,?,?,?,?,?)",
            (now, utc_day(now), alert_id, model, input_tokens, output_tokens, cost_usd),
        )

    def spend_on_day(self, day: str) -> float:
        """Total USD spent on AI calls on one UTC day."""
        row = self.db.execute("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM usage WHERE day=?", (day,)).fetchone()
        return float(row["s"])

    def usage_count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM usage").fetchone()[0])

    # ---- outbox --------------------------------------------------------
    def outbox_add(self, text: str, now: float) -> None:
        self.db.execute("INSERT INTO outbox(created, text, attempts, next_try) VALUES (?, ?, 0, ?)", (now, text, now))

    def outbox_items(self) -> list[OutboxItem]:
        rows = self.db.execute("SELECT * FROM outbox ORDER BY id").fetchall()
        return [OutboxItem(r["id"], r["text"], r["attempts"], r["next_try"]) for r in rows]

    def outbox_count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

    def outbox_delete(self, item_id: int) -> None:
        self.db.execute("DELETE FROM outbox WHERE id=?", (item_id,))

    def outbox_retry_later(self, item_id: int, next_try: float) -> None:
        self.db.execute("UPDATE outbox SET attempts = attempts + 1, next_try=? WHERE id=?", (next_try, item_id))

    # ---- key / value ---------------------------------------------------
    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return default if row is None else row["value"]

    def set(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)", (key, value))
