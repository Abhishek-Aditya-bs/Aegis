"""Deterministic anomaly classifier (no LLM in the decision path).

Public surface:

- :class:`ClassifierGraph` — LangGraph-orchestrated state machine that
  consumes a :class:`TelemetryWindow` and emits an :class:`Anomaly`.
- :func:`classify_window` — sync entry point for tests + the CLI runner.
"""

from .graph import ClassifierGraph, classify_window
from .rules import RuleResult

__all__ = ["ClassifierGraph", "classify_window", "RuleResult"]
