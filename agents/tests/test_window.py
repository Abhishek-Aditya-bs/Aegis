from datetime import datetime, timedelta, timezone

from aegis_agents.common.telemetry import MetricSample, RaftEventSample, TelemetryWindow


def test_empty_window_has_correct_duration():
    end = datetime(2026, 5, 26, 12, 0, 30, tzinfo=timezone.utc)
    w = TelemetryWindow.empty(observed_at=end, window_seconds=30)
    assert w.duration_seconds == 30.0
    assert w.events == []


def test_extend_and_filter():
    end = datetime(2026, 5, 26, 12, 0, 30, tzinfo=timezone.utc)
    w = TelemetryWindow.empty(observed_at=end, window_seconds=30)
    w.events.append(RaftEventSample(type="term_changed", node="n1",
                                     at=end - timedelta(seconds=5), fields={}))
    w.events.append(RaftEventSample(type="leader_changed", node="n2",
                                     at=end - timedelta(seconds=3), fields={}))
    w.metrics.append(MetricSample(name="aegis_raft_term", labels={"node": "n1"},
                                   value=12.0, at=end))
    assert {e.type for e in w.events_of("term_changed")} == {"term_changed"}
    assert w.metrics_named("aegis_raft_term")[0].value == 12.0
    assert w.nodes() == {"n1", "n2"}


def test_event_from_stream_fields():
    payload = {"type": "term_changed", "node": "n1", "at": "2026-05-26T12:00:00Z",
               "previous_term": "12", "new_term": "13"}
    e = RaftEventSample.from_stream_fields(payload)
    assert e.type == "term_changed"
    assert e.fields["new_term"] == "13"
