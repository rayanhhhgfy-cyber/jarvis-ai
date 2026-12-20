"""JarvisAI provider: Responses streaming parse, payload, fallback."""
from __future__ import annotations

import json

import httpx
import pytest

from backend.services.jarvisai_service import (
    build_payload,
    extract_output_text,
    jarvisai_reply,
    parse_sse_lines,
    resolve_model,
    status,
)


def test_resolve_model():
    assert resolve_model("jarvisai-astra") == "gpt-6.3-astra"
    assert resolve_model("jarvisai-sol") == "gpt-6.1-sol"
    assert resolve_model("gpt-6-astra") == "gpt-6-astra"
    assert resolve_model("nonsense") == "gpt-6.1-sol"
    assert resolve_model(None) == "gpt-6.1-sol"


def test_build_payload_responses_shape():
    payload = build_payload(
        [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
        ],
        "gpt-6.1-sol",
        max_output_tokens=64,
    )
    assert payload["model"] == "gpt-6.1-sol"
    assert payload["stream"] is True
    assert payload["instructions"] == "Be brief."
    assert payload["input"] == [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
    ]
    assert "messages" not in payload  # not Chat Completions


def test_parse_sse_deltas_and_completed_fallback():
    lines = [
        'data: {"type":"response.created"}',
        'data: {"type":"response.output_text.delta","delta":"Hel"}',
        "data: not-json",
        'data: {"type":"response.output_text.delta","delta":"lo"}',
        "data: [DONE]",
    ]
    assert parse_sse_lines(lines) == "Hello"
    completed = [
        'data: {"type":"response.completed","response":{"output_text":"Done."}}'
    ]
    assert parse_sse_lines(completed) == "Done."
    assert extract_output_text(
        {"output": [{"content": [{"text": "A"}, {"text": "B"}]}]}
    ) == "AB"


def _sse(text: str) -> bytes:
    event = {"type": "response.output_text.delta", "delta": text}
    return f"data: {json.dumps(event)}\n\ndata: [DONE]\n".encode()


@pytest.mark.asyncio
async def test_reply_streams_and_sends_bearer_key():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, content=_sse("OK"), headers={"content-type": "text/event-stream"}
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        reply = await jarvisai_reply(
            [{"role": "user", "content": "hi"}],
            model="jarvisai-sol",
            client=client,
            api_key="sk-test",
        )
    assert reply == "OK"
    assert seen["url"] == "https://jarvisai.to/v1/responses"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["stream"] is True


@pytest.mark.asyncio
async def test_paused_astra_falls_back_to_sol():
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        models.append(model)
        if model == "gpt-6.3-astra":
            return httpx.Response(503, json={"error": "paused"})
        return httpx.Response(
            200, content=_sse("fallback"), headers={"content-type": "text/event-stream"}
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        reply = await jarvisai_reply(
            [{"role": "user", "content": "hi"}],
            model="jarvisai-astra",
            client=client,
            api_key="sk-test",
        )
    assert reply == "fallback"
    assert models == ["gpt-6.3-astra", "gpt-6.1-sol"]


@pytest.mark.asyncio
async def test_no_key_returns_none():
    assert (
        await jarvisai_reply([{"role": "user", "content": "hi"}], api_key="")
        is None
    )


def test_status_never_contains_key():
    info = status()
    assert info["provider"] == "jarvisai"
    assert "api_key" not in json.dumps(info).lower().replace("jarvisai_api_key", "")
    assert {m["model"] for m in info["models"]} == {
        "gpt-6.3-astra",
        "gpt-6.1-sol",
        "gpt-6-astra",
    }
