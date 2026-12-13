"""Một lượt suy nghĩ: ghép lời nhắc, gọi LLM (có thể gọi công cụ), cho đầu ra qua cổng kiểm tra."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from bo_nao.contract import CONTRACT
from bo_nao.gate import BadOutput, GateResult, check_output
from bo_nao.llm import ChatMessage, LLMClient, LLMError, ToolResult, ToolSpec
from bo_nao.memory import ShortTermMemory
from bo_nao.prompt import build_system_prompt, reply_schema, tools_section
from bo_nao.state import CharacterState
from bo_nao.tools import Tool

log = logging.getLogger("bo_nao.brain")

MAX_TOOL_ROUNDS = 1  # số vòng gọi công cụ tối đa trong một lượt (các công cụ trong một vòng chạy cùng nhau)
TOOL_FAILED_TEXT = "Mình chưa lấy được thông tin đó lúc này, lát nữa bạn hỏi lại giúp mình nhé."

# Số liệu: chữ số, hoặc số viết bằng chữ kèm đơn vị ("ba mươi độ C", "sáu mươi phần trăm").
NUMBERS = re.compile(r"\d|độ C|phần trăm", re.I)

StatusCallback = Callable[[str], Awaitable[None]]


async def _no_status(_: str) -> None:
    return None


class Brain:
    def __init__(
        self,
        llm: LLMClient,
        persona: dict[str, Any],
        tz_name: str = "Asia/Ho_Chi_Minh",
        log_conversation: bool = True,
        tools: list[Tool] | None = None,
    ):
        self.llm = llm
        self.persona = persona
        self.tz_name = tz_name
        self.log_conversation = log_conversation
        self.tools: dict[str, Tool] = {t.name: t for t in (tools or [])}
        self.schema = reply_schema(CONTRACT)

    def tool_specs(self) -> list[ToolSpec]:
        return [ToolSpec(t.name, t.description, t.parameters) for t in self.tools.values()]

    def system_prompt(self, memory: ShortTermMemory) -> str:
        return build_system_prompt(
            self.persona,
            CONTRACT,
            datetime.now(ZoneInfo(self.tz_name)),
            self.tz_name,
            tools=tools_section([t.prompt_hint for t in self.tools.values() if t.prompt_hint]),
            conversation_summary=memory.summary,
        )

    async def _run_tool(self, name: str, args: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        tool = self.tools.get(name)
        start = time.monotonic()
        if tool is None:
            result: dict[str, Any] = {"loi": f"Không có công cụ tên {name}."}
        else:
            try:
                result = await tool.run(args)
            except Exception as e:  # công cụ không được làm hỏng cả lượt
                log.exception("Công cụ %s lỗi bất ngờ", name)
                result = {"loi": f"Công cụ gặp lỗi ({type(e).__name__}). Hãy nói thật là chưa làm được."}
        cached = bool(result.pop("_cached", False))
        record.update(
            seconds=round(time.monotonic() - start, 3),
            ok="loi" not in result,
            cached=cached,
            result=result,
        )
        return result

    async def respond(
        self,
        user_text: str,
        memory: ShortTermMemory,
        state: CharacterState | None = None,
        trace: dict[str, Any] | None = None,
        on_status: StatusCallback = _no_status,
    ) -> GateResult:
        """Trả về câu trả lời đã qua cổng kiểm tra. Ném LLMError hoặc BadOutput nếu thất bại.

        on_status(state) được gọi trước khi chạy công cụ (ví dụ "checking_weather").
        trace (nếu có) được điền dần thông tin để ghi nhật ký lượt, kể cả khi thất bại.
        """
        state = state or CharacterState()
        trace = trace if trace is not None else {}
        calls: list[dict[str, Any]] = trace.setdefault("llm_calls", [])
        tool_log: list[dict[str, Any]] = trace.setdefault("tools", [])

        system = self.system_prompt(memory)
        messages = memory.messages_with(user_text)
        # Chỉ đưa công cụ dính tới câu này (mô hình nhỏ hay gọi công cụ thừa, ví dụ câu chào cũng xem thời tiết).
        offered = [t for t in self.tools.values() if t.wanted(user_text, t.name in memory.last_tools)]
        specs = [ToolSpec(t.name, t.description, t.parameters) for t in offered]
        trace["tools_offered"] = [t.name for t in offered]
        tool_rounds = 0
        bad_outputs = 0
        while True:
            # Đã có kết quả công cụ thì vẫn khai báo (lịch sử có lượt gọi) nhưng cấm gọi thêm.
            can_call = bool(specs) and tool_rounds < MAX_TOOL_ROUNDS
            use_tools = specs or None
            call: dict[str, Any] = {"attempt": len(calls) + 1}
            calls.append(call)
            start = time.monotonic()
            try:
                result = await self.llm.complete(system, messages, self.schema, use_tools, allow_tool_calls=can_call)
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

            # Mô hình muốn gọi công cụ.
            if result.tool_calls and can_call:
                tool_rounds += 1
                call["tool_calls"] = [{"name": c.name, "args": c.args} for c in result.tool_calls]
                states = {self.tools[c.name].status_state for c in result.tool_calls if c.name in self.tools}
                for st in sorted(states):
                    await on_status(st)
                outputs = []
                for c in result.tool_calls:
                    record: dict[str, Any] = {"name": c.name, "args": c.args}
                    tool_log.append(record)
                    out = await self._run_tool(c.name, c.args, record)
                    outputs.append(ToolResult(c.name, out, c.id))
                messages = messages + [
                    ChatMessage("model", raw=result.raw_content),
                    ChatMessage("user", tool_results=outputs),
                ]
                continue
            if result.tool_calls and not result.text.strip():
                # Hết lượt gọi công cụ mà mô hình vẫn đòi gọi: coi như đầu ra hỏng, hỏi lại một lần.
                err = BadOutput("Mô hình vẫn đòi gọi công cụ sau khi đã hết lượt")
                call["gate_error"] = str(err)
                log.warning("%s (lần %d)", err, bad_outputs + 1)
                bad_outputs += 1
                if bad_outputs >= 2:
                    raise err
                continue

            gate_start = time.monotonic()
            try:
                gated = check_output(result.text, user_text, state)
            except BadOutput as e:
                call["gate_error"] = str(e)
                log.warning("Đầu ra LLM không dùng được (lần %d): %s", bad_outputs + 1, e)
                bad_outputs += 1
                if bad_outputs >= 2:
                    raise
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

            # Công cụ lỗi mà câu trả lời vẫn có số: không để nhân vật bịa số liệu.
            if tool_log and not any(t.get("ok") for t in tool_log) and NUMBERS.search(gated.reply.text):
                msg = "Công cụ lỗi nhưng câu trả lời có số liệu: thay bằng câu nói thật"
                log.warning(msg)
                gated.fixes.append(msg)
                gated.reply.text = TOOL_FAILED_TEXT
                gated.reply.emotion = "sad"
            trace["fixes"] = gated.fixes
            memory.last_tools = {t["name"] for t in tool_log}
            return gated
