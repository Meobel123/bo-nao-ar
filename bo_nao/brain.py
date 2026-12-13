"""Một lượt suy nghĩ: ghép lời nhắc, gọi LLM, cho đầu ra qua cổng kiểm tra."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from bo_nao.contract import CONTRACT
from bo_nao.gate import BadOutput, GateResult, check_output
from bo_nao.llm import ChatMessage, LLMClient, LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.prompt import build_system_prompt, reply_schema
from bo_nao.state import CharacterState

log = logging.getLogger("bo_nao.brain")


class Brain:
    def __init__(
        self,
        llm: LLMClient,
        persona: dict[str, Any],
        tz_name: str = "Asia/Ho_Chi_Minh",
        log_conversation: bool = True,
    ):
        self.llm = llm
        self.persona = persona
        self.tz_name = tz_name
        self.log_conversation = log_conversation
        self.schema = reply_schema(CONTRACT)

    def system_prompt(self, memory: ShortTermMemory) -> str:
        return build_system_prompt(
            self.persona,
            CONTRACT,
            datetime.now(ZoneInfo(self.tz_name)),
            self.tz_name,
            conversation_summary=memory.summary,
        )

    async def respond(
        self,
        user_text: str,
        memory: ShortTermMemory,
        state: CharacterState | None = None,
        trace: dict[str, Any] | None = None,
    ) -> GateResult:
        """Trả về câu trả lời đã qua cổng kiểm tra. Ném LLMError hoặc BadOutput nếu thất bại.

        trace (nếu có) được điền dần thông tin để ghi nhật ký lượt, kể cả khi thất bại.
        """
        state = state or CharacterState()
        trace = trace if trace is not None else {}
        calls: list[dict[str, Any]] = trace.setdefault("llm_calls", [])
        trace.setdefault("tools", [])  # chưa có công cụ nào

        system = self.system_prompt(memory)
        messages = memory.messages_with(user_text)
        last_error: BadOutput | None = None
        for attempt in (1, 2):
            call: dict[str, Any] = {"attempt": attempt}
            calls.append(call)
            start = time.monotonic()
            try:
                result = await self.llm.complete(system, messages, self.schema)
            except LLMError as e:
                call.update(seconds=round(time.monotonic() - start, 3), error=e.kind)
                raise
            call.update(
                seconds=round(time.monotonic() - start, 3),
                tokens_in=result.usage.get("promptTokenCount"),
                tokens_out=result.usage.get("candidatesTokenCount"),
                tokens_thinking=result.usage.get("thoughtsTokenCount", 0),
                raw=result.text[:2000],
            )
            gate_start = time.monotonic()
            try:
                gated = check_output(result.text, user_text, state)
            except BadOutput as e:
                call["gate_error"] = str(e)
                log.warning("Đầu ra LLM không dùng được (lần %d): %s", attempt, e)
                last_error = e
                # Thử lại một lần, kèm thông báo lỗi cho mô hình.
                messages = messages + [
                    ChatMessage("model", result.text[:1000]),
                    ChatMessage(
                        "user",
                        f"(Hệ thống: câu trả lời trước không hợp lệ: {e}. "
                        "Hãy trả lại đúng một đối tượng JSON có text, emotion, action.)",
                    ),
                ]
                continue
            finally:
                call["gate_seconds"] = round(time.monotonic() - gate_start, 4)
            trace["fixes"] = gated.fixes
            return gated
        assert last_error is not None
        raise last_error
