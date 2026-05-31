from datetime import datetime, timezone

from aegis_agents.common.prometheus import parse_exposition, scrape_one


SAMPLE = """\
# HELP aegis_raft_term Current Raft term
# TYPE aegis_raft_term gauge
aegis_raft_term{node="node1",} 12.0
aegis_raft_is_leader{node="node1"} 1.0
aegis_raft_log_lag{node="node1",follower="node3"} 420.0
# TYPE aegis_lease_renewals_total counter
aegis_lease_renewals_total{node="node1"} 38.0
aegis_lease_expirations_total{node="node1"} 84.0
# TYPE aegis_client_request_seconds summary
aegis_client_request_seconds{quantile="0.5",service="LockService"} 0.002
aegis_client_request_seconds{quantile="0.99",service="LockService"} 0.013
"""


def test_parses_gauges_counters_and_summaries():
    samples = parse_exposition(SAMPLE)
    by_name = {(s.name, tuple(sorted(s.labels.items()))): s.value for s in samples}
    assert by_name[("aegis_raft_term", (("node", "node1"),))] == 12.0
    assert by_name[("aegis_raft_log_lag", (("follower", "node3"), ("node", "node1")))] == 420.0
    assert by_name[("aegis_lease_expirations_total", (("node", "node1"),))] == 84.0


def test_merges_default_labels_without_clobbering():
    samples = parse_exposition(SAMPLE, default_labels={"cluster": "locks"})
    assert all("cluster" in s.labels for s in samples)
    by_name = {(s.name, tuple(sorted(s.labels.items()))): s.value for s in samples}
    # The metric-provided node label remains.
    assert any(s.labels.get("node") == "node1" for s in samples)
    assert by_name[("aegis_raft_term",
                    (("cluster", "locks"), ("node", "node1")))] == 12.0


def test_scrape_one_uses_injected_http_get():
    class Fake:
        text = SAMPLE
        def raise_for_status(self): pass
    called = {}
    def get(u, timeout):
        called["url"] = u
        called["timeout"] = timeout
        return Fake()
    samples = scrape_one("http://x/actuator/prometheus", http_get=get,
                         default_labels={"node": "node1:8081"})
    assert called["url"].endswith("/actuator/prometheus")
    assert samples and any(s.name == "aegis_raft_term" for s in samples)
