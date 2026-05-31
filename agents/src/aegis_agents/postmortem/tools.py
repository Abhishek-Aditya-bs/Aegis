"""The four bounded tools the spec calls out for M8.

Each tool function returns a JSON-serialisable dict. The optional
LLM-narrated strategy (Anthropic Messages SDK tool-use loop) wraps these
into tool definitions; the template strategy calls them directly to
gather evidence before rendering.

Why "bounded": the spec is explicit that the agent gets a small, fixed
tool budget. Two consequences:

1. We don't expose ad-hoc cluster RPCs (kv.get, lock.acquire) as tools.
   Those are control-plane mutations and would violate the
   data-plane-is-LLM-free invariant.
2. Each tool answers from telemetry only — events that already happened.
   The agent reasons about the past; it doesn't poke the cluster.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from .telemetry_source import TelemetrySource


# ---------------------------------------------------------------- get_timeline
def get_timeline(source: TelemetrySource, *, around: datetime,
                 window_seconds: float = 120.0) -> dict[str, Any]:
    """Ordered list of telemetry events in a window around ``around``.

    Bounded to ±``window_seconds/2`` so a stray ``around=epoch`` doesn't
    drag the entire stream into context. Returned events are stable across
    repeated calls.
    """
    half = timedelta(seconds=window_seconds / 2.0)
    start = around - half
    end = around + half
    events = source.events_between(start, end)
    return {
        "window_seconds": window_seconds,
        "centered_at": _iso(around),
        "events": [_event_to_dict(e) for e in events],
        "count": len(events),
    }


# ---------------------------------------------------------------- get_raft_term_history
def get_raft_term_history(source: TelemetrySource, *, around: datetime,
                          window_seconds: float = 300.0) -> dict[str, Any]:
    """Sequence of term changes in the window — the leadership timeline."""
    half = timedelta(seconds=window_seconds / 2.0)
    events = source.events_between(around - half, around + half)
    terms = [
        {
            "node": e.node,
            "at": _iso(e.at),
            "previous_term": _to_int_or_none(e.fields.get("previous_term")),
            "new_term": _to_int_or_none(e.fields.get("new_term")),
        }
        for e in events if e.type == "term_changed"
    ]
    leaders = [
        {
            "node": e.node,
            "at": _iso(e.at),
            "term": _to_int_or_none(e.fields.get("term")),
            "previous_leader": e.fields.get("previous_leader") or None,
            "new_leader": e.fields.get("new_leader") or None,
        }
        for e in events if e.type == "leader_changed"
    ]
    return {
        "window_seconds": window_seconds,
        "term_changes": terms,
        "leader_changes": leaders,
        "term_change_count": len(terms),
        "leader_change_count": len(leaders),
    }


# ---------------------------------------------------------------- correlate_metric
def correlate_metric(source: TelemetrySource, *, name: str,
                     around: datetime, window_seconds: float = 300.0) -> dict[str, Any]:
    """Summary statistics for a metric in the window — what spiked, when, where.

    Returns min/max/mean per label set so the agent can describe behaviour
    ("follower=node3 lag stayed at 420 throughout the window") without
    pulling thousands of raw samples into context.
    """
    half = timedelta(seconds=window_seconds / 2.0)
    samples = source.metric_samples(name, around - half, around + half)
    if not samples:
        return {"name": name, "window_seconds": window_seconds, "series": [], "count": 0}

    by_labels: dict[tuple, list[float]] = {}
    label_dicts: dict[tuple, dict[str, str]] = {}
    for s in samples:
        key = tuple(sorted(s.labels.items()))
        by_labels.setdefault(key, []).append(s.value)
        label_dicts.setdefault(key, dict(s.labels))

    series = []
    for key, values in sorted(by_labels.items(), key=lambda kv: kv[0]):
        n = len(values)
        mean = sum(values) / n
        series.append({
            "labels": label_dicts[key],
            "min": min(values),
            "max": max(values),
            "mean": mean,
            "count": n,
        })
    return {
        "name": name,
        "window_seconds": window_seconds,
        "series": series,
        "count": len(samples),
    }


# ---------------------------------------------------------------- find_similar_past_incident
def find_similar_past_incident(source: TelemetrySource, *, query: str,
                               kind: str | None = None,
                               limit: int = 3) -> dict[str, Any]:
    """Lookup in the local historical-incidents catalogue.

    Without a real embeddings store we fall back to a hybrid match:

    1. Exact ``kind`` filter when supplied.
    2. Bag-of-words scoring of ``query`` against the catalogue summary.

    Returns the top ``limit`` matches with a ``score`` field. The
    template strategy uses these as "Similar past incidents" bullets; the
    LLM-narrated strategy lets the model decide which (if any) to cite.
    """
    catalogue = source.historical_incidents()
    if kind:
        candidates = [c for c in catalogue if c.get("kind") == kind]
    else:
        candidates = list(catalogue)

    if query:
        terms = {t for t in _tokens(query) if len(t) > 2}
        scored = []
        for c in candidates:
            body = f"{c.get('summary','')} {c.get('remediation','')}"
            doc = set(_tokens(body))
            overlap = len(terms & doc)
            scored.append((overlap, c))
        scored.sort(key=lambda kv: kv[0], reverse=True)
        ranked = [{**c, "score": s} for s, c in scored if s > 0 or kind]
    else:
        ranked = [{**c, "score": 0} for c in candidates]

    return {"query": query, "kind": kind, "matches": ranked[:limit], "considered": len(candidates)}


# ---------------------------------------------------------------- helpers
def _event_to_dict(e) -> dict[str, Any]:
    return {"type": e.type, "node": e.node, "at": _iso(e.at), "fields": dict(e.fields)}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _to_int_or_none(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _tokens(s: str) -> list[str]:
    return [t.strip(".,;:()[]\"'").lower() for t in s.split()]
