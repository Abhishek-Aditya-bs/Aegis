"""Orchestrator — gathers tool evidence then asks a strategy to render markdown.

Why a separate orchestrator instead of letting the strategy own tool
calls itself: the template strategy is deterministic and doesn't need
the agent loop; the Claude strategy uses tool-use natively. Both
benefit from a shared pre-gather pass so:

1. Tests can assert on the evidence dict directly.
2. The Claude strategy starts with seed evidence (cheaper, fewer tool
   round-trips).
3. The classifier output and the postmortem use the *same* anomaly
   evidence shape — no silent divergence.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..common.anomaly import Anomaly
from ..common.telemetry import TelemetryWindow
from .diagnosis import Diagnoser, HeuristicDiagnoser, window_from_anomaly_source
from .telemetry_source import TelemetrySource
from .template import TemplateDraftStrategy
from .tools import (
    correlate_metric,
    find_similar_past_incident,
    get_raft_term_history,
    get_timeline,
)


REQUIRED_SECTIONS = (
    "Summary",
    "Impact",
    "Timeline",
    "Root Cause",
    "Contributing Factors",
    "Lessons",
    "Action Items",
)


class DraftStrategy(Protocol):
    def draft(self, *, anomaly: Anomaly, evidence: dict) -> tuple[str, str]:
        ...


@dataclass(frozen=True)
class PostmortemDraft:
    title: str
    body: str
    evidence: dict
    anomaly: Anomaly

    def has_required_sections(self) -> bool:
        return all(f"## {s}" in self.body for s in REQUIRED_SECTIONS)

    def missing_sections(self) -> list[str]:
        return [s for s in REQUIRED_SECTIONS if f"## {s}" not in self.body]


@dataclass
class PostmortemDrafter:
    source: TelemetrySource
    strategy: DraftStrategy = None  # type: ignore[assignment]
    metric_hint: str | None = None
    fallback: DraftStrategy = None  # type: ignore[assignment]
    diagnoser: Diagnoser = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.strategy is None:
            self.strategy = TemplateDraftStrategy()
        if self.fallback is None:
            self.fallback = TemplateDraftStrategy()
        if self.diagnoser is None:
            # Default ranked diagnosis is the deterministic baseline — keeps the
            # default postmortem path keyless. The RAG diagnoser is opt-in.
            self.diagnoser = HeuristicDiagnoser()

    def gather(self, anomaly: Anomaly) -> dict:
        """Pre-pull the evidence dict the template strategy renders from.

        The Claude strategy still gets to query tools itself; this is the
        seed it starts with. Keeping ``gather`` pure (no LLM by default) is
        what makes the M8 replay tests deterministic — the default diagnoser
        is the heuristic baseline.
        """
        around = anomaly.observed_at
        metric_name = self.metric_hint or _default_metric_for(anomaly.kind)
        primary_metric = correlate_metric(self.source, name=metric_name,
                                           around=around, window_seconds=300.0) if metric_name else {}

        diagnosis = self._diagnose(anomaly)

        return {
            "timeline": get_timeline(self.source, around=around, window_seconds=120.0),
            "term_history": get_raft_term_history(self.source, around=around, window_seconds=300.0),
            "primary_metric": primary_metric,
            "similar_past_incidents": find_similar_past_incident(
                self.source, query=_query_for(anomaly), kind=anomaly.kind, limit=3),
            "diagnosis": diagnosis.to_dict(),
        }

    def _diagnose(self, anomaly: Anomaly):
        """Run the ranked root-cause diagnoser (M13).

        Never fatal: if the diagnoser raises (e.g. an injected RAG client
        explodes outside its own fallback), we fall back to the heuristic
        baseline so the postmortem still leads with a ranked block.
        """
        window = window_from_anomaly_source(anomaly, self.source)
        try:
            return self.diagnoser.diagnose(anomaly=anomaly, window=window, source=self.source)
        except Exception:
            return HeuristicDiagnoser().diagnose(anomaly=anomaly, window=window, source=self.source)

    def draft(self, anomaly: Anomaly) -> PostmortemDraft:
        evidence = self.gather(anomaly)
        try:
            title, body = self.strategy.draft(anomaly=anomaly, evidence=evidence)
        except Exception:
            title, body = self.fallback.draft(anomaly=anomaly, evidence=evidence)
        return PostmortemDraft(title=title, body=body, evidence=evidence, anomaly=anomaly)


def _default_metric_for(kind: str) -> str | None:
    return {
        "slow_follower": "aegis_raft_log_lag",
        "lease_starvation": "aegis_lease_expirations_total",
        "clock_skew": "aegis_raft_term",
        "split_brain_risk": "aegis_raft_is_leader",
        "election_churn": "aegis_raft_term",
        "none": None,
    }.get(kind)


def _query_for(anomaly: Anomaly) -> str:
    base = anomaly.kind.replace("_", " ")
    follower = anomaly.evidence.get("follower") if isinstance(anomaly.evidence, dict) else None
    return f"{base} {follower}".strip() if follower else base
