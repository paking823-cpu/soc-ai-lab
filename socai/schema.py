"""The shape every AI answer must have. Anything else is rejected."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AttackMapping(BaseModel):
    """One MITRE ATT&CK technique the AI thinks fits the alert."""

    model_config = ConfigDict(extra="forbid")

    technique_id: str = Field(pattern=r"^T\d{4}(\.\d{3})?$", description="e.g. T1110 or T1110.001")
    name: str
    why: str


class Evidence(BaseModel):
    """One alert field the AI used, with its value."""

    model_config = ConfigDict(extra="forbid")

    field: str
    value: str


class TriageResult(BaseModel):
    """The AI's triage of one alert."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    attack_mapping: list[AttackMapping]
    suggested_severity: Literal["low", "medium", "high", "critical"]
    confidence: Literal["low", "medium", "high"]
    evidence: list[Evidence]
    next_steps: list[str] = Field(min_length=1, max_length=6)
    injection_suspected: bool
