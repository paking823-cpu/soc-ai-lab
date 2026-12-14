"""Command line: `socai worker`, `socai triage-file`, `socai telegram-test`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from socai.alert import extract
from socai.config import Config, ConfigError
from socai.llm import get_backend
from socai.notify.telegram import PrintNotifier, TelegramNotifier
from socai.spool import Spool
from socai.store import Store
from socai.worker import Outcome, Pipeline, Worker


def setup_logging() -> None:
    """INFO lines to stderr. Alert bodies and secrets are never logged."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # Keep HTTP libraries quiet: their debug lines can include URLs with the bot token.
    for noisy in ("urllib3", "httpx", "httpx2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def make_telegram(config: Config, store: Store) -> TelegramNotifier:
    return TelegramNotifier(
        config.telegram_bot_token, config.telegram_chat_id, store, min_interval_s=config.telegram_min_interval_s
    )


def cmd_worker(args: argparse.Namespace) -> int:
    config = Config.from_env(require_telegram=True)
    store = Store(config.db_path)
    spool = Spool(config.spool_dir)
    worker = Worker(config, spool, store, get_backend(config), make_telegram(config, store))
    if args.once:
        spool.recover()
        count = worker.run_once()
        print(f"processed {count} file(s)")
        return 0
    worker.run_forever()
    return 0


def cmd_triage_file(args: argparse.Namespace) -> int:
    """Run the pipeline on one alert file (no spool, no dedup)."""
    config = Config.from_env(require_telegram=False)
    try:
        alert = json.loads(Path(args.alert_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"cannot read alert file: {type(e).__name__}", file=sys.stderr)
        return 2
    if not isinstance(alert, dict):
        print("alert file is not a JSON object", file=sys.stderr)
        return 2
    store = Store(config.db_path)
    pipeline = Pipeline(config, store, get_backend(config))
    info = extract(alert)
    outcome = Outcome(alert_id=info.alert_id, file=Path(args.alert_file).name)
    text = pipeline.build_message(alert, info, outcome)
    if args.print or not config.telegram_configured:
        PrintNotifier().send(text)
    else:
        sent = make_telegram(config, store).send(text)
        print("sent" if sent else "Telegram failed: message queued in the outbox")
    logging.getLogger("socai.cli").info(outcome.log_line())
    return 0


def cmd_telegram_test(args: argparse.Namespace) -> int:
    config = Config.from_env(require_telegram=True)
    notifier = make_telegram(config, Store(config.db_path))
    ok = notifier.send_now("socai telegram test: if you can read this, the bot and chat id work.")
    print("Telegram test message sent" if ok else "Telegram test FAILED (see log line above)")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="socai", description="AI triage of Wazuh alerts")
    sub = parser.add_subparsers(dest="command", required=True)

    worker = sub.add_parser("worker", help="process the spool (runs forever unless --once)")
    worker.add_argument("--once", action="store_true", help="process what is there now, then exit")
    worker.set_defaults(func=cmd_worker)

    triage = sub.add_parser("triage-file", help="triage one alert JSON file")
    triage.add_argument("alert_file")
    triage.add_argument("--print", action="store_true", help="print the message instead of sending it")
    triage.set_defaults(func=cmd_triage_file)

    test = sub.add_parser("telegram-test", help="send one test message")
    test.set_defaults(func=cmd_telegram_test)

    args = parser.parse_args(argv)
    setup_logging()
    try:
        return args.func(args)
    except ConfigError as e:
        print(str(e), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
