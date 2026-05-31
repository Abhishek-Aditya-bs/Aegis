"""Telemetry sample records.

Two delivery vectors come out of the telemetry pipeline:

1. **Redis Streams** events — sealed `RaftEvent` hierarchy serialised as
   flat field maps by :class:`RedisRaftEventPublisher` on the Java side.
2. **Prometheus scrape** — `/actuator/prometheus` exposes Micrometer-backed
   gauges + counters + summaries.

We model both as immutable records and pile them into a
:class:`TelemetryWindow` for the classifier to reason over.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable


@dataclass(frozen=True)
class RaftEventSample:
    """One Redis Streams entry, parsed.

    ``type`` is the event tag set by the Java side
    (``leader_changed`` / ``term_changed`` / ``role_changed`` /
    ``log_lag_sampled`` / ``snapshot_installed``).
    """
    type: str
    node: str
    at: datetime
    fields: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_stream_fields(cls, payload: dict[str, str]) -> "RaftEventSample":
        try:
            event_type = payload["type"]
            node = payload["node"]
            at = datetime.fromisoformat(payload["at"].replace("Z", "+00:00"))
        except KeyError as e:
            raise ValueError(f"missing required field: {e!s}") from e
        # ``fields`` carries everything; cheaper than splitting per type.
        return cls(type=event_type, node=node, at=at, fields=dict(payload))


@dataclass(frozen=True)
class MetricSample:
    """One Prometheus scrape line for a single metric+label set."""
    name: str
    labels: dict[str, str]
    value: float
    at: datetime

    def label(self, key: str) -> str | None:
        return self.labels.get(key)


@dataclass
class TelemetryWindow:
    """A bounded buffer of events + metric samples for one classification pass.

    The classifier never operates on a single event in isolation — it needs
    the rate of expirations, the spread of follower lags, the leader-change
    cardinality across a window. So everything funnels through here.
    """
    started_at: datetime
    ended_at: datetime
    events: list[RaftEventSample] = field(default_factory=list)
    metrics: list[MetricSample] = field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (self.ended_at - self.started_at).total_seconds())

    def events_of(self, kind: str) -> list[RaftEventSample]:
        return [e for e in self.events if e.type == kind]

    def metrics_named(self, name: str) -> list[MetricSample]:
        return [m for m in self.metrics if m.name == name]

    def nodes(self) -> set[str]:
        """All node ids observed in either events or metrics."""
        seen: set[str] = {e.node for e in self.events}
        for m in self.metrics:
            n = m.labels.get("node")
            if n:
                seen.add(n)
        return seen

    @classmethod
    def empty(cls, observed_at: datetime, window_seconds: float = 30.0) -> "TelemetryWindow":
        """A window of length ``window_seconds`` ending at ``observed_at``."""
        from datetime import timedelta
        return cls(
            started_at=observed_at - timedelta(seconds=window_seconds),
            ended_at=observed_at,
        )

    def extend(self, events: Iterable[RaftEventSample] = (), metrics: Iterable[MetricSample] = ()) -> None:
        for e in events:
            self.events.append(e)
        for m in metrics:
            self.metrics.append(m)


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)
