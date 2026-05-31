"""Deterministic markdown postmortem template.

Used by:

1. **Tests** — the replay test asserts on stable text.
2. **CI / no-API-key environments** — the agent still produces a useful
   draft without billing the user.
3. **Fallback** — if the Claude strategy errors out at runtime, the
   drafter swaps in the template so the operator gets *something*.

The output sections match the spec exactly: Summary, Impact, Timeline,
Root Cause, Contributing Factors, Lessons, Action Items. The template is
populated from the gathered tool evidence — it's not just an empty form.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..common.anomaly import Anomaly


_KIND_NARRATIVES = {
    "slow_follower": {
        "summary": "A follower's log replication lag breached the configured threshold, "
                    "putting commit liveness at risk if another peer were to fail.",
        "impact": "Reads from the lagging follower may have returned stale state. "
                  "Cluster availability remained intact (quorum was healthy).",
        "root_cause": "A single follower's append-entries pipeline could not keep "
                      "pace with the leader's write rate. The classifier observed "
                      "the lag growing over the telemetry window.",
    },
    "lease_starvation": {
        "summary": "Lease expirations spiked relative to renewals, suggesting "
                    "client renew RPCs were not reaching (or not being applied "
                    "by) the leader in time.",
        "impact": "Clients holding locks may have lost them and seen "
                  "`LockHeldByOtherException` on the next operation. "
                  "Sessions were reaped server-side as the lease ticker advanced.",
        "root_cause": "Either renew RPCs were dropped en route, or the apply path "
                      "for renew commands ran behind the tick reaper. Telemetry "
                      "alone cannot distinguish these without a packet capture.",
    },
    "clock_skew": {
        "summary": "Telemetry timestamps from multiple nodes diverged beyond the "
                    "configured skew tolerance — at least one node's wall clock is "
                    "out of sync with the rest of the cluster.",
        "impact": "Lease TTL math is approximate under skew. False expirations are "
                  "possible if the skew exceeds the clock-skew grace; conversely, "
                  "a fast clock can extend a lease past its intended deadline.",
        "root_cause": "NTP / chrony discipline on one or more nodes is degraded "
                      "or absent. Container-host time sync may have drifted.",
    },
    "split_brain_risk": {
        "summary": "Two or more nodes reported leadership in the same window. "
                    "Raft's term mechanism guarantees only one is authoritative, "
                    "but the divergence indicates instability worth investigating.",
        "impact": "Until terms reconcile, writes routed to the stale leader will "
                  "fail or block. Clients with multi-endpoint failover absorb the "
                  "transient; single-endpoint clients see errors.",
        "root_cause": "A partition healed while the previous leader was still "
                      "asserting leadership, or election timeouts collided.",
    },
    "election_churn": {
        "summary": "Term changes occurred at a rate far above steady-state, "
                    "indicating no node could hold leadership long enough to commit.",
        "impact": "Writes block until a stable leader emerges; clients see "
                  "elevated p99 latencies and may exhaust retry budgets.",
        "root_cause": "Network or scheduler noise prevented at least one of the "
                      "follower → candidate → leader transitions from completing "
                      "before the next election timer fired.",
    },
    "none": {
        "summary": "Manual postmortem invocation against a healthy window.",
        "impact": "No user-visible impact observed in the telemetry feed.",
        "root_cause": "Not applicable — no anomaly was detected.",
    },
}


@dataclass(frozen=True)
class TemplateDraftStrategy:
    """No-LLM strategy. Deterministic; same input → same output."""

    title_prefix: str = "AEGIS postmortem"

    def draft(self, *, anomaly: Anomaly, evidence: dict[str, Any]) -> tuple[str, str]:
        """Return ``(title, markdown_body)``."""
        title = self._title(anomaly)
        body = self._body(anomaly, evidence)
        return title, body

    def _title(self, anomaly: Anomaly) -> str:
        kind = anomaly.kind.replace("_", " ").title()
        date = anomaly.observed_at.date().isoformat()
        return f"[{self.title_prefix}] {date} — {kind} ({anomaly.severity})"

    def _body(self, anomaly: Anomaly, evidence: dict[str, Any]) -> str:
        narrative = _KIND_NARRATIVES.get(anomaly.kind, _KIND_NARRATIVES["none"])
        lines: list[str] = []

        lines.append("> Drafted automatically by the AEGIS M8 postmortem agent.")
        lines.append("> The agent observes — a human SRE edits + signs off.\n")

        lines.append("## Metadata")
        lines.append(f"- **Anomaly kind:** `{anomaly.kind}`")
        lines.append(f"- **Severity:** `{anomaly.severity}`")
        lines.append(f"- **Observed at:** `{anomaly.observed_at.isoformat()}`")
        lines.append(f"- **Window:** `{anomaly.window_seconds:.0f}s`")
        lines.append(f"- **Suggested action class:** `{anomaly.suggested_action_class}`")
        lines.append("")

        lines.append("## Summary")
        lines.append(narrative["summary"])
        lines.append("")

        lines.append("## Impact")
        lines.append(narrative["impact"])
        lines.append("")

        lines.append("## Timeline")
        lines.extend(_render_timeline(evidence.get("timeline") or {}))
        lines.append("")

        lines.append("## Root Cause")
        # M13: lead the section with the ranked causal hypothesis + cited
        # most-similar past incident before the prose narrative.
        lines.extend(_render_ranked_hypotheses(evidence))
        lines.append("")
        lines.append(narrative["root_cause"])
        lines.append("")
        lines.extend(_render_root_cause_evidence(anomaly, evidence))
        lines.append("")

        lines.append("## Contributing Factors")
        lines.extend(_render_contributing(anomaly, evidence))
        lines.append("")

        lines.append("## Lessons")
        lines.extend(_render_lessons(anomaly))
        lines.append("")

        lines.append("## Action Items")
        lines.extend(_render_actions(anomaly, evidence))
        lines.append("")

        lines.append("---")
        lines.append("### Appendix — raw evidence")
        lines.append("```json")
        lines.append(json.dumps(_compact_evidence(evidence), indent=2, default=str, sort_keys=True))
        lines.append("```")
        return "\n".join(lines)


def _render_timeline(timeline: dict[str, Any]) -> list[str]:
    events = timeline.get("events") or []
    if not events:
        return ["_(no events observed in the window)_"]
    out = []
    for e in events[:30]:
        meta = []
        for k in ("term", "new_term", "previous_term", "new_leader", "previous_leader"):
            v = e.get("fields", {}).get(k)
            if v:
                meta.append(f"{k}={v}")
        meta_str = f" ({', '.join(meta)})" if meta else ""
        out.append(f"- `{e['at']}` — **{e['type']}** on `{e['node']}`{meta_str}")
    if len(events) > 30:
        out.append(f"- _… {len(events) - 30} more events truncated for brevity_")
    return out


def _render_ranked_hypotheses(evidence: dict[str, Any]) -> list[str]:
    """M13 ranked root-cause block — leads the Root Cause section.

    Renders the diagnoser's ranked candidate causes (cause, confidence,
    evidence) followed by the cited most-similar past incident. Degrades
    gracefully when no diagnosis is present in the evidence dict (older
    callers / tests that build evidence by hand).
    """
    diagnosis = evidence.get("diagnosis") or {}
    hypotheses = diagnosis.get("hypotheses") or []
    if not hypotheses:
        return ["_(no ranked diagnosis available — see anomaly evidence below)_"]

    strategy = diagnosis.get("strategy", "heuristic")
    out = [f"**Ranked root-cause hypothesis** (diagnoser: `{strategy}`):", ""]
    for i, h in enumerate(hypotheses[:5], start=1):
        cause = h.get("cause", "?")
        conf = h.get("confidence", 0.0)
        marker = " ⟵ most likely" if i == 1 else ""
        out.append(f"{i}. **`{cause}`** — confidence {float(conf):.2f}{marker}")
        for ev in (h.get("evidence") or [])[:4]:
            out.append(f"   - {ev}")
    out.append("")

    similar = diagnosis.get("similar_incident")
    if similar:
        out.append(
            f"**Cited similar past incident:** `{similar.get('id', '?')}` "
            f"({similar.get('kind', '?')}) — {_short(similar.get('summary', ''))}")
        if similar.get("remediation"):
            out.append(f"  - Prior remediation: {_short(similar.get('remediation', ''))}")
    else:
        out.append("**Cited similar past incident:** _none retrieved._")
    return out


def _short(s: str, n: int = 160) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _render_root_cause_evidence(anomaly: Anomaly, evidence: dict[str, Any]) -> list[str]:
    out = ["**Anomaly evidence:**"]
    if not anomaly.evidence:
        out.append("- _(none recorded by the classifier)_")
        return out
    for k, v in sorted(anomaly.evidence.items()):
        out.append(f"- `{k}` = `{v}`")
    return out


def _render_contributing(anomaly: Anomaly, evidence: dict[str, Any]) -> list[str]:
    term_history = evidence.get("term_history") or {}
    metric = evidence.get("primary_metric") or {}
    factors: list[str] = []
    if term_history.get("term_change_count"):
        factors.append(f"- **Term churn:** {term_history['term_change_count']} term changes within ±150s of the anomaly.")
    if term_history.get("leader_change_count"):
        factors.append(f"- **Leader churn:** {term_history['leader_change_count']} leader changes within ±150s of the anomaly.")
    if metric.get("series"):
        for s in metric["series"][:5]:
            labels = ",".join(f"{k}={v}" for k, v in sorted(s.get("labels", {}).items()))
            factors.append(
                f"- **Metric `{metric['name']}`** [{labels}]: "
                f"min={s['min']:.2f}, max={s['max']:.2f}, mean={s['mean']:.2f} over {s['count']} samples."
            )
    if not factors:
        factors.append("- _No additional contributing factors surfaced by the bounded tool budget._")
    return factors


def _render_lessons(anomaly: Anomaly) -> list[str]:
    common = [
        "- The classifier saw the signal before a human did — keep the M5 telemetry pipeline healthy.",
        "- The agent observed but did not mutate. Every action below is for a human reviewer to take.",
    ]
    specific = {
        "slow_follower": [
            "- Single-follower lag does not break liveness, but compounds risk if another peer fails. Watch this metric continuously."
        ],
        "lease_starvation": [
            "- Lease TTL is a knob, not a substitute for fixing renewal-path congestion. The PR that gets opened is a band-aid."
        ],
        "clock_skew": [
            "- Clock-skew grace masks symptoms. Treat the underlying NTP problem; don't normalise wide grace windows."
        ],
        "split_brain_risk": [
            "- Two leaders for seconds is *expected* on partition heal. Two leaders for tens of seconds is not — investigate."
        ],
        "election_churn": [
            "- Election storms cascade. Find the root noise source (network, scheduler) before tuning timeouts further."
        ],
    }
    return common + specific.get(anomaly.kind, [])


def _render_actions(anomaly: Anomaly, evidence: dict[str, Any]) -> list[str]:
    common = [
        f"- [ ] **Review the M7 config-tuning PR** linked to this incident "
        f"(if one opened) — assess fit, merge or close.",
        f"- [ ] **Validate telemetry coverage** for `{anomaly.kind}` — were all "
        f"relevant signals captured? Patch M5 if not.",
    ]
    similar = (evidence.get("similar_past_incidents") or {}).get("matches") or []
    if similar:
        common.append(f"- [ ] **Compare with prior incidents:** "
                       + ", ".join(f"`{c.get('id', '?')}`" for c in similar))
    specific = {
        "slow_follower": [
            "- [ ] Inspect the lagging follower's host — disk pressure, GC pauses, CPU saturation."
        ],
        "lease_starvation": [
            "- [ ] Check the lease tick scheduler's wall-clock budget and the apply queue depth."
        ],
        "clock_skew": [
            "- [ ] Confirm NTP / chrony is running and synchronised on every node host."
        ],
        "split_brain_risk": [
            "- [ ] Audit recent partition events; confirm the stale leader stepped down with a lower term."
        ],
        "election_churn": [
            "- [ ] Identify the noise source (network drop tests, scheduler trace, recent deploys) before changing timeouts."
        ],
    }
    return common + specific.get(anomaly.kind, [])


def _compact_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """Trim verbose fields so the appendix doesn't dominate the issue body."""
    timeline = dict(evidence.get("timeline") or {})
    if isinstance(timeline.get("events"), list):
        timeline["events"] = timeline["events"][:10]
    compact = dict(evidence)
    compact["timeline"] = timeline
    return compact
