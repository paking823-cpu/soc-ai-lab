"""The worker: takes alerts from the spool, triages them, sends messages.

For each alert file:
  1. move incoming/ -> processing/
  2. read the JSON (bad file -> failed/)
  3. dedup: a repeat within the window only adds to a counter -> done/
  4. budget and call-rate check (over -> fallback message, no AI call)
  5. AI triage; if the answer does not fit the schema, retry ONCE with the
     problem described; still bad or any error -> fallback message
  6. send (or queue in the outbox if Telegram is down)
  7. one JSON log line, then move processing/ -> done/

One bad file never stops the loop.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from socai.alert import AlertInfo, extract
from socai.config import Config
from socai.format import fallback_message, repeat_message, triage_message
from socai.llm.base import LLMBackend, LLMResult
from socai.ratelimit import Limiter, cost_usd
from socai.spool import Spool
from socai.store import Store

log = logging.getLogger("socai.worker")

PRUNE_EVERY_S = 3600


@dataclass
class Outcome:
    """What happened to one alert. Logged as one JSON line."""

    alert_id: str = ""
    file: str = ""
    outcome: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    llm_calls: int = 0
    error: str = ""
    timings: dict[str, float] = field(default_factory=dict)

    def log_line(self) -> str:
        data = {
            "event": "alert",
            "alert_id": self.alert_id,
            "file": self.file,
            "outcome": self.outcome,
            "model": self.model,
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "timings_s": {k: round(v, 3) for k, v in self.timings.items()},
        }
        if self.error:
            data["error"] = self.error
        return json.dumps(data, sort_keys=True)


class Pipeline:
    """Turns one parsed alert into one message text (AI or fallback)."""

    def __init__(self, config: Config, store: Store, backend: LLMBackend, clock: Callable[[], float] = time.time):
        self.config = config
        self.store = store
        self.backend = backend
        self.limiter = Limiter(config, store)
        self.clock = clock

    def _record(self, info: AlertInfo, result: LLMResult, outcome: Outcome) -> None:
        """Save tokens and cost of one AI call and add them to the outcome."""
        cost = cost_usd(result.model, result.input_tokens, result.output_tokens)
        self.store.add_usage(self.clock(), info.alert_id, result.model, result.input_tokens, result.output_tokens, cost)
        outcome.llm_calls += 1
        outcome.model = result.model
        outcome.input_tokens += result.input_tokens
        outcome.output_tokens += result.output_tokens
        outcome.cost_usd += cost

    def _call_backend(self, alert: dict, feedback: str | None = None) -> LLMResult:
        """Call the AI backend. A backend bug that raises becomes an LLM error."""
        try:
            return self.backend.triage(alert, feedback=feedback)
        except Exception as e:
            return LLMResult(result=None, error=f"AI backend crashed ({type(e).__name__})", model=self.backend.name)

    def build_message(self, alert: dict, info: AlertInfo, outcome: Outcome) -> str:
        """Run budget check, AI triage (with one retry) and formatting."""
        blocked = self.limiter.check_llm_allowed(self.clock())
        if blocked:
            outcome.outcome = "fallback"
            outcome.error = blocked
            return fallback_message(info, blocked)

        start = time.monotonic()
        result = self._call_backend(alert)
        self._record(info, result, outcome)
        if result.schema_error:
            # One retry, telling the AI what was wrong.
            result = self._call_backend(alert, feedback=result.error)
            self._record(info, result, outcome)
        outcome.timings["llm"] = time.monotonic() - start

        if result.ok:
            outcome.outcome = "triaged"
            return triage_message(info, result, outcome.cost_usd, self.config.llm_effort)
        outcome.outcome = "fallback"
        outcome.error = result.error or "unknown AI error"
        return fallback_message(info, outcome.error)


class Worker:
    """Polls the spool and handles every alert file."""

    def __init__(
        self,
        config: Config,
        spool: Spool,
        store: Store,
        backend: LLMBackend,
        notifier: Any,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.spool = spool
        self.store = store
        self.notifier = notifier
        self.clock = clock
        self.sleep = sleep
        self.pipeline = Pipeline(config, store, backend, clock)
        self._last_prune = 0.0

    # ---- housekeeping --------------------------------------------------
    def send_repeat_summaries(self) -> int:
        """Send one message for each dedup window that ended with repeats."""
        summaries = self.pipeline.limiter.due_summaries(self.clock())
        for summary in summaries:
            self.notifier.send(repeat_message(summary))
            log.info(json.dumps({"event": "repeat_summary", "repeats": summary.repeats}))
        return len(summaries)

    def housekeeping(self) -> None:
        """Retry the outbox, report ended repeat windows, prune old done/ files."""
        self.notifier.flush_outbox()
        self.send_repeat_summaries()
        now = self.clock()
        if now - self._last_prune >= PRUNE_EVERY_S:
            self.spool.prune_done(self.config.done_retention_days, now)
            self._last_prune = now

    # ---- one file ------------------------------------------------------
    def process_file(self, path: Path) -> Outcome:
        """Handle one incoming file. Never raises."""
        outcome = Outcome(file=path.name)
        started = time.monotonic()
        claimed = self.spool.claim(path)
        if claimed is None:
            outcome.outcome = "vanished"
            return outcome
        ok = True
        try:
            ok = self._handle(claimed, outcome)
        except Exception as e:  # keep the loop alive whatever happens
            ok = False
            outcome.outcome = "error"
            outcome.error = type(e).__name__
            # Class name only: exception texts may quote alert content.
            log.error("unexpected error on %s: %s", claimed.name, type(e).__name__)
        try:
            self.spool.finish(claimed, ok)
        except OSError as e:
            log.error("could not move %s: %s", claimed.name, type(e).__name__)
        outcome.timings["total"] = time.monotonic() - started
        log.info(outcome.log_line())
        return outcome

    def _handle(self, path: Path, outcome: Outcome) -> bool:
        """The steps for one claimed file. Returns False if it belongs in failed/."""
        t0 = time.monotonic()
        try:
            alert = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            outcome.outcome = "bad_file"
            outcome.error = "not valid JSON"
            return False
        if not isinstance(alert, dict):
            outcome.outcome = "bad_file"
            outcome.error = "JSON is not an object"
            return False
        info = extract(alert)
        outcome.alert_id = info.alert_id
        outcome.timings["parse"] = time.monotonic() - t0

        repeats = self.pipeline.limiter.repeat_count(info.dedup_key, info.label, self.clock())
        if repeats:
            outcome.outcome = "dedup_repeat"
            return True

        text = self.pipeline.build_message(alert, info, outcome)
        t1 = time.monotonic()
        if not self.notifier.send(text):
            outcome.outcome += "+queued"
        outcome.timings["send"] = time.monotonic() - t1
        return True

    # ---- loops ---------------------------------------------------------
    def run_once(self) -> int:
        """Process everything in incoming/ now. Returns how many files."""
        self.housekeeping()
        files = self.spool.list_incoming()
        for path in files:
            self.send_repeat_summaries()
            self.process_file(path)
        self.housekeeping()
        return len(files)

    def run_forever(self) -> None:
        """Main service loop: recover, then poll every POLL_INTERVAL_S."""
        recovered = self.spool.recover()
        if recovered:
            log.info(json.dumps({"event": "recovered", "files": recovered}))
        log.info(json.dumps({"event": "started", "backend": self.config.llm_backend}))
        while True:
            try:
                self.run_once()
            except Exception as e:  # e.g. database locked; try again next round
                log.error("worker loop error: %s", type(e).__name__)
            self.sleep(self.config.poll_interval_s)
