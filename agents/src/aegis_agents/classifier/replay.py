"""Replay a JSON trace through the classifier.

Trace format (used by tests + chaos harness in M9):

    {
      "label": "slow_follower",
      "window_seconds": 30,
      "observed_at": "2026-05-26T12:00:00Z",
      "events": [{"type": "log_lag_sampled", "node": "node1", "at": "...", "follower_lags": "[...]"}, ...],
      "metrics": [{"name": "aegis_raft_log_lag", "labels": {"node": "node1", "follower": "node3"}, "value": 420.0}, ...]
    }

``label`` is used by the replay tests to score classifier accuracy.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..common.anomaly import Anomaly
from ..common.telemetry import MetricSample, RaftEventSample, TelemetryWindow
from .graph import classify_window


@dataclass
class Trace:
    label: str
    window: TelemetryWindow

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Trace":
        observed_at = _parse_dt(payload["observed_at"])
        window_seconds = float(payload.get("window_seconds", 30.0))
        window = TelemetryWindow.empty(observed_at=observed_at, window_seconds=window_seconds)

        for raw_evt in payload.get("events") or []:
            window.events.append(_event_from_dict(raw_evt))
        for raw_met in payload.get("metrics") or []:
            window.metrics.append(_metric_from_dict(raw_met, observed_at))

        return cls(label=payload["label"], window=window)

    @classmethod
    def from_file(cls, path: str | Path) -> "Trace":
        return cls.from_dict(json.loads(Path(path).read_text()))


def replay_trace(trace: Trace) -> Anomaly:
    return classify_window(trace.window)


def _event_from_dict(payload: dict[str, Any]) -> RaftEventSample:
    at = _parse_dt(payload.get("at"))
    fields = {k: str(v) for k, v in payload.items() if k != "at"}
    return RaftEventSample(
        type=str(payload["type"]),
        node=str(payload.get("node", "")),
        at=at,
        fields=fields,
    )


def _metric_from_dict(payload: dict[str, Any], default_at: datetime) -> MetricSample:
    labels = {str(k): str(v) for k, v in (payload.get("labels") or {}).items()}
    return MetricSample(
        name=str(payload["name"]),
        labels=labels,
        value=float(payload["value"]),
        at=_parse_dt(payload.get("at"), default_at),
    )


def _parse_dt(value, default: datetime | None = None) -> datetime:
    if value is None:
        return default or datetime.now(tz=timezone.utc)
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
