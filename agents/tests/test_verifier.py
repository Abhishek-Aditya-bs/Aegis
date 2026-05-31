"""Counterfactual verifier logic — offline, via RecordedSandboxRunner (no docker).

Two cases the verifier must handle:

* an **improving** proposal → ``report.improved is True``, the summary carries
  both before/after numbers, and a PR built from it is a normal (non-draft) PR
  whose body shows the numbers;
* a **negative-control** proposal (no better / worse) → ``report.improved is
  False``, marked draft / ``no-improvement``, and NOT presented as a win.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aegis_agents.common.telemetry import (
    MetricSample,
    RaftEventSample,
    TelemetryWindow,
)
from aegis_agents.proposer.diff import apply_patch, propose_patch, render_patch_yaml
from aegis_agents.proposer.github_publisher import DryRunProposer
from aegis_agents.proposer.pr_body import build_pr_payload
from aegis_agents.verify.proposer_hook import SandboxVerifier
from aegis_agents.verify.runners import (
    SOURCE_RECORDED,
    RecordedSandboxRunner,
)
from aegis_agents.verify.verifier import verify_proposal

from .conftest import mk_anomaly


BASE_YAML = """
raft:
  heartbeat-interval-ms: 50
  rpc-request-timeout-ms: 3000
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
"""


def _t(second: int) -> datetime:
    return datetime(2026, 5, 26, 12, 0, second, tzinfo=timezone.utc)


def _lag_event(at: datetime, lag: int) -> RaftEventSample:
    raw = f'[{{"id":"node3","match_index":100,"lag":{lag}}}]'
    return RaftEventSample(
        type="log_lag_sampled", node="node1", at=at,
        fields={"type": "log_lag_sampled", "node": "node1",
                "at": at.isoformat(), "follower_lags": raw},
    )


def _term_event(at: datetime, node: str) -> RaftEventSample:
    return RaftEventSample(
        type="term_changed", node=node, at=at,
        fields={"type": "term_changed", "node": node, "at": at.isoformat()},
    )


def _capture(*, lag_events, term_events, lease_expirations=0) -> TelemetryWindow:
    w = TelemetryWindow.empty(observed_at=_t(30), window_seconds=30)
    w.events.extend(lag_events)
    w.events.extend(term_events)
    if lease_expirations:
        w.metrics.append(MetricSample(name="aegis_lease_expirations_total",
                                      labels={"node": "node1"},
                                      value=float(lease_expirations), at=_t(20)))
    return w


def _before_capture() -> TelemetryWindow:
    """22s of sustained lag + 3 term changes — the anomaly as observed."""
    return _capture(
        lag_events=[_lag_event(_t(3), 420), _lag_event(_t(25), 420)],  # 22s span
        term_events=[_term_event(_t(4), "node1"), _term_event(_t(12), "node2"),
                     _term_event(_t(20), "node3")],
    )


def _improved_capture() -> TelemetryWindow:
    """4s of lag + 0 term changes — the proposed config recovers fast."""
    return _capture(
        lag_events=[_lag_event(_t(3), 420), _lag_event(_t(7), 420)],  # 4s span
        term_events=[],
    )


def _worse_capture() -> TelemetryWindow:
    """Lag unchanged, churn up — a deliberately-bad negative control."""
    return _capture(
        lag_events=[_lag_event(_t(3), 420), _lag_event(_t(25), 420)],  # same 22s
        term_events=[_term_event(_t(4), "node1"), _term_event(_t(8), "node2"),
                     _term_event(_t(12), "node3"), _term_event(_t(18), "node4"),
                     _term_event(_t(24), "node5")],  # MORE churn
    )


def _slow_follower_proposal():
    """The real proposer patch for a slow_follower anomaly → before/after config."""
    anomaly = mk_anomaly(kind="slow_follower",
                         evidence={"follower": "node3", "max_lag": 420.0})
    patch = propose_patch(anomaly, BASE_YAML)
    import yaml
    before = yaml.safe_load(BASE_YAML)
    after = apply_patch(BASE_YAML, patch)
    return anomaly, patch, before, after


# ----------------------------------------------------------------- improving case

def test_improving_proposal_is_flagged_improved_with_numbers():
    anomaly, patch, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _improved_capture())

    report = verify_proposal(anomaly, before, after, trace=None, runner=runner)

    assert report.improved is True
    assert report.label is None
    assert report.source == SOURCE_RECORDED  # honest: recorded, not "measured"
    # Summary carries both the lag-recovery AND the spurious-election numbers.
    assert "lag-recovery" in report.summary
    assert "22.0s" in report.summary and "4.0s" in report.summary
    assert "spurious elections" in report.summary
    assert "3 → 0" in report.summary

    # The target metric delta is real and in the right direction.
    target = report.delta_for("follower_lag_recovery_ms")
    assert target.before == pytest.approx(22_000.0)
    assert target.after == pytest.approx(4_000.0)
    assert target.improved


def test_improving_proposal_builds_a_normal_non_draft_pr():
    anomaly, patch, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _improved_capture())
    report = verify_proposal(anomaly, before, after, trace=None, runner=runner)

    payload = build_pr_payload(
        anomaly=anomaly, patch=patch, config_path="aegis-cluster.yml",
        file_contents_after=render_patch_yaml(after), verification=report,
    )
    assert payload.draft is False
    assert payload.labels == ()
    assert "no-improvement" not in payload.title.lower()
    # Body embeds the before/after proof.
    assert "Counterfactual verification (M11)" in payload.body
    assert "22.0s" in payload.body and "4.0s" in payload.body
    assert "recorded/estimated" in payload.body  # honest source label
    assert "improves" in payload.body


def test_improving_proposal_through_dry_run_proposer():
    anomaly, _, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _improved_capture())
    verifier = SandboxVerifier(runner=runner, trace=None)

    proposer = DryRunProposer(config_path="aegis-cluster.yml",
                              current_yaml=BASE_YAML, verifier=verifier)
    result = proposer.propose(anomaly)
    assert result.status == "dry_run"
    assert result.verification is not None
    assert result.verification.improved is True
    assert result.payload.draft is False
    assert "22.0s" in result.payload.body


# ----------------------------------------------------------------- negative control

def test_negative_control_proposal_is_flagged_no_improvement():
    anomaly, patch, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _worse_capture())  # no better, more churn

    report = verify_proposal(anomaly, before, after, trace=None, runner=runner)

    assert report.improved is False
    assert report.label == "no-improvement"
    assert report.is_no_improvement
    # It is NOT presented as a win.
    assert "does NOT improve" in report.summary


def test_negative_control_builds_a_draft_pr_not_a_win():
    anomaly, patch, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _worse_capture())
    report = verify_proposal(anomaly, before, after, trace=None, runner=runner)

    payload = build_pr_payload(
        anomaly=anomaly, patch=patch, config_path="aegis-cluster.yml",
        file_contents_after=render_patch_yaml(after), verification=report,
    )
    assert payload.draft is True
    assert "no-improvement" in payload.labels
    assert "[no-improvement]" in payload.title  # title does not oversell it
    assert "does NOT improve" in payload.body
    assert "draft" in payload.body.lower()


def test_negative_control_through_dry_run_proposer_marks_draft():
    anomaly, _, before, after = _slow_follower_proposal()
    runner = RecordedSandboxRunner()
    runner.register(before, _before_capture())
    runner.register(after, _worse_capture())
    verifier = SandboxVerifier(runner=runner, trace=None)

    proposer = DryRunProposer(config_path="aegis-cluster.yml",
                              current_yaml=BASE_YAML, verifier=verifier)
    result = proposer.propose(anomaly)
    assert result.status == "dry_run"
    assert result.verification.improved is False
    assert result.payload.draft is True
    assert "no-improvement" in result.payload.labels


# ----------------------------------------------------------------- default path unchanged

def test_proposer_without_verifier_is_unchanged():
    """No verifier → no verification section, no draft, behaviour as before."""
    anomaly = mk_anomaly(kind="slow_follower",
                         evidence={"follower": "node3", "max_lag": 420.0})
    proposer = DryRunProposer(config_path="aegis-cluster.yml", current_yaml=BASE_YAML)
    result = proposer.propose(anomaly)
    assert result.status == "dry_run"
    assert result.verification is None
    assert result.payload.draft is False
    assert result.payload.labels == ()
    assert "Counterfactual verification" not in result.payload.body


# ----------------------------------------------------------------- regression guard

def test_target_improves_but_regression_blocks_the_win():
    """Lag recovers, but lease expirations explode → not a win (regression)."""
    anomaly, _, before, after = _slow_follower_proposal()
    before_cap = _capture(
        lag_events=[_lag_event(_t(3), 420), _lag_event(_t(25), 420)],
        term_events=[], lease_expirations=2,
    )
    after_cap = _capture(
        lag_events=[_lag_event(_t(3), 420), _lag_event(_t(7), 420)],  # lag better
        term_events=[], lease_expirations=200,  # but leases regress hard
    )
    runner = RecordedSandboxRunner()
    runner.register(before, before_cap)
    runner.register(after, after_cap)
    report = verify_proposal(anomaly, before, after, trace=None, runner=runner)
    assert report.improved is False
    assert report.label == "no-improvement"
    assert "regression" in report.summary.lower()


def test_recorded_runner_refuses_unknown_config_without_default():
    runner = RecordedSandboxRunner()
    with pytest.raises(KeyError):
        runner.run({"raft": {"heartbeat-interval-ms": 999}})
