"""End-to-end: classifier output → proposer dry-run.

Covers the config-proposer contract — given a canned anomaly, the agent opens a
real PR (against a test repo) — using the dry-run path so the test stays
hermetic. The GitHub publisher tests cover the publish path against a fake.
"""
from __future__ import annotations

import json
from pathlib import Path

from aegis_agents.classifier.replay import Trace, replay_trace
from aegis_agents.proposer.github_publisher import DryRunProposer


FIXTURE_DIR = Path(__file__).parent / "fixtures"
CONFIG_PATH = Path(__file__).resolve().parents[2] / "config-repo" / "aegis-cluster.yml"


def test_slow_follower_trace_produces_full_pr_payload():
    trace = Trace.from_dict(json.loads((FIXTURE_DIR / "slow_follower.json").read_text()))
    anomaly = replay_trace(trace)
    assert anomaly.kind == "slow_follower"

    publisher = DryRunProposer(config_path="aegis-cluster.yml",
                               current_yaml=CONFIG_PATH.read_text())
    result = publisher.propose(anomaly)
    assert result.status == "dry_run"
    payload = result.payload
    assert payload is not None
    assert payload.config_path == "aegis-cluster.yml"
    assert "node3" in payload.body
    # File contents must be a valid YAML and contain the bumped values.
    import yaml
    updated = yaml.safe_load(payload.file_contents_after)
    assert updated["raft"]["heartbeat-interval-ms"] > 50
    assert updated["raft"]["rpc-request-timeout-ms"] > 3000


def test_lease_starvation_trace_widens_lease_ttl():
    trace = Trace.from_dict(json.loads((FIXTURE_DIR / "lease_starvation.json").read_text()))
    anomaly = replay_trace(trace)
    assert anomaly.kind == "lease_starvation"

    publisher = DryRunProposer(config_path="aegis-cluster.yml",
                               current_yaml=CONFIG_PATH.read_text())
    result = publisher.propose(anomaly)
    assert result.status == "dry_run"
    import yaml
    updated = yaml.safe_load(result.payload.file_contents_after)
    assert updated["locks"]["lease-default-ttl-ms"] > 15000


def test_healthy_baseline_emits_no_pr():
    trace = Trace.from_dict(json.loads((FIXTURE_DIR / "healthy_baseline.json").read_text()))
    anomaly = replay_trace(trace)
    assert anomaly.kind == "none"
    publisher = DryRunProposer(config_path="aegis-cluster.yml",
                               current_yaml=CONFIG_PATH.read_text())
    assert publisher.propose(anomaly).status == "no_change"


def test_split_brain_trace_widens_election_timeout():
    trace = Trace.from_dict(json.loads((FIXTURE_DIR / "split_brain_risk.json").read_text()))
    anomaly = replay_trace(trace)
    assert anomaly.kind == "split_brain_risk"

    publisher = DryRunProposer(config_path="aegis-cluster.yml",
                               current_yaml=CONFIG_PATH.read_text())
    import yaml
    updated = yaml.safe_load(publisher.propose(anomaly).payload.file_contents_after)
    assert updated["raft"]["election-timeout-min-ms"] > 150
    assert updated["raft"]["election-timeout-max-ms"] > 300
