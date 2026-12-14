"""Build the plain-text Telegram messages.

Plain text only (no Markdown/HTML parse mode), so text from an alert or the
AI cannot inject formatting or links into the message markup.
"""

from __future__ import annotations

import time

from socai.alert import AlertInfo
from socai.llm.base import LLMResult
from socai.llm.fake import FAKE_MODEL
from socai.store import RepeatSummary


def _alert_lines(info: AlertInfo) -> list[str]:
    """Facts taken straight from the alert (no AI)."""
    lines = [
        f"Wazuh level {info.rule_level} | agent {info.agent_name or '?'} ({info.agent_id or '?'})",
        f"Time: {info.timestamp or '?'}",
        f"Rule {info.rule_id or '?'}: {info.rule_description or 'no description'}",
    ]
    who = []
    if info.src_ip:
        who.append(f"Source IP: {info.src_ip}")
    if info.user:
        who.append(f"User: {info.user}")
    if who:
        lines.append("  ".join(who))
    if info.process_image:
        lines.append(f"Process: {info.process_image}")
    return lines


def triage_message(info: AlertInfo, llm: LLMResult, cost: float, effort: str) -> str:
    """Message for a successful AI triage."""
    result = llm.result
    assert result is not None
    lines = []
    if llm.model == FAKE_MODEL:
        lines.append("[FAKE AI OUTPUT - demo only, not a real analysis]")
    lines.append(f"[{result.suggested_severity.upper()}] AI-suggested severity")
    lines += _alert_lines(info)
    lines += ["", f"Summary: {result.summary}"]
    if result.attack_mapping:
        lines.append("ATT&CK:")
        lines += [f"- {m.technique_id} {m.name}: {m.why}" for m in result.attack_mapping]
    lines.append(f"Confidence: {result.confidence}")
    if result.evidence:
        lines.append("Evidence:")
        lines += [f"- {e.field} = {e.value}" for e in result.evidence[:8]]
    lines.append("Next steps:")
    lines += [f"{n}. {step}" for n, step in enumerate(result.next_steps, start=1)]
    if result.injection_suspected:
        lines.append("WARNING: the alert text seems to try to instruct the AI (possible prompt injection).")
    lines.append("Repeats of this alert in the next 10 min are counted and reported in one message.")
    lines.append(
        f"AI: {llm.model}"
        + (f" (effort {effort})" if llm.model.startswith("claude") else "")
        + f", {llm.input_tokens} in / {llm.output_tokens} out tokens, ${cost:.4f}"
    )
    lines.append(f"Alert id: {info.alert_id or '?'}")
    return "\n".join(lines)


def fallback_message(info: AlertInfo, reason: str) -> str:
    """Message built only from alert fields, used when AI triage is not available."""
    lines = [f"AI triage unavailable: {reason}", "[ALERT] Wazuh alert, no AI analysis"]
    lines += _alert_lines(info)
    if info.mitre_ids:
        lines.append("ATT&CK (from the Wazuh rule): " + ", ".join(info.mitre_ids))
    if info.rule_groups:
        lines.append("Groups: " + ", ".join(info.rule_groups))
    lines.append(f"Alert id: {info.alert_id or '?'}")
    lines.append("Look at this alert in the Wazuh dashboard.")
    return "\n".join(lines)


def repeat_message(summary: RepeatSummary) -> str:
    """Message for a dedup window that ended with repeats."""
    start = time.strftime("%H:%M", time.gmtime(summary.window_start))
    end = time.strftime("%H:%M", time.gmtime(summary.window_end))
    return (
        f"REPEATS: the alert below happened {summary.repeats} more time(s) between {start} and {end} UTC.\n"
        f"{summary.label}\n"
        "No new AI triage was run for these repeats."
    )


def delayed_notice(count: int) -> str:
    """Sent once the Telegram outbox is empty again after a failure."""
    return f"NOTICE: {count} alert message(s) were delayed because Telegram could not be reached. They are above."
