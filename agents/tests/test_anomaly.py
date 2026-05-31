from datetime import datetime, timezone

import pytest

from aegis_agents.common.anomaly import Anomaly


def test_to_from_dict_round_trip():
    a = Anomaly(
        kind="slow_follower",
        severity="warning",
        evidence={"follower": "node3", "max_lag": 420},
        suggested_action_class="raise_heartbeat_interval",
        observed_at=datetime(2026, 5, 26, 12, 0, tzinfo=timezone.utc),
        window_seconds=30,
    )
    payload = a.to_dict()
    assert payload["kind"] == "slow_follower"
    assert payload["observed_at"].endswith("+00:00")
    back = Anomaly.from_dict(payload)
    assert back == a


def test_healthy_factory():
    a = Anomaly.healthy(observed_at=datetime(2026, 5, 26, tzinfo=timezone.utc))
    assert a.kind == "none"
    assert a.severity == "info"
    assert a.suggested_action_class == "no_action"


def test_rejects_unknown_kind():
    with pytest.raises(ValueError):
        Anomaly(kind="oops", severity="warning", evidence={},  # type: ignore[arg-type]
                suggested_action_class="x",
                observed_at=datetime(2026, 5, 26, tzinfo=timezone.utc))


def test_rejects_unknown_severity():
    with pytest.raises(ValueError):
        Anomaly(kind="slow_follower", severity="catastrophic",  # type: ignore[arg-type]
                evidence={}, suggested_action_class="x",
                observed_at=datetime(2026, 5, 26, tzinfo=timezone.utc))


def test_rejects_non_positive_window():
    with pytest.raises(ValueError):
        Anomaly(kind="none", severity="info", evidence={},
                suggested_action_class="no_action",
                observed_at=datetime(2026, 5, 26, tzinfo=timezone.utc),
                window_seconds=0.0)


def test_from_dict_parses_z_suffix():
    a = Anomaly.from_dict({
        "kind": "none", "severity": "info", "evidence": {},
        "suggested_action_class": "no_action",
        "observed_at": "2026-05-26T12:00:00Z",
        "window_seconds": 30,
    })
    assert a.observed_at.tzinfo is not None
