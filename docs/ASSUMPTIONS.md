# Assumptions (Milestone 1)

Everything here was built and tested offline on a Mac, with mocks. Nothing
was run against a real Wazuh manager, the Claude API, Ollama or Telegram.

## Wazuh

1. integratord calls `/var/ossec/integrations/custom-ai-triage <alert_file> [api_key] [hook_url]`.
   Only argv[1] is used. The alert file is JSON because of `<alert_format>json</alert_format>`.
2. `<level>10</level>` in the integration block means level 10 **and above**.
3. integratord runs as user `wazuh` (older versions: `ossec`) and passes no
   custom environment, so the script uses the default spool `/var/spool/soc-ai`.
4. Wazuh's bundled Python is at `/var/ossec/framework/python/bin/python3`.
   The wrapper falls back to `python3` from PATH.
5. Alert field names: `id`, `timestamp`, `rule.{id,level,description,groups,mitre.id}`,
   `agent.{id,name,ip}`, `data.srcip`, `data.srcuser`, `data.dstuser`,
   `data.win.eventdata.{ipAddress,targetUserName,image,...}`. Taken from
   Wazuh 4.x documentation as remembered, not from your alerts.
6. Rule ids in the fixtures (60122, 60204, 5712, 92057) are typical Wazuh 4.x
   ids. 92057 is made up for the Sysmon sample. All fixtures are synthetic.
7. Windows failed logons arrive as event 4625 with `ipAddress` and `targetUserName`.

## Claude API (from the bundled claude-api skill docs, SDK anthropic 2.18.0)

8. Calls use `client.beta.messages.create` (beta, because `fallbacks` is a
   beta parameter) with `output_config={"effort": ..., "format": {"type": "json_schema", "schema": ...}}`.
   The docs recommend `messages.parse()`; I used `create` + our own Pydantic
   check instead, because in this SDK version `parse()` validates the text
   **before** returning, so a cut-off (`max_tokens`) or refused answer would
   raise a validation error before `stop_reason` could be checked. The docs
   list `output_config.format` as the canonical alternative, so this follows the docs.
9. The schema is passed through `anthropic.transform_schema(TriageResult)`.
   It moves constraints the API does not support (the technique-id `pattern`,
   `maxItems: 6`) into descriptions; Pydantic enforces them after the reply.
   A reply breaking them triggers the one retry.
10. Fallbacks: `betas=["server-side-fallback-2026-07-01"]` + `fallbacks="default"`,
    on by default (env `LLM_FALLBACKS=false` turns them off), never for models
    whose id contains `haiku` (no server-side fallback for Haiku 5.5).
    The README shows `"default"` with this header; I assumed it applies to Opus 5.5 too.
11. Thinking is not set (always on for Opus 5.5). Effort default `low`.
    `max_tokens` default 8000 to leave room for thinking plus the JSON;
    not tuned with real calls.
12. Timeout 60 s on the client, `max_retries=2` (SDK default). No retry loop
    around the SDK. The one "retry with the validation error" is a new
    request with new content, not a transport retry.
13. A refusal, `max_tokens`, or any other stop reason except `end_turn` is an
    LLM failure (fallback message). Tokens of a refused call are still
    counted toward cost.
14. Prices per 1M tokens (input/output): opus-5-5 $4/$20, sonnet-5-5 $2/$10,
    haiku-5-5 $0.10/$0.50. Any other Claude model id (for example a fallback
    model reported in `response.model`) is priced at $4/$20 to be safe.
    Cost uses `usage.input_tokens` / `usage.output_tokens` only; cache tokens
    and per-model fallback billing (`usage.iterations`) are ignored.
15. The budget check happens before a call, so the last call of the day can
    go slightly over the budget.

## Ollama

16. `POST {OLLAMA_HOST}/api/chat` with `stream: false` and `format` = the full
    Pydantic JSON schema (with `$defs`/`$ref`). Assumed your Ollama version
    accepts a JSON schema in `format`. Token counts come from
    `prompt_eval_count` / `eval_count`. Cost is 0.

## Behaviour choices

17. **Dedup / storm policy.** Key = rule id + agent id + source IP + user
    (lower case). The first alert is triaged and sent at once. Repeats within
    10 minutes are only counted. When the window ends, ONE "REPEATS" message
    reports the count. So a storm gives 2 messages (triage + count), not 1:
    the first one is not held back for 10 minutes. A repeat after the window
    starts a new window and a new triage.
18. The call-rate limit is a token bucket (default 60 calls/hour, refills
    smoothly). The schema retry also uses AI budget but does not take a
    second bucket token.
19. Budget day = UTC day.
20. If Telegram fails, the alert still counts as done; the message waits in
    the SQLite outbox. Backoff 5 s, 10 s, 20 s ... max 5 min. New messages
    queue behind old ones to keep order. The "delayed" notice counts messages
    (a long message split into parts counts once).
21. Telegram length is counted in UTF-16 units (emoji count 2). A message is
    split on line breaks into at most 4 parts of 4096; beyond that it is cut.
22. Telegram 429 (rate limit) is treated like any other failure: outbox.
23. `triage-file` skips dedup (it is for one-off checks and demos). It still
    respects the budget and records usage in the DB at `SOC_AI_DB_PATH`.
24. `done/` files are pruned after 7 days (`DONE_RETENTION_DAYS`); `failed/`
    is never pruned.
25. Logs: one JSON line per alert with alert id, outcome, tokens, cost and
    stage timings. Errors are logged by class name only, because exception
    texts can contain URLs (with the bot token) or alert content.
26. The alert sent to the AI has every string cut to 2000 characters and the
    whole JSON cut to 20000 characters. `<` and `>` are written as `<` /
    `>` so alert text cannot fake the end marker.
27. `LLM_BACKEND=fake` exists for demos and tests. It is not listed in error
    messages, and its messages start with `[FAKE AI OUTPUT`.
28. The worker is single-threaded. Alerts are handled one at a time, oldest first.

## Data that leaves the lab

29. With `LLM_BACKEND=claude`, the (size-capped) alert JSON is sent to the
    Claude API: host names, user names, IPs, command lines. Telegram gets the
    message text (alert facts and the AI summary). With Ollama on the lab
    network, only Telegram traffic leaves.
