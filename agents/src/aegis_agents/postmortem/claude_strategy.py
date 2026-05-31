"""Optional LLM-narrated postmortem strategy (Anthropic Messages SDK).

This drives Claude through a bounded tool-use loop using the plain
**Anthropic Messages SDK** (the ``anthropic`` package) — not the
official ``claude-agent-sdk``. A future version could swap in
``claude-agent-sdk`` for native agent orchestration; today we hand-roll
the tool-use loop on top of ``client.messages.create``.

The ``anthropic`` package is an *optional* dependency (the ``claude``
extra), only imported when this strategy actually runs — so ``pytest``
and the default template path need neither the package nor
``ANTHROPIC_API_KEY``. The strategy exposes the four bounded tools to
the model, drives it with a narrow system prompt, and returns the
rendered markdown.

If the package isn't installed or an API call fails, callers should swap
to :class:`TemplateDraftStrategy`. :class:`PostmortemDrafter` does this
automatically: if Claude fails, it ships the template.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..common.anomaly import Anomaly


SYSTEM_PROMPT = """\
You are AEGIS, the operations agent for a Raft-based distributed
coordination service. You have been triggered to draft an incident
postmortem from telemetry data. You are advisory only — your output is
a markdown draft for a human SRE to edit.

Rules:
1. Use only the data returned by the provided tools. Do not invent numbers,
   node names, or timeline events. If a tool returns no data, say so.
2. Be honest about uncertainty. If telemetry alone can't disambiguate a
   root cause, list the alternatives.
3. Output a single markdown document with these sections, in this order:
   Summary, Impact, Timeline, Root Cause, Contributing Factors, Lessons,
   Action Items.
4. The agent is forbidden from suggesting any direct cluster mutation.
   Recommendations are config-tuning PRs (delegated to the config proposer) or human
   operational actions.
"""


@dataclass
class ClaudeAgentDraftStrategy:
    """Calls Claude via the Anthropic Messages SDK with the bounded tool set.

    Uses the plain ``anthropic`` package's ``client.messages.create``
    tool-use loop (not the official ``claude-agent-sdk``; that could be
    a future swap-in).

    ``tool_callbacks`` lets a caller (drafter or test) inject the four
    tool functions pre-bound to a :class:`TelemetrySource`. The
    ``anthropic`` package is imported lazily inside :meth:`draft` so
    importing this module on a machine without it is harmless.
    """
    tool_callbacks: dict[str, Callable[..., Any]]
    model: str = "claude-opus-4-8"
    max_iterations: int = 8
    api_key: str | None = None
    title_prefix: str = "AEGIS postmortem"
    # When set, takes precedence over the Anthropic SDK: a zero-arg callable
    # returning an object that exposes `.messages.create(...)` (e.g. an
    # OpenRouter-backed client). Lets the postmortem run through any
    # OpenAI-compatible backend without the `anthropic` package installed.
    client_factory: Callable[[], Any] | None = None

    def draft(self, *, anomaly: Anomaly, evidence: dict[str, Any]) -> tuple[str, str]:
        if self.client_factory is not None:
            client = self.client_factory()
        else:
            # The package is only resolved here so the rest of the module is
            # importable in environments without it (CI without the API key).
            try:
                from anthropic import Anthropic  # type: ignore
            except Exception as e:  # pragma: no cover - exercised when package missing
                raise RuntimeError(
                    "the 'anthropic' package is not installed; "
                    "install the optional extra with `pip install -e \".[claude]\"`"
                ) from e

            client = Anthropic(api_key=self.api_key) if self.api_key else Anthropic()

        tools_spec = _tools_spec()
        seed = _seed_message(anomaly, evidence)
        messages: list[dict[str, Any]] = [{"role": "user", "content": seed}]

        for _ in range(self.max_iterations):
            response = client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=SYSTEM_PROMPT,
                tools=tools_spec,
                messages=messages,
            )
            stop_reason = getattr(response, "stop_reason", None)
            content = getattr(response, "content", []) or []
            messages.append({"role": "assistant", "content": content})

            if stop_reason != "tool_use":
                text = _join_text_blocks(content)
                title = _title(anomaly, self.title_prefix)
                return title, text

            tool_results: list[dict[str, Any]] = []
            for block in content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                name = getattr(block, "name", "")
                args = getattr(block, "input", {}) or {}
                cb = self.tool_callbacks.get(name)
                if cb is None:
                    payload = {"error": f"unknown tool {name}"}
                else:
                    try:
                        payload = cb(**args)
                    except Exception as exc:
                        payload = {"error": f"{type(exc).__name__}: {exc}"}
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": getattr(block, "id", ""),
                    "content": json.dumps(payload, default=str),
                })
            messages.append({"role": "user", "content": tool_results})

        # Ran out of iterations — return whatever text we got so the
        # caller can still ship a draft.
        final_text = _join_text_blocks(messages[-1].get("content") if messages else [])
        return _title(anomaly, self.title_prefix), final_text or "_(Claude tool loop did not converge)_"


def _seed_message(anomaly: Anomaly, evidence: dict[str, Any]) -> str:
    return (
        "Draft a postmortem for the following anomaly. Use the tools to "
        "gather supporting evidence before writing. Anomaly JSON:\n\n"
        + json.dumps(anomaly.to_dict(), default=str, indent=2)
        + "\n\nPre-gathered evidence summary (you may re-query via tools):\n\n"
        + json.dumps(_compact(evidence), default=str, indent=2)
    )


def _tools_spec() -> list[dict[str, Any]]:
    return [
        {
            "name": "get_timeline",
            "description": "Ordered Raft + lock events in a window around the anomaly.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "around_iso": {"type": "string", "description": "ISO-8601 UTC timestamp the window centers on."},
                    "window_seconds": {"type": "number", "default": 120},
                },
                "required": ["around_iso"],
            },
        },
        {
            "name": "get_raft_term_history",
            "description": "Term and leader changes in the window — leadership timeline.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "around_iso": {"type": "string"},
                    "window_seconds": {"type": "number", "default": 300},
                },
                "required": ["around_iso"],
            },
        },
        {
            "name": "correlate_metric",
            "description": "Summary statistics for a named Prometheus metric in the window.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "around_iso": {"type": "string"},
                    "window_seconds": {"type": "number", "default": 300},
                },
                "required": ["name", "around_iso"],
            },
        },
        {
            "name": "find_similar_past_incident",
            "description": "Look up similar incidents from the historical catalogue.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {"type": "string"},
                    "limit": {"type": "integer", "default": 3},
                },
                "required": ["query"],
            },
        },
    ]


def _join_text_blocks(content) -> str:
    if not content:
        return ""
    out: list[str] = []
    for block in content:
        if getattr(block, "type", None) == "text":
            out.append(getattr(block, "text", "") or "")
    return "\n".join(s for s in out if s)


def _title(anomaly: Anomaly, prefix: str) -> str:
    kind = anomaly.kind.replace("_", " ").title()
    date = anomaly.observed_at.date().isoformat()
    return f"[{prefix}] {date} — {kind} ({anomaly.severity})"


def _compact(evidence: dict[str, Any]) -> dict[str, Any]:
    timeline = dict(evidence.get("timeline") or {})
    if isinstance(timeline.get("events"), list):
        timeline["events"] = timeline["events"][:10]
    out = dict(evidence)
    out["timeline"] = timeline
    return out


def build_tool_callbacks(source) -> dict[str, Callable[..., Any]]:
    """Bind the four tool functions to a :class:`TelemetrySource`.

    The Anthropic tool-use loop passes JSON args directly to the
    callbacks, so we translate ``around_iso`` strings to ``datetime``
    here rather than asking the model to produce a Python datetime literal.
    """
    from .tools import (
        correlate_metric,
        find_similar_past_incident,
        get_raft_term_history,
        get_timeline,
    )

    def _around(iso: str) -> datetime:
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))

    return {
        "get_timeline": lambda around_iso, window_seconds=120.0: get_timeline(
            source, around=_around(around_iso), window_seconds=float(window_seconds)),
        "get_raft_term_history": lambda around_iso, window_seconds=300.0: get_raft_term_history(
            source, around=_around(around_iso), window_seconds=float(window_seconds)),
        "correlate_metric": lambda name, around_iso, window_seconds=300.0: correlate_metric(
            source, name=name, around=_around(around_iso), window_seconds=float(window_seconds)),
        "find_similar_past_incident": lambda query, kind=None, limit=3: find_similar_past_incident(
            source, query=query, kind=kind, limit=int(limit)),
    }
