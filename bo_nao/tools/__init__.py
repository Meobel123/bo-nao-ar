"""Công cụ mà LLM được gọi (thời tiết, sau này: tra cứu, nhạc, thiết bị)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import Any

# Câu hỏi nối tiếp ngay sau một lượt vừa dùng công cụ, ví dụ "thế ở Hà Nội thì sao?", "còn ngày mai?".
FOLLOW_UP = re.compile(r"thì sao|thế còn|còn .*\?|(^|\s)(ở|tại)\s|ngày mai|ngày kia|mai thì|tuần (này|sau)", re.I)


class Tool(ABC):
    name: str
    description: str
    parameters: dict[str, Any]  # khuôn tham số (JSON schema) khai báo cho LLM
    status_state: str  # trạng thái gửi cho Unity trước khi chạy (theo contract.json)
    prompt_hint: str = ""  # hướng dẫn dùng công cụ, ghép vào phần 5 của lời nhắc hệ thống
    # Từ khóa: chỉ đưa công cụ cho LLM khi câu người dùng có dính tới việc này.
    # Mô hình nhỏ hay gọi công cụ thừa (ví dụ câu chào cũng đi xem thời tiết), nên server lọc trước.
    triggers: re.Pattern[str] | None = None

    def wanted(self, user_text: str, used_last_turn: bool = False) -> bool:
        if self.triggers is None or self.triggers.search(user_text):
            return True
        return used_last_turn and bool(FOLLOW_UP.search(user_text))

    @abstractmethod
    async def run(self, args: dict[str, Any]) -> dict[str, Any]:
        """Chạy công cụ. Không ném lỗi: lỗi thì trả về {"loi": "..."} để LLM nói thật."""

    def failed(self, result: dict[str, Any]) -> bool:
        return "loi" in result

    async def aclose(self) -> None:
        pass
