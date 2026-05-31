"""End-to-end: trace fixture → classifier → drafter → GitHub Issue dry-run.

Hits all four bounded tools (via gather), the deterministic template
strategy, and the dry-run issue publisher in one pass. This is the
postmortem-drafter contract — given a canned incident the drafter produces a
postmortem with the required sections.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis_agents.classifier.replay import Trace, replay_trace
from aegis_agents.postmortem.drafter import REQUIRED_SECTIONS, PostmortemDrafter
from aegis_agents.postmortem.github_issue import DryRunIssuePublisher
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource


FIXTURE_DIR = Path(__file__).parent / "fixtures"
ALL_FIXTURES = sorted(FIXTURE_DIR.glob("*.json"))


@pytest.mark.parametrize("fixture", ALL_FIXTURES, ids=lambda p: p.stem)
def test_drafter_produces_complete_postmortem_for_every_fixture(fixture: Path):
    """Every fixture in tests/fixtures/ classifies → drafts → all sections present."""
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)

    source = CannedTelemetrySource.from_trace_file(fixture)
    drafter = PostmortemDrafter(source=source)
    draft = drafter.draft(anomaly)

    assert draft.has_required_sections(), (
        f"{fixture.name}: missing sections {draft.missing_sections()}"
    )
    # The anomaly metadata must surface in the body (proves we're not
    # rendering a generic blob).
    assert anomaly.kind.replace("_", " ").lower() in draft.body.lower()


def test_dry_run_issue_publisher_returns_title_without_network():
    fixture = FIXTURE_DIR / "critical_cascade.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    source = CannedTelemetrySource.from_trace_file(fixture)
    draft = PostmortemDrafter(source=source).draft(anomaly)

    result = DryRunIssuePublisher().publish(draft)
    assert result.status == "dry_run"
    assert result.title == draft.title
    assert "AEGIS postmortem" in draft.title


def test_critical_cascade_postmortem_references_evidence():
    """The cascade fixture should produce a postmortem that references the
    specific evidence the classifier surfaced (follower id, lag value)."""
    fixture = FIXTURE_DIR / "critical_cascade.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    drafter = PostmortemDrafter(source=CannedTelemetrySource.from_trace_file(fixture))
    draft = drafter.draft(anomaly)

    # The follower id from the anomaly evidence must appear in the body.
    follower = anomaly.evidence.get("follower")
    assert follower is not None
    assert follower in draft.body

    # Term history pulled from telemetry must be reflected in the body.
    assert "term" in draft.body.lower()

    # Similar past incidents should be cited under Action Items.
    assert "INC-" in draft.body or "Compare with prior incidents" in draft.body


def test_root_cause_section_leads_with_ranked_hypothesis():
    """The Root Cause section must lead with the ranked causal hypothesis + the
    cited most-similar past incident, before the prose narrative."""
    fixture = FIXTURE_DIR / "slow_follower.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    drafter = PostmortemDrafter(source=CannedTelemetrySource.from_trace_file(fixture))
    draft = drafter.draft(anomaly)
    body = draft.body

    # The ranked block header appears inside the Root Cause section, and the
    # top-1 cause is the slow-follower-disk root cause.
    rc_start = body.index("## Root Cause")
    rc_end = body.index("## Contributing Factors")
    section = body[rc_start:rc_end]
    assert "Ranked root-cause hypothesis" in section
    assert "slow_follower_disk" in section
    assert "most likely" in section  # the top-1 marker
    # The cited similar past incident must appear in the leading block.
    assert "Cited similar past incident" in section
    assert "INC-" in section
    # And the ranked block must precede the prose narrative paragraph.
    assert section.index("Ranked root-cause hypothesis") < section.index(
        "append-entries pipeline")


def test_diagnosis_block_present_in_evidence_for_every_fixture():
    """The drafter's evidence now carries a ranked diagnosis for every fixture."""
    for fixture in ALL_FIXTURES:
        trace = Trace.from_dict(json.loads(fixture.read_text()))
        anomaly = replay_trace(trace)
        drafter = PostmortemDrafter(source=CannedTelemetrySource.from_trace_file(fixture))
        evidence = drafter.gather(anomaly)
        diagnosis = evidence["diagnosis"]
        assert diagnosis["hypotheses"], f"{fixture.name}: empty ranked diagnosis"
        assert diagnosis["strategy"] == "heuristic"


def test_postmortem_body_mentions_no_data_plane_mutation():
    """The control-plane invariant must be visible in the rendered body — the
    agent never claims to fix anything itself."""
    fixture = FIXTURE_DIR / "slow_follower.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    drafter = PostmortemDrafter(source=CannedTelemetrySource.from_trace_file(fixture))
    draft = drafter.draft(anomaly)
    forbidden_phrases = ["agent applied", "automatically fixed", "cluster mutated by agent"]
    for phrase in forbidden_phrases:
        assert phrase.lower() not in draft.body.lower()
    # Affirmative: the body must remind the reader the agent is advisory.
    assert "human" in draft.body.lower() or "advisory" in draft.body.lower()
