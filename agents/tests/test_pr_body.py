from aegis_agents.proposer.diff import apply_patch, propose_patch, render_patch_yaml
from aegis_agents.proposer.pr_body import build_pr_payload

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


def _payload(kind: str, evidence: dict):
    a = mk_anomaly(kind=kind, evidence=evidence)
    patch = propose_patch(a, BASE_YAML)
    updated = render_patch_yaml(apply_patch(BASE_YAML, patch))
    return a, patch, build_pr_payload(
        anomaly=a, patch=patch, config_path="aegis-cluster.yml",
        file_contents_after=updated,
    )


def test_title_contains_severity_and_kind():
    _, _, p = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    assert "WARNING" in p.title  # mk_anomaly default severity
    assert "slow follower" in p.title.lower()
    assert "raft" in p.title.lower()


def test_body_contains_evidence_and_diff_table():
    _, _, p = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    assert "## Anomaly" in p.body
    assert "## Proposed change" in p.body
    assert "| `raft.heartbeat-interval-ms` |" in p.body
    assert "## Rollback" in p.body
    assert "## Expected effect" in p.body
    assert "node3" in p.body


def test_branch_name_is_deterministic_for_same_anomaly_and_patch():
    _, _, p1 = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    _, _, p2 = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    assert p1.branch_name == p2.branch_name


def test_branch_name_changes_with_different_evidence():
    _, _, p1 = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    _, _, p2 = _payload("slow_follower", {"follower": "node4", "max_lag": 880})
    assert p1.branch_name != p2.branch_name


def test_summary_serialises_payload_fields():
    _, _, p = _payload("slow_follower", {"follower": "node3", "max_lag": 420})
    s = p.summary()
    assert s["title"] == p.title
    assert s["branch"] == p.branch_name
    assert len(s["entries"]) >= 1
    assert all("yaml_path" in e for e in s["entries"])
