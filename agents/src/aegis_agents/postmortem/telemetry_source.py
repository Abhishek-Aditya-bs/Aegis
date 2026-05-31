"""Telemetry adapters consumed by the postmortem tools.

The drafter must work in three modes:

1. **Online.** Tail Redis Streams + scrape Prometheus history. This is what
   the live demo uses.
2. **Replay.** Load a canned trace file (the same format M9's chaos harness
   writes) and answer queries from it. Tests + the offline drafting flow
   share this path.
3. **Hybrid.** Replay events from a file but augment with a cached
   :class:`TelemetryWindow` produced by the classifier.

Keeping the contract narrow (only :class:`TelemetrySource`) means the tool
functions never have to know which path supplied the data.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Protocol

from ..common.prometheus import parse_exposition
from ..common.telemetry import MetricSample, RaftEventSample, TelemetryWindow


class TelemetrySource(Protocol):
    """Narrow contract: enough for the four bounded tools to answer.

    Implementations are expected to be cheap to call repeatedly — the
    drafter and the Anthropic tool-use loop both make multiple tool
    invocations.
    """

    def events_between(self, start: datetime, end: datetime) -> list[RaftEventSample]:
        ...

    def metric_samples(self, name: str, start: datetime, end: datetime) -> list[MetricSample]:
        ...

    def historical_incidents(self) -> list[dict]:
        ...


@dataclass
class CannedTelemetrySource:
    """Replay source backed by an in-memory event + metric buffer.

    Two construction paths:
      - ``from_trace_file`` reads the same JSON format that
        :mod:`aegis_agents.classifier.replay` uses; convenient for tests.
      - direct construction is what the drafter uses when given a
        :class:`TelemetryWindow` straight from the classifier.

    The ``historical`` field is a small canned catalogue of past
    incidents — without a real embeddings store, this is the simplest
    thing that makes ``find_similar_past_incident`` non-trivial.
    """
    events: list[RaftEventSample] = field(default_factory=list)
    metrics: list[MetricSample] = field(default_factory=list)
    historical: list[dict] = field(default_factory=list)

    @classmethod
    def from_window(cls, window: TelemetryWindow,
                    historical: Iterable[dict] | None = None) -> "CannedTelemetrySource":
        return cls(events=list(window.events), metrics=list(window.metrics),
                   historical=list(historical or _default_history()))

    @classmethod
    def from_trace_file(cls, path: str | Path,
                        historical: Iterable[dict] | None = None) -> "CannedTelemetrySource":
        payload = json.loads(Path(path).read_text())
        observed_at = _parse_dt(payload["observed_at"])
        window = TelemetryWindow.empty(observed_at=observed_at,
                                       window_seconds=float(payload.get("window_seconds", 30.0)))
        for raw in payload.get("events", []) or []:
            at = _parse_dt(raw.get("at"), observed_at)
            fields = {str(k): str(v) for k, v in raw.items() if k != "at"}
            window.events.append(RaftEventSample(type=str(raw["type"]),
                                                  node=str(raw.get("node", "")),
                                                  at=at, fields=fields))
        for raw in payload.get("metrics", []) or []:
            labels = {str(k): str(v) for k, v in (raw.get("labels") or {}).items()}
            window.metrics.append(MetricSample(name=str(raw["name"]),
                                                labels=labels, value=float(raw["value"]),
                                                at=_parse_dt(raw.get("at"), observed_at)))
        return cls.from_window(window, historical=historical)

    def events_between(self, start: datetime, end: datetime) -> list[RaftEventSample]:
        return sorted([e for e in self.events if start <= e.at <= end], key=lambda e: e.at)

    def metric_samples(self, name: str, start: datetime, end: datetime) -> list[MetricSample]:
        return [m for m in self.metrics if m.name == name and start <= m.at <= end]

    def historical_incidents(self) -> list[dict]:
        # If no catalogue was supplied, fall back to the built-in defaults so
        # ``find_similar_past_incident`` is non-trivial out of the box.
        return list(self.historical) if self.historical else _default_history()


@dataclass
class RedisTelemetrySource:
    """Online source backed by Redis Streams ``XRANGE``.

    Reads are bounded to the time-range requested by the tool, so a large
    backlog doesn't cause the agent to drag entire stream history into
    context. Prometheus history is optional; if a list of scrape URLs is
    given they're fetched on demand and parsed into metric samples.
    """
    client: object
    stream_key: str = "aegis.events"
    prometheus_urls: list[str] = field(default_factory=list)
    historical: list[dict] = field(default_factory=list)
    http_get: object | None = None

    def events_between(self, start: datetime, end: datetime) -> list[RaftEventSample]:
        min_id = _ts_to_stream_id(start)
        max_id = _ts_to_stream_id(end, end_of_ms=True)
        try:
            entries = self.client.xrange(self.stream_key, min=min_id, max=max_id)
        except Exception:
            return []
        out: list[RaftEventSample] = []
        for entry_id, fields in entries:
            decoded = {_dec(k): _dec(v) for k, v in fields.items()}
            try:
                out.append(RaftEventSample.from_stream_fields(decoded))
            except ValueError:
                continue
        return sorted(out, key=lambda e: e.at)

    def metric_samples(self, name: str, start: datetime, end: datetime) -> list[MetricSample]:
        if not self.prometheus_urls:
            return []
        observed = datetime.now(tz=timezone.utc)
        out: list[MetricSample] = []
        for url in self.prometheus_urls:
            try:
                text = _http_get_text(url, self.http_get)
            except Exception:
                continue
            samples = parse_exposition(text, observed_at=observed,
                                       default_labels={"prometheus_url": url})
            out.extend(s for s in samples if s.name == name)
        return out

    def historical_incidents(self) -> list[dict]:
        return list(self.historical) if self.historical else _default_history()


def _default_history() -> list[dict]:
    """The smallest catalogue that lets ``find_similar_past_incident`` be
    non-trivial. Add real entries when the demo accumulates them.
    """
    return [
        {
            "id": "INC-2026-03-14",
            "kind": "slow_follower",
            "summary": "GCP egress regression caused follower2 to lag 5 minutes; "
                        "mitigated by raising heartbeat interval 50→100ms.",
            "remediation": "Doubled raft.heartbeat-interval-ms + tagged the GCP "
                            "region issue in the operator runbook.",
        },
        {
            "id": "INC-2026-04-02",
            "kind": "lease_starvation",
            "summary": "Tick scheduler starvation on a busy host caused 60s of "
                        "false lease expirations across all 5 nodes.",
            "remediation": "Pinned tick scheduler to a dedicated thread; "
                            "lease default TTL doubled.",
        },
        {
            "id": "INC-2026-04-19",
            "kind": "election_churn",
            "summary": "Two nodes saw 8 term changes in 90s due to a flapping "
                        "rack switch.",
            "remediation": "Election timeout widened; switch firmware update from "
                            "the network team.",
        },
        {
            "id": "INC-2026-05-07",
            "kind": "split_brain_risk",
            "summary": "Two leaders observed for 4s after a partition healed; "
                        "old leader's term was lower so it stepped down cleanly.",
            "remediation": "No code change; confirmed bench math showed expected "
                            "behaviour under a partition heal.",
        },
    ]


def _parse_dt(value, default: datetime | None = None) -> datetime:
    if value is None:
        return default or datetime.now(tz=timezone.utc)
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _ts_to_stream_id(ts: datetime, *, end_of_ms: bool = False) -> str:
    ms = int(ts.astimezone(timezone.utc).timestamp() * 1000)
    return f"{ms}-{'9999' if end_of_ms else '0'}"


def _dec(v) -> str:
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def _http_get_text(url: str, http_get) -> str:
    if http_get is None:
        import requests
        r = requests.get(url, timeout=5.0)
        r.raise_for_status()
        return r.text
    response = http_get(url, 5.0)
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    return getattr(response, "text", "") or ""
