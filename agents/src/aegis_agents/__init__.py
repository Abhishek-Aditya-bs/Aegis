"""AEGIS control-plane agents.

Public surface:

- :mod:`aegis_agents.common` — :class:`Anomaly` model, telemetry samples, window aggregator.
- :mod:`aegis_agents.classifier` — anomaly classifier (LangGraph + heuristics).
- :mod:`aegis_agents.proposer` — config-diff PR publisher.
"""

from .common.anomaly import Anomaly
from .common.telemetry import RaftEventSample, MetricSample, TelemetryWindow

__all__ = ["Anomaly", "RaftEventSample", "MetricSample", "TelemetryWindow"]
