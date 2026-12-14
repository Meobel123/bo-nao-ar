"""Kiểm tra GeminiClient bằng mạng giả (không gọi Gemini thật)."""

import asyncio
import json

import httpx
import pytest

from bo_nao import config, llm as llm_module
from bo_nao.llm import ChatMessage, GeminiClient, LLMError, make_llm_client

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


def ok_response(text='{"text": "Chào", "emotion": "happy", "action": "idle"}'):
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "totalTokenCount": 120},
        },
    )


def client_with(handler, **kw) -> GeminiClient:
    return GeminiClient(
        model="gemini-3.1-flash-lite",
        api_key="KHOA-GIA",
        api_base="https://example.test/v1beta",
        transport=httpx.MockTransport(handler),
        **kw,
    )


def run(coro):
    return asyncio.run(coro)


def test_request_shape_and_key_in_header_not_url():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("x-goog-api-key")
        seen["body"] = json.loads(req.content)
        return ok_response()

    c = client_with(handler)
    res = run(c.complete("LỜI NHẮC", [ChatMessage("user", "a"), ChatMessage("model", "b"), ChatMessage("user", "c")], SCHEMA))
    assert seen["url"] == "https://example.test/v1beta/models/gemini-3.1-flash-lite:generateContent"
    assert "KHOA-GIA" not in seen["url"]
    assert seen["key"] == "KHOA-GIA"
    body = seen["body"]
    assert body["systemInstruction"] == {"parts": [{"text": "LỜI NHẮC"}]}
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    gen = body["generationConfig"]
    assert gen["responseMimeType"] == "application/json"
    assert gen["responseJsonSchema"] == SCHEMA
    assert gen["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert res.text.startswith('{"text"')
    assert res.usage["promptTokenCount"] == 100


def test_no_schema_means_plain_text():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return ok_response("tóm tắt")

    run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert "responseMimeType" not in seen["body"]["generationConfig"]


def test_thought_parts_are_skipped():
    def handler(req):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": "đang nghĩ...", "thought": True}, {"text": "kết quả"}]}}]})

    assert run(client_with(handler).complete("s", [ChatMessage("user", "x")])).text == "kết quả"


def test_429_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(llm_module.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={}) if calls["n"] <= 2 else ok_response()

    run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert calls["n"] == 3


def test_429_too_many_times_is_rate_limited(monkeypatch):
    monkeypatch.setattr(llm_module.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={})

    with pytest.raises(LLMError) as e:
        run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert e.value.kind == "rate_limited"
    assert calls["n"] == 3  # 1 lần + thử lại tối đa 2 lần


async def _no_sleep(_):
    return None


@pytest.mark.parametrize(
    "handler, kind",
    [
        (lambda req: httpx.Response(500, text="lỗi máy chủ"), "bad_response"),
        (lambda req: httpx.Response(400, text="sai yêu cầu"), "bad_response"),
        (lambda req: httpx.Response(200, json={"candidates": []}), "bad_response"),
        (lambda req: httpx.Response(200, text="không phải json"), "bad_response"),
        (lambda req: httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}), "bad_response"),
    ],
)
def test_bad_responses(handler, kind):
    with pytest.raises(LLMError) as e:
        run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert e.value.kind == kind


def test_network_down_is_offline():
    def handler(req):
        raise httpx.ConnectError("không có mạng")

    with pytest.raises(LLMError) as e:
        run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert e.value.kind == "offline"


def test_slow_network_is_timeout():
    def handler(req):
        raise httpx.ReadTimeout("chậm")

    with pytest.raises(LLMError) as e:
        run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert e.value.kind == "timeout"


def test_missing_key_is_config_error():
    c = GeminiClient(model="m", api_key="", api_base="https://example.test")
    with pytest.raises(LLMError) as e:
        run(c.complete("s", [ChatMessage("user", "x")]))
    assert e.value.kind == "config"


def test_error_message_never_contains_key():
    def handler(req):
        return httpx.Response(403, text="forbidden")

    with pytest.raises(LLMError) as e:
        run(client_with(handler).complete("s", [ChatMessage("user", "x")]))
    assert "KHOA-GIA" not in str(e.value)


def test_model_name_comes_from_config(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "x")
    cfg = config.settings()["llm"]
    assert cfg["model"] == "gemini-3.1-flash-lite"
    c = make_llm_client({**cfg, "fallback_model": ""})
    assert isinstance(c, GeminiClient) and c.model == "gemini-3.1-flash-lite"


def test_unknown_provider_rejected():
    with pytest.raises(ValueError):
        make_llm_client({"provider": "khong-co"})
