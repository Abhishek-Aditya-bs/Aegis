import yaml

from aegis_agents.proposer.policies import decide_policy

from .conftest import mk_anomaly


CURRENT_YAML = yaml.safe_load("""
raft:
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
  heartbeat-interval-ms: 50
  rpc-request-timeout-ms: 3000
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
""")


def test_slow_follower_raises_heartbeat_and_rpc_timeout():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    d = decide_policy(a, CURRENT_YAML)
    assert d.branch_prefix == "aegis-agent/slow-follower"
    paths = {c.yaml_path for c in d.changes}
    # Always bumps heartbeat + rpc timeout.
    assert {"raft.heartbeat-interval-ms", "raft.rpc-request-timeout-ms"} <= paths
    by_path = {c.yaml_path: c.new_value for c in d.changes}
    assert 50 < by_path["raft.heartbeat-interval-ms"] <= 250
    # Safety-aware: against the default config the heartbeat bump would erode the
    # election-timeout >> heartbeat margin, so the policy also widens the
    # election timeout to keep heartbeat well below it (the safety envelope
    # requires election-timeout >= K * heartbeat with K=3).
    assert {"raft.election-timeout-min-ms", "raft.election-timeout-max-ms"} <= paths
    assert by_path["raft.election-timeout-min-ms"] >= 3 * by_path["raft.heartbeat-interval-ms"]
    assert by_path["raft.election-timeout-min-ms"] < by_path["raft.election-timeout-max-ms"]


def test_slow_follower_skips_election_widen_when_margin_safe():
    # If the baseline already has a generous margin, no election co-change.
    roomy = {"raft": {"election-timeout-min-ms": 1000, "election-timeout-max-ms": 1500,
                      "heartbeat-interval-ms": 50, "rpc-request-timeout-ms": 3000}}
    d = decide_policy(mk_anomaly(kind="slow_follower",
                                 evidence={"follower": "node3", "max_lag": 420}), roomy)
    paths = {c.yaml_path for c in d.changes}
    assert paths == {"raft.heartbeat-interval-ms", "raft.rpc-request-timeout-ms"}


def test_lease_starvation_extends_ttl():
    a = mk_anomaly(kind="lease_starvation",
                   evidence={"expirations": 80, "renewals": 30, "expirations_per_sec": 2.6})
    d = decide_policy(a, CURRENT_YAML)
    paths = {c.yaml_path for c in d.changes}
    assert paths == {"locks.lease-default-ttl-ms", "locks.tick-interval-ms"}
    for c in d.changes:
        if c.yaml_path == "locks.lease-default-ttl-ms":
            assert c.new_value > 15000


def test_clock_skew_extends_grace():
    a = mk_anomaly(kind="clock_skew",
                   evidence={"future_offset_ms": 6000, "spread_ms": 6500})
    d = decide_policy(a, CURRENT_YAML)
    assert {c.yaml_path for c in d.changes} == {"locks.clock-skew-grace-ms"}
    assert d.changes[0].new_value > 500
    assert d.changes[0].new_value <= 5000  # cap


def test_split_brain_widens_election_timeout():
    a = mk_anomaly(kind="split_brain_risk",
                   evidence={"concurrent_leaders": ["node1", "node3"]})
    d = decide_policy(a, CURRENT_YAML)
    paths = {c.yaml_path for c in d.changes}
    assert paths == {"raft.election-timeout-min-ms", "raft.election-timeout-max-ms"}


def test_election_churn_widens_jitter_range():
    a = mk_anomaly(kind="election_churn",
                   evidence={"term_changes": 6})
    d = decide_policy(a, CURRENT_YAML)
    paths = {c.yaml_path for c in d.changes}
    assert paths == {"raft.election-timeout-min-ms", "raft.election-timeout-max-ms"}
    by_path = {c.yaml_path: c.new_value for c in d.changes}
    assert by_path["raft.election-timeout-max-ms"] > by_path["raft.election-timeout-min-ms"]


def test_none_anomaly_is_noop():
    a = mk_anomaly(kind="none", severity="info",
                   evidence={}, suggested="no_action")
    d = decide_policy(a, CURRENT_YAML)
    assert d.is_noop()
