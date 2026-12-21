"""Công cụ dùng chung cho test: LLM giả, không gọi mạng."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from typing import Any

# Test ghi log vào thư mục tạm, không lẫn vào logs/ thật. Phải đặt trước khi import bo_nao.
# File này có thể bị nạp hai lần (pytest nạp "conftest", test lại import "tests.conftest"):
# chỉ tạo thư mục tạm ở lần đầu, nếu không server ghi một nơi mà test đọc một nẻo.
if os.environ.get("_BO_NAO_TEST_DIRS") != "1":
    os.environ["BO_NAO_LOG_DIR"] = tempfile.mkdtemp(prefix="bo_nao_test_logs_")
    os.environ["BO_NAO_DATA_DIR"] = tempfile.mkdtemp(prefix="bo_nao_test_data_")
    os.environ["_BO_NAO_TEST_DIRS"] = "1"
# Test không nạp sẵn mô hình nghe, đọc thật (nặng, chậm).
os.environ["BO_NAO_VOICE_PRELOAD"] = "0"
# Test không tự tạo phần nghe, đọc thật; test nào cần thì tự gắn bộ nghe, bộ đọc giả vào app.state.voice.
os.environ["BO_NAO_VOICE"] = "0"

import pytest  # noqa: E402

from bo_nao import config  # noqa: E402
from bo_nao.brain import Brain  # noqa: E402
from bo_nao.llm import ChatMessage, LLMClient, LLMError, LLMResult, ToolCall  # noqa: E402


def reply_json(text="Chào bạn nha!", action=None, **extra) -> str:
    """Đầu ra giả của LLM. Không có action: nhân vật giữ nguyên việc đang làm."""
    return json.dumps({"text": text, **({"action": action} if action else {}), **extra}, ensure_ascii=False)


def tool_call(name="get_weather", **args) -> LLMResult:
    """Đầu ra giả: mô hình đòi gọi công cụ."""
    raw = {"role": "model", "parts": [{"functionCall": {"name": name, "args": args, "id": "call-1"}, "thoughtSignature": "SIG"}]}
    return LLMResult(text="", tool_calls=[ToolCall(name, args, "call-1")], raw_content=raw)


class FakeLLM(LLMClient):
    """Trả lần lượt các đầu ra cho sẵn. Phần tử là str (đầu ra), LLMError (ném lỗi)
    hoặc số (ngủ bấy nhiêu giây rồi trả câu mặc định). Hết danh sách thì trả câu mặc định."""

    def __init__(self, outputs: list[Any] | None = None, default: str | None = None):
        self.outputs = list(outputs or [])
        self.default = default or reply_json()
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self, system, messages: list[ChatMessage], json_schema=None, tools=None, allow_tool_calls=True
    ) -> LLMResult:
        self.calls.append({"system": system, "messages": list(messages), "schema": json_schema,
                           "tools": tools, "allow_tool_calls": allow_tool_calls})
        item = self.outputs.pop(0) if self.outputs else self.default
        if isinstance(item, LLMError):
            raise item
        if isinstance(item, LLMResult):
            return item
        if isinstance(item, (int, float)):
            await asyncio.sleep(item)
            item = self.default
        return LLMResult(text=item, usage={"promptTokenCount": 1, "candidatesTokenCount": 1})


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def make_brain():
    def _make(llm: LLMClient) -> Brain:
        return Brain(llm, config.persona())

    return _make
