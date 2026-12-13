"""Server FastAPI: một đường WebSocket /ws theo hợp đồng trong PROTOCOL.md.

Giai đoạn 1: chưa gọi AI, trả lời cố định.
"""

import logging

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from bo_nao.contract import (
    PROJECT_DIR,
    Interrupt,
    MusicEnded,
    Ping,
    Reply,
    Status,
    UserText,
    parse_incoming,
)
from bo_nao.log import setup_logging

setup_logging()
log = logging.getLogger("bo_nao.ws")

TEST_PAGE = PROJECT_DIR / "web" / "index.html"
PLACEHOLDER_TEXT = "Chào bạn, mình đang được xây dựng nhé"
RAW_LOG_LIMIT = 200

app = FastAPI(title="Bộ não AR")


@app.get("/")
def test_page() -> FileResponse:
    return FileResponse(TEST_PAGE, media_type="text/html; charset=utf-8")


async def handle_user_text(ws: WebSocket, msg: UserText) -> None:
    # Gửi status ngay lập tức (hợp đồng: trong 1 giây).
    await ws.send_text(Status(id=msg.id, state="thinking").model_dump_json())
    reply = Reply(
        id=msg.id,
        text=PLACEHOLDER_TEXT,
        emotion="happy",
        action="idle",
        commands=[],
    )
    await ws.send_text(reply.model_dump_json())
    log.info("Đã trả lời lượt %s", msg.id)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    client = f"{ws.client.host}:{ws.client.port}" if ws.client else "?"
    log.info("Kết nối mới từ %s", client)
    try:
        while True:
            event = await ws.receive()
            if event["type"] == "websocket.disconnect":
                break
            raw = event.get("text")
            if raw is None:
                log.warning("Bỏ qua tin nhị phân từ %s", client)
                continue
            msg = parse_incoming(raw)
            if msg is None:
                log.warning("Bỏ qua tin sai khuôn: %s", raw[:RAW_LOG_LIMIT])
            elif isinstance(msg, UserText):
                log.info("user_text %s: %s", msg.id, msg.text[:RAW_LOG_LIMIT])
                await handle_user_text(ws, msg)
            elif isinstance(msg, Ping):
                log.info("Nhận ping (tạm thời chưa trả lời)")
            elif isinstance(msg, Interrupt):
                log.info("Nhận interrupt cho lượt %s (giai đoạn 1 chưa xử lý)", msg.id)
            elif isinstance(msg, MusicEnded):
                log.info("Nhận music_ended (giai đoạn 1 chưa xử lý)")
    except WebSocketDisconnect:
        pass
    log.info("Đóng kết nối %s", client)
