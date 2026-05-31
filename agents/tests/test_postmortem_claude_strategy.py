"""Tests for the optional LLM-narrated postmortem strategy.

:class:`ClaudeAgentDraftStrategy` drives Claude through a bounded
tool-use loop on the **Anthropic Messages SDK** (``client.messages.create``).
These tests never touch the network and need no ``ANTHROPIC_API_KEY`` —
the ``Anthropic`` class is monkeypatched with a scripted fake client, so
we assert on the loop's control flow (tool dispatch, tool_result
feedback, termination) directly.

Style mirrors ``test_postmortem_drafter.py`` / ``test_postmortem_template.py``:
small helpers, ``mk_anomaly`` from conftest, fixtures from tests/fixtures/.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import aegis_agents.postmortem.claude_strategy as cs
from aegis_agents.postmortem.claude_strategy import (
    ClaudeAgentDraftStrategy,
    build_tool_callbacks,
)
from aegis_agents.postmortem.drafter import REQUIRED_SECTIONS, PostmortemDrafter
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource

from .conftest import mk_anomaly

FIXTURE_DIR = Path(__file__).parent / "fixtures"
TOOL_NAMES = ("get_timeline", "get_raft_term_history",
              "correlate_metric", "find_similar_past_incident")


# --------------------------------------------------------------------------- #
# Fake Anthropic SDK plumbing                                                  #
# --------------------------------------------------------------------------- #
def _text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _tool_use_block(tool_name: str, *, tool_id: str, **input_) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", name=tool_name, id=tool_id, input=input_)


def _find_tool_results(messages: list) -> list[dict]:
    """All tool_result blocks across the message history (user turns only —
    assistant turns hold SimpleNamespace blocks, which we skip)."""
    return [
        block
        for msg in messages if isinstance(msg.get("content"), list)
        for block in msg["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]


def _response(content: list, stop_reason: str) -> SimpleNamespace:
    return SimpleNamespace(content=content, stop_reason=stop_reason)


_FINAL_BODY = "\n".join(f"## {s}\n\n_narrated by Claude_\n" for s in REQUIRED_SECTIONS)


class _FakeMessages:
    """Replays a scripted list of responses and records every call."""

    def __init__(self, scripted_responses: list):
        self._scripted = list(scripted_responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._scripted:
            raise AssertionError("fake client ran out of scripted responses")
        return self._scripted.pop(0)


class _FakeClient:
    def __init__(self, scripted_responses: list, **_kwargs):
        self.messages = _FakeMessages(scripted_responses)
        self.init_kwargs = _kwargs


def _patch_anthropic(monkeypatch, fake_client) -> None:
    """Make ``from anthropic import Anthropic`` resolve to a factory that
    returns our scripted fake (regardless of api_key arg)."""
    fake_module = SimpleNamespace(Anthropic=lambda *a, **k: fake_client)
    monkeypatch.setitem(__import__("sys").modules, "anthropic", fake_module)


# --------------------------------------------------------------------------- #
# Tool-use loop                                                               #
# --------------------------------------------------------------------------- #
def test_tool_use_loop_dispatches_all_four_tools_then_returns(monkeypatch):
    """One turn per tool, then a final text turn — assert the loop
    dispatches each of the four tools and returns a sectioned postmortem."""
    source = CannedTelemetrySource.from_trace_file(FIXTURE_DIR / "critical_cascade.json")
    callbacks = build_tool_callbacks(source)

    around = "2026-05-26T12:00:30+00:00"
    scripted = [
        _response([_tool_use_block("get_timeline", tool_id="t1", around_iso=around)],
                  stop_reason="tool_use"),
        _response([_tool_use_block("get_raft_term_history", tool_id="t2", around_iso=around)],
                  stop_reason="tool_use"),
        _response([_tool_use_block("correlate_metric", tool_id="t3",
                                   name="aegis_raft_log_lag", around_iso=around)],
                  stop_reason="tool_use"),
        _response([_tool_use_block("find_similar_past_incident", tool_id="t4",
                                   query="slow follower node3", kind="slow_follower")],
                  stop_reason="tool_use"),
        _response([_text_block(_FINAL_BODY)], stop_reason="end_turn"),
    ]
    fake = _FakeClient(scripted)
    _patch_anthropic(monkeypatch, fake)

    strategy = ClaudeAgentDraftStrategy(tool_callbacks=callbacks)
    anomaly = mk_anomaly(kind="slow_follower", severity="critical",
                         evidence={"follower": "node3", "max_lag": 650})
    title, body = strategy.draft(anomaly=anomaly, evidence={"timeline": {"events": []}})

    # Loop terminated on the text turn and returned the narrated body.
    assert body == _FINAL_BODY
    for section in REQUIRED_SECTIONS:
        assert f"## {section}" in body
    assert "slow follower" in title.lower()
    assert "critical" in title.lower()

    # Five create() calls: one per tool turn + the final text turn.
    assert len(fake.messages.calls) == 5

    # Every create() call advertised exactly the four bounded tools.
    for call in fake.messages.calls:
        assert {t["name"] for t in call["tools"]} == set(TOOL_NAMES)

    # After dispatching a tool, the strategy fed a tool_result back as the
    # next user message — so by the final call the message history holds a
    # tool_result for each tool, with valid JSON content.
    final_messages = fake.messages.calls[-1]["messages"]
    tool_results = _find_tool_results(final_messages)
    assert {tr["tool_use_id"] for tr in tool_results} == {"t1", "t2", "t3", "t4"}
    for tr in tool_results:
        json.loads(tr["content"])  # round-trips → real tool payload, not an error string


def test_tool_use_loop_terminates_immediately_on_text(monkeypatch):
    """If the model never calls a tool, the first text turn ends the loop."""
    fake = _FakeClient([_response([_text_block(_FINAL_BODY)], stop_reason="end_turn")])
    _patch_anthropic(monkeypatch, fake)

    strategy = ClaudeAgentDraftStrategy(tool_callbacks={})
    _, body = strategy.draft(anomaly=mk_anomaly(), evidence={})
    assert body == _FINAL_BODY
    assert len(fake.messages.calls) == 1


def test_unknown_tool_is_reported_back_not_fatal(monkeypatch):
    """A tool the strategy doesn't know about yields an error tool_result
    (so the model can recover) rather than crashing the loop."""
    scripted = [
        _response([_tool_use_block("not_a_real_tool", tool_id="x1")], stop_reason="tool_use"),
        _response([_text_block(_FINAL_BODY)], stop_reason="end_turn"),
    ]
    fake = _FakeClient(scripted)
    _patch_anthropic(monkeypatch, fake)

    strategy = ClaudeAgentDraftStrategy(tool_callbacks={})  # no callbacks at all
    _, body = strategy.draft(anomaly=mk_anomaly(), evidence={})
    assert body == _FINAL_BODY

    tool_results = _find_tool_results(fake.messages.calls[-1]["messages"])
    assert len(tool_results) == 1
    payload = json.loads(tool_results[0]["content"])
    assert "error" in payload
    assert "not_a_real_tool" in payload["error"]


# --------------------------------------------------------------------------- #
# Bounded tool budget / max-iterations                                        #
# --------------------------------------------------------------------------- #
def test_max_iterations_bounds_the_loop(monkeypatch):
    """A model that keeps asking for tools forever must not loop unbounded —
    the strategy stops after ``max_iterations`` create() calls and still
    returns a (degraded) draft string."""
    source = CannedTelemetrySource.from_trace_file(FIXTURE_DIR / "critical_cascade.json")
    callbacks = build_tool_callbacks(source)

    # Always ask for a tool, never emit a final text block.
    never_ending = [
        _response([_tool_use_block("get_timeline", tool_id=f"loop{i}",
                                   around_iso="2026-05-26T12:00:30+00:00")],
                  stop_reason="tool_use")
        for i in range(50)
    ]
    fake = _FakeClient(never_ending)
    _patch_anthropic(monkeypatch, fake)

    strategy = ClaudeAgentDraftStrategy(tool_callbacks=callbacks, max_iterations=4)
    title, body = strategy.draft(anomaly=mk_anomaly(), evidence={})

    # Hard cap respected: exactly max_iterations create() calls, no more.
    assert len(fake.messages.calls) == 4
    # Still returns a usable title + a non-empty (degraded) body.
    assert title
    assert isinstance(body, str) and body  # didn't return None / empty


# --------------------------------------------------------------------------- #
# Graceful degradation                                                        #
# --------------------------------------------------------------------------- #
def test_missing_anthropic_package_raises_runtime_error(monkeypatch):
    """When the optional ``anthropic`` package isn't importable, draft()
    raises RuntimeError — which the drafter catches to fall back to the
    template (covered separately below)."""
    monkeypatch.setitem(__import__("sys").modules, "anthropic", None)
    strategy = ClaudeAgentDraftStrategy(tool_callbacks={})
    with pytest.raises(RuntimeError) as exc:
        strategy.draft(anomaly=mk_anomaly(), evidence={})
    assert "anthropic" in str(exc.value).lower()


def test_drafter_falls_back_to_template_when_claude_strategy_raises(monkeypatch):
    """End-to-end fallback contract: if the Claude strategy blows up (here:
    missing package), PostmortemDrafter still ships a complete template
    postmortem with all required sections."""
    monkeypatch.setitem(__import__("sys").modules, "anthropic", None)

    source = CannedTelemetrySource.from_trace_file(FIXTURE_DIR / "critical_cascade.json")
    strategy = ClaudeAgentDraftStrategy(tool_callbacks=build_tool_callbacks(source))
    drafter = PostmortemDrafter(source=source, strategy=strategy)

    anomaly = mk_anomaly(kind="slow_follower", severity="critical",
                         evidence={"follower": "node3", "max_lag": 650})
    draft = drafter.draft(anomaly)

    # Fell back to the deterministic template → all sections present.
    assert draft.has_required_sections(), f"missing: {draft.missing_sections()}"


def test_drafter_falls_back_when_api_call_raises(monkeypatch):
    """A runtime API error mid-loop (e.g. auth / network) must also trip the
    template fallback rather than surfacing to the operator."""
    class _Boom:
        def create(self, **_kwargs):
            raise RuntimeError("simulated 401 from the Anthropic API")

    fake_client = SimpleNamespace(messages=_Boom())
    _patch_anthropic(monkeypatch, fake_client)

    source = CannedTelemetrySource.from_trace_file(FIXTURE_DIR / "critical_cascade.json")
    strategy = ClaudeAgentDraftStrategy(tool_callbacks=build_tool_callbacks(source))
    drafter = PostmortemDrafter(source=source, strategy=strategy)

    draft = drafter.draft(mk_anomaly(kind="slow_follower", severity="critical",
                                     evidence={"follower": "node3", "max_lag": 650}))
    assert draft.has_required_sections(), f"missing: {draft.missing_sections()}"


def test_default_model_is_current(monkeypatch):
    """The default model id is passed through to the SDK on every call."""
    fake = _FakeClient([_response([_text_block(_FINAL_BODY)], stop_reason="end_turn")])
    _patch_anthropic(monkeypatch, fake)

    strategy = ClaudeAgentDraftStrategy(tool_callbacks={})
    assert strategy.model == "claude-opus-4-8"
    strategy.draft(anomaly=mk_anomaly(), evidence={})
    assert fake.messages.calls[0]["model"] == "claude-opus-4-8"


def test_keyless_default_drafter_path_unaffected():
    """Sanity: the keyless default drafter (no Claude strategy) still works —
    we did not break the template-only path that needs no anthropic package."""
    source = CannedTelemetrySource.from_trace_file(FIXTURE_DIR / "critical_cascade.json")
    draft = PostmortemDrafter(source=source).draft(
        mk_anomaly(kind="slow_follower", severity="critical",
                   evidence={"follower": "node3", "max_lag": 650}))
    assert draft.has_required_sections()
