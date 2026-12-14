# SOC AI Lab: AI triage for Wazuh alerts

Wazuh alerts of level 10 and above get a short AI triage (summary, MITRE ATT&CK
mapping, severity, next steps) and land in a Telegram chat. If the AI is
down, over budget or gives a bad answer, you still get the alert facts.

Status: Milestone 1. Built and tested offline with mocks (96 tests). Not yet run in a live lab.

## Features

- **AI triage** with Claude (Anthropic API) or a local Ollama model, checked against a strict schema, with one retry.
- **Always a message:** a plain fallback with the alert facts if the AI fails, times out or is over budget.
- **Noise control:** de-duplication, a per-hour call limit and a daily dollar budget, stored in SQLite.
- **Outbox:** messages wait and resend if Telegram is down.
- **Prompt-injection aware:** alert text is treated as untrusted data, with a test fixture for it.
- **Thin Wazuh hook:** the integration script only copies the alert and exits, so Wazuh is never slowed down.

## Tech stack

Python 3.12, `anthropic`, `pydantic`, `requests`, SQLite, systemd, Wazuh `integratord`, Telegram Bot API, pytest.

## Sample message (fake AI backend)

```
[FAKE AI OUTPUT - demo only, not a real analysis]
[MEDIUM] AI-suggested severity
Wazuh level 10 | agent SYNTH-WIN11 (002)
Rule 60204: Multiple Windows Logon Failures
Source IP: 192.168.56.10  User: administrator

Summary: FAKE BACKEND OUTPUT for demos and tests.
ATT&CK:
- T1110.001 Brute Force: Password Guessing
Confidence: low
Next steps:
1. This is demo output. Configure a real backend (claude or ollama).
AI: fake, 0 in / 0 out tokens, $0.0000
```

## Architecture

```
Kali (attacker) --> Win11 (Wazuh agent + Sysmon)
                         |
                         v
                  Wazuh manager
                         | integratord, per alert with level >= 10
                         v
   /var/ossec/integrations/custom-ai-triage   (thin, stdlib only:
                         |                     copy alert JSON, exit 0)
                         v
   /var/spool/soc-ai/incoming/*.json
                         |
                         v
   soc-ai-worker.service (user soc-ai, /opt/soc-ai/.venv, env /etc/soc-ai/env)
     dedup + rate limit + daily budget   (SQLite /var/lib/soc-ai/state.db)
        -> AI triage (Claude or Ollama), schema check, 1 retry
        -> fallback text if anything fails
        -> Telegram (outbox if Telegram is down)
```

## Local quick start (no keys, no network)

```bash
git clone https://github.com/paking823-cpu/soc-ai-lab.git
cd soc-ai-lab
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python anthropic pydantic requests pytest
uv pip install --python .venv/bin/python -e .
.venv/bin/pytest -q

# Demo with the fake AI (output is labelled FAKE):
SOC_AI_SPOOL_DIR=/tmp/socai-demo/spool SOC_AI_DB_PATH=/tmp/socai-demo/state.db LLM_BACKEND=fake \
  .venv/bin/socai triage-file tests/fixtures/alerts/win_4625_bruteforce.json --print
```

Commands:
- `socai worker [--once]` runs the service loop (or one pass).
- `socai triage-file <alert.json> [--print]` triages one file and prints the
  message (it prints anyway when Telegram is not configured).
- `socai telegram-test` sends one test message.

Settings: see `.env.example`. Missing settings stop the program with a
message naming them.

## Lab install and test

- Install on the manager: `deploy/install.md`
- Test plan: `docs/LAB-TEST-M1.md`
- What was assumed: `docs/ASSUMPTIONS.md`

## Data that leaves the lab

- Claude backend: the alert JSON (size-capped) goes to the Claude API. It
  contains host names, user names, IP addresses and command lines.
- Telegram: every message (alert facts and AI summary) goes to Telegram's servers.
- Ollama backend on the lab network: only Telegram traffic leaves.
- API key and bot token stay in `/etc/soc-ai/env` (root, mode 600) and are
  never logged.

## Limits

- The AI can be wrong. Treat its severity and steps as suggestions.
- Alert text is attacker-controlled. The prompt marks it as untrusted and
  escapes the markers, but prompt injection is not solved; a later milestone
  tests it (`tests/fixtures/alerts/injection_in_username.json`).
- Field names and rule ids come from documentation, not your alerts. Check them.
- A storm gives two messages (first triage, then one repeat count after
  10 minutes), not one.
- One worker, one alert at a time. Fine for a lab, not for production volume.
- Daily budget is checked before each call, so it can go slightly over.

## Licence

[MIT](LICENSE)
