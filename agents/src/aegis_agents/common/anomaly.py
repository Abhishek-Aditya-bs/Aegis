"""The Anomaly contract — the only thing the classifier emits and the
only thing the proposer consumes.

Keeping it dataclass-based (not pydantic) means it's cheap to construct in
tight rule loops and trivial to JSON-serialise. ``from_dict`` / ``to_dict``
provide the wire format used by the CLI runners and the test fixtures.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Literal


AnomalyKind = Literal[
    "slow_follower",
    "lease_starvation",
    "clock_skew",
    "split_brain_risk",
    "election_churn",
    "none",
]

Severity = Literal["info", "warning", "critical"]

VALID_KINDS: tuple[str, ...] = (
    "slow_follower",
    "lease_starvation",
    "clock_skew",
    "split_brain_risk",
    "election_churn",
    "none",
)

VALID_SEVERITIES: tuple[str, ...] = ("info", "warning", "critical")


@dataclass(frozen=True)
class Anomaly:
    kind: AnomalyKind
    severity: Severity
    evidence: dict[str, Any]
    suggested_action_class: str
    observed_at: datetime
    window_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.kind not in VALID_KINDS:
            raise ValueError(f"unknown anomaly kind: {self.kind!r}")
        if self.severity not in VALID_SEVERITIES:
            raise ValueError(f"unknown severity: {self.severity!r}")
        if self.window_seconds <= 0:
            raise ValueError("window_seconds must be positive")

    @classmethod
    def healthy(cls, observed_at: datetime, window_seconds: float = 30.0) -> "Anomaly":
        return cls(
            kind="none",
            severity="info",
            evidence={},
            suggested_action_class="no_action",
            observed_at=observed_at,
            window_seconds=window_seconds,
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["observed_at"] = self.observed_at.astimezone(timezone.utc).isoformat()
        return d

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Anomaly":
        observed_at = payload["observed_at"]
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        return cls(
            kind=payload["kind"],
            severity=payload["severity"],
            evidence=dict(payload.get("evidence") or {}),
            suggested_action_class=payload["suggested_action_class"],
            observed_at=observed_at,
            window_seconds=float(payload.get("window_seconds", 30.0)),
        )
