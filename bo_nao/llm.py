"""Lớp LLMClient: mọi lời gọi LLM đi qua đây.

Đổi nhà cung cấp hay mô hình chỉ cần đổi config/settings.yaml (và thêm một lớp
con nếu là nhà cung cấp mới). Khóa API đọc từ biến môi trường, không bao giờ ghi log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

log = logging.getLogger("bo_nao.llm")

Role = Literal["user", "model"]


@dataclass
class ChatMessage:
    role: Role
    text: str


@dataclass
class LLMResult:
    text: str
    usage: dict[str, Any] = field(default_factory=dict)


class LLMError(Exception):
    """Lỗi khi gọi LLM. kind: timeout | rate_limited | offline | bad_response | config."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class LLMClient(ABC):
    @abstractmethod
    async def complete(
        self,
        system: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        """Gửi lời nhắc hệ thống và các tin, trả về chữ mô hình viết ra.

        Có json_schema thì yêu cầu mô hình trả JSON đúng khuôn đó.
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

    def build_body(
        self, system: str, messages: list[ChatMessage], json_schema: dict[str, Any] | None
    ) -> dict[str, Any]:
        gen: dict[str, Any] = {}
        if self.max_output_tokens:
            gen["maxOutputTokens"] = self.max_output_tokens
        if self.thinking_level:
            gen["thinkingConfig"] = {"thinkingLevel": self.thinking_level.upper()}
        if json_schema is not None:
            gen["responseMimeType"] = "application/json"
            gen["responseJsonSchema"] = json_schema
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": m.role, "parts": [{"text": m.text}]} for m in messages],
            "generationConfig": gen,
        }

    async def complete(self, system, messages, json_schema=None) -> LLMResult:
        if not self._api_key:
            raise LLMError("config", "Chưa có khóa API trong .env")
        body = self.build_body(system, messages, json_schema)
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
                raise LLMError("rate_limited", "Gemini báo hết hạn mức hoặc giới hạn tốc độ")
            if resp.status_code >= 400:
                # Chỉ ghi phần thông báo lỗi, không ghi header (có khóa API).
                raise LLMError("bad_response", f"Gemini báo lỗi {resp.status_code}: {resp.text[:300]}")
            return self._parse(resp)
        raise LLMError("rate_limited", "Gemini báo giới hạn tốc độ")  # không tới được

    @staticmethod
    def _parse(resp: httpx.Response) -> LLMResult:
        try:
            data = resp.json()
            cand = data["candidates"][0]
            parts = cand.get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMError("bad_response", f"Không đọc được phản hồi Gemini: {resp.text[:300]}") from e
        if not text.strip():
            reason = cand.get("finishReason", "?")
            raise LLMError("bad_response", f"Gemini trả về rỗng (finishReason={reason})")
        return LLMResult(text=text, usage=data.get("usageMetadata", {}))

    async def aclose(self) -> None:
        await self._http.aclose()


def make_llm_client(cfg: dict[str, Any]) -> LLMClient:
    """Tạo LLMClient theo phần `llm` của config/settings.yaml."""
    provider = cfg.get("provider")
    if provider == "gemini":
        return GeminiClient(
            model=cfg["model"],
            api_key=os.getenv(cfg.get("api_key_env", "LLM_API_KEY"), "").strip(),
            api_base=cfg["api_base"],
            thinking_level=cfg.get("thinking_level"),
            request_timeout_seconds=cfg.get("request_timeout_seconds", 12),
            rate_limit_retries=cfg.get("rate_limit_retries", 2),
            max_output_tokens=cfg.get("max_output_tokens"),
        )
    raise ValueError(f"Chưa hỗ trợ nhà cung cấp LLM: {provider}")


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
