"""Pull the fields we use out of a Wazuh alert, safely.

Alerts are untrusted input: any field may be missing, have the wrong type
or be huge. Every getter here returns a short string (or list of strings)
and never raises.

Field names follow Wazuh 4.x JSON alerts as commonly documented.
They must be checked against real alerts from the lab (see docs/ASSUMPTIONS.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MAX_FIELD = 200


def dig(data: Any, path: str) -> Any:
    """Follow a dotted path like 'rule.mitre.id'. Returns None if any step is missing."""
    current = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def text(value: Any, limit: int = MAX_FIELD) -> str:
    """Turn a value into a single-line string of at most `limit` characters."""
    if value is None or isinstance(value, (dict, list)):
        return ""
    result = " ".join(str(value).split())
    return result if len(result) <= limit else result[: limit - 3] + "..."


def text_list(value: Any, limit_items: int = 10) -> list[str]:
    """Turn a value (string or list) into a short list of short strings."""
    if isinstance(value, list):
        items = [text(v, 60) for v in value[:limit_items]]
    else:
        items = [text(value, 60)]
    return [i for i in items if i]


def first(data: dict, paths: list[str]) -> str:
    """Return the first non-empty field among several possible paths."""
    for path in paths:
        value = text(dig(data, path))
        if value and value != "-":
            return value
    return ""


SOURCE_IP_PATHS = ["data.srcip", "data.win.eventdata.ipAddress", "data.src_ip"]
USER_PATHS = [
    "data.win.eventdata.targetUserName",
    "data.dstuser",
    "data.srcuser",
    "data.win.eventdata.user",
    "data.win.eventdata.subjectUserName",
]


@dataclass
class AlertInfo:
    """The few alert fields the pipeline and messages use."""

    alert_id: str
    timestamp: str
    rule_id: str
    rule_level: int
    rule_description: str
    rule_groups: list[str] = field(default_factory=list)
    mitre_ids: list[str] = field(default_factory=list)
    agent_id: str = ""
    agent_name: str = ""
    agent_ip: str = ""
    src_ip: str = ""
    user: str = ""
    process_image: str = ""

    @property
    def dedup_key(self) -> str:
        """Alerts with the same rule, agent, source IP and user count as repeats."""
        return "|".join([self.rule_id, self.agent_id, self.src_ip, self.user.lower()])

    @property
    def label(self) -> str:
        """One short line describing the alert, for repeat summaries."""
        parts = [f"rule {self.rule_id or '?'} (level {self.rule_level})", self.rule_description or "no description"]
        parts.append(f"agent {self.agent_name or '?'} ({self.agent_id or '?'})")
        if self.src_ip:
            parts.append(f"source {self.src_ip}")
        if self.user:
            parts.append(f"user {self.user}")
        return " | ".join(parts)


def extract(alert: dict) -> AlertInfo:
    """Build an AlertInfo from a parsed alert dict. Never raises on odd input."""
    level_raw = dig(alert, "rule.level")
    try:
        level = int(level_raw)
    except (TypeError, ValueError):
        level = 0
    return AlertInfo(
        alert_id=text(alert.get("id"), 64),
        timestamp=text(alert.get("timestamp"), 64),
        rule_id=text(dig(alert, "rule.id"), 20),
        rule_level=level,
        rule_description=text(dig(alert, "rule.description")),
        rule_groups=text_list(dig(alert, "rule.groups")),
        mitre_ids=text_list(dig(alert, "rule.mitre.id")),
        agent_id=text(dig(alert, "agent.id"), 20),
        agent_name=text(dig(alert, "agent.name"), 80),
        agent_ip=text(dig(alert, "agent.ip"), 64),
        src_ip=first(alert, SOURCE_IP_PATHS),
        user=first(alert, USER_PATHS),
        process_image=text(dig(alert, "data.win.eventdata.image")),
    )
