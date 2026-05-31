"""Heuristic rule classifiers — one per anomaly kind.

Each rule returns a :class:`RuleResult` with a confidence score in
``[0.0, 1.0]``. ``ClassifierGraph`` consolidates by picking the highest
score across rules; ties break by severity (critical > warning > info).

Why heuristics and not an LLM call:

1. **Determinism.** The replay test needs identical output across runs.
2. **No API key in CI.** The classifier has to be testable on every push.
3. **The headline of the paper is the *control-plane invariant*** —
   keeping the classifier rule-based is consistent with that framing.

The graph layer below leaves room to bolt an LLM-augmented summarizer
later (e.g. for postmortem severity narration in M8), but the *decision*
stays deterministic.

Thresholds are tunable via :class:`RuleConfig`; defaults match the
chaos scenarios shipped under ``chaos/`` (M9).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable

from ..common.anomaly import AnomalyKind, Severity
from ..common.telemetry import TelemetryWindow, RaftEventSample


@dataclass(frozen=True)
class RuleConfig:
    # slow_follower
    slow_follower_lag_warning: float = 50.0
    slow_follower_lag_critical: float = 200.0
    # lease_starvation
    lease_expirations_per_sec_warning: float = 0.5
    lease_expirations_per_sec_critical: float = 2.0
    lease_expiration_to_renewal_warning: float = 0.25
    # clock_skew
    clock_skew_warning_ms: float = 750.0
    clock_skew_critical_ms: float = 2000.0
    # split_brain_risk
    split_brain_concurrent_leaders: int = 2
    # election_churn
    term_changes_warning: int = 3
    term_changes_critical: int = 6


@dataclass(frozen=True)
class RuleResult:
    kind: AnomalyKind
    severity: Severity
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)
    suggested_action_class: str = "no_action"

    @classmethod
    def none(cls) -> "RuleResult":
        return cls(kind="none", severity="info", confidence=0.0,
                   evidence={}, suggested_action_class="no_action")


Rule = Callable[[TelemetryWindow, RuleConfig], RuleResult]


# ---------------------------------------------------------------------- slow_follower
def check_slow_follower(window: TelemetryWindow, cfg: RuleConfig) -> RuleResult:
    """Detect a follower whose log lag is sustained above threshold.

    Two signals:
      1. Prometheus gauge ``aegis_raft_log_lag{follower=…}`` (leader-emitted).
      2. ``log_lag_sampled`` Redis stream events with a ``follower_lags`` JSON
         payload (so the agent works even without Prometheus).
    """
    lag_by_follower: dict[str, float] = {}

    for m in window.metrics_named("aegis_raft_log_lag"):
        follower = m.label("follower")
        if follower:
            lag_by_follower[follower] = max(lag_by_follower.get(follower, 0.0), m.value)

    for ev in window.events_of("log_lag_sampled"):
        raw = ev.fields.get("follower_lags")
        if not raw:
            continue
        try:
            entries = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for entry in entries or []:
            fid = str(entry.get("id") or entry.get("follower") or "")
            lag = float(entry.get("lag") or 0)
            if fid:
                lag_by_follower[fid] = max(lag_by_follower.get(fid, 0.0), lag)

    if not lag_by_follower:
        return RuleResult.none()

    worst_follower, worst_lag = max(lag_by_follower.items(), key=lambda kv: kv[1])
    if worst_lag < cfg.slow_follower_lag_warning:
        return RuleResult.none()

    severity: Severity = "critical" if worst_lag >= cfg.slow_follower_lag_critical else "warning"
    confidence = _saturate(worst_lag / cfg.slow_follower_lag_critical)
    return RuleResult(
        kind="slow_follower",
        severity=severity,
        confidence=confidence,
        evidence={
            "follower": worst_follower,
            "max_lag": worst_lag,
            "lag_by_follower": lag_by_follower,
        },
        suggested_action_class="raise_heartbeat_interval",
    )


# ---------------------------------------------------------------------- lease_starvation
def check_lease_starvation(window: TelemetryWindow, cfg: RuleConfig) -> RuleResult:
    """Detect rising lease expiration rate or a high expiration/renewal ratio.

    Counters are cluster-wide ``_total`` values from Prometheus; we take the
    max across nodes (each replica counts independently because state machines
    are deterministic — see locks/.../LockMetrics.java)."""
    expirations = _max_counter(window, "aegis_lease_expirations_total")
    renewals = _max_counter(window, "aegis_lease_renewals_total")
    duration = max(window.duration_seconds, 1.0)

    rate = expirations / duration
    ratio = expirations / renewals if renewals > 0 else 0.0

    if expirations == 0:
        return RuleResult.none()

    if rate >= cfg.lease_expirations_per_sec_critical or ratio >= 0.5:
        severity: Severity = "critical"
    elif rate >= cfg.lease_expirations_per_sec_warning or ratio >= cfg.lease_expiration_to_renewal_warning:
        severity = "warning"
    else:
        return RuleResult.none()

    confidence = _saturate(max(rate / cfg.lease_expirations_per_sec_critical, ratio / 0.5))
    return RuleResult(
        kind="lease_starvation",
        severity=severity,
        confidence=confidence,
        evidence={
            "expirations": expirations,
            "renewals": renewals,
            "expirations_per_sec": rate,
            "expiration_to_renewal_ratio": ratio,
            "window_seconds": duration,
        },
        suggested_action_class="extend_lease_ttl",
    )


# ---------------------------------------------------------------------- clock_skew
def check_clock_skew(window: TelemetryWindow, cfg: RuleConfig) -> RuleResult:
    """Detect that the leader's stamped time disagrees with the observer's wall clock.

    Each Raft event arrives with the producing node's local timestamp in
    ``at`` and is appended to the stream by Redis at receive time. We don't
    see Redis's stamp here; instead, we compare ``at`` across events from
    different nodes within the same logical window — a large spread between
    the earliest and latest event time, normalised by the number of distinct
    nodes, is the signal.

    Also flags events with an ``at`` from the future relative to the window's
    ``ended_at`` — a classic clock-skew signature.
    """
    if not window.events:
        return RuleResult.none()

    ats = [e.at for e in window.events]
    earliest, latest = min(ats), max(ats)
    spread_ms = (latest - earliest).total_seconds() * 1000.0

    # window.ended_at is the observer's clock; events with ``at`` strictly after
    # it suggest skew on the producing node.
    future_offsets_ms = [
        (e.at - window.ended_at).total_seconds() * 1000.0
        for e in window.events
        if e.at > window.ended_at
    ]
    worst_future_ms = max(future_offsets_ms, default=0.0)

    nodes_seen = len({e.node for e in window.events})
    # Spread is only suspicious if it's much larger than the window itself.
    normalised_spread = max(0.0, spread_ms - window.duration_seconds * 1000.0)

    signal_ms = max(worst_future_ms, normalised_spread if nodes_seen >= 2 else 0.0)
    if signal_ms < cfg.clock_skew_warning_ms:
        return RuleResult.none()

    severity: Severity = "critical" if signal_ms >= cfg.clock_skew_critical_ms else "warning"
    return RuleResult(
        kind="clock_skew",
        severity=severity,
        confidence=_saturate(signal_ms / cfg.clock_skew_critical_ms),
        evidence={
            "spread_ms": spread_ms,
            "future_offset_ms": worst_future_ms,
            "nodes_observed": nodes_seen,
        },
        suggested_action_class="raise_clock_skew_grace",
    )


# ---------------------------------------------------------------------- split_brain_risk
def check_split_brain(window: TelemetryWindow, cfg: RuleConfig) -> RuleResult:
    """Two or more nodes claiming leadership in the same window."""
    leaders_now: set[str] = set()
    for m in window.metrics_named("aegis_raft_is_leader"):
        if m.value >= 1.0:
            node = m.label("node")
            if node:
                leaders_now.add(node)

    # Also fall back to LeaderChanged events when Prometheus isn't available:
    # multiple distinct ``new_leader`` ids within the same window also count.
    distinct_new_leaders: set[str] = {
        ev.fields.get("new_leader", "") for ev in window.events_of("leader_changed")
    }
    distinct_new_leaders.discard("")

    combined = leaders_now | distinct_new_leaders
    if len(combined) < cfg.split_brain_concurrent_leaders:
        return RuleResult.none()

    severity: Severity = "critical"
    return RuleResult(
        kind="split_brain_risk",
        severity=severity,
        confidence=1.0,
        evidence={
            "concurrent_leaders": sorted(leaders_now),
            "leader_changes_in_window": sorted(distinct_new_leaders),
        },
        suggested_action_class="raise_election_timeout",
    )


# ---------------------------------------------------------------------- election_churn
def check_election_churn(window: TelemetryWindow, cfg: RuleConfig) -> RuleResult:
    """Many term changes in the window → leadership is unstable."""
    term_changes = len(window.events_of("term_changed"))
    leader_changes = len(window.events_of("leader_changed"))
    churn = max(term_changes, leader_changes)

    if churn < cfg.term_changes_warning:
        return RuleResult.none()

    severity: Severity = "critical" if churn >= cfg.term_changes_critical else "warning"
    return RuleResult(
        kind="election_churn",
        severity=severity,
        confidence=_saturate(churn / float(cfg.term_changes_critical)),
        evidence={
            "term_changes": term_changes,
            "leader_changes": leader_changes,
            "window_seconds": window.duration_seconds,
        },
        suggested_action_class="raise_election_timeout",
    )


ALL_RULES: tuple[Rule, ...] = (
    check_slow_follower,
    check_lease_starvation,
    check_clock_skew,
    check_split_brain,
    check_election_churn,
)


# ---------------------------------------------------------------------- helpers

def _saturate(x: float) -> float:
    if math.isnan(x):
        return 0.0
    return max(0.0, min(1.0, x))


def _max_counter(window: TelemetryWindow, name: str) -> float:
    samples = window.metrics_named(name)
    if not samples:
        return 0.0
    return max(s.value for s in samples)
