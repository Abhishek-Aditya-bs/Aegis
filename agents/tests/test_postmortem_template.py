from aegis_agents.postmortem.drafter import REQUIRED_SECTIONS
from aegis_agents.postmortem.template import TemplateDraftStrategy

from .conftest import mk_anomaly


def _evidence() -> dict:
    return {
        "timeline": {
            "centered_at": "2026-05-26T12:00:00+00:00",
            "events": [
                {"type": "term_changed", "node": "node1",
                 "at": "2026-05-26T11:59:50+00:00",
                 "fields": {"previous_term": "10", "new_term": "11"}},
                {"type": "log_lag_sampled", "node": "node1",
                 "at": "2026-05-26T12:00:05+00:00", "fields": {}},
            ],
            "count": 2,
        },
        "term_history": {"term_change_count": 1, "leader_change_count": 0,
                         "term_changes": [], "leader_changes": []},
        "primary_metric": {"name": "aegis_raft_log_lag",
                            "series": [{"labels": {"follower": "node3"},
                                         "min": 100, "max": 420, "mean": 250, "count": 3}],
                            "count": 3},
        "similar_past_incidents": {
            "matches": [{"id": "INC-2026-03-14", "kind": "slow_follower",
                          "summary": "..."}],
            "considered": 4,
        },
    }


def test_template_emits_all_required_sections():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    strategy = TemplateDraftStrategy()
    title, body = strategy.draft(anomaly=a, evidence=_evidence())
    for section in REQUIRED_SECTIONS:
        assert f"## {section}" in body, f"missing section: {section}"


def test_template_title_includes_date_and_severity():
    a = mk_anomaly(kind="lease_starvation", severity="critical",
                   evidence={"expirations": 80, "renewals": 30, "expirations_per_sec": 2.6})
    strategy = TemplateDraftStrategy()
    title, _ = strategy.draft(anomaly=a, evidence=_evidence())
    assert "2026-05-26" in title
    assert "critical" in title.lower()
    assert "lease starvation" in title.lower()


def test_template_includes_anomaly_evidence_in_body():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    _, body = TemplateDraftStrategy().draft(anomaly=a, evidence=_evidence())
    assert "node3" in body
    assert "420" in body


def test_template_renders_per_kind_narrative():
    bodies = {}
    for kind in ("slow_follower", "lease_starvation", "clock_skew",
                  "split_brain_risk", "election_churn"):
        a = mk_anomaly(kind=kind, evidence={"follower": "node3", "max_lag": 420})
        bodies[kind] = TemplateDraftStrategy().draft(anomaly=a, evidence=_evidence())[1]
    # Per-kind narratives must differ (no one-size-fits-all body).
    assert len({b for b in bodies.values()}) == len(bodies)


def test_template_handles_empty_timeline_gracefully():
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    empty = {"timeline": {"events": [], "count": 0}, "term_history": {},
             "primary_metric": {}, "similar_past_incidents": {"matches": []}}
    _, body = TemplateDraftStrategy().draft(anomaly=a, evidence=empty)
    assert "no events observed" in body
