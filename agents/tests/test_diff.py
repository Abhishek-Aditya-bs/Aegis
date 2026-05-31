import yaml

from aegis_agents.proposer.diff import apply_patch, propose_patch, render_patch_yaml

from .conftest import mk_anomaly


BASE_YAML = """
raft:
  election-timeout-min-ms: 150
  election-timeout-max-ms: 300
  heartbeat-interval-ms: 50
  rpc-request-timeout-ms: 3000
locks:
  lease-default-ttl-ms: 15000
  tick-interval-ms: 500
  clock-skew-grace-ms: 500
"""


def test_propose_patch_captures_before_after():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    patch = propose_patch(a, BASE_YAML)
    by_path = {e.yaml_path: e for e in patch.entries}
    assert by_path["raft.heartbeat-interval-ms"].before == 50
    assert by_path["raft.heartbeat-interval-ms"].after > 50


def test_apply_patch_does_not_mutate_input():
    parsed = yaml.safe_load(BASE_YAML)
    a = mk_anomaly(kind="lease_starvation",
                   evidence={"expirations_per_sec": 2.6, "expirations": 80, "renewals": 30})
    patch = propose_patch(a, parsed)
    updated = apply_patch(parsed, patch)
    assert parsed["locks"]["lease-default-ttl-ms"] == 15000
    assert updated["locks"]["lease-default-ttl-ms"] > 15000


def test_render_yaml_preserves_section_order():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    patch = propose_patch(a, BASE_YAML)
    out = render_patch_yaml(apply_patch(BASE_YAML, patch))
    # raft section must appear before locks
    assert out.index("raft:") < out.index("locks:")


def test_no_change_for_none_anomaly():
    a = mk_anomaly(kind="none", severity="info", evidence={},
                   suggested="no_action")
    patch = propose_patch(a, BASE_YAML)
    assert not patch.has_changes
    assert patch.entries == []
