"""Công cụ mà LLM được gọi (thời tiết, tra cứu, sau này: nhạc, thiết bị)."""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

# Câu hỏi nối tiếp ngay sau một lượt vừa dùng công cụ, ví dụ "thế ở Hà Nội thì sao?", "còn ngày mai?".
FOLLOW_UP = re.compile(r"thì sao|thế còn|còn .*\?|(^|\s)(ở|tại)\s|ngày mai|ngày kia|mai thì|tuần (này|sau)", re.I)

# Hợp đồng: cả lượt không quá reply_timeout_seconds (contract.json). Luôn chừa bấy nhiêu giây cho lần gọi LLM cuối cùng.
REPLY_RESERVE_SECONDS = 3.0


@dataclass
class TurnContext:
    """Thông tin của một lượt trả lời, tạo mới cho mỗi câu người dùng nói."""

    turn_timeout: float = 15.0
    clock: Callable[[], float] = time.monotonic
    started: float = field(default=-1.0)
    calls: dict[str, int] = field(default_factory=dict)  # số lần đã gọi từng công cụ
    # Đã đưa nội dung từ internet vào lượt này: khóa mọi công cụ điều khiển (nhạc, thiết bị).
    locked: bool = False
    # Địa chỉ web của server mà điện thoại tải được (ví dụ http://192.168.1.5:8000), cho url nhạc.
    base_url: str = ""
    # Trạng thái nhân vật (đang ngồi/nhảy, đang phát bài gì) để công cụ đọc.
    state: Any = None
    # Bộ nhớ ngắn hạn của phiên (công cụ quên ghi chuyện cần quên vào đây).
    memory: Any = None
    user_text: str = ""  # câu người dùng vừa nói
    # Lệnh do công cụ sinh ra trong lượt này (play_music, stop_music, set_volume) và hành động đi kèm.
    # Brain gắn chúng vào câu trả lời sau cổng kiểm tra; LLM không tự viết lệnh.
    commands: list[dict[str, Any]] = field(default_factory=list)
    action: str | None = None
    # Việc công cụ làm sẵn trong lúc chờ LLM (xem Tool.prefetch), theo khóa riêng của công cụ.
    prefetched: dict[Any, Any] = field(default_factory=dict)
    _windows: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.started < 0:
            self.started = self.clock()

    def elapsed(self) -> float:
        return self.clock() - self.started

    def deadline(self, name: str, budget_seconds: float) -> float:
        """Hạn chót (theo clock) cho công cụ `name`: budget tính từ lần gọi đầu,
        nhưng không vượt quá giới hạn cả lượt trừ phần chừa cho câu trả lời."""
        if name not in self._windows:
            self._windows[name] = self.clock() + budget_seconds
        turn_end = self.started + self.turn_timeout - REPLY_RESERVE_SECONDS
        return min(self._windows[name], turn_end)

    def remaining(self, name: str, budget_seconds: float) -> float:
        return self.deadline(name, budget_seconds) - self.clock()


class Tool(ABC):
    name: str
    description: str
    parameters: dict[str, Any]  # khuôn tham số (JSON schema) khai báo cho LLM
    status_state: str | None  # trạng thái gửi cho Unity trước khi chạy (theo contract.json); None: không gửi
    prompt_hint: str = ""  # hướng dẫn dùng công cụ, ghép vào phần 5 của lời nhắc hệ thống
    # Từ khóa: chỉ đưa công cụ cho LLM khi câu người dùng có dính tới việc này.
    # Mô hình nhỏ hay gọi công cụ thừa (ví dụ câu chào cũng đi xem thời tiết), nên server lọc trước.
    triggers: re.Pattern[str] | None = None
    max_calls_per_turn: int = 1
    # Công cụ điều khiển (nhạc, thiết bị): chỉ được chạy theo câu nói của người dùng,
    # bị khóa trong lượt đã đưa nội dung từ internet vào.
    controls: bool = False
    # Kết quả lấy từ nguồn không tin được (internet): gọi công cụ này là khóa công cụ điều khiển.
    untrusted_output: bool = False

    def wanted(self, user_text: str, used_last_turn: bool = False) -> bool:
        if self.triggers is None or self.triggers.search(user_text):
            return True
        return used_last_turn and bool(FOLLOW_UP.search(user_text))

    @abstractmethod
    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        """Chạy công cụ. Không ném lỗi: lỗi thì trả về {"loi": "..."} để LLM nói thật."""

    def prefetch(self, user_text: str, turn: TurnContext) -> None:
        """Lấy sẵn dữ liệu trong lúc chờ LLM quyết định có gọi công cụ không. Chỉ dùng cho việc đọc, không đổi gì."""

    def direct_commands(self, user_text: str, state: Any) -> list[dict[str, Any]]:
        """Lệnh chắc chắn phải có khi người dùng bảo thẳng mà LLM quên gọi công cụ (chỉ nói suông). Mặc định: không có."""
        return []

    def instant(self, user_text: str, state: Any) -> bool:
        """Lệnh rõ ràng tới mức server chạy công cụ luôn, không hỏi LLM (nhanh, và vẫn chạy khi LLM quá tải).
        Câu trả lời lấy từ template_reply. Chỉ dùng cho công cụ không cần tham số."""
        return False

    # Câu nói thật khi must_run mà LLM nhắc rồi vẫn không gọi công cụ.
    skipped_text: str = ""

    def must_run(self, user_text: str) -> bool:
        """Người dùng nhờ rõ ràng nên bắt buộc phải gọi công cụ. LLM chỉ nói suông ("để mình xem") thì server nhắc một lần.
        Chỉ nhận câu chắc chắn: nhận nhầm sẽ tốn thêm một lần hỏi LLM."""
        return False

    def own_args(self, user_text: str) -> dict[str, Any] | None:
        """Tham số để server tự chạy công cụ khi must_run mà LLM không gọi hoặc bị lỗi. None: không tự chạy được."""
        return None

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        """Câu trả lời theo mẫu từ kết quả vừa lấy, dùng khi LLM không kịp viết câu trả lời.
        result có trường "loi" thì câu mẫu phải nói thật là chưa làm được. None: không có câu mẫu."""
        return None

    def template_fits(self, user_text: str) -> bool:
        """Câu mẫu có trả lời đúng câu hỏi không. AI đôi khi gọi nhầm công cụ; khi đó thà báo lỗi còn hơn trả lời lạc đề."""
        return True

    def failed(self, result: dict[str, Any]) -> bool:
        return "loi" in result

    async def aclose(self) -> None:
        pass
