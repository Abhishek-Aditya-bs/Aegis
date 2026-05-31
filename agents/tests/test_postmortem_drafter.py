from datetime import datetime, timezone

from aegis_agents.postmortem.drafter import PostmortemDrafter, REQUIRED_SECTIONS
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource

from .conftest import mk_anomaly


def test_gather_returns_evidence_dict_with_all_keys():
    source = CannedTelemetrySource()
    drafter = PostmortemDrafter(source=source)
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    evidence = drafter.gather(a)
    # M13 adds the ranked-diagnosis block alongside the original four tool outputs.
    assert set(evidence.keys()) == {"timeline", "term_history",
                                      "primary_metric", "similar_past_incidents",
                                      "diagnosis"}
    # The diagnosis carries a ranked hypothesis list + a strategy tag.
    diagnosis = evidence["diagnosis"]
    assert diagnosis["strategy"] == "heuristic"
    assert isinstance(diagnosis["hypotheses"], list)


def test_draft_returns_renderable_markdown_via_template():
    source = CannedTelemetrySource()
    drafter = PostmortemDrafter(source=source)
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    draft = drafter.draft(a)
    assert draft.has_required_sections(), f"missing: {draft.missing_sections()}"
    assert draft.anomaly == a


def test_drafter_falls_back_when_strategy_raises():
    """If the primary strategy throws, the fallback (template) ships."""
    class _Boom:
        def draft(self, *, anomaly, evidence):
            raise RuntimeError("simulated Claude failure")

    drafter = PostmortemDrafter(source=CannedTelemetrySource(), strategy=_Boom())
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    draft = drafter.draft(a)
    # Template fallback got us all sections.
    assert draft.has_required_sections()


def test_metric_hint_overrides_default_metric_pick():
    captured = {}

    class _Spy(CannedTelemetrySource):
        def metric_samples(self, name, start, end):
            captured["name"] = name
            return []

    drafter = PostmortemDrafter(source=_Spy(), metric_hint="aegis_lease_renewals_total")
    a = mk_anomaly(kind="slow_follower",
                   evidence={"follower": "node3", "max_lag": 420})
    drafter.gather(a)
    assert captured["name"] == "aegis_lease_renewals_total"
