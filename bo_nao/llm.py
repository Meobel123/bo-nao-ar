"""Lớp LLMClient: mọi lời gọi LLM đi qua đây.

Đổi nhà cung cấp hay mô hình chỉ cần đổi config/settings.yaml (và thêm một lớp
con nếu là nhà cung cấp mới). Khóa API đọc từ biến môi trường, không bao giờ ghi log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

log = logging.getLogger("bo_nao.llm")

Role = Literal["user", "model"]


@dataclass
class ToolSpec:
    """Khai báo một công cụ cho LLM."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    id: str | None = None


@dataclass
class ToolResult:
    name: str
    response: dict[str, Any]
    id: str | None = None


@dataclass
class ChatMessage:
    """Một tin trong cuộc trò chuyện gửi cho LLM.

    - Tin thường: role + text.
    - Lượt mô hình đã gọi công cụ: role "model" + raw (nội dung gốc của nhà cung cấp,
      gửi lại nguyên văn; Gemini 3 bắt buộc vì có thoughtSignature).
    - Kết quả công cụ: role "user" + tool_results.
    """

    role: Role
    text: str = ""
    raw: Any = None
    tool_results: list[ToolResult] | None = None


@dataclass
class LLMResult:
    text: str
    usage: dict[str, Any] = field(default_factory=dict)
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_content: Any = None  # để gửi lại nguyên văn khi trả kết quả công cụ
    model: str = ""  # mô hình đã trả lời (ghi vào nhật ký lượt)


class LLMError(Exception):
    """Lỗi khi gọi LLM. kind: timeout | rate_limited | offline | bad_response | config."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status  # mã HTTP nếu có (ví dụ 503 là máy chủ quá tải)


class LLMClient(ABC):
    @abstractmethod
    async def complete(
        self,
        system: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None = None,
        tools: list[ToolSpec] | None = None,
        allow_tool_calls: bool = True,
    ) -> LLMResult:
        """Gửi lời nhắc hệ thống và các tin, trả về chữ mô hình viết ra.

        Có json_schema thì yêu cầu mô hình trả JSON đúng khuôn đó.
        Có tools thì mô hình có thể trả về tool_calls (yêu cầu gọi công cụ) thay vì chữ.
        allow_tool_calls=False: vẫn khai báo công cụ (vì lịch sử có lượt gọi công cụ) nhưng cấm gọi thêm,
        buộc mô hình trả lời bằng chữ.
        """

    async def aclose(self) -> None:
        pass


class GeminiClient(LLMClient):
    def __init__(
        self,
        model: str,
        api_key: str,
        api_base: str,
        thinking_level: str | None = "minimal",
        request_timeout_seconds: float = 12,
        rate_limit_retries: int = 2,
        max_output_tokens: int | None = 512,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.model = model
        self._api_key = api_key
        self._url = f"{api_base.rstrip('/')}/models/{model}:generateContent"
        self.thinking_level = thinking_level
        self.rate_limit_retries = rate_limit_retries
        self.max_output_tokens = max_output_tokens
        self._http = httpx.AsyncClient(timeout=request_timeout_seconds, transport=transport)

    @staticmethod
    def _content(m: ChatMessage) -> dict[str, Any]:
        if m.raw is not None:
            return m.raw  # nội dung gốc của Gemini, gửi lại nguyên văn (kể cả thoughtSignature)
        if m.tool_results:
            parts = []
            for r in m.tool_results:
                fr: dict[str, Any] = {"name": r.name, "response": r.response}
                if r.id:
                    fr["id"] = r.id
                parts.append({"functionResponse": fr})
            return {"role": "user", "parts": parts}
        return {"role": m.role, "parts": [{"text": m.text}]}

    def build_body(
        self,
        system: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None,
        tools: list[ToolSpec] | None = None,
        allow_tool_calls: bool = True,
    ) -> dict[str, Any]:
        gen: dict[str, Any] = {}
        if self.max_output_tokens:
            gen["maxOutputTokens"] = self.max_output_tokens
        if self.thinking_level:
            gen["thinkingConfig"] = {"thinkingLevel": self.thinking_level.upper()}
        if json_schema is not None:
            gen["responseMimeType"] = "application/json"
            gen["responseJsonSchema"] = json_schema
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [self._content(m) for m in messages],
            "generationConfig": gen,
        }
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {"name": t.name, "description": t.description, "parameters": t.parameters} for t in tools
                    ]
                }
            ]
            if not allow_tool_calls:
                body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
        return body

    async def complete(self, system, messages, json_schema=None, tools=None, allow_tool_calls=True) -> LLMResult:
        if not self._api_key:
            raise LLMError("config", "Chưa có khóa API trong .env")
        body = self.build_body(system, messages, json_schema, tools, allow_tool_calls)
        headers = {"x-goog-api-key": self._api_key, "Content-Type": "application/json"}
        for attempt in range(self.rate_limit_retries + 1):
            try:
                resp = await self._http.post(self._url, json=body, headers=headers)
            except httpx.TimeoutException as e:
                raise LLMError("timeout", "Gemini trả lời quá lâu") from e
            except httpx.TransportError as e:
                raise LLMError("offline", f"Không nối được tới Gemini: {type(e).__name__}") from e
            if resp.status_code == 429:
                if attempt < self.rate_limit_retries:
                    wait = 1.0 * (attempt + 1)
                    log.warning("Gemini báo 429 (giới hạn tốc độ), chờ %.0f giây rồi thử lại", wait)
                    await asyncio.sleep(wait)
                    continue
                raise LLMError("rate_limited", "Gemini báo hết hạn mức hoặc giới hạn tốc độ", 429)
            if resp.status_code >= 400:
                # Chỉ ghi phần thông báo lỗi, không ghi header (có khóa API).
                raise LLMError("bad_response", f"Gemini báo lỗi {resp.status_code}: {resp.text[:300]}",
                               resp.status_code)
            result = self._parse(resp)
            result.model = self.model
            return result
        raise LLMError("rate_limited", "Gemini báo giới hạn tốc độ")  # không tới được

    @staticmethod
    def _parse(resp: httpx.Response) -> LLMResult:
        try:
            data = resp.json()
            cand = data["candidates"][0]
            content = cand.get("content", {})
            parts = content.get("parts", [])
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            calls = [
                ToolCall(p["functionCall"]["name"], p["functionCall"].get("args") or {}, p["functionCall"].get("id"))
                for p in parts
                if "functionCall" in p
            ]
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            raise LLMError("bad_response", f"Không đọc được phản hồi Gemini: {resp.text[:300]}") from e
        if not text.strip() and not calls:
            reason = cand.get("finishReason", "?")
            raise LLMError("bad_response", f"Gemini trả về rỗng (finishReason={reason})")
        if calls:
            content = {"role": "model", **content}
        return LLMResult(
            text=text,
            usage=data.get("usageMetadata", {}),
            tool_calls=calls,
            raw_content=content if calls else None,
        )

    async def aclose(self) -> None:
        await self._http.aclose()


# Lỗi HTTP do phía máy chủ Google (quá tải, trục trặc): đổi sang mô hình dự phòng thì có thể qua được.
SERVER_SIDE_STATUS = {500, 502, 503, 504}


def should_fall_back(e: LLMError) -> bool:
    """Lỗi nào thì đáng thử mô hình dự phòng.

    Có: hết lượt (429), máy chủ quá tải (5xx), quá lâu. Không: khóa sai (400/403),
    tên mô hình sai, mất mạng, chưa có khóa: đổi mô hình cũng không sửa được.
    """
    if e.kind in ("rate_limited", "timeout"):
        return True
    return e.kind == "bad_response" and e.status in SERVER_SIDE_STATUS


class FallbackLLMClient(LLMClient):
    """Gọi mô hình chính; bị chặn, quá tải hay chậm quá thì tự đổi sang mô hình dự phòng.

    - Mô hình chính chưa trả lời sau `switch_after_seconds` giây: bỏ, hỏi mô hình dự phòng.
    - Sau khi phải đổi, dùng thẳng mô hình dự phòng trong `cooldown_seconds` giây rồi mới thử lại mô hình chính.
    - Trong thời gian đó mà mô hình dự phòng cũng quá tải hay chậm: thử lại mô hình chính ngay trong lượt.
    - Lỗi do phía mình (khóa sai, mất mạng) thì không đổi, báo lỗi luôn.
    Giới hạn cả lượt 15 giây vẫn do app.py giữ (asyncio.wait_for bao ngoài).
    """

    def __init__(self, primary: LLMClient, fallback: LLMClient, switch_after_seconds: float = 6.5,
                 cooldown_seconds: float = 300, clock=time.monotonic):
        self.primary = primary
        self.fallback = fallback
        self.switch_after_seconds = switch_after_seconds
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._primary_blocked_until = 0.0

    @property
    def model(self) -> str:
        return getattr(self.primary, "model", "")

    def primary_blocked(self) -> bool:
        return self._clock() < self._primary_blocked_until

    async def complete(self, system, messages, json_schema=None, tools=None, allow_tool_calls=True) -> LLMResult:
        args = (system, messages, json_schema, tools, allow_tool_calls)
        blocked = self.primary_blocked()
        first, second = (self.fallback, self.primary) if blocked else (self.primary, self.fallback)
        try:
            result = await asyncio.wait_for(first.complete(*args), self.switch_after_seconds)
            return self._named(result, first)
        except asyncio.TimeoutError:
            reason = f"chưa trả lời sau {self.switch_after_seconds:g} giây"
        except LLMError as e:
            if not should_fall_back(e):
                raise
            reason = f"{e.kind}{f' {e.status}' if e.status else ''}"
        if blocked:
            log.warning("Mô hình dự phòng %s cũng lỗi (%s): thử lại mô hình chính %s",
                        getattr(first, "model", "?"), reason, self.model)
        else:
            self._primary_blocked_until = self._clock() + self.cooldown_seconds
            log.warning("Mô hình chính %s lỗi (%s): đổi sang %s trong %.0f phút",
                        self.model, reason, getattr(second, "model", "?"), self.cooldown_seconds / 60)
        result = await second.complete(*args)
        if blocked:
            self._primary_blocked_until = 0.0  # mô hình chính đã trả lời được: dùng lại ngay
        return self._named(result, second)

    @staticmethod
    def _named(result: LLMResult, client: LLMClient) -> LLMResult:
        result.model = result.model or getattr(client, "model", "")
        return result

    async def aclose(self) -> None:
        await self.primary.aclose()
        await self.fallback.aclose()


def _gemini(cfg: dict[str, Any], model: str, rate_limit_retries: int) -> GeminiClient:
    return GeminiClient(
        model=model,
        api_key=os.getenv(cfg.get("api_key_env", "LLM_API_KEY"), "").strip(),
        api_base=cfg["api_base"],
        thinking_level=cfg.get("thinking_level"),
        request_timeout_seconds=cfg.get("request_timeout_seconds", 12),
        rate_limit_retries=rate_limit_retries,
        max_output_tokens=cfg.get("max_output_tokens"),
    )


def make_llm_client(cfg: dict[str, Any]) -> LLMClient:
    """Tạo LLMClient theo phần `llm` của config/settings.yaml (có fallback_model thì kèm mô hình dự phòng)."""
    provider = cfg.get("provider")
    if provider != "gemini":
        raise ValueError(f"Chưa hỗ trợ nhà cung cấp LLM: {provider}")
    retries = cfg.get("rate_limit_retries", 2)
    fallback_model = (cfg.get("fallback_model") or "").strip()
    if not fallback_model or fallback_model == cfg["model"]:
        return _gemini(cfg, cfg["model"], retries)
    # Có dự phòng: mô hình chính hết lượt thì đổi ngay, không ngồi chờ thử lại.
    return FallbackLLMClient(
        _gemini(cfg, cfg["model"], 0),
        _gemini(cfg, fallback_model, retries),
        switch_after_seconds=cfg.get("switch_after_seconds", 6.5),
        cooldown_seconds=cfg.get("fallback_cooldown_minutes", 5) * 60,
    )


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
