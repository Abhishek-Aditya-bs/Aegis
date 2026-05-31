"""Tests for the OpenRouter (OpenAI-compatible) LLM backend adapter.

All offline — `responses` mocks the HTTP layer, so no key/network is needed
and these run in CI alongside the existing suite.
"""
import json

import pytest
import responses

from aegis_agents.common.openrouter import (
    OpenRouterClient,
    OpenRouterError,
    make_client_factory,
)

URL = "https://openrouter.ai/api/v1/chat/completions"


@responses.activate
def test_single_shot_text_and_request_translation():
    responses.add(responses.POST, URL, json={
        "choices": [{"finish_reason": "stop",
                     "message": {"role": "assistant", "content": "hello world"}}],
    }, status=200)

    client = OpenRouterClient(api_key="sk-or-test")
    resp = client.messages.create(
        model="x/y", max_tokens=64, system="sys",
        messages=[{"role": "user", "content": "hi"}])

    assert resp.stop_reason == "end_turn"
    assert [b.type for b in resp.content] == ["text"]
    assert resp.content[0].text == "hello world"

    body = json.loads(responses.calls[0].request.body)
    assert body["model"] == "x/y"
    assert body["max_tokens"] == 64
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1] == {"role": "user", "content": "hi"}
    assert "tools" not in body
    assert responses.calls[0].request.headers["Authorization"] == "Bearer sk-or-test"


@responses.activate
def test_tool_use_response_and_tool_spec_translation():
    responses.add(responses.POST, URL, json={
        "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "call_1", "type": "function", "function": {
                "name": "get_timeline",
                "arguments": "{\"around_iso\": \"2026-01-01T00:00:00Z\"}"}}]}}],
    }, status=200)

    tools = [{"name": "get_timeline", "description": "d", "input_schema": {
        "type": "object", "properties": {"around_iso": {"type": "string"}},
        "required": ["around_iso"]}}]
    client = OpenRouterClient(api_key="k")
    resp = client.messages.create(
        model="m", max_tokens=10, system="s", tools=tools,
        messages=[{"role": "user", "content": "go"}])

    assert resp.stop_reason == "tool_use"
    block = resp.content[0]
    assert block.type == "tool_use"
    assert block.name == "get_timeline"
    assert block.id == "call_1"
    assert block.input["around_iso"].startswith("2026")

    body = json.loads(responses.calls[0].request.body)
    assert body["tools"][0]["type"] == "function"
    assert body["tools"][0]["function"]["name"] == "get_timeline"
    assert body["tools"][0]["function"]["parameters"]["required"] == ["around_iso"]


@responses.activate
def test_round_trips_prior_response_blocks_and_tool_results():
    # First call -> tool_use; second call -> final text. Mimics the postmortem
    # loop feeding a prior response.content (block objects) back as the
    # assistant turn, plus a tool_result user turn.
    responses.add(responses.POST, URL, json={
        "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "call_1", "type": "function",
                            "function": {"name": "get_timeline", "arguments": "{}"}}]}}],
    }, status=200)
    responses.add(responses.POST, URL, json={
        "choices": [{"finish_reason": "stop",
                     "message": {"role": "assistant", "content": "done"}}],
    }, status=200)

    tools = [{"name": "get_timeline", "description": "d",
              "input_schema": {"type": "object", "properties": {}}}]
    client = OpenRouterClient(api_key="k")

    first = client.messages.create(
        model="m", max_tokens=10, tools=tools,
        messages=[{"role": "user", "content": "go"}])

    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": first.content},  # SimpleNamespace blocks
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call_1",
             "content": "{\"events\": []}"}]},
    ]
    second = client.messages.create(model="m", max_tokens=10, tools=tools, messages=messages)

    assert second.stop_reason == "end_turn"
    assert second.content[0].text == "done"

    sent = json.loads(responses.calls[1].request.body)["messages"]
    roles = [m["role"] for m in sent]
    assert "assistant" in roles and "tool" in roles
    asst = next(m for m in sent if m["role"] == "assistant")
    assert asst["tool_calls"][0]["id"] == "call_1"
    tool_msg = next(m for m in sent if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "call_1"


@responses.activate
def test_ping_round_trip():
    responses.add(responses.POST, URL, json={
        "choices": [{"finish_reason": "stop",
                     "message": {"role": "assistant", "content": "pong"}}],
    }, status=200)
    assert OpenRouterClient(api_key="k").ping("some/model") is True


@responses.activate
def test_http_error_raises():
    responses.add(responses.POST, URL, json={"error": "bad model"}, status=400)
    client = OpenRouterClient(api_key="k")
    with pytest.raises(OpenRouterError):
        client.messages.create(model="nope", max_tokens=5,
                               messages=[{"role": "user", "content": "x"}])


def test_factory_requires_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(OpenRouterError):
        make_client_factory()


def test_factory_uses_env_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-env")
    factory = make_client_factory()
    client = factory()
    assert isinstance(client, OpenRouterClient)
    assert client.api_key == "sk-or-env"
