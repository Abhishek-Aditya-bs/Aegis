"""Target-metric extraction from a telemetry capture (M11).

The verifier replays the *exact* chaos trace that triggered an anomaly under
two configs (current vs proposed) in a throwaway sandbox, captures telemetry,
and compares the same handful of numbers before and after. This module is the
"same handful of numbers" — pure functions over a
:class:`~aegis_agents.common.telemetry.TelemetryWindow` (the same shape the M6
classifier already consumes from the chaos fixtures / Prometheus scrape).

The four target metrics (one per failure family the proposer tunes for):

``follower_lag_recovery_ms``
    How long the worst follower's log lag stays above a recovery threshold
    inside the window. A heartbeat / rpc-timeout bump should *shorten* this.
    Computed from the timestamped ``log_lag_sampled`` events (preferred) or,
    failing that, from the worst ``aegis_raft_log_lag`` gauge as a coarse
    "still lagging across the whole window" proxy.

``spurious_election_count``
    Term changes + leader changes in the window — the churn signature. A
    widened election timeout should *reduce* this.

``client_p99_ms``
    Worst observed ``aegis_client_request_p99_ms`` (or the Micrometer
    ``..._seconds`` summary quantile, converted to ms). Lower is better.

``lease_expirations``
    Peak ``aegis_lease_expirations_total`` across nodes (counters are
    per-replica and deterministic — take the max, mirroring the classifier's
    ``_max_counter``). Lower is better.

Every function returns a plain ``float`` so the verifier can diff them
arithmetically and the PR body can print them. ``LOWER_IS_BETTER`` records the
polarity of each metric so the improvement rule stays data-driven.
"""
from __future__ import annotations

import json

from ..common.telemetry import TelemetryWindow


# The capture the sandbox runners hand back *is* a TelemetryWindow — same record
# type the classifier consumes, so the verifier reuses the existing parsing.
TelemetryCapture = TelemetryWindow


#: Metric id -> polarity. ``True`` means a smaller value is healthier; the
#: verifier uses this to decide which direction counts as an improvement.
LOWER_IS_BETTER: dict[str, bool] = {
    "follower_lag_recovery_ms": True,
    "spurious_election_count": True,
    "client_p99_ms": True,
    "lease_expirations": True,
}

#: Stable, ordered list of the metric ids this module extracts.
METRIC_NAMES: tuple[str, ...] = tuple(LOWER_IS_BETTER.keys())

#: A follower at or below this many log entries behind is considered "recovered"
#: for the purpose of lag-recovery timing. Matches the classifier's warning
#: floor (``RuleConfig.slow_follower_lag_warning``) so the two agree on what
#: "lagging" means.
LAG_RECOVERY_THRESHOLD: float = 50.0


def _lag_from_event_entries(raw: str | None) -> float:
    """Worst lag in a ``log_lag_sampled`` event's ``follower_lags`` JSON blob."""
    if not raw:
        return 0.0
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError):
        return 0.0
    worst = 0.0
    for entry in entries or []:
        try:
            worst = max(worst, float(entry.get("lag") or 0))
        except (TypeError, ValueError):
            continue
    return worst


def follower_lag_recovery_ms(capture: TelemetryCapture,
                             *, threshold: float = LAG_RECOVERY_THRESHOLD) -> float:
    """Milliseconds the worst follower lag stays above ``threshold`` in-window.

    Preferred signal: the span between the first and last ``log_lag_sampled``
    event whose worst per-follower lag is above ``threshold`` — i.e. how long
    the cluster was visibly behind. If only Prometheus gauges are present (no
    timestamped lag events), fall back to "is the worst gauge still above
    threshold?": if so the lag persisted for (at least) the whole window, which
    we report as the full window duration; otherwise 0.
    """
    lagging_ats = []
    for ev in capture.events_of("log_lag_sampled"):
        if _lag_from_event_entries(ev.fields.get("follower_lags")) > threshold:
            lagging_ats.append(ev.at)

    if lagging_ats:
        span_s = (max(lagging_ats) - min(lagging_ats)).total_seconds()
        if span_s > 0:
            return span_s * 1000.0
        # A single lagging sample: the lag was present but we can't time its
        # span from one point — attribute one inter-sample gap if we can infer
        # one, else fall through to the gauge proxy below.
        all_ats = sorted(e.at for e in capture.events_of("log_lag_sampled"))
        if len(all_ats) >= 2:
            gaps = [(b - a).total_seconds() for a, b in zip(all_ats, all_ats[1:])]
            gap = min(g for g in gaps if g > 0) if any(g > 0 for g in gaps) else 0.0
            return gap * 1000.0
        # Single sample, no cadence: report the whole window as "still lagging".
        return max(capture.duration_seconds, 0.0) * 1000.0

    # No timestamped lagging events — fall back to the gauge.
    worst_gauge = 0.0
    for m in capture.metrics_named("aegis_raft_log_lag"):
        worst_gauge = max(worst_gauge, m.value)
    if worst_gauge > threshold:
        return max(capture.duration_seconds, 0.0) * 1000.0
    return 0.0


def spurious_election_count(capture: TelemetryCapture) -> float:
    """Term changes + leader changes in the window — the churn signature."""
    term_changes = len(capture.events_of("term_changed"))
    leader_changes = len(capture.events_of("leader_changed"))
    return float(term_changes + leader_changes)


def _quantile_to_ms(sample_value: float, metric_name: str) -> float:
    """Micrometer summaries export latency in *seconds*; ms metrics in ms.

    If the metric name carries ``_seconds`` we convert; an explicit ``_ms``
    name (or no unit) is taken as already-milliseconds."""
    if metric_name.endswith("_seconds") or "_seconds" in metric_name:
        return sample_value * 1000.0
    return sample_value


def client_p99_ms(capture: TelemetryCapture) -> float:
    """Worst observed client request p99 latency, in milliseconds.

    Accepts either a direct ``aegis_client_request_p99_ms`` gauge or a
    Micrometer summary quantile line (``..._seconds{quantile="0.99"}``)."""
    worst = 0.0
    seen = False
    for name in ("aegis_client_request_p99_ms", "aegis_client_request_p99",
                 "client_request_p99_ms"):
        for m in capture.metrics_named(name):
            worst = max(worst, _quantile_to_ms(m.value, name))
            seen = True
    # Micrometer summary quantile form, e.g.
    #   aegis_client_request_seconds{quantile="0.99"} 0.012
    for name in ("aegis_client_request_seconds", "aegis_client_request_duration_seconds"):
        for m in capture.metrics_named(name):
            if m.labels.get("quantile") in ("0.99", "0.990"):
                worst = max(worst, _quantile_to_ms(m.value, name))
                seen = True
    return worst if seen else 0.0


def _max_counter(capture: TelemetryCapture, name: str) -> float:
    samples = capture.metrics_named(name)
    return max((s.value for s in samples), default=0.0)


def lease_expirations(capture: TelemetryCapture) -> float:
    """Peak lease-expiration counter across nodes (per-replica, deterministic)."""
    return _max_counter(capture, "aegis_lease_expirations_total")


#: metric id -> extractor. Keeps :func:`extract_metrics` a one-liner and lets
#: the verifier iterate the set without hard-coding names.
_EXTRACTORS = {
    "follower_lag_recovery_ms": follower_lag_recovery_ms,
    "spurious_election_count": spurious_election_count,
    "client_p99_ms": client_p99_ms,
    "lease_expirations": lease_expirations,
}


def extract_metrics(capture: TelemetryCapture) -> dict[str, float]:
    """Extract the full target-metric set from one capture."""
    return {name: float(fn(capture)) for name, fn in _EXTRACTORS.items()}
