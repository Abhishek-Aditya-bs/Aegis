"""Ranked root-cause diagnosis.

Upgrades the postmortem from prose-only to a **ranked causal hypothesis**:
given an incident's telemetry, produce a ranked list of candidate root
causes, each with a confidence and a list of human-readable evidence
strings::

    [{"cause": "slow_follower_disk", "confidence": 0.82, "evidence": [...]}, ...]

Two strategies share one interface (:class:`Diagnoser`):

- :class:`HeuristicDiagnoser` — the deterministic BASELINE. Reuses the
  deterministic classifier rules (the *same* signals the decision path
  uses), adds cross-signal correlation, and blends in retrieval
  (:func:`find_similar_past_incident`). Fully offline, no API key, no
  network — the thing CI scores.

- :class:`RetrievalAugmentedDiagnoser` — the LLM path (RAG). Retrieves the
  top-k similar past incidents and asks Claude (via the existing Anthropic
  tool-use machinery) to rank the hypotheses with evidence. It **degrades to
  the heuristic baseline** when the ``anthropic`` package is missing, no API
  key is set, or any API call fails — the same graceful-fallback contract as
  the drafter. In tests it's exercised with a mocked Anthropic client.

The LLM stays strictly in the postmortem-diagnosis path — never the
classifier decision path, never the data plane. The default postmortem
still uses :class:`HeuristicDiagnoser` and needs no key.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ..common.anomaly import Anomaly
from ..common.telemetry import (
    MetricSample,
    RaftEventSample,
    TelemetryWindow,
)
from ..classifier.rules import ALL_RULES, RuleConfig, RuleResult
from .corpus import KIND_TO_ROOT_CAUSE, ROOT_CAUSES
from .telemetry_source import CannedTelemetrySource, TelemetrySource
from .tools import find_similar_past_incident


@dataclass(frozen=True)
class Hypothesis:
    """One candidate root cause in a ranked diagnosis."""

    cause: str
    confidence: float
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cause": self.cause,
            "confidence": round(self.confidence, 4),
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class DiagnosisResult:
    """A ranked list of hypotheses plus the cited most-similar past incident."""

    hypotheses: list[Hypothesis]
    similar_incident: dict[str, Any] | None
    strategy: str  # "heuristic" | "retrieval_augmented" | "retrieval_augmented(fallback=heuristic)"

    @property
    def top(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None

    def top_k_causes(self, k: int) -> list[str]:
        return [h.cause for h in self.hypotheses[:k]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "hypotheses": [h.to_dict() for h in self.hypotheses],
            "similar_incident": self.similar_incident,
        }


class Diagnoser(Protocol):
    """Common interface for the heuristic + RAG diagnosers."""

    def diagnose(self, *, anomaly: Anomaly, window: TelemetryWindow,
                 source: TelemetrySource) -> DiagnosisResult:
        ...


# --------------------------------------------------------------------------- #
# Heuristic baseline                                                          #
# --------------------------------------------------------------------------- #
@dataclass
class HeuristicDiagnoser:
    """Deterministic ranked diagnoser — the baseline the LLM must beat.

    Pipeline:

    1. Run the five deterministic classifier rules over the window. Each
       fired rule maps to a candidate root cause via
       :data:`KIND_TO_ROOT_CAUSE`, scored by the rule's own confidence.
    2. Apply cross-signal correlation bonuses — e.g. concurrent lag *and*
       leader churn nudges ``network_partition`` above a plain
       ``slow_follower_disk``; lag with no churn reinforces the disk story.
    3. Blend in retrieval: a strong ``find_similar_past_incident`` match for a
       cause adds a small confidence bonus and is cited as evidence.
    4. If nothing fires, ``healthy`` wins with the residual confidence.

    Same-input → same-output (no RNG, no clock reads), so the eval harness is
    reproducible in CI.
    """

    config: RuleConfig = field(default_factory=RuleConfig)
    retrieval_bonus: float = 0.08

    def diagnose(self, *, anomaly: Anomaly, window: TelemetryWindow,
                 source: TelemetrySource) -> DiagnosisResult:
        scores: dict[str, float] = {c: 0.0 for c in ROOT_CAUSES}
        evidence: dict[str, list[str]] = {c: [] for c in ROOT_CAUSES}

        rule_results = [rule(window, self.config) for rule in ALL_RULES]
        fired = [r for r in rule_results if r.kind != "none" and r.confidence > 0]

        for r in fired:
            cause = KIND_TO_ROOT_CAUSE.get(r.kind, "healthy")
            # Severity weights the base score so a critical signal outranks a
            # marginal warning even when raw confidences are close.
            sev_weight = {"info": 0.4, "warning": 0.7, "critical": 1.0}.get(r.severity, 0.7)
            scores[cause] = max(scores[cause], r.confidence * sev_weight)
            evidence[cause].extend(_rule_evidence(r))

        self._apply_cross_signal(window, scores, evidence, fired)

        # Retrieval: cite + lightly boost the cause of the best similar incident.
        similar = self._retrieve(anomaly, source)
        best_match = (similar.get("matches") or [None])[0] if similar else None
        if best_match:
            matched_kind = best_match.get("kind", "")
            matched_cause = KIND_TO_ROOT_CAUSE.get(matched_kind, None)
            if matched_cause and scores.get(matched_cause, 0.0) > 0.0 and best_match.get("score", 0) > 0:
                scores[matched_cause] = _clamp(scores[matched_cause] + self.retrieval_bonus)
                evidence[matched_cause].append(
                    f"retrieval: similar past incident {best_match.get('id', '?')} "
                    f"({matched_kind}) — {_short(best_match.get('summary', ''))}"
                )

        if not any(v > 0 for v in scores.values()):
            scores["healthy"] = 0.9
            evidence["healthy"].append(
                "no anomaly rule fired over the telemetry window")

        hypotheses = self._rank(scores, evidence)
        return DiagnosisResult(
            hypotheses=hypotheses,
            similar_incident=best_match,
            strategy="heuristic",
        )

    # ----------------------------------------------------------------- internals
    def _retrieve(self, anomaly: Anomaly, source: TelemetrySource) -> dict[str, Any]:
        return _retrieve_similar(anomaly, source, limit=3)

    def _apply_cross_signal(self, window: TelemetryWindow,
                            scores: dict[str, float], evidence: dict[str, list[str]],
                            fired: list[RuleResult]) -> None:
        kinds = {r.kind for r in fired}
        term_changes = len(window.events_of("term_changed"))
        leader_changes = len(window.events_of("leader_changed"))
        churn = max(term_changes, leader_changes)

        # Lag co-occurring with leadership churn points at a partition, not a
        # plain slow disk — promote network_partition, dampen the disk story.
        if "slow_follower" in kinds and churn >= 1:
            bump = min(0.25, 0.08 * churn)
            scores["network_partition"] = _clamp(scores["network_partition"] + bump)
            evidence["network_partition"].append(
                f"cross-signal: follower lag co-occurs with {churn} leadership "
                f"change(s) — consistent with a partition/link fault, not just disk")
            scores["slow_follower_disk"] = max(0.0, scores["slow_follower_disk"] - 0.05)
            evidence["slow_follower_disk"].append(
                "cross-signal: leadership churn present, so isolated-disk cause is less likely")
        elif "slow_follower" in kinds and churn == 0:
            evidence["slow_follower_disk"].append(
                "cross-signal: lag with zero leadership churn — isolated host (disk/IO) cause")

        # Split-brain with election churn is a classic partition-heal signature.
        if "split_brain_risk" in kinds and churn >= 1:
            scores["network_partition"] = _clamp(scores["network_partition"] + 0.05)
            evidence["network_partition"].append(
                f"cross-signal: concurrent leaders plus {churn} term change(s) — partition heal")

        # Election churn without any lag/lease signal is a pure election storm.
        if "election_churn" in kinds and "slow_follower" not in kinds and "split_brain_risk" not in kinds:
            evidence["election_storm"].append(
                "cross-signal: term churn with no follower-lag or split-brain signal — "
                "self-sustaining election storm")

    def _rank(self, scores: dict[str, float],
              evidence: dict[str, list[str]]) -> list[Hypothesis]:
        ranked = [
            Hypothesis(cause=c, confidence=_clamp(s), evidence=evidence[c])
            for c, s in scores.items()
            if s > 0.0
        ]
        # Stable, deterministic order: confidence desc, then cause name.
        ranked.sort(key=lambda h: (-h.confidence, h.cause))
        if not ranked:
            ranked = [Hypothesis(cause="healthy", confidence=0.9,
                                 evidence=["no anomaly signal present"])]
        return ranked


def _retrieve_similar(anomaly: Anomaly, source: TelemetrySource, *, limit: int) -> dict[str, Any]:
    """RAG retrieval for the diagnoser.

    First a free-text bag-of-words search over the whole catalogue (so a match
    can corroborate *or* contradict the rule signal); if that returns nothing
    (the canned bag-of-words tool is brittle), fall back to a ``kind``-filtered
    lookup so a plausible same-class incident is still surfaced — which is what
    an SRE would actually pull up.
    """
    query = anomaly.kind.replace("_", " ")
    follower = anomaly.evidence.get("follower") if isinstance(anomaly.evidence, dict) else None
    if follower:
        query = f"{query} {follower}"
    free = find_similar_past_incident(source, query=query, kind=None, limit=limit)
    if free.get("matches"):
        return free
    if anomaly.kind != "none":
        return find_similar_past_incident(source, query=query, kind=anomaly.kind, limit=limit)
    return free


def _rule_evidence(r: RuleResult) -> list[str]:
    out = [f"classifier rule `{r.kind}` fired ({r.severity}, confidence={r.confidence:.2f})"]
    ev = r.evidence or {}
    if r.kind == "slow_follower":
        out.append(f"max follower lag = {ev.get('max_lag')} on `{ev.get('follower')}`")
    elif r.kind == "lease_starvation":
        out.append(
            f"{ev.get('expirations')} expirations vs {ev.get('renewals')} renewals "
            f"({ev.get('expirations_per_sec', 0):.2f}/s)")
    elif r.kind == "clock_skew":
        out.append(
            f"timestamp spread {ev.get('spread_ms', 0):.0f}ms / future offset "
            f"{ev.get('future_offset_ms', 0):.0f}ms across {ev.get('nodes_observed')} nodes")
    elif r.kind == "split_brain_risk":
        out.append(f"concurrent leaders: {ev.get('concurrent_leaders')}")
    elif r.kind == "election_churn":
        out.append(
            f"{ev.get('term_changes')} term changes / {ev.get('leader_changes')} "
            f"leader changes in window")
    return out


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _short(s: str, n: int = 90) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------- #
# Retrieval-augmented (LLM) diagnoser                                         #
# --------------------------------------------------------------------------- #
DIAGNOSIS_SYSTEM_PROMPT = """\
You are AEGIS, the operations agent for a Raft-based distributed coordination
service. You are diagnosing the ROOT CAUSE of an incident from telemetry plus
retrieved similar past incidents. You are advisory only.

Produce a RANKED list of candidate root causes. The only valid cause labels are:
  slow_follower_disk, network_partition, clock_drift, election_storm,
  lease_starvation, healthy

Rules:
1. Use only the supplied telemetry summary, the retrieved similar incidents,
   and the deterministic baseline ranking you are given. Do not invent numbers.
2. Rank by likelihood. The most likely cause is first. Include a confidence in
   [0,1] and 1-3 short evidence strings citing the specific signal for each.
3. If the telemetry shows no anomaly, rank `healthy` first.
4. Return ONLY a JSON object, no prose:
   {"hypotheses": [{"cause": "...", "confidence": 0.0, "evidence": ["..."]}, ...]}
"""


@dataclass
class RetrievalAugmentedDiagnoser:
    """LLM-with-retrieval diagnoser (RAG). Degrades to the heuristic baseline.

    ``client_factory`` returns an Anthropic-style client exposing
    ``messages.create(...)``. It defaults to constructing a real
    ``anthropic.Anthropic`` lazily (so importing this module never requires
    the package). Tests inject a factory that returns a scripted fake client —
    no network, no key — exactly like ``test_postmortem_claude_strategy.py``.

    On *any* failure (missing package, no key, API error, unparseable
    response) it falls back to :class:`HeuristicDiagnoser` and tags the result
    strategy accordingly, so the caller always gets a ranked diagnosis.
    """

    model: str = "claude-opus-4-8"
    api_key: str | None = None
    top_k_retrieval: int = 3
    max_tokens: int = 1024
    baseline: HeuristicDiagnoser = field(default_factory=HeuristicDiagnoser)
    client_factory: Any = None  # callable() -> client, or None for default

    def diagnose(self, *, anomaly: Anomaly, window: TelemetryWindow,
                 source: TelemetrySource) -> DiagnosisResult:
        baseline_result = self.baseline.diagnose(
            anomaly=anomaly, window=window, source=source)
        try:
            client = self._client()
            retrieved = self._retrieve(anomaly, source)
            llm_hyps = self._call_llm(client, anomaly, window, retrieved, baseline_result)
            if not llm_hyps:
                raise RuntimeError("LLM returned no usable hypotheses")
            return DiagnosisResult(
                hypotheses=llm_hyps,
                similar_incident=(retrieved.get("matches") or [None])[0],
                strategy="retrieval_augmented",
            )
        except Exception:
            # Graceful fallback — same contract as the postmortem drafter.
            return DiagnosisResult(
                hypotheses=baseline_result.hypotheses,
                similar_incident=baseline_result.similar_incident,
                strategy="retrieval_augmented(fallback=heuristic)",
            )

    # ----------------------------------------------------------------- internals
    def _client(self):
        if self.client_factory is not None:
            return self.client_factory()
        from anthropic import Anthropic  # type: ignore  # pragma: no cover

        return Anthropic(api_key=self.api_key) if self.api_key else Anthropic()

    def _retrieve(self, anomaly: Anomaly, source: TelemetrySource) -> dict[str, Any]:
        return _retrieve_similar(anomaly, source, limit=self.top_k_retrieval)

    def _call_llm(self, client, anomaly: Anomaly, window: TelemetryWindow,
                  retrieved: dict[str, Any], baseline: DiagnosisResult) -> list[Hypothesis]:
        prompt = _diagnosis_user_message(anomaly, window, retrieved, baseline)
        response = client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=DIAGNOSIS_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        text = _join_text_blocks(getattr(response, "content", []) or [])
        return _parse_hypotheses(text)


def _diagnosis_user_message(anomaly: Anomaly, window: TelemetryWindow,
                            retrieved: dict[str, Any],
                            baseline: DiagnosisResult) -> str:
    telemetry = _summarise_window(window)
    return (
        "Diagnose the root cause of this incident.\n\n"
        "## Anomaly (from the deterministic anomaly classifier)\n"
        + json.dumps(anomaly.to_dict(), default=str, indent=2)
        + "\n\n## Telemetry summary\n"
        + json.dumps(telemetry, default=str, indent=2)
        + "\n\n## Retrieved similar past incidents (RAG)\n"
        + json.dumps(retrieved.get("matches", []), default=str, indent=2)
        + "\n\n## Deterministic baseline ranking (for reference)\n"
        + json.dumps([h.to_dict() for h in baseline.hypotheses], default=str, indent=2)
        + "\n\nReturn the ranked hypotheses JSON now."
    )


def _summarise_window(window: TelemetryWindow) -> dict[str, Any]:
    metric_names = sorted({m.name for m in window.metrics})
    return {
        "duration_seconds": window.duration_seconds,
        "term_changes": len(window.events_of("term_changed")),
        "leader_changes": len(window.events_of("leader_changed")),
        "event_types": sorted({e.type for e in window.events}),
        "nodes": sorted(window.nodes()),
        "metric_names": metric_names,
    }


def _parse_hypotheses(text: str) -> list[Hypothesis]:
    payload = _extract_json(text)
    raw = payload.get("hypotheses") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[Hypothesis] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        cause = str(item.get("cause", ""))
        if cause not in ROOT_CAUSES:
            continue
        try:
            conf = _clamp(float(item.get("confidence", 0.0)))
        except (TypeError, ValueError):
            conf = 0.0
        ev = item.get("evidence") or []
        ev_list = [str(e) for e in ev] if isinstance(ev, list) else [str(ev)]
        out.append(Hypothesis(cause=cause, confidence=conf, evidence=ev_list))
    # Preserve the model's ranking order but guard against a degenerate empty set.
    return out


def _extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        return {}
    # Tolerate a fenced ```json block or surrounding prose by slicing to the
    # outermost braces.
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return {}
    try:
        return json.loads(text[start: end + 1])
    except json.JSONDecodeError:
        return {}


def _join_text_blocks(content) -> str:
    out: list[str] = []
    for block in content:
        if getattr(block, "type", None) == "text":
            out.append(getattr(block, "text", "") or "")
        elif isinstance(block, dict) and block.get("type") == "text":
            out.append(block.get("text", "") or "")
    return "\n".join(s for s in out if s)


# --------------------------------------------------------------------------- #
# Convenience                                                                 #
# --------------------------------------------------------------------------- #
def window_from_incident(record, *, default_observed: datetime | None = None) -> TelemetryWindow:
    """Build a :class:`TelemetryWindow` from a corpus :class:`IncidentRecord`.

    Mirrors :meth:`classifier.replay.Trace.from_dict` so the diagnoser scores
    on exactly the same window the classifier sees.
    """
    observed = record.observed_at
    window = TelemetryWindow.empty(observed_at=observed,
                                   window_seconds=record.window_seconds)
    for raw in record.events:
        at = _parse_at(raw.get("at"), observed)
        fields = {str(k): str(v) for k, v in raw.items() if k != "at"}
        window.events.append(RaftEventSample(
            type=str(raw["type"]), node=str(raw.get("node", "")), at=at, fields=fields))
    for raw in record.metrics:
        labels = {str(k): str(v) for k, v in (raw.get("labels") or {}).items()}
        window.metrics.append(MetricSample(
            name=str(raw["name"]), labels=labels, value=float(raw["value"]),
            at=_parse_at(raw.get("at"), observed)))
    return window


def source_from_incident(record) -> CannedTelemetrySource:
    """A :class:`CannedTelemetrySource` over a corpus incident (for retrieval)."""
    window = window_from_incident(record)
    return CannedTelemetrySource.from_window(window)


def window_from_anomaly_source(anomaly: Anomaly, source: TelemetrySource,
                               *, window_seconds: float | None = None) -> TelemetryWindow:
    """Reconstruct the diagnoser's :class:`TelemetryWindow` from a live source.

    The drafter holds a :class:`TelemetrySource` + an :class:`Anomaly` but not
    the original window. We rebuild a window centred on ``anomaly.observed_at``
    by pulling events + the cluster-state metrics the classifier rules read,
    so the heuristic diagnoser scores on the same signals the classifier did.
    """
    from datetime import timedelta

    span = window_seconds if window_seconds is not None else max(anomaly.window_seconds, 30.0)
    observed = anomaly.observed_at
    # Pull a generous bracket so future-stamped (clock-skew) events are included.
    start = observed - timedelta(seconds=span * 2)
    end = observed + timedelta(seconds=span * 2)
    window = TelemetryWindow.empty(observed_at=observed, window_seconds=span)
    try:
        window.events.extend(source.events_between(start, end))
    except Exception:
        pass
    for name in _DIAGNOSIS_METRIC_NAMES:
        try:
            window.metrics.extend(source.metric_samples(name, start, end))
        except Exception:
            continue
    return window


# The cluster-state metrics the classifier rules + cross-signal correlation read.
_DIAGNOSIS_METRIC_NAMES: tuple[str, ...] = (
    "aegis_raft_log_lag",
    "aegis_raft_is_leader",
    "aegis_raft_term",
    "aegis_lease_expirations_total",
    "aegis_lease_renewals_total",
)


def _parse_at(value: Any, default: datetime) -> datetime:
    if value is None:
        return default
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
