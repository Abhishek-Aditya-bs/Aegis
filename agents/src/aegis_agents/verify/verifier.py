"""Counterfactual verification — propose *and prove* (M11).

:func:`verify_proposal` is the headline: before M7 opens a PR for a
(safety-passed) config patch, replay the *exact* chaos trace that triggered the
anomaly under both the current config and the proposed config, capture the same
telemetry, compute a per-metric before/after delta, and decide whether the
proposal actually *improves* the target metric. If it doesn't, the proposal is
flagged ``no-improvement`` so the PR opens as a draft rather than being passed
off as a win.

The :class:`VerificationReport` it returns clearly labels its data **source**
(``measured (docker sandbox)`` vs ``recorded/estimated``) so modeled numbers are
never presented as real cluster measurements. Honesty is load-bearing for the
paper.

Improvement decision rule
--------------------------
1. Pick the **target metric** for the anomaly kind (e.g. ``slow_follower`` →
   ``follower_lag_recovery_ms``). It must improve by more than ``MARGIN`` (a
   relative 5% by default, with a tiny absolute floor so near-zero baselines
   don't trip on rounding).
2. **No critical regression**: no metric may get materially worse. The target
   metric improving while spurious elections double is not a win.

Both conditions must hold for ``improved is True``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..common.anomaly import Anomaly
from .metrics import LOWER_IS_BETTER, METRIC_NAMES, extract_metrics
from .runners import CaptureResult, SandboxRunner


#: Anomaly kind -> the primary metric the proposer's tuning is meant to move.
TARGET_METRIC_FOR_KIND: dict[str, str] = {
    "slow_follower": "follower_lag_recovery_ms",
    "split_brain_risk": "spurious_election_count",
    "election_churn": "spurious_election_count",
    "clock_skew": "lease_expirations",
    "lease_starvation": "lease_expirations",
}

#: Relative improvement the target metric must clear to count as a win.
MARGIN: float = 0.05

#: Absolute floor so a baseline of ~0 doesn't register a spurious improvement.
ABS_FLOOR: float = 1e-6

#: A metric regressing by more than this *relative* amount (with the same
#: absolute floor) counts as a material regression and blocks the win.
REGRESSION_TOLERANCE: float = 0.05


@dataclass(frozen=True)
class MetricDelta:
    """Before/after for one metric, with direction-aware improvement flags."""
    name: str
    before: float
    after: float
    lower_is_better: bool

    @property
    def absolute_change(self) -> float:
        return self.after - self.before

    @property
    def relative_change(self) -> float:
        """Signed relative change vs the *before* value (0 if before≈0)."""
        if abs(self.before) <= ABS_FLOOR:
            return 0.0
        return (self.after - self.before) / abs(self.before)

    @property
    def improved(self) -> bool:
        if self.lower_is_better:
            return self.after < self.before - ABS_FLOOR
        return self.after > self.before + ABS_FLOOR

    @property
    def regressed(self) -> bool:
        if self.lower_is_better:
            return self.after > self.before + ABS_FLOOR
        return self.after < self.before - ABS_FLOOR

    def improvement_fraction(self) -> float:
        """How much better (as a positive fraction of ``before``); 0 if not improved."""
        if abs(self.before) <= ABS_FLOOR:
            # No baseline to improve against; only an absolute drop to 0 counts.
            return 0.0
        delta = (self.before - self.after) if self.lower_is_better else (self.after - self.before)
        frac = delta / abs(self.before)
        return max(0.0, frac)


@dataclass(frozen=True)
class VerificationReport:
    anomaly_kind: str
    target_metric: str
    deltas: list[MetricDelta]
    improved: bool
    source: str  # "measured (docker sandbox)" | "recorded/estimated"
    summary: str
    label: str | None = None  # "no-improvement" when not a win, else None

    @property
    def is_no_improvement(self) -> bool:
        return self.label == "no-improvement"

    @property
    def measured(self) -> bool:
        from .runners import SOURCE_MEASURED
        return self.source == SOURCE_MEASURED

    def delta_for(self, name: str) -> MetricDelta | None:
        for d in self.deltas:
            if d.name == name:
                return d
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "anomaly_kind": self.anomaly_kind,
            "target_metric": self.target_metric,
            "improved": self.improved,
            "source": self.source,
            "label": self.label,
            "summary": self.summary,
            "deltas": [
                {
                    "name": d.name,
                    "before": d.before,
                    "after": d.after,
                    "lower_is_better": d.lower_is_better,
                    "improved": d.improved,
                    "regressed": d.regressed,
                }
                for d in self.deltas
            ],
        }


def target_metric_for(kind: str) -> str:
    """Primary metric for an anomaly kind. Falls back to lag-recovery."""
    return TARGET_METRIC_FOR_KIND.get(kind, "follower_lag_recovery_ms")


def _fmt_value(name: str, value: float) -> str:
    """Human-friendly rendering: ms metrics as seconds, counts as integers."""
    if name.endswith("_ms"):
        return f"{value / 1000.0:.1f}s"
    if value == int(value):
        return str(int(value))
    return f"{value:.2f}"


def _fmt_delta_phrase(d: MetricDelta) -> str:
    """e.g. 'lag-recovery 22.0s → 4.0s (−82%)' or 'spurious elections 3 → 0'."""
    pretty = {
        "follower_lag_recovery_ms": "lag-recovery",
        "spurious_election_count": "spurious elections",
        "client_p99_ms": "client p99",
        "lease_expirations": "lease expirations",
    }.get(d.name, d.name)
    before = _fmt_value(d.name, d.before)
    after = _fmt_value(d.name, d.after)
    rel = d.relative_change
    if abs(d.before) > ABS_FLOOR and abs(rel) >= 0.005:
        pct = f" ({'−' if rel < 0 else '+'}{abs(rel) * 100:.0f}%)"
    else:
        pct = ""
    return f"{pretty} {before} → {after}{pct}"


def verify_proposal(
    anomaly: Anomaly,
    resulting_config_before: dict[str, Any],
    resulting_config_after: dict[str, Any],
    trace: Any,
    *,
    runner: SandboxRunner,
    margin: float = MARGIN,
) -> VerificationReport:
    """Replay ``trace`` under before/after configs and judge the improvement.

    ``resulting_config_before`` is the deployed config; ``resulting_config_after``
    is the deployed config with the proposed patch applied (the same *resulting
    full config* the M12 safety validator already approved). The ``runner``
    replays the chaos trace under each and hands back telemetry captures.
    """
    before_result: CaptureResult = runner.run(resulting_config_before, trace)
    after_result: CaptureResult = runner.run(resulting_config_after, trace)

    # Honesty: if the two captures disagree on provenance, downgrade to the less
    # trustworthy label so we never over-claim "measured".
    source = (after_result.source
              if before_result.source == after_result.source
              else _least_trusted(before_result.source, after_result.source))

    before_metrics = extract_metrics(before_result.capture)
    after_metrics = extract_metrics(after_result.capture)

    deltas = [
        MetricDelta(
            name=name,
            before=before_metrics.get(name, 0.0),
            after=after_metrics.get(name, 0.0),
            lower_is_better=LOWER_IS_BETTER[name],
        )
        for name in METRIC_NAMES
    ]

    target = target_metric_for(anomaly.kind)
    target_delta = next(d for d in deltas if d.name == target)

    target_improved = target_delta.improvement_fraction() > margin
    regressions = [
        d for d in deltas
        if d.name != target and d.regressed and _relative_regression(d) > REGRESSION_TOLERANCE
    ]
    improved = target_improved and not regressions

    summary = _build_summary(anomaly.kind, target, deltas, improved, regressions, source)
    label = None if improved else "no-improvement"

    return VerificationReport(
        anomaly_kind=anomaly.kind,
        target_metric=target,
        deltas=deltas,
        improved=improved,
        source=source,
        summary=summary,
        label=label,
    )


def _relative_regression(d: MetricDelta) -> float:
    if abs(d.before) <= ABS_FLOOR:
        # Going from 0 to anything worse is a meaningful regression.
        return float("inf") if d.regressed else 0.0
    return abs(d.relative_change)


def _least_trusted(a: str, b: str) -> str:
    from .runners import SOURCE_MEASURED, SOURCE_RECORDED
    return SOURCE_RECORDED if SOURCE_RECORDED in (a, b) else SOURCE_MEASURED


def _build_summary(kind: str, target: str, deltas: list[MetricDelta],
                   improved: bool, regressions: list[MetricDelta], source: str) -> str:
    """Human-readable one-liner carrying the before/after numbers."""
    target_delta = next(d for d in deltas if d.name == target)
    # Lead with the target metric, then any other metric that moved.
    phrases = [_fmt_delta_phrase(target_delta)]
    for d in deltas:
        if d.name == target:
            continue
        if d.improved or d.regressed:
            phrases.append(_fmt_delta_phrase(d))

    verdict = "improves the target metric" if improved else "does NOT improve the target metric"
    note = ""
    if regressions:
        note = " — regression in " + ", ".join(d.name for d in regressions)
    return (f"Proposal {verdict}: " + ", ".join(phrases)
            + note + f" [source: {source}]")
