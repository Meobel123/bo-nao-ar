"""Trò chuyện với bộ não bằng dòng lệnh, không cần Unity.

Nối vào server đang chạy qua WebSocket, đúng như Unity, gõ chữ vào và xem
text, emotion, action, commands mà server trả về. Dùng để thử nhanh và để
chỉnh tính cách (config/persona.yaml) mà không cần mở điện thoại.

Cách chạy (server phải đang chạy ở một cửa sổ khác: uv run python -m bo_nao):
    uv run python -m bo_nao.chat_cli
Tùy chọn:
    --url ws://192.168.1.5:8000/ws   nối tới server ở máy khác (mặc định máy này, cổng trong .env)
    --cau "Chào bạn"                 hỏi sẵn một câu rồi thoát (lặp lại để hỏi nhiều câu)
    --json                           in nguyên tin JSON server gửi về

Trong lúc trò chuyện, gõ:
    /het-nhac   báo nhạc đã hết (giống Unity gửi music_ended)
    /ping       gửi ping
    /thoat      thoát (hoặc Ctrl+C)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any, Callable

from bo_nao import config
from bo_nao.contract import CONTRACT

# Chờ tối đa bấy nhiêu giây cho một câu trả lời (hợp đồng: server trả lời trong 15 giây).
WAIT_SECONDS = CONTRACT["limits"]["reply_timeout_seconds"] + 5

STATUS_TEXT = {
    "thinking": "đang nghĩ",
    "searching": "đang tra internet",
    "checking_weather": "đang xem thời tiết",
    "playing_music": "đang tìm nhạc",
    "controlling_device": "đang điều khiển thiết bị",
}


def default_url() -> str:
    port = (os.getenv("PORT") or "").strip() or "8000"
    return f"ws://localhost:{port}/ws"


def format_message(m: dict[str, Any], raw: bool = False) -> str:
    """Đổi một tin server gửi về thành chữ dễ đọc."""
    if raw:
        return json.dumps(m, ensure_ascii=False)
    kind = m.get("type")
    if kind == "status":
        return f"  … {STATUS_TEXT.get(m.get('state'), m.get('state'))}"
    if kind == "transcript":
        return f"  (nghe được: {m.get('text') or '(im lặng)'})"
    if kind == "error":
        return f"  LỖI [{m.get('code')}] {m.get('text')}"
    if kind == "reply":
        lines = []
        if str(m.get("id", "")).startswith("server-"):
            lines.append("  (server tự gửi, không phải trả lời câu nào)")
        lines += [
            f"Mây: {m.get('text')}",
            f"  cảm xúc: {m.get('emotion')}   hành động: {m.get('action')}",
        ]
        for c in m.get("commands") or []:
            args = {k: v for k, v in c.items() if k != "cmd"}
            lines.append(f"  lệnh: {c.get('cmd')} {json.dumps(args, ensure_ascii=False) if args else ''}".rstrip())
        if m.get("voice_url"):
            lines.append(f"  giọng đọc: {m['voice_url']}")
        return "\n".join(lines)
    return f"  (tin khác) {json.dumps(m, ensure_ascii=False)}"


class Chat:
    """Một kết nối tới server. Tin server gửi về được in ra ngay khi tới."""

    def __init__(self, ws, show: Callable[[str], None] = print, raw: bool = False):
        self.ws = ws
        self.show = show
        self.raw = raw
        self._waiting: dict[str, asyncio.Future] = {}
        self._n = 0
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for text in self.ws:
                if isinstance(text, bytes):
                    continue
                try:
                    m = json.loads(text)
                except ValueError:
                    self.show(f"  (tin không đọc được) {text[:200]}")
                    continue
                self.show(format_message(m, self.raw))
                fut = self._waiting.pop(str(m.get("id")), None) if m.get("type") in ("reply", "error") else None
                if fut and not fut.done():
                    fut.set_result(m)
        except Exception as e:  # mất kết nối
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(str(e) or type(e).__name__))
            self._waiting.clear()
            raise

    async def say(self, text: str, wait: float = WAIT_SECONDS) -> dict[str, Any] | None:
        """Gửi một câu, chờ reply hoặc error cùng id. Trả về tin đó (None nếu quá giờ)."""
        self._n += 1
        msg_id = f"cli-{int(time.time())}-{self._n}"
        fut = asyncio.get_running_loop().create_future()
        self._waiting[msg_id] = fut
        start = time.monotonic()
        await self.ws.send(json.dumps({"type": "user_text", "id": msg_id, "text": text}, ensure_ascii=False))
        try:
            m = await asyncio.wait_for(fut, wait)
        except asyncio.TimeoutError:
            self._waiting.pop(msg_id, None)
            self.show(f"  (chờ {wait:g} giây không thấy trả lời)")
            return None
        self.show(f"  ({time.monotonic() - start:.1f} giây)")
        return m

    async def send(self, msg: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(msg))

    async def handle_line(self, line: str) -> bool:
        """Xử lý một dòng người dùng gõ. Trả về False nếu muốn thoát."""
        line = line.strip()
        if not line:
            return True
        if line in ("/thoat", "/thoát", "/quit", "/exit"):
            return False
        if line in ("/het-nhac", "/hết-nhạc"):
            await self.send({"type": "music_ended"})
            self.show("  (đã báo nhạc hết)")
            await asyncio.sleep(0.5)  # để kịp in tin server tự gửi (nếu có)
            return True
        if line == "/ping":
            await self.send({"type": "ping"})
            self.show("  (đã gửi ping)")
            return True
        if line.startswith("/"):
            self.show("  Lệnh có: /het-nhac, /ping, /thoat")
            return True
        await self.say(line)
        return True

    async def close(self) -> None:
        self._reader.cancel()
        try:
            await self._reader
        except BaseException:
            pass


async def run(url: str, questions: list[str] | None, raw: bool = False, show=print,
              read_line: Callable[[], str] | None = None) -> int:
    """Nối tới server rồi trò chuyện. questions: hỏi sẵn rồi thoát. Trả về mã thoát (0 là ổn)."""
    import websockets

    try:
        ws = await websockets.connect(url, open_timeout=5, max_size=2**20)
    except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
        show(f"Không nối được tới {url} ({type(e).__name__}).")
        show("Server đã chạy chưa? Mở một cửa sổ khác và chạy: uv run python -m bo_nao")
        return 1
    chat = Chat(ws, show, raw)
    try:
        if questions:
            failed = 0
            for q in questions:
                show(f"Bạn: {q}")
                m = await chat.say(q)
                failed += m is None or m.get("type") != "reply"
            return 1 if failed else 0
        show(f"Đã nối tới {url}. Gõ câu rồi Enter. Lệnh: /het-nhac, /ping, /thoat")
        read_line = read_line or (lambda: input("Bạn: "))
        while True:
            try:
                line = await asyncio.to_thread(read_line)
            except (EOFError, KeyboardInterrupt):
                break
            if not await chat.handle_line(line):
                break
        return 0
    except ConnectionError as e:
        show(f"Mất kết nối tới server: {e}")
        return 1
    finally:
        await chat.close()
        await ws.close()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Trò chuyện với bộ não qua WebSocket, không cần Unity.")
    ap.add_argument("--url", help="địa chỉ WebSocket của server (mặc định ws://localhost:<PORT>/ws)")
    ap.add_argument("--cau", action="append", help="hỏi sẵn câu này rồi thoát (lặp lại để hỏi nhiều câu)")
    ap.add_argument("--json", action="store_true", help="in nguyên tin JSON server gửi về")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    config.load_env()  # chỉ để đọc PORT; không đọc khóa nào
    try:
        code = asyncio.run(run(args.url or default_url(), args.cau, args.json))
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
