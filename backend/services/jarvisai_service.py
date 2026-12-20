# ====================================================================
# JARVIS OMEGA — JarvisAI (jarvisai.to) provider
# ====================================================================
"""
JarvisAI relay support: Sir's own jarvisai.to API key, entered by Sir
himself — never in chat, never logged, never returned by any API.

Protocol facts (verified 2026-12-20):
* Endpoint: ``https://jarvisai.to/v1`` — OpenAI **Responses** protocol
  with streaming only. Chat Completions and the Claude/Anthropic
  protocol do NOT work on this relay (Claude models are disabled
  there; only Codex/GPT models are available).
* Models: ``gpt-6.3-astra`` (may be paused on the relay — when it
  errors, the reply automatically falls back), ``gpt-6.1-sol`` and
  ``gpt-6-astra``.
* The relay records prompts/replies/IP for operations, so secrets and
  private code must not be sent through it.

Key sources, in order: ``JARVISAI_API_KEY`` env var, then the
encrypted credentials vault entry ``jarvisai_api_key`` (settable from
the dashboard Settings tab via ``PUT /api/settings/credentials``).
"""

from __future__ import annotations

import json
from typing import Any, Iterable

import httpx

from shared.logger import get_logger

log = get_logger("jarvisai_service")

JARVISAI_BASE_URL = "https://jarvisai.to/v1"
JARVISAI_RESPONSES_URL = f"{JARVISAI_BASE_URL}/responses"

# Selectable model ids (the /model switch names) -> relay model names.
JARVISAI_MODELS: dict[str, str] = {
    "jarvisai-astra": "gpt-6.3-astra",
    "jarvisai-sol": "gpt-6.1-sol",
    "jarvisai-6": "gpt-6-astra",
}
DEFAULT_JARVISAI_MODEL = "gpt-6.1-sol"
# When the requested model is paused/errors, try these in order.
_FALLBACK_ORDER = ("gpt-6.1-sol", "gpt-6-astra", "gpt-6.3-astra")


def resolve_model(model: str | None) -> str:
    """Map a /model switch name (or raw relay name) to a relay model."""
    name = (model or "").strip().lower()
    if name in JARVISAI_MODELS:
        return JARVISAI_MODELS[name]
    if name in JARVISAI_MODELS.values():
        return name
    return DEFAULT_JARVISAI_MODEL


def get_api_key() -> str:
    """Sir's jarvisai.to key from env or the encrypted vault. Never logged."""
    try:
        from backend.config import settings

        key = (getattr(settings, "jarvisai_api_key", "") or "").strip()
        if key:
            return key
    except Exception as e:  # config unavailable — try the vault next
        log.debug("jarvisai_config_unavailable", error=str(e))
    try:
        from backend.services.credentials_vault import credentials_vault

        return (credentials_vault.get("jarvisai_api_key") or "").strip()
    except Exception as e:
        log.debug("jarvisai_vault_unavailable", error=str(e))
        return ""


def is_configured() -> bool:
    return bool(get_api_key())


def status() -> dict[str, Any]:
    """Provider status for the Settings UI — never includes the key."""
    return {
        "provider": "jarvisai",
        "configured": is_configured(),
        "base_url": JARVISAI_BASE_URL,
        "protocol": "openai-responses-streaming",
        "models": [
            {"id": switch, "model": relay}
            for switch, relay in JARVISAI_MODELS.items()
        ],
        "note": (
            "Claude models are disabled on jarvisai.to; Codex/GPT only. "
            "gpt-6.3-astra may be paused — replies fall back to "
            "gpt-6.1-sol / gpt-6-astra automatically."
        ),
    }


def build_payload(
    messages: list[dict[str, Any]],
    model: str,
    max_output_tokens: int = 1500,
) -> dict[str, Any]:
    """Convert chat messages to a Responses API streaming payload.

    System messages become ``instructions``; the rest become ``input``
    items. Tool/tool-result messages are flattened to user text because
    this relay path is used for plain replies (the tool loop stays on
    Groq/OpenRouter).
    """
    instructions: list[str] = []
    items: list[dict[str, str]] = []
    for msg in messages or []:
        role = str(msg.get("role", "user"))
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        if role == "system":
            instructions.append(content)
        elif role in ("user", "assistant"):
            items.append({"role": role, "content": content})
        else:
            items.append({"role": "user", "content": content})
    if not items:
        items.append({"role": "user", "content": "Hello"})
    payload: dict[str, Any] = {
        "model": model,
        "input": items,
        "stream": True,
        "max_output_tokens": max(1, int(max_output_tokens or 1500)),
    }
    if instructions:
        payload["instructions"] = "\n\n".join(instructions)
    return payload


def extract_output_text(body: dict[str, Any]) -> str:
    """Pull text out of a non-streaming Responses JSON body."""
    text = body.get("output_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    parts: list[str] = []
    for item in body.get("output") or []:
        if not isinstance(item, dict):
            continue
        for chunk in item.get("content") or []:
            if isinstance(chunk, dict) and isinstance(chunk.get("text"), str):
                parts.append(chunk["text"])
    return "".join(parts).strip()


def parse_sse_lines(lines: Iterable[str]) -> str:
    """Collect ``response.output_text.delta`` text from SSE lines.

    Falls back to the completed response object when no deltas were
    sent. Malformed lines are skipped, never fatal.
    """
    deltas: list[str] = []
    completed_text = ""
    for raw in lines:
        line = (raw or "").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type", "")
        if kind == "response.output_text.delta":
            delta = event.get("delta")
            if isinstance(delta, str):
                deltas.append(delta)
        elif kind in ("response.completed", "response.done"):
            response = event.get("response")
            if isinstance(response, dict):
                completed_text = extract_output_text(response)
    text = "".join(deltas).strip()
    return text or completed_text


async def _reply_once(
    client: httpx.AsyncClient,
    api_key: str,
    messages: list[dict[str, Any]],
    model: str,
    max_output_tokens: int,
) -> str | None:
    payload = build_payload(messages, model, max_output_tokens)
    try:
        async with client.stream(
            "POST",
            JARVISAI_RESPONSES_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            json=payload,
            timeout=120.0,
        ) as resp:
            if resp.status_code != 200:
                await resp.aread()
                # Status only — the body may echo request details.
                log.warning("jarvisai_error", model=model, status_code=resp.status_code)
                return None
            content_type = resp.headers.get("content-type", "")
            if "application/json" in content_type:
                body = json.loads((await resp.aread()).decode("utf-8", "replace"))
                return extract_output_text(body) or None
            lines = [line async for line in resp.aiter_lines()]
            return parse_sse_lines(lines) or None
    except (httpx.HTTPError, ValueError) as e:
        log.warning("jarvisai_failed", model=model, error=str(e))
        return None


async def jarvisai_reply(
    messages: list[dict[str, Any]],
    model: str | None = None,
    max_output_tokens: int = 1500,
    client: httpx.AsyncClient | None = None,
    api_key: str | None = None,
) -> str | None:
    """One JarvisAI reply, or None when unconfigured/failing.

    Tries the requested model first, then the fallback order — so a
    paused gpt-6.3-astra transparently lands on gpt-6.1-sol instead of
    leaving Sir unanswered. Callers fall through to Groq/Gemini when
    this returns None.
    """
    key = (api_key if api_key is not None else get_api_key()).strip()
    if not key:
        log.debug("jarvisai_no_key")
        return None
    requested = resolve_model(model)
    order = [requested] + [m for m in _FALLBACK_ORDER if m != requested]
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=120.0, trust_env=False)
    assert client is not None
    try:
        for candidate in order:
            reply = await _reply_once(client, key, messages, candidate, max_output_tokens)
            if reply:
                if candidate != requested:
                    log.info("jarvisai_fell_back", requested=requested, used=candidate)
                return reply
        return None
    finally:
        if own_client:
            await client.aclose()
