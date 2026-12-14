"""Hàng chờ lượt của một kết nối: chạy lần lượt từng việc, hủy được lượt đang chạy khi Unity gửi interrupt.

Trước đây vòng nhận tin chờ xử lý xong một câu mới đọc tin tiếp theo, nên không thể nhận
`interrupt` giữa chừng. Giờ vòng nhận tin chỉ xếp việc vào hàng, một "người làm" chạy từng việc
theo đúng thứ tự (câu trước trả lời xong mới tới câu sau, như cũ), còn vòng nhận tin vẫn đọc
được `interrupt` để hủy.

Quy tắc khi nhận interrupt có id:
- lượt đó đang chạy, chưa gửi câu trả lời: hủy, không gửi reply hay error cho lượt đó;
- lượt đó đang gửi câu trả lời (đã quá muộn để hủy): để nó gửi xong;
- lượt đó còn đang chờ trong hàng: bỏ khỏi hàng;
- không có lượt nào như vậy: chỉ ghi log.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

log = logging.getLogger("bo_nao.ws")


@dataclass
class Job:
    """Một việc trong hàng. id là id của lượt (None với việc không thuộc lượt nào, như music_ended)."""

    id: str | None
    run: Callable[["Job"], Awaitable[None]]
    # Việc tự đặt True ngay trước khi gửi câu trả lời cuối: từ lúc đó không hủy nữa,
    # để không bao giờ có chuyện đã gửi reply mà chưa ghi vào bộ nhớ, trạng thái.
    committing: bool = False
    interrupted: bool = False
    task: asyncio.Task | None = field(default=None, repr=False)


class TurnQueue:
    def __init__(self, drain_seconds: float = 20.0):
        self._jobs: deque[Job] = deque()
        self._wake = asyncio.Event()
        self._closing = False
        self.current: Job | None = None
        self.drain_seconds = drain_seconds
        self._worker = asyncio.create_task(self._work())

    def add(self, job: Job) -> None:
        self._jobs.append(job)
        self._wake.set()

    def interrupt(self, turn_id: str) -> str:
        """Hủy lượt có id này. Trả về: "cancelled", "dropped", "too_late" hoặc "none"."""
        cur = self.current
        if cur is not None and cur.id == turn_id and cur.task is not None and not cur.task.done():
            if cur.committing:
                return "too_late"
            cur.interrupted = True
            cur.task.cancel()
            return "cancelled"
        for job in list(self._jobs):
            if job.id == turn_id:
                self._jobs.remove(job)
                return "dropped"
        return "none"

    async def _work(self) -> None:
        while True:
            while not self._jobs:
                if self._closing:
                    return
                self._wake.clear()
                await self._wake.wait()
            job = self._jobs.popleft()
            self.current = job
            job.task = asyncio.create_task(job.run(job))
            # asyncio.wait không ném lỗi khi việc bị hủy, nên người làm không bị hủy theo.
            await asyncio.wait({job.task})
            self.current = None
            if job.task.cancelled():
                if job.interrupted:
                    log.info("Đã hủy lượt %s theo interrupt (không gửi câu trả lời)", job.id)
            elif job.task.exception() is not None:
                e = job.task.exception()
                log.warning("Lượt %s dừng vì lỗi: %s: %s", job.id, type(e).__name__, e)

    async def close(self) -> None:
        """Kết nối đã đóng: làm nốt các việc đã nhận (để bộ nhớ, trạng thái, nhật ký đầy đủ như trước), rồi dừng."""
        self._closing = True
        if not self._jobs and self.current is None:
            self._worker.cancel()  # không còn việc gì: dừng ngay, không phải chờ
            return
        self._wake.set()
        try:
            await asyncio.wait_for(asyncio.shield(self._worker), self.drain_seconds)
        except asyncio.TimeoutError:
            log.warning("Hết %.0f giây vẫn chưa xong các lượt còn lại: dừng hẳn", self.drain_seconds)
            if self.current is not None and self.current.task is not None:
                self.current.task.cancel()
            self._worker.cancel()
            await asyncio.wait({self._worker})
