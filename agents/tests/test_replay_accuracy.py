"""Replay every fixture trace through the classifier and verify accuracy.

Replaying canned traces through the deterministic anomaly classifier must
yield the right anomaly kind with >90% accuracy.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis_agents.classifier.replay import Trace, replay_trace


FIXTURE_DIR = Path(__file__).parent / "fixtures"


def _all_fixtures() -> list[Path]:
    return sorted(FIXTURE_DIR.glob("*.json"))


@pytest.mark.parametrize("fixture", _all_fixtures(), ids=lambda p: p.stem)
def test_individual_trace_classifies_correctly(fixture: Path):
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    assert anomaly.kind == trace.label, (
        f"{fixture.name}: expected {trace.label}, got {anomaly.kind} (severity={anomaly.severity})"
    )


def test_overall_accuracy_exceeds_90_percent():
    """The classifier's accuracy bar — independent assertion across all fixtures."""
    fixtures = _all_fixtures()
    assert fixtures, "no fixtures found"

    correct = 0
    failures: list[str] = []
    for f in fixtures:
        trace = Trace.from_dict(json.loads(f.read_text()))
        anomaly = replay_trace(trace)
        if anomaly.kind == trace.label:
            correct += 1
        else:
            failures.append(f"{f.name}: expected={trace.label} got={anomaly.kind}")

    accuracy = correct / len(fixtures)
    assert accuracy > 0.9, (
        f"classifier accuracy {accuracy:.2%} (target >90%); failures:\n  " + "\n  ".join(failures)
    )
