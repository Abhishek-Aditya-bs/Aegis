"""Tests for the retrieval-augmented (LLM) root-cause diagnoser (M13).

:class:`RetrievalAugmentedDiagnoser` retrieves top-k similar past incidents
and asks Claude to rank the hypotheses. These tests never touch the network
and need no ``ANTHROPIC_API_KEY`` — a scripted fake client is injected via
``client_factory`` (mirroring ``test_postmortem_claude_strategy.py``), and the
graceful-degradation path is exercised by making the client unavailable.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegis_agents.classifier.replay import Trace, replay_trace
from aegis_agents.postmortem.corpus import ROOT_CAUSES
from aegis_agents.postmortem.diagnosis import (
    HeuristicDiagnoser,
    RetrievalAugmentedDiagnoser,
)
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource

FIXTURE_DIR = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------------- #
# Fake Anthropic SDK plumbing (scripted, no network)                          #
# --------------------------------------------------------------------------- #
def _text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _response(text: str) -> SimpleNamespace:
    return SimpleNamespace(content=[_text_block(text)], stop_reason="end_turn")


class _FakeMessages:
    def __init__(self, scripted_text: str):
        self._text = scripted_text
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _response(self._text)


class _FakeClient:
    def __init__(self, scripted_text: str):
        self.messages = _FakeMessages(scripted_text)


def _load(stem: str):
    fixture = FIXTURE_DIR / f"{stem}.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    source = CannedTelemetrySource.from_trace_file(fixture)
    return anomaly, trace.window, source


# --------------------------------------------------------------------------- #
# Happy path — mocked client returns a ranked hypothesis                      #
# --------------------------------------------------------------------------- #
def test_rag_returns_ranked_hypothesis_from_mocked_client():
    anomaly, window, source = _load("slow_follower")
    # The "LLM" reorders/annotates the ranking and returns strict JSON.
    scripted = json.dumps({
        "hypotheses": [
            {"cause": "slow_follower_disk", "confidence": 0.9,
             "evidence": ["follower node3 lag 420 with no leadership churn",
                          "retrieved INC-2026-03-14 matches disk-bound follower"]},
            {"cause": "network_partition", "confidence": 0.2,
             "evidence": ["no concurrent leaders observed"]},
        ]
    })
    diag = RetrievalAugmentedDiagnoser(
        client_factory=lambda: _FakeClient(scripted))
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)

    assert result.strategy == "retrieval_augmented"
    assert result.top.cause == "slow_follower_disk"
    assert result.top.confidence == pytest.approx(0.9)
    assert result.top.evidence  # populated by the model
    # Ranking preserves the model's order.
    assert result.top_k_causes(2) == ["slow_follower_disk", "network_partition"]
    # All causes are from the taxonomy.
    assert all(h.cause in ROOT_CAUSES for h in result.hypotheses)


def test_rag_actually_calls_the_client_with_a_prompt():
    anomaly, window, source = _load("election_churn")
    fake = _FakeClient(json.dumps({"hypotheses": [
        {"cause": "election_storm", "confidence": 0.95, "evidence": ["6 term changes"]}]}))
    diag = RetrievalAugmentedDiagnoser(client_factory=lambda: fake)
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)

    assert result.top.cause == "election_storm"
    # The client was invoked exactly once with the diagnosis system prompt + a
    # user message that embedded the retrieved incidents (RAG) and the baseline.
    assert len(fake.messages.calls) == 1
    call = fake.messages.calls[0]
    assert "root cause" in call["system"].lower()
    user_msg = call["messages"][0]["content"]
    assert "Retrieved similar past incidents" in user_msg
    assert "Deterministic baseline ranking" in user_msg


def test_rag_drops_invalid_cause_labels_from_model_output():
    """A hallucinated cause label outside the taxonomy must be discarded, not
    surfaced as a hypothesis."""
    anomaly, window, source = _load("slow_follower")
    scripted = json.dumps({"hypotheses": [
        {"cause": "gremlins_in_the_disk", "confidence": 0.99, "evidence": ["made up"]},
        {"cause": "slow_follower_disk", "confidence": 0.8, "evidence": ["real signal"]},
    ]})
    diag = RetrievalAugmentedDiagnoser(client_factory=lambda: _FakeClient(scripted))
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)
    assert result.strategy == "retrieval_augmented"
    assert [h.cause for h in result.hypotheses] == ["slow_follower_disk"]


# --------------------------------------------------------------------------- #
# Graceful degradation → heuristic baseline                                   #
# --------------------------------------------------------------------------- #
def test_rag_degrades_to_heuristic_when_client_unavailable(monkeypatch):
    """No api key + no anthropic package → the default client factory raises;
    the diagnoser must fall back to the heuristic baseline and tag it."""
    monkeypatch.setitem(__import__("sys").modules, "anthropic", None)
    anomaly, window, source = _load("slow_follower")
    diag = RetrievalAugmentedDiagnoser()  # default factory → import anthropic → None
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)

    assert result.strategy == "retrieval_augmented(fallback=heuristic)"
    # Still produces a correct, ranked baseline diagnosis.
    assert result.top.cause == "slow_follower_disk"

    baseline = HeuristicDiagnoser().diagnose(anomaly=anomaly, window=window, source=source)
    assert result.top_k_causes(3) == baseline.top_k_causes(3)


def test_rag_degrades_when_api_call_raises():
    """A runtime API error (auth/network) mid-call falls back, not crashes."""
    class _Boom:
        def create(self, **_kwargs):
            raise RuntimeError("simulated 401 from the Anthropic API")

    anomaly, window, source = _load("clock_skew")
    diag = RetrievalAugmentedDiagnoser(
        client_factory=lambda: SimpleNamespace(messages=_Boom()))
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)
    assert result.strategy == "retrieval_augmented(fallback=heuristic)"
    assert result.top.cause == "clock_drift"


def test_rag_degrades_when_model_returns_unparseable_text():
    """If the model returns prose with no JSON, fall back rather than emit an
    empty ranking."""
    anomaly, window, source = _load("lease_starvation")
    diag = RetrievalAugmentedDiagnoser(
        client_factory=lambda: _FakeClient("I think it might be the leases, hard to say."))
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)
    assert result.strategy == "retrieval_augmented(fallback=heuristic)"
    assert result.top.cause == "lease_starvation"


def test_rag_tolerates_json_wrapped_in_prose_or_fences():
    """A ```json fenced block or surrounding prose must still parse."""
    anomaly, window, source = _load("split_brain_risk")
    scripted = (
        "Here is my analysis.\n```json\n"
        + json.dumps({"hypotheses": [
            {"cause": "network_partition", "confidence": 0.88,
             "evidence": ["two concurrent leaders"]}]})
        + "\n```\nHope that helps."
    )
    diag = RetrievalAugmentedDiagnoser(client_factory=lambda: _FakeClient(scripted))
    result = diag.diagnose(anomaly=anomaly, window=window, source=source)
    assert result.strategy == "retrieval_augmented"
    assert result.top.cause == "network_partition"
