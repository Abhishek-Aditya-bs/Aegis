"""Shared test fixtures + helpers."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aegis_agents.common.anomaly import Anomaly
from aegis_agents.common.telemetry import MetricSample, RaftEventSample, TelemetryWindow

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def utc(year=2026, month=5, day=26, hour=12, minute=0, second=0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


@pytest.fixture
def fixture_dir() -> Path:
    return FIXTURE_DIR


@pytest.fixture
def window(observed=utc(second=30)) -> TelemetryWindow:
    return TelemetryWindow.empty(observed_at=observed, window_seconds=30)


def mk_event(*, type_: str, node: str, at: datetime | None = None, **fields) -> RaftEventSample:
    if at is None:
        at = utc(second=10)
    full = {"type": type_, "node": node, "at": at.isoformat()}
    full.update({k: str(v) for k, v in fields.items()})
    return RaftEventSample(type=type_, node=node, at=at, fields=full)


def mk_metric(*, name: str, value: float, at: datetime | None = None, **labels) -> MetricSample:
    if at is None:
        at = utc(second=20)
    return MetricSample(name=name, labels={k: str(v) for k, v in labels.items()}, value=value, at=at)


def mk_anomaly(kind: str = "slow_follower", severity: str = "warning",
               evidence: dict | None = None,
               suggested: str = "raise_heartbeat_interval",
               observed: datetime | None = None,
               window_seconds: float = 30.0) -> Anomaly:
    return Anomaly(
        kind=kind,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        evidence=evidence or {"follower": "node3", "max_lag": 420.0},
        suggested_action_class=suggested,
        observed_at=observed or utc(second=30),
        window_seconds=window_seconds,
    )
