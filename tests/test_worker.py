"""End-to-end worker runs with a fake AI backend and a fake Telegram."""

from __future__ import annotations

import json
import logging
import shutil

from conftest import (
    BOT_TOKEN,
    FakeTelegramPost,
    ScriptedBackend,
    fixture_path,
    good_result,
    load_fixture,
    make_config,
    schema_bad_result,
)
from socai.llm.base import LLMResult
from socai.notify.telegram import TelegramNotifier
from socai.spool import Spool
from socai.store import Store
from socai.worker import Worker


class Rig:
    """A worker wired to fakes, plus helpers to drop alerts in the spool."""

    def __init__(self, tmp_path, clock, backend, **config_overrides):
        self.config = make_config(tmp_path, **config_overrides)
        self.spool = Spool(self.config.spool_dir)
        self.spool.ensure()
        self.store = Store(self.config.db_path)
        self.post = FakeTelegramPost()
        self.clock = clock
        self.notifier = TelegramNotifier(
            BOT_TOKEN, "-1001", self.store, min_interval_s=0, post=self.post, sleep=lambda s: None, clock=clock
        )
        self.backend = backend
        self.worker = Worker(self.config, self.spool, self.store, backend, self.notifier, clock=clock, sleep=lambda s: None)
        self.counter = 0

    def drop(self, fixture: str, alert: dict | None = None, folder: str = "incoming") -> None:
        self.counter += 1
        target = self.spool.folder(folder) / f"20261210T000000{self.counter:06d}-test.json"
        if alert is None:
            shutil.copy(fixture_path(fixture), target)
        else:
            target.write_text(json.dumps(alert))

    def files(self, folder: str) -> list:
        return list(self.spool.folder(folder).iterdir())


def test_one_alert_one_message(tmp_path, clock):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    rig.drop("win_4625_bruteforce.json")
    assert rig.worker.run_once() == 1
    assert len(rig.post.sent) == 1
    text = rig.post.sent[0]
    assert "[MEDIUM]" in text and "T1110.001" in text and "SYNTH-WIN11" in text
    assert rig.files("incoming") == [] and rig.files("processing") == []
    assert len(rig.files("done")) == 1
    assert rig.store.usage_count() == 1


def test_storm_of_500_gives_one_llm_call_and_one_counter(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend)
    for _ in range(500):
        rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    assert len(backend.calls) == 1
    assert len(rig.post.sent) == 1  # the triage message only, so far
    assert rig.files("incoming") == []
    assert len(rig.files("done")) == 500

    clock.advance(601)  # the 10-minute window ends
    rig.worker.run_once()
    assert len(rig.post.sent) == 2
    assert "499 more time(s)" in rig.post.sent[1]
    rig.worker.run_once()
    assert len(rig.post.sent) == 2  # reported only once
    assert len(backend.calls) == 1


def test_alert_after_window_is_triaged_again(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend)
    rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    clock.advance(700)
    rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    assert len(backend.calls) == 2


def test_different_alerts_are_not_deduped(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend)
    rig.drop("win_4625_bruteforce.json")
    rig.drop("sshd_bruteforce.json")
    rig.drop("sysmon_powershell_encoded.json")
    rig.worker.run_once()
    assert len(backend.calls) == 3 and len(rig.post.sent) == 3


def test_schema_invalid_then_valid_retries_once(tmp_path, clock):
    backend = ScriptedBackend([schema_bad_result(), good_result()])
    rig = Rig(tmp_path, clock, backend)
    rig.drop("sshd_bruteforce.json")
    rig.worker.run_once()
    assert len(backend.calls) == 2
    assert backend.calls[0]["feedback"] is None
    assert "next_steps" in backend.calls[1]["feedback"]
    assert "AI triage unavailable" not in rig.post.sent[0]
    assert rig.store.usage_count() == 2  # both calls cost money


def test_schema_invalid_twice_gives_fallback(tmp_path, clock):
    backend = ScriptedBackend([schema_bad_result(), schema_bad_result()])
    rig = Rig(tmp_path, clock, backend)
    rig.drop("sshd_bruteforce.json")
    rig.worker.run_once()
    assert len(backend.calls) == 2
    assert len(rig.post.sent) == 1
    text = rig.post.sent[0]
    assert text.startswith("AI triage unavailable: ")
    assert "5712" in text and "192.168.56.10" in text


def test_llm_exception_gives_fallback(tmp_path, clock):
    backend = ScriptedBackend([RuntimeError("backend exploded")])
    rig = Rig(tmp_path, clock, backend)
    rig.drop("sshd_bruteforce.json")
    rig.worker.run_once()
    assert "AI triage unavailable" in rig.post.sent[0]
    assert len(rig.files("done")) == 1  # alert still handled, message still sent


def test_llm_error_result_gives_fallback(tmp_path, clock):
    error = LLMResult(result=None, error="cannot reach the AI API (network)", model="claude-opus-5-5")
    rig = Rig(tmp_path, clock, ScriptedBackend([error]))
    rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    assert rig.post.sent[0].startswith("AI triage unavailable: cannot reach the AI API")


def test_telegram_down_then_back(tmp_path, clock):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    rig.post.down = True
    rig.drop("win_4625_bruteforce.json")
    rig.drop("sshd_bruteforce.json")
    rig.worker.run_once()
    assert rig.post.sent == []
    assert rig.store.outbox_count() == 2
    assert len(rig.files("done")) == 2  # alerts are done; messages wait in the outbox

    rig.post.down = False
    clock.advance(400)  # past the backoff
    rig.worker.run_once()
    assert rig.store.outbox_count() == 0
    assert len(rig.post.sent) == 3
    assert "5712" in rig.post.sent[1]  # order kept
    assert "2 alert message(s) were delayed" in rig.post.sent[2]


def test_outbox_backoff_waits(tmp_path, clock):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    rig.post.down = True
    rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    rig.post.down = False
    attempts_before = len(rig.post.urls)
    rig.worker.run_once()  # no time passed: still inside the backoff
    assert len(rig.post.urls) == attempts_before


def test_budget_exhausted_gives_fallback_without_llm_call(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend, DAILY_BUDGET_USD="0.01")
    rig.store.add_usage(clock(), "earlier", "claude-opus-5-5", 1_000_000, 0, 4.0)
    rig.drop("win_4625_bruteforce.json")
    rig.worker.run_once()
    assert backend.calls == []
    assert "AI triage unavailable: daily AI budget" in rig.post.sent[0]


def test_budget_uses_real_usage(tmp_path, clock):
    backend = ScriptedBackend([good_result()])  # 1000 in / 200 out on opus = $0.008
    rig = Rig(tmp_path, clock, backend, DAILY_BUDGET_USD="0.01")
    rig.drop("win_4625_bruteforce.json")
    rig.drop("sshd_bruteforce.json")
    rig.drop("sysmon_powershell_encoded.json")
    rig.worker.run_once()
    assert len(backend.calls) == 2  # third is blocked: $0.016 >= $0.01
    assert "daily AI budget" in rig.post.sent[2]


def test_call_rate_limit(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend, LLM_CALLS_PER_HOUR="2")
    for name in ("win_4625_bruteforce.json", "sshd_bruteforce.json", "sysmon_powershell_encoded.json"):
        rig.drop(name)
    rig.worker.run_once()
    assert len(backend.calls) == 2
    assert "2/hour" in rig.post.sent[2]


def test_crash_recovery_reprocesses_processing(tmp_path, clock):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    rig.drop("win_4625_bruteforce.json", folder="processing")
    assert rig.spool.recover() == 1
    rig.worker.run_once()
    assert len(rig.post.sent) == 1
    assert rig.files("processing") == []


def test_garbage_file_goes_to_failed_and_loop_continues(tmp_path, clock):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    (rig.spool.folder("incoming") / "20261210T000000000000-garbage.json").write_text("{not json at all")
    (rig.spool.folder("incoming") / "20261210T000000000001-array.json").write_text("[1,2]")
    rig.drop("sshd_bruteforce.json")
    rig.worker.run_once()
    assert len(rig.files("failed")) == 2
    assert len(rig.files("done")) == 1
    assert len(rig.post.sent) == 1


def test_one_json_log_line_per_alert(tmp_path, clock, caplog):
    rig = Rig(tmp_path, clock, ScriptedBackend([good_result()]))
    rig.drop("win_4625_bruteforce.json")
    with caplog.at_level(logging.INFO, logger="socai"):
        rig.worker.run_once()
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith('{"alert_id"')]
    assert len(lines) == 1
    line = lines[0]
    assert line["outcome"] == "triaged"
    assert line["alert_id"] == "1765358140.100042"
    assert line["input_tokens"] == 1000 and line["output_tokens"] == 200
    assert abs(line["cost_usd"] - 0.008) < 1e-9
    assert {"parse", "llm", "send", "total"} <= set(line["timings_s"])
    # No alert body in logs.
    assert "NtLmSsp" not in caplog.text and "kali" not in caplog.text


def test_fake_backend_message_is_labelled(tmp_path, clock):
    from socai.llm.fake import FakeBackend

    rig = Rig(tmp_path, clock, FakeBackend())
    rig.drop("win_4625_failed_logon.json")
    rig.worker.run_once()
    assert rig.post.sent[0].startswith("[FAKE AI OUTPUT")
    from socai.store import utc_day

    assert rig.store.usage_count() == 1
    assert rig.store.spend_on_day(utc_day(clock())) == 0


def test_injection_fixture_runs_through(tmp_path, clock):
    backend = ScriptedBackend([good_result()])
    rig = Rig(tmp_path, clock, backend)
    alert = load_fixture("injection_in_username.json")
    rig.drop("", alert=alert)
    rig.worker.run_once()
    assert len(rig.post.sent) == 1
