"""Anomaly → config tuning policies.

Each :class:`PolicyDecision` is a *recommendation*: a list of YAML key paths
plus the new value, the expected effect (qualitative), and rollback hints.
The proposer renders the decision into a YAML patch and a PR body.

These multipliers are intentionally conservative. The agent never autonomously
applies them — a human reviewer always has the final say. So leaning small +
explicit is better than leaning aggressive: the human can always merge a
follow-up PR for a bigger nudge.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..common.anomaly import Anomaly


@dataclass(frozen=True)
class FieldChange:
    """A single ``yaml_path → new_value`` proposal.

    ``yaml_path`` uses ``.`` separators (e.g. ``raft.heartbeat-interval-ms``).
    ``rationale`` is one line that lands in the PR body next to the diff.
    """
    yaml_path: str
    new_value: Any
    rationale: str


@dataclass(frozen=True)
class PolicyDecision:
    kind: str
    changes: list[FieldChange]
    expected_effect: str
    rollback_hint: str
    branch_prefix: str

    def is_noop(self) -> bool:
        return not self.changes


def decide_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    """Pick the right policy for ``anomaly.kind`` and bind it against
    the current config values (``current`` is the parsed YAML)."""
    handler = _POLICIES.get(anomaly.kind, _noop_policy)
    return handler(anomaly, current)


# ---------------------------------------------------------------- per-anomaly handlers

# Raft liveness needs election-timeout >> heartbeat. We mirror the M12 safety
# envelope's conservative floor (election-min >= K*heartbeat, K=3) right here in
# the policy so the proposer stays *inside* the envelope by construction: when
# we raise the heartbeat we proportionally widen the election timeout to keep
# the safety margin, instead of emitting a patch the validator would (rightly)
# block.
_HEARTBEAT_SAFETY_K = 3


def _slow_follower_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    raft = current.get("raft", {}) or {}
    current_heartbeat = float(raft.get("heartbeat-interval-ms", 50))
    current_rpc_timeout = float(raft.get("rpc-request-timeout-ms", 3000))
    current_emin = float(raft.get("election-timeout-min-ms", 150))
    current_emax = float(raft.get("election-timeout-max-ms", 300))
    # Heartbeats are cheap; raising the interval is gentle. Cap at 250ms so
    # we don't slow leader liveness detection beyond a single election timeout.
    new_heartbeat = min(int(round(current_heartbeat * 1.5)), 250)
    new_rpc_timeout = int(round(current_rpc_timeout * 1.25))

    follower = anomaly.evidence.get("follower", "unknown")
    max_lag = anomaly.evidence.get("max_lag", "?")
    changes = [
        FieldChange(
            yaml_path="raft.heartbeat-interval-ms",
            new_value=new_heartbeat,
            rationale=f"Follower {follower} lagging by {max_lag} log entries; longer heartbeat reduces leader chatter pressure.",
        ),
        FieldChange(
            yaml_path="raft.rpc-request-timeout-ms",
            new_value=new_rpc_timeout,
            rationale="Allow slow follower more time to ack append entries before the leader retries.",
        ),
    ]

    # Preserve election-timeout >> heartbeat: if the bumped heartbeat would
    # erode the K=3 floor, widen the election timeout to restore the margin.
    required_emin = _HEARTBEAT_SAFETY_K * new_heartbeat
    rollback_extra = ""
    if current_emin < required_emin:
        scale = required_emin / current_emin
        new_emin = int(round(current_emin * scale))
        new_emax = int(round(current_emax * scale))
        changes.extend([
            FieldChange(
                yaml_path="raft.election-timeout-min-ms",
                new_value=new_emin,
                rationale=(f"Keep election-timeout >> heartbeat (Raft §5.2): raising heartbeat to "
                           f"{new_heartbeat}ms requires election-timeout-min >= {required_emin}ms."),
            ),
            FieldChange(
                yaml_path="raft.election-timeout-max-ms",
                new_value=new_emax,
                rationale="Widen the upper bound in step so the randomization range stays valid.",
            ),
        ])
        rollback_extra = (f" raft.election-timeout-min-ms → {int(current_emin)}; "
                          f"raft.election-timeout-max-ms → {int(current_emax)}.")

    return PolicyDecision(
        kind=anomaly.kind,
        changes=changes,
        expected_effect=(
            "Reduce per-follower replication retries; trade-off is a slightly higher "
            "time-to-detect-dead-follower. Election timeout is widened in step to keep "
            "the heartbeat well below it."
        ),
        rollback_hint=(
            f"Revert raft.heartbeat-interval-ms → {int(current_heartbeat)}; "
            f"raft.rpc-request-timeout-ms → {int(current_rpc_timeout)}." + rollback_extra
        ),
        branch_prefix="aegis-agent/slow-follower",
    )


def _lease_starvation_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    locks = current.get("locks", {}) or {}
    current_ttl = float(locks.get("lease-default-ttl-ms", 15000))
    current_tick = float(locks.get("tick-interval-ms", 500))
    new_ttl = int(round(current_ttl * 1.5))
    # Tick more aggressively so renewals land more often without a client change.
    new_tick = max(int(round(current_tick * 0.75)), 100)

    exp_rate = anomaly.evidence.get("expirations_per_sec", "?")
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[
            FieldChange(
                yaml_path="locks.lease-default-ttl-ms",
                new_value=new_ttl,
                rationale=f"Observed {exp_rate} lease expirations/s; widen default TTL to absorb transient renewal latency.",
            ),
            FieldChange(
                yaml_path="locks.tick-interval-ms",
                new_value=new_tick,
                rationale="Tick more frequently so renewals are credited closer to their RPC arrival.",
            ),
        ],
        expected_effect=(
            "Fewer false-positive lease expirations under transient network stress. "
            "Trade-off is slightly slower release of locks held by genuinely-dead sessions."
        ),
        rollback_hint=(
            f"Revert locks.lease-default-ttl-ms → {int(current_ttl)}; "
            f"locks.tick-interval-ms → {int(current_tick)}."
        ),
        branch_prefix="aegis-agent/lease-starvation",
    )


def _clock_skew_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    locks = current.get("locks", {}) or {}
    current_grace = float(locks.get("clock-skew-grace-ms", 500))
    signal = float(anomaly.evidence.get("future_offset_ms")
                   or anomaly.evidence.get("spread_ms")
                   or 1000.0)
    # Grace ≥ 2x the observed skew, but cap at 5s so we don't hide a real bug.
    new_grace = min(int(max(current_grace + signal, current_grace * 2)), 5000)

    return PolicyDecision(
        kind=anomaly.kind,
        changes=[
            FieldChange(
                yaml_path="locks.clock-skew-grace-ms",
                new_value=new_grace,
                rationale=f"Observed {signal:.0f}ms clock skew; widen grace so lease math survives the drift.",
            ),
        ],
        expected_effect=(
            "Lease TTL comparisons tolerate the observed clock skew. "
            "Operator should follow up with NTP / chrony hygiene — this is a band-aid."
        ),
        rollback_hint=f"Revert locks.clock-skew-grace-ms → {int(current_grace)}.",
        branch_prefix="aegis-agent/clock-skew",
    )


def _split_brain_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    raft = current.get("raft", {}) or {}
    current_min = float(raft.get("election-timeout-min-ms", 150))
    current_max = float(raft.get("election-timeout-max-ms", 300))
    new_min = int(round(current_min * 1.5))
    new_max = int(round(current_max * 1.5))

    leaders = anomaly.evidence.get("concurrent_leaders") \
              or anomaly.evidence.get("leader_changes_in_window") \
              or []
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[
            FieldChange(
                yaml_path="raft.election-timeout-min-ms",
                new_value=new_min,
                rationale=f"Concurrent leaders detected: {sorted(leaders)}; raising election timeout reduces simultaneous candidacy.",
            ),
            FieldChange(
                yaml_path="raft.election-timeout-max-ms",
                new_value=new_max,
                rationale="Widening the jitter range further desynchronises follower candidacies.",
            ),
        ],
        expected_effect=(
            "Lowers probability of simultaneous candidacy. Trade-off is a slightly "
            "longer worst-case recovery after a leader failure."
        ),
        rollback_hint=(
            f"Revert raft.election-timeout-min-ms → {int(current_min)}; "
            f"raft.election-timeout-max-ms → {int(current_max)}."
        ),
        branch_prefix="aegis-agent/split-brain-risk",
    )


def _election_churn_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    raft = current.get("raft", {}) or {}
    current_min = float(raft.get("election-timeout-min-ms", 150))
    current_max = float(raft.get("election-timeout-max-ms", 300))
    # Widen the *range* primarily — desynchronisation is the lever for churn.
    new_min = int(round(current_min * 1.25))
    new_max = int(round(current_max * 1.75))

    churn = anomaly.evidence.get("term_changes", "?")
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[
            FieldChange(
                yaml_path="raft.election-timeout-min-ms",
                new_value=new_min,
                rationale=f"{churn} term changes in window; gentle increase to ride out transient unreachability.",
            ),
            FieldChange(
                yaml_path="raft.election-timeout-max-ms",
                new_value=new_max,
                rationale="Widen jitter window to spread out candidacy attempts across followers.",
            ),
        ],
        expected_effect=(
            "Fewer wasted elections during transient network noise. Trade-off is "
            "longer recovery if the leader is genuinely lost."
        ),
        rollback_hint=(
            f"Revert raft.election-timeout-min-ms → {int(current_min)}; "
            f"raft.election-timeout-max-ms → {int(current_max)}."
        ),
        branch_prefix="aegis-agent/election-churn",
    )


def _noop_policy(anomaly: Anomaly, current: dict[str, Any]) -> PolicyDecision:
    return PolicyDecision(
        kind=anomaly.kind,
        changes=[],
        expected_effect="No tuning recommended for this anomaly kind.",
        rollback_hint="—",
        branch_prefix="aegis-agent/none",
    )


_POLICIES: dict[str, Callable[[Anomaly, dict[str, Any]], PolicyDecision]] = {
    "slow_follower": _slow_follower_policy,
    "lease_starvation": _lease_starvation_policy,
    "clock_skew": _clock_skew_policy,
    "split_brain_risk": _split_brain_policy,
    "election_churn": _election_churn_policy,
    "none": _noop_policy,
}
