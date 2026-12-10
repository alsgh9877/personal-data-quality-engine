"""Data models for Personal Data Quality & Reconciliation Engine.

Strictly read-only: issues are emitted as reviewable candidates with raw evidence,
never as automatic mutations to underlying ledgers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    HIGH = "high"
    MID = "mid"
    LOW = "low"


class ObservationState(str, Enum):
    VALID = "VALID"
    ACTUAL_ZERO = "ACTUAL_ZERO"
    UNCOLLECTED = "UNCOLLECTED"
    MISSING = "MISSING"
    ERROR = "ERROR"
    PARTIAL_WEAR = "PARTIAL_WEAR"
    COLLECTION_FAILED = "COLLECTION_FAILED"


class FreshnessState(str, Enum):
    FRESH = "FRESH"
    DELAYED = "DELAYED"
    STALE = "STALE"
    NEVER_SYNCED = "NEVER_SYNCED"
    FUTURE_TIMESTAMP_ANOMALY = "FUTURE_TIMESTAMP_ANOMALY"
    AUTH_OR_CONFIG_PENDING = "AUTH_OR_CONFIG_PENDING"
    COLLECTION_FAILED = "COLLECTION_FAILED"


@dataclass(frozen=True)
class NormalizedTimestamp:
    raw_timestamp: Any
    raw_timezone: str | None
    kst_iso: str | None
    kst_date: str | None
    timezone_assumed: bool = False
    offset_shifted_date: bool = False
    parse_error: bool = False
    error_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RawEvidence:
    source: str
    record_id: str | None
    raw_timestamp: Any = None
    raw_timezone: str | None = None
    kst_iso: str | None = None
    summary: str = ""
    raw_fields: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class IssueCandidate:
    issue_id: str
    category: str
    severity: Severity
    title: str
    description: str
    affected_date: str | None
    sources: list[str]
    confidence: float
    recommended_action: str
    raw_evidence: list[RawEvidence]
    auto_applied: bool = False
    status: str = "candidate_review"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass(frozen=True)
class MetricObservation:
    date: str
    metric: str
    state: ObservationState
    value: float | None
    source: str
    reason: str
    raw_timestamp: Any = None
    kst_iso: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d


@dataclass(frozen=True)
class SourceFreshness:
    source_id: str
    source_name: str
    state: FreshnessState
    last_synced_kst: str | None
    raw_last_synced: Any
    lag_hours: float | None
    fresh_threshold_hours: float
    stale_threshold_hours: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d
