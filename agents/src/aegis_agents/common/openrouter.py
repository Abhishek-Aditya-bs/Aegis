"""OpenRouter (OpenAI-compatible) backend for the LLM call sites.

The two LLM call sites in this package — :class:`ClaudeAgentDraftStrategy`
(postmortem drafter) and :class:`RetrievalAugmentedDiagnoser` (root-cause
diagnoser) — were written against the **Anthropic Messages SDK**
(``client.messages.create``).
OpenRouter, however, exposes the **OpenAI chat-completions** API, which is a
different wire format. This module bridges the two: :class:`OpenRouterClient`
exposes a ``.messages.create(...)`` method with the same signature and the same
*Anthropic-shaped* response (``.stop_reason`` + ``.content`` blocks) the two
call sites already parse, so neither call site needs to change its parsing.

It also round-trips tool use: Anthropic ``tools`` / ``tool_use`` / ``tool_result``
are translated to OpenAI ``tools`` / ``tool_calls`` / ``role:"tool"`` messages
and back, so the postmortem tool-use loop works unchanged.

Why a hand-rolled adapter and not the ``openai`` package: ``requests`` is
already a dependency, the translation is small and explicit, and keeping it
here means OpenRouter users need *neither* the ``anthropic`` nor the ``openai``
package. Point any OpenAI-compatible gateway at it via ``base_url``.

Usage::

    from aegis_agents.common.openrouter import make_client_factory
    from aegis_agents.postmortem.diagnosis import RetrievalAugmentedDiagnoser

    diag = RetrievalAugmentedDiagnoser(
        model="deepseek/deepseek-chat",                 # an OpenRouter slug
        client_factory=make_client_factory(api_key="sk-or-..."),
    )

Environment variables honoured by :func:`make_client_factory` defaults:

- ``OPENROUTER_API_KEY``  — the key (required)
- ``OPENROUTER_BASE_URL`` — override the endpoint (default OpenRouter)
- ``OPENROUTER_REFERER`` / ``OPENROUTER_TITLE`` — optional attribution headers
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any, Callable

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


# --------------------------------------------------------------------------- #
# Small accessors that work on both dicts and block objects                   #
# (the postmortem loop feeds a prior response's `.content` — SimpleNamespace  #
# blocks — straight back in as the next assistant message).                   #
# --------------------------------------------------------------------------- #
def _get(block: Any, key: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


def _btype(block: Any) -> str | None:
    return _get(block, "type")


# --------------------------------------------------------------------------- #
# Anthropic -> OpenAI request translation                                     #
# --------------------------------------------------------------------------- #
def _to_openai_messages(system: str | None, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")

        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue

        blocks = content or []

        if role == "assistant":
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for b in blocks:
                bt = _btype(b)
                if bt == "text":
                    text_parts.append(_get(b, "text", "") or "")
                elif bt == "tool_use":
                    tool_calls.append({
                        "id": _get(b, "id", ""),
                        "type": "function",
                        "function": {
                            "name": _get(b, "name", ""),
                            "arguments": json.dumps(_get(b, "input", {}) or {}),
                        },
                    })
            assistant_msg: dict[str, Any] = {"role": "assistant"}
            assistant_msg["content"] = "\n".join(p for p in text_parts if p) or None
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            out.append(assistant_msg)

        else:  # user (may carry tool_result blocks and/or text)
            text_parts = []
            for b in blocks:
                bt = _btype(b)
                if bt == "tool_result":
                    payload = _get(b, "content", "")
                    if not isinstance(payload, str):
                        payload = json.dumps(payload, default=str)
                    out.append({
                        "role": "tool",
                        "tool_call_id": _get(b, "tool_use_id", ""),
                        "content": payload,
                    })
                elif bt == "text":
                    text_parts.append(_get(b, "text", "") or "")
            if text_parts:
                out.append({"role": "user", "content": "\n".join(text_parts)})

    return out


def _to_openai_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for t in tools
    ]


# --------------------------------------------------------------------------- #
# OpenAI -> Anthropic response translation                                    #
# --------------------------------------------------------------------------- #
def _to_anthropic_response(data: dict[str, Any]) -> SimpleNamespace:
    choices = data.get("choices") or []
    if not choices:
        raise OpenRouterError(f"OpenRouter returned no choices: {json.dumps(data)[:500]}")
    choice = choices[0]
    message = choice.get("message") or {}
    finish = choice.get("finish_reason")

    blocks: list[SimpleNamespace] = []
    text = message.get("content")
    if text:
        blocks.append(SimpleNamespace(type="text", text=text))

    tool_calls = message.get("tool_calls") or []
    for tc in tool_calls:
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except json.JSONDecodeError:
            parsed = {}
        blocks.append(SimpleNamespace(
            type="tool_use",
            id=tc.get("id", ""),
            name=fn.get("name", ""),
            input=parsed,
        ))

    stop_reason = "tool_use" if (tool_calls or finish == "tool_calls") else "end_turn"
    return SimpleNamespace(stop_reason=stop_reason, content=blocks, usage=data.get("usage"))


class OpenRouterError(RuntimeError):
    """Raised on a non-2xx OpenRouter response or a malformed payload."""


class _Messages:
    def __init__(self, client: "OpenRouterClient") -> None:
        self._client = client

    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        **_ignored: Any,
    ) -> SimpleNamespace:
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": _to_openai_messages(system, messages),
        }
        oai_tools = _to_openai_tools(tools)
        if oai_tools:
            body["tools"] = oai_tools
        if temperature is not None:
            body["temperature"] = temperature

        data = self._client._post("/chat/completions", body)
        return _to_anthropic_response(data)


class OpenRouterClient:
    """Minimal OpenAI-compatible client exposing an Anthropic-shaped surface.

    Mirrors the slice of ``anthropic.Anthropic`` the call sites use:
    ``client.messages.create(model=..., max_tokens=..., system=..., tools=...,
    messages=...)`` returning an object with ``.stop_reason`` and ``.content``.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        referer: str | None = None,
        title: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        if not api_key:
            raise OpenRouterError("OpenRouterClient requires an api_key")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.referer = referer
        self.title = title
        self.timeout = timeout
        self.messages = _Messages(self)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.referer:
            headers["HTTP-Referer"] = self.referer
        if self.title:
            headers["X-Title"] = self.title
        return headers

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        import requests  # local import: keeps module import cheap

        url = f"{self.base_url}{path}"
        try:
            resp = requests.post(url, headers=self._headers(), json=body, timeout=self.timeout)
        except requests.RequestException as exc:  # network error
            raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc
        if resp.status_code >= 300:
            raise OpenRouterError(
                f"OpenRouter HTTP {resp.status_code} for model "
                f"{body.get('model')!r}: {resp.text[:500]}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise OpenRouterError(f"OpenRouter returned non-JSON: {resp.text[:500]}") from exc

    def ping(self, model: str) -> bool:
        """One tiny round-trip to surface auth/model errors early.

        Raises :class:`OpenRouterError` on failure; returns ``True`` on success.
        Useful as a benchmark pre-flight so a bad key/slug fails loudly instead
        of silently falling back to the heuristic baseline.
        """
        self.messages.create(
            model=model,
            max_tokens=1,
            messages=[{"role": "user", "content": "ping"}],
        )
        return True


def make_client_factory(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    referer: str | None = None,
    title: str | None = None,
    timeout: float = 60.0,
) -> Callable[[], OpenRouterClient]:
    """Return a zero-arg factory the diagnoser/strategy can call to get a client.

    Defaults read ``OPENROUTER_API_KEY`` / ``OPENROUTER_BASE_URL`` /
    ``OPENROUTER_REFERER`` / ``OPENROUTER_TITLE`` from the environment.
    """
    resolved_key = api_key or os.environ.get("OPENROUTER_API_KEY")
    resolved_base = base_url or os.environ.get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL)
    resolved_referer = referer or os.environ.get("OPENROUTER_REFERER")
    resolved_title = title or os.environ.get("OPENROUTER_TITLE", "AEGIS ConsensusOps-Bench")

    if not resolved_key:
        raise OpenRouterError(
            "no OpenRouter API key: pass api_key= or set OPENROUTER_API_KEY"
        )

    def factory() -> OpenRouterClient:
        return OpenRouterClient(
            api_key=resolved_key,
            base_url=resolved_base,
            referer=resolved_referer,
            title=resolved_title,
            timeout=timeout,
        )

    return factory
