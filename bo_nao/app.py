"""Server FastAPI: một đường WebSocket /ws theo hợp đồng trong PROTOCOL.md."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

from bo_nao import config
from bo_nao.giong import VoiceError, make_voice_service
from bo_nao.ky_uc import make_store
from bo_nao.brain import Brain
from bo_nao.contract import (
    CONTRACT,
    PROJECT_DIR,
    Error,
    Interrupt,
    MusicEnded,
    Ping,
    Reply,
    Status,
    UserText,
    parse_incoming,
)
from bo_nao.gate import BadOutput
from bo_nao.llm import LLMError, make_llm_client
from bo_nao.log import setup_logging, write_turn
from bo_nao.memory import ShortTermMemory
from bo_nao.state import CharacterState
from bo_nao.tools.music import is_local_host, music_folder
from bo_nao.tools.registry import ToolEnv, make_tools

setup_logging()
log = logging.getLogger("bo_nao.ws")

TEST_PAGE = PROJECT_DIR / "web" / "index.html"
RAW_LOG_LIMIT = 200
TURN_TIMEOUT = CONTRACT["limits"]["reply_timeout_seconds"]

# Câu nhân vật đọc khi có lỗi: lỗi cũng không làm nhân vật im lặng.
ERROR_TEXTS = {
    "llm_timeout": "Mình chưa kịp suy nghĩ xong, bạn nói lại giúp mình nhé?",
    "rate_limited": "Mình đang hơi quá tải, đợi mình một chút rồi nói lại nhé.",
    "offline": "Mình đang bị mất mạng, lát nữa bạn thử lại giúp mình nhé.",
    "bad_output": "Xin lỗi bạn, mình bị rối một chút. Bạn nói lại giúp mình nhé?",
}
# Loại lỗi của LLMClient → mã lỗi trong hợp đồng.
LLM_ERROR_CODES = {
    "timeout": "llm_timeout",
    "rate_limited": "rate_limited",
    "offline": "offline",
    "bad_response": "bad_output",
    "config": "bad_output",
}


# ---------------------------------------------------------------------------
# Phiên: lịch sử + trạng thái nhân vật. Giữ lại một lúc sau khi rớt mạng.
# ---------------------------------------------------------------------------

@dataclass
class Session:
    memory: ShortTermMemory
    state: CharacterState = field(default_factory=CharacterState)
    server_msgs: int = 0  # đếm tin server tự gửi (không trả lời câu nào), để đặt id "server-1", "server-2"…


class SessionStore:
    """Giữ phiên đã ngắt kết nối trong resume_seconds giây, nhận diện theo IP máy nối vào.

    Hợp đồng chưa có trường nhận diện phiên; ban đầu chỉ có một người dùng nên IP là đủ.
    """

    def __init__(self, resume_seconds: float = 300, clock=time.monotonic):
        self.resume_seconds = resume_seconds
        self.clock = clock
        self._detached: dict[str, tuple[Session, float]] = {}
        # Phiên đang có kết nối mở, kèm số kết nối đang dùng nó. Điện thoại (hay nút "Kết nối lại")
        # có thể mở kết nối mới trước khi kết nối cũ kịp đóng: khi đó dùng chung phiên, không mất lịch sử.
        self._active: dict[str, tuple[Session, int]] = {}

    def take(self, key: str) -> Session | None:
        """Phiên cũ của máy này (đang mở, hoặc mới ngắt trong resume_seconds giây); None nếu không có."""
        if key in self._active:
            return self._active[key][0]
        now = self.clock()
        self._detached = {k: v for k, v in self._detached.items() if now - v[1] <= self.resume_seconds}
        item = self._detached.pop(key, None)
        return item[0] if item else None

    def attach(self, key: str, session: Session) -> None:
        old = self._active.get(key)
        self._active[key] = (session, old[1] + 1 if old and old[0] is session else 1)

    def detach(self, key: str, session: Session) -> None:
        cur = self._active.get(key)
        if cur and cur[0] is session and cur[1] > 1:
            self._active[key] = (session, cur[1] - 1)  # vẫn còn kết nối khác đang dùng phiên này
            return
        if cur and cur[0] is session:
            del self._active[key]
        self._detached[key] = (session, self.clock())


def new_session() -> Session:
    m = config.settings().get("memory", {})
    return Session(
        ShortTermMemory(max_turns=m.get("max_turns", 20), keep_recent_turns=m.get("keep_recent_turns", 10))
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.load_env()
    s = config.settings()
    created = False
    if getattr(app.state, "brain", None) is None:
        llm = make_llm_client(s["llm"])
        tz = s.get("timezone", "Asia/Ho_Chi_Minh")
        ltm = s.get("long_term_memory", {})
        store = make_store(ltm, tz)
        log.info("Ký ức dài hạn: %d điều đã lưu", store.count())
        app.state.brain = Brain(
            llm,
            config.persona(),
            tz_name=s.get("timezone", "Asia/Ho_Chi_Minh"),
            log_conversation=s.get("logging", {}).get("log_conversation", True),
            tools=make_tools(ToolEnv(s, tz, store)),
            memories=store,
            memory_cfg=ltm,
        )
        created = True
        log.info("Dùng LLM %s / %s, công cụ: %s", s["llm"]["provider"], s["llm"]["model"],
                 ", ".join(app.state.brain.tools))
    sessions_created = False
    if getattr(app.state, "sessions", None) is None:
        app.state.sessions = SessionStore(s.get("session", {}).get("resume_seconds", 300))
        sessions_created = True
    voice_created = False
    if getattr(app.state, "voice", None) is None:
        app.state.voice = make_voice_service(s.get("voice", {}))
        voice_created = app.state.voice is not None
        if voice_created and os.environ.get("BO_NAO_VOICE_PRELOAD", "1") != "0":
            # Nạp mô hình nghe, đọc ở luồng riêng: server nhận kết nối ngay, không phải chờ.
            asyncio.create_task(asyncio.to_thread(app.state.voice.preload))
    yield
    if voice_created:
        app.state.voice = None
    if created:
        await app.state.brain.llm.aclose()
        for t in app.state.brain.tools.values():
            await t.aclose()
        app.state.brain = None
    if sessions_created:
        app.state.sessions = None


app = FastAPI(title="Bộ não AR", lifespan=lifespan)
app.state.brain = None
app.state.sessions = None
app.state.voice = None


@app.get("/")
def test_page() -> FileResponse:
    return FileResponse(TEST_PAGE, media_type="text/html; charset=utf-8")


@app.get("/nhac/{name}")
def music_file(name: str) -> FileResponse:
    """Phục vụ file mp3 trong nhac/ để điện thoại cùng mạng tải về phát. Chỉ file .mp3, không ra ngoài thư mục."""
    folder = music_folder(config.settings()["music"]).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.suffix.lower() != ".mp3" or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="audio/mpeg")


def voice_error(e: VoiceError) -> JSONResponse:
    return JSONResponse({"error": e.code, "text": e.text}, status_code=e.status)


@app.post("/nghe")
async def listen(request: Request) -> JSONResponse:
    """Nghe: thân là file WAV 16 bit; trả {"text", "seconds"}. Chữ rỗng là không nghe được gì."""
    voice = request.app.state.voice
    t0 = time.monotonic()
    try:
        if voice is None:
            raise VoiceError("voice_off", "Phần nghe và nói đang tắt.")
        body = await request.body()
        text, seconds = await voice.listen(body)
    except VoiceError as e:
        log.warning("Nghe lỗi (%s): %s", e.code, e.text)
        return voice_error(e)
    took = time.monotonic() - t0
    brain = request.app.state.brain
    if brain is not None and not brain.log_conversation:
        log.info("Nghe %.1f giây ghi âm trong %.1f giây (%d ký tự)", seconds, took, len(text))
    else:
        log.info("Nghe %.1f giây ghi âm trong %.1f giây: %s", seconds, took, text)
    return JSONResponse({"text": text, "seconds": round(seconds, 2)})


@app.post("/noi")
async def speak(request: Request) -> Response:
    """Nói: thân {"text": "..."}; trả file WAV."""
    voice = request.app.state.voice
    t0 = time.monotonic()
    try:
        if voice is None:
            raise VoiceError("voice_off", "Phần nghe và nói đang tắt.")
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise VoiceError("bad_text", 'Cần gửi {"text": "câu cần đọc"}.')
        wav = await voice.speak(data["text"])
    except VoiceError as e:
        log.warning("Đọc lỗi (%s): %s", e.code, e.text)
        return voice_error(e)
    log.info("Đọc %d ký tự trong %.1f giây", len(data["text"]), time.monotonic() - t0)
    return Response(wav, media_type="audio/wav")


def lan_ip() -> str:
    """Địa chỉ mạng của máy trong Wi-Fi (ví dụ 192.168.1.5). Không gửi gói tin nào ra ngoài."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def public_base_url(ws: WebSocket) -> str:
    """Địa chỉ web của server mà điện thoại tải được, dùng cho url nhạc. Không dùng localhost."""
    fixed = (config.settings().get("music", {}).get("public_base_url") or "").strip()
    if fixed:
        return fixed.rstrip("/")
    scheme = "https" if ws.url.scheme == "wss" else "http"
    host = ws.headers.get("host") or ""
    if host and not is_local_host(host):
        return f"{scheme}://{host}"  # điện thoại nối qua địa chỉ nào thì dùng địa chỉ đó
    port = ws.url.port or os.environ.get("PORT") or 8000
    return f"{scheme}://{lan_ip()}:{port}"


def error_code_for(e: BaseException) -> str:
    if isinstance(e, asyncio.TimeoutError):
        return "llm_timeout"
    if isinstance(e, LLMError):
        return LLM_ERROR_CODES.get(e.kind, "bad_output")
    return "bad_output"


async def handle_user_text(ws: WebSocket, msg: UserText, brain: Brain, session: Session, base_url: str = "") -> None:
    t0 = time.monotonic()
    # Hợp đồng: gửi status trong 1 giây.
    await ws.send_text(Status(id=msg.id, state="thinking").model_dump_json())
    trace: dict[str, Any] = {"id": msg.id, "received": msg.text, "state_before": session.state.posture}
    trace["timings"] = {"status_ms": round((time.monotonic() - t0) * 1000, 1)}

    async def send_status(state: str) -> None:
        # Ví dụ "checking_weather" ngay trước khi lấy thời tiết.
        await ws.send_text(Status(id=msg.id, state=state).model_dump_json())
        trace.setdefault("statuses", []).append(state)

    out: Reply | Error
    try:
        gated = await asyncio.wait_for(
            brain.respond(msg.text, session.memory, session.state, trace, on_status=send_status, base_url=base_url),
            timeout=TURN_TIMEOUT,
        )
    except (asyncio.TimeoutError, LLMError, BadOutput) as e:
        code = error_code_for(e)
        log.warning("Lượt %s thất bại (%s): %s", msg.id, code, e)
        out = Error(id=msg.id, code=code, text=ERROR_TEXTS[code])
        trace["outcome"] = f"error:{code}"
    else:
        r = gated.reply
        out = Reply(id=msg.id, text=r.text, emotion=r.emotion, action=r.action, commands=r.commands)
        trace["outcome"] = "reply"

    await ws.send_text(out.model_dump_json())
    trace["sent"] = out.model_dump()
    trace["timings"]["total_ms"] = round((time.monotonic() - t0) * 1000, 1)
    trace["timings"]["llm_ms"] = round(sum(c.get("seconds", 0) for c in trace.get("llm_calls", [])) * 1000, 1)

    if isinstance(out, Reply):
        session.state.apply(out.action, [c.model_dump() for c in out.commands])
        session.memory.add(msg.text, gated.reply.to_json())
    trace["state_after"] = session.state.posture
    write_turn(trace, brain.log_conversation)
    log.info("Lượt %s: %s (%.0f ms, %d lượt trong bộ nhớ)", msg.id, trace["outcome"],
             trace["timings"]["total_ms"], len(session.memory.turns))

    if session.memory.needs_summary():
        await session.memory.summarize(brain.llm)


async def handle_music_ended(ws: WebSocket, session: Session, brain: Brain) -> None:
    """Hết bài: ghi nhận hết nhạc; nếu nhân vật đang nhảy thì gửi action idle để đứng lại.

    Tạm thời (chờ chủ dự án chốt câu hỏi số 3): gửi một reply bình thường với id do server đặt ("server-1"…).
    """
    was_dancing = session.state.posture == "dancing"
    session.state.music_ended()
    if not was_dancing:
        log.info("Nhận music_ended: ghi nhận đã hết nhạc (nhân vật không nhảy, không gửi gì)")
        return
    session.server_msgs += 1
    text = config.settings().get("music", {}).get("ended_text") or "Hết bài rồi nè."
    out = Reply(id=f"server-{session.server_msgs}", text=text, emotion="happy", action="idle", commands=[])
    await ws.send_text(out.model_dump_json())
    session.state.apply("idle", [])
    write_turn({"id": out.id, "received": "(music_ended)", "sent": out.model_dump(), "outcome": "reply",
                "tools": [], "llm_calls": [], "fixes": [], "timings": {}}, brain.log_conversation)
    log.info("Nhận music_ended: gửi %s action idle", out.id)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    host = ws.client.host if ws.client else "?"
    client = f"{host}:{ws.client.port}" if ws.client else "?"
    brain: Brain = ws.app.state.brain
    sessions: SessionStore = ws.app.state.sessions
    base_url = public_base_url(ws)
    session = sessions.take(host)
    if session:
        log.info("Kết nối lại từ %s, giữ phiên cũ (%d lượt)", client, len(session.memory.turns))
    else:
        session = new_session()
        log.info("Kết nối mới từ %s", client)
    sessions.attach(host, session)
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
                shown = raw[:RAW_LOG_LIMIT] if brain.log_conversation else f"({len(raw)} ký tự)"
                log.warning("Bỏ qua tin sai khuôn: %s", shown)
            elif isinstance(msg, UserText):
                if brain.log_conversation:
                    log.info("user_text %s: %s", msg.id, msg.text[:RAW_LOG_LIMIT])
                else:
                    log.info("user_text %s", msg.id)
                await handle_user_text(ws, msg, brain, session, base_url)
            elif isinstance(msg, Ping):
                log.info("Nhận ping (tạm thời chưa trả lời)")
            elif isinstance(msg, Interrupt):
                log.info("Nhận interrupt cho lượt %s (chưa xử lý)", msg.id)
            elif isinstance(msg, MusicEnded):
                await handle_music_ended(ws, session, brain)
    except WebSocketDisconnect:
        pass
    finally:
        sessions.detach(host, session)
        log.info("Đóng kết nối %s (giữ phiên %.0f giây)", client, sessions.resume_seconds)
        # Cuối phiên: rút tối đa 5 sự kiện đáng nhớ về người dùng, lưu vào SQLite.
        try:
            await brain.remember_session(session.memory)
        except Exception:  # không để lỗi lúc lưu ký ức làm hỏng server
            log.exception("Lỗi khi lưu ký ức cuối phiên")
