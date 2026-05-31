"""LangGraph state machine wrapping the rule classifiers.

The pipeline is:

    ingest_window → score_rules → consolidate → emit

We use LangGraph not because we need branching control flow today, but
because:

1. The postmortem drafter reuses parts of this graph and benefits from a
   uniform orchestration substrate.
2. Adding an LLM-augmented summary node later, on the boundary between
   classification and postmortem drafting, is a single ``add_node`` away.

If LangGraph isn't importable the module falls back to a hand-rolled
linear pipeline so unit tests stay green on minimal CI installs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..common.anomaly import Anomaly
from ..common.telemetry import TelemetryWindow
from .rules import ALL_RULES, Rule, RuleConfig, RuleResult


SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}


@dataclass
class ClassifierState:
    window: TelemetryWindow
    config: RuleConfig = field(default_factory=RuleConfig)
    rule_results: list[RuleResult] = field(default_factory=list)
    anomaly: Anomaly | None = None


def _ingest(state: ClassifierState) -> ClassifierState:
    # Hook for future enrichment (e.g. fetch a snapshot of cluster role from
    # the REST surface). Today the window is already populated by the caller.
    return state


def _score(state: ClassifierState, rules: tuple[Rule, ...] = ALL_RULES) -> ClassifierState:
    results = [rule(state.window, state.config) for rule in rules]
    state.rule_results = [r for r in results if r.kind != "none" or r.confidence > 0]
    return state


def _consolidate(state: ClassifierState) -> ClassifierState:
    observed_at = state.window.ended_at
    window_seconds = state.window.duration_seconds or 30.0

    if not state.rule_results:
        state.anomaly = Anomaly.healthy(observed_at=observed_at, window_seconds=window_seconds)
        return state

    # Pick highest severity; break ties by confidence.
    best = max(
        state.rule_results,
        key=lambda r: (SEVERITY_RANK[r.severity], r.confidence),
    )
    state.anomaly = Anomaly(
        kind=best.kind,
        severity=best.severity,
        evidence=dict(best.evidence),
        suggested_action_class=best.suggested_action_class,
        observed_at=observed_at,
        window_seconds=window_seconds,
    )
    return state


class ClassifierGraph:
    """LangGraph-orchestrated classifier with a hand-rolled fallback.

    Construction does not raise even if langgraph isn't available — the
    fallback path is used. This lets ``pytest`` work without optional deps.
    """

    def __init__(self, *, rules: tuple[Rule, ...] = ALL_RULES, config: RuleConfig | None = None):
        self._rules = rules
        self._config = config or RuleConfig()
        self._compiled = self._build_langgraph()

    def _build_langgraph(self):
        try:
            from langgraph.graph import StateGraph, START, END  # type: ignore
        except Exception:
            return None

        def ingest_node(state: dict) -> dict:
            s = _ingest(ClassifierState(window=state["window"], config=self._config))
            return {"window": s.window, "config": s.config}

        def score_node(state: dict) -> dict:
            s = _score(
                ClassifierState(window=state["window"], config=state.get("config", self._config)),
                rules=self._rules,
            )
            return {**state, "rule_results": s.rule_results}

        def consolidate_node(state: dict) -> dict:
            s = ClassifierState(
                window=state["window"],
                config=state.get("config", self._config),
                rule_results=state.get("rule_results", []),
            )
            s = _consolidate(s)
            return {**state, "anomaly": s.anomaly}

        builder: Any = StateGraph(dict)
        builder.add_node("ingest", ingest_node)
        builder.add_node("score", score_node)
        builder.add_node("consolidate", consolidate_node)
        builder.add_edge(START, "ingest")
        builder.add_edge("ingest", "score")
        builder.add_edge("score", "consolidate")
        builder.add_edge("consolidate", END)
        return builder.compile()

    def classify(self, window: TelemetryWindow) -> Anomaly:
        if self._compiled is not None:
            try:
                final = self._compiled.invoke({"window": window, "config": self._config})
                anomaly = final.get("anomaly")
                if anomaly is not None:
                    return anomaly
            except Exception:
                # Fall back to the deterministic pipeline if LangGraph misbehaves.
                pass
        state = ClassifierState(window=window, config=self._config)
        return _consolidate(_score(_ingest(state), rules=self._rules)).anomaly  # type: ignore[return-value]


def classify_window(window: TelemetryWindow, *, config: RuleConfig | None = None) -> Anomaly:
    """One-shot convenience for tests + replay scripts."""
    return ClassifierGraph(config=config).classify(window)
