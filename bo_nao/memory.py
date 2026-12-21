"""Bộ nhớ ngắn hạn: các lượt gần nhất của một kết nối WebSocket.

Khi quá max_turns lượt, nhờ LLM tóm tắt phần cũ thành vài câu thay vì cắt cụt.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from bo_nao.llm import ChatMessage, LLMClient, LLMError

log = logging.getLogger("bo_nao.memory")

SUMMARY_SYSTEM = (
    "Bạn tóm tắt một đoạn trò chuyện giữa người dùng và nhân vật đồng hành. "
    "Viết bằng tiếng Việt, tối đa 5 câu, chỉ giữ những gì cần để nói chuyện tiếp: "
    "chủ đề, điều người dùng kể về bản thân, điều đã hứa hoặc đang dở. Không thêm chi tiết không có trong đoạn."
)


@dataclass
class Turn:
    user: str
    reply_json: str  # câu trả lời của nhân vật, dạng JSON {"text","action"} (action có thể vắng)


@dataclass
class ShortTermMemory:
    max_turns: int = 20
    keep_recent_turns: int = 10
    turns: list[Turn] = field(default_factory=list)
    summary: str = ""
    last_tools: set[str] = field(default_factory=set)  # công cụ đã dùng ở lượt trước (để nhận câu hỏi nối tiếp)
    # Các lượt chưa được rút ký ức dài hạn (rút khi kết nối đóng rồi xóa danh sách này).
    unextracted: list[Turn] = field(default_factory=list)
    # Chuyện người dùng bảo quên trong phiên này (để lúc rút ký ức cuối phiên không lưu lại).
    forget_topics: list[str] = field(default_factory=list)
    # Lượt sắp thêm là lượt bảo quên: không rút ký ức từ lượt đó.
    skip_next_extract: bool = False

    def __post_init__(self) -> None:
        if not 0 < self.keep_recent_turns < self.max_turns:
            raise ValueError("Cần 0 < keep_recent_turns < max_turns")

    def messages_with(self, user_text: str) -> list[ChatMessage]:
        msgs: list[ChatMessage] = []
        for t in self.turns:
            msgs.append(ChatMessage("user", t.user))
            msgs.append(ChatMessage("model", t.reply_json))
        msgs.append(ChatMessage("user", user_text))
        return msgs

    def add(self, user_text: str, reply_json: str) -> None:
        self.turns.append(Turn(user_text, reply_json))
        if self.skip_next_extract:
            self.skip_next_extract = False
        else:
            self.unextracted.append(Turn(user_text, reply_json))

    def forget_session(self) -> None:
        """Người dùng bảo xóa hết: quên cả cuộc trò chuyện đang diễn ra."""
        self.turns.clear()
        self.summary = ""
        self.unextracted.clear()

    def needs_summary(self) -> bool:
        return len(self.turns) > self.max_turns

    async def summarize(self, llm: LLMClient) -> None:
        """Gộp các lượt cũ (trừ keep_recent_turns lượt mới nhất) vào summary."""
        if not self.needs_summary():
            return
        old = self.turns[: -self.keep_recent_turns]
        transcript = []
        if self.summary:
            transcript.append(f"Tóm tắt trước đó: {self.summary}")
        for t in old:
            transcript.append(f"Người dùng: {t.user}")
            transcript.append(f"Nhân vật: {t.reply_json}")
        try:
            result = await llm.complete(SUMMARY_SYSTEM, [ChatMessage("user", "\n".join(transcript))])
        except LLMError as e:
            log.warning("Tóm tắt lịch sử thất bại (%s), giữ nguyên lịch sử: %s", e.kind, e)
            if len(self.turns) > 2 * self.max_turns:
                # Phòng xa: không để lịch sử phình mãi khi tóm tắt lỗi liên tục.
                self.turns = self.turns[-self.max_turns :]
            return
        self.summary = result.text.strip()
        self.turns = self.turns[-self.keep_recent_turns :]
        log.info("Đã tóm tắt %d lượt cũ, còn giữ %d lượt", len(old), len(self.turns))
