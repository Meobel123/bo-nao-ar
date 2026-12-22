"""Server FastAPI: một đường WebSocket /ws theo hợp đồng trong PROTOCOL.md."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

from bo_nao import config
from bo_nao.giong import VoiceError, VoiceFiles, VoiceService, make_voice_service
from bo_nao.ky_uc import make_store
from bo_nao.brain import Brain
from bo_nao.contract import (
    AUDIO,
    CONTRACT,
    PROJECT_DIR,
    AudioEnd,
    AudioStart,
    Error,
    Interrupt,
    MusicEnded,
    Ping,
    Reply,
    Status,
    Transcript,
    UserText,
    parse_incoming,
)
from bo_nao.gate import BadOutput
from bo_nao.llm import LLMError, make_llm_client
from bo_nao.log import setup_logging, write_turn
from bo_nao.memory import ShortTermMemory
from bo_nao.state import CharacterState
from bo_nao.tools.music import correct_heard, is_local_host, music_folder
from bo_nao.tools.registry import ToolEnv, make_tools
from bo_nao.turn_queue import Job, TurnQueue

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
class PendingAudio:
    """Câu nói đang nhận: từ audio_start tới audio_end, các khung nhị phân được nối vào buf."""
    id: str
    sample_rate: int
    channels: int
    max_bytes: int
    buf: bytearray = field(default_factory=bytearray)
    dropped_bytes: int = 0  # phần vượt quá giới hạn thời lượng, bỏ đi

    def add(self, chunk: bytes) -> None:
        room = self.max_bytes - len(self.buf)
        self.buf += chunk[: max(room, 0)]
        self.dropped_bytes += max(len(chunk) - max(room, 0), 0)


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
        log.info("Dùng LLM %s / %s (dự phòng: %s), công cụ: %s", s["llm"]["provider"], s["llm"]["model"],
                 s["llm"].get("fallback_model") or "không", ", ".join(app.state.brain.tools))
    sessions_created = False
    if getattr(app.state, "sessions", None) is None:
        app.state.sessions = SessionStore(s.get("session", {}).get("resume_seconds", 300))
        sessions_created = True
    voice_created = False
    if getattr(app.state, "voice", None) is None and os.environ.get("BO_NAO_VOICE", "1") != "0":
        app.state.voice = make_voice_service(s.get("voice", {}))
        voice_created = app.state.voice is not None
        if voice_created and os.environ.get("BO_NAO_VOICE_PRELOAD", "1") != "0":
            # Nạp mô hình nghe, đọc ở luồng riêng: server nhận kết nối ngay, không phải chờ.
            asyncio.create_task(asyncio.to_thread(app.state.voice.preload))
    if getattr(app.state, "voice_files", None) is None:
        app.state.voice_files = VoiceFiles(config.data_dir() / "giong",
                                           float(s.get("voice", {}).get("reply_voice_keep_minutes", 60)))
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
app.state.voice_files = None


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


@app.get("/giong/{name}")
def voice_file(name: str, request: Request) -> FileResponse:
    """Phục vụ file giọng đọc của trường voice_url. Chỉ file do server tạo, còn hạn."""
    files: VoiceFiles | None = request.app.state.voice_files
    path = files.path(name) if files else None
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="audio/wav")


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


def voice_cfg() -> dict[str, Any]:
    return config.settings().get("voice", {}) or {}


async def make_voice_url(app_state: Any, text: str, base_url: str, deadline: float,
                         timings: dict[str, Any]) -> str | None:
    """Đọc câu trả lời thành file wav, trả địa chỉ cho trường voice_url. Lỗi hoặc quá giờ thì trả None."""
    voice: VoiceService | None = app_state.voice
    files: VoiceFiles | None = getattr(app_state, "voice_files", None)
    cfg = voice_cfg()
    if voice is None or voice.tts is None or files is None or not base_url or not cfg.get("reply_voice", True):
        return None
    budget = min(float(cfg.get("reply_voice_timeout_seconds", 9)), deadline - time.monotonic() - 0.2)
    if budget < 0.3:
        log.warning("Không còn thời gian tạo giọng đọc, gửi reply không có voice_url")
        return None
    t = time.monotonic()
    try:
        wav = await asyncio.wait_for(voice.speak(text), timeout=budget)
        name = files.save(wav)
    except asyncio.TimeoutError:
        log.warning("Tạo giọng đọc quá %.1f giây, gửi reply không có voice_url", budget)
        return None
    except VoiceError as e:
        log.warning("Không tạo được giọng đọc (%s): %s", e.code, e.text)
        return None
    except Exception:
        log.exception("Lỗi khi tạo giọng đọc")
        return None
    finally:
        timings["tts_ms"] = round((time.monotonic() - t) * 1000, 1)
    return f"{base_url}/giong/{name}"


# LLM tự nói là không nghe rõ (câu nghe được lộn xộn, không có nghĩa).
SAYS_NOT_HEARD = re.compile(r"\b(?:(?:chưa|không) nghe (?:được )?(?:rõ|kịp|ra)|nghe (?:\w+ ){0,2}?(?:chưa|không) (?:được )?rõ)\b", re.I)


def quiet_music(state: CharacterState) -> tuple[str, list[dict[str, Any]]] | None:
    """Không nghe rõ vì nhạc đang phát: (câu nói, lệnh giảm nhạc). None: không có nhạc, đã giảm rồi, hoặc nhạc vốn đã nhỏ."""
    cfg = voice_cfg()
    level, say = float(cfg.get("quiet_music_level") or 0), cfg.get("not_heard_music_text")
    if not (state.music_playing and state.quiet_from is None and say and 0 < level < state.volume):
        return None
    return say, [{"cmd": "set_volume", "level": level}]


async def _answer(ws: WebSocket, msg: UserText, brain: Brain, session: Session, base_url: str, deadline: float,
                  trace: dict[str, Any], send_status) -> Reply | Error:
    """Hỏi bộ não, tạo giọng đọc; trả về tin sẽ gửi (reply hoặc error)."""
    state = session.state
    low, loud = state.volume, state.quiet_from
    if loud is not None:
        state.volume = loud  # "to lên", "nhỏ lại" tính theo âm lượng thật của người dùng, không theo mức tạm giảm
    try:
        gated = await asyncio.wait_for(
            brain.respond(msg.text, session.memory, session.state, trace, on_status=send_status, base_url=base_url,
                          deadline=deadline),
            timeout=max(deadline - time.monotonic(), 0.5),
        )
    except (asyncio.TimeoutError, LLMError, BadOutput) as e:
        code = error_code_for(e)
        log.warning("Lượt %s thất bại (%s): %s", msg.id, code, e)
        trace["outcome"] = f"error:{code}"
        return Error(id=msg.id, code=code, text=ERROR_TEXTS[code])
    finally:
        state.volume = low  # chỉ đổi thật khi đã gửi lệnh (state.apply)
    r = gated.reply
    unclear = trace.get("input") == "voice" and not r.commands and SAYS_NOT_HEARD.search(r.text)
    if unclear and (quiet := quiet_music(state)):
        r.text, r.commands = quiet
        trace["quiet_from"] = state.volume
    elif loud is not None and not unclear and not any(c["cmd"] == "set_volume" for c in r.commands):
        r.commands = [*r.commands, {"cmd": "set_volume", "level": loud}]  # nghe được rồi: trả nhạc về mức cũ
    voice_url = await make_voice_url(ws.app.state, r.text, base_url, deadline, trace["timings"])
    trace["outcome"] = "reply"
    trace["_reply_json"] = r.to_json()  # để ghi vào bộ nhớ sau khi đã gửi
    return Reply(id=msg.id, text=r.text, action=r.action, commands=r.commands,
                 voice_url=voice_url)


async def handle_user_text(ws: WebSocket, msg: UserText, brain: Brain, session: Session, base_url: str = "",
                           t0: float | None = None, status_sent: bool = False,
                           extra: dict[str, Any] | None = None, job: Job | None = None) -> None:
    """Một lượt trò chuyện. t0, status_sent, extra dùng khi lượt bắt đầu từ giọng nói (audio_end).

    job: việc trong hàng chờ; đặt job.committing ngay trước khi gửi câu trả lời để interrupt không hủy nữa.
    """
    t0 = time.monotonic() if t0 is None else t0
    deadline = t0 + TURN_TIMEOUT
    if not status_sent:
        # Hợp đồng: gửi status trong 1 giây.
        await ws.send_text(Status(id=msg.id, state="thinking").model_dump_json())
    trace: dict[str, Any] = {"id": msg.id, "received": msg.text, "state_before": session.state.posture}
    # Lượt từ giọng nói: status đã gửi lúc nhận audio_end, thời điểm đó nằm trong extra.
    trace["timings"] = {} if status_sent else {"status_ms": round((time.monotonic() - t0) * 1000, 1)}
    if extra:
        trace["timings"].update(extra.pop("timings", {}))
        trace.update(extra)

    async def send_status(state: str) -> None:
        # Ví dụ "checking_weather" ngay trước khi lấy thời tiết.
        await ws.send_text(Status(id=msg.id, state=state).model_dump_json())
        trace.setdefault("statuses", []).append(state)

    try:
        out = await _answer(ws, msg, brain, session, base_url, deadline, trace, send_status)
    except asyncio.CancelledError:
        # Unity gửi interrupt: bỏ lượt này, không gửi gì, không ghi vào bộ nhớ.
        trace["outcome"] = "interrupted"
        trace["timings"]["total_ms"] = round((time.monotonic() - t0) * 1000, 1)
        write_turn(trace, brain.log_conversation)
        raise

    if job is not None:
        job.committing = True
    await ws.send_text(out.model_dump_json())
    trace["sent"] = out.model_dump()
    trace["timings"]["total_ms"] = round((time.monotonic() - t0) * 1000, 1)
    trace["timings"]["llm_ms"] = round(sum(c.get("seconds", 0) for c in trace.get("llm_calls", [])) * 1000, 1)

    if isinstance(out, Reply):
        session.state.apply(out.action, [c.model_dump() for c in out.commands])
        if "quiet_from" in trace:
            session.state.quiet_from = trace["quiet_from"]
        session.memory.add(msg.text, trace.pop("_reply_json"))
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
    timings: dict[str, Any] = {}
    voice_url = await make_voice_url(ws.app.state, text, public_base_url(ws), time.monotonic() + TURN_TIMEOUT, timings)
    out = Reply(id=f"server-{session.server_msgs}", text=text, action="idle", commands=[],
                voice_url=voice_url)
    await ws.send_text(out.model_dump_json())
    session.state.apply("idle", [])
    write_turn({"id": out.id, "received": "(music_ended)", "sent": out.model_dump(), "outcome": "reply",
                "tools": [], "llm_calls": [], "fixes": [], "timings": timings}, brain.log_conversation)
    log.info("Nhận music_ended: gửi %s action idle", out.id)


async def handle_audio_end(ws: WebSocket, audio: PendingAudio, brain: Brain, session: Session,
                           base_url: str, job: Job | None = None) -> None:
    """Hết một câu nói: gửi status ngay, nghe thành chữ, gửi transcript, rồi xử lý như user_text."""
    t0 = time.monotonic()
    await ws.send_text(Status(id=audio.id, state="thinking").model_dump_json())  # hợp đồng: status trong 1 giây
    status_ms = round((time.monotonic() - t0) * 1000, 1)
    voice: VoiceService | None = ws.app.state.voice
    seconds = len(audio.buf) / (2 * audio.channels * audio.sample_rate)
    text, heard = "", "not_heard"
    if audio.dropped_bytes:
        log.warning("Câu nói %s dài quá %s giây, chỉ nghe phần đầu", audio.id, AUDIO["max_seconds"])
    if voice is None or voice.stt is None:
        heard = "voice_off"
    else:
        try:
            loud = session.state.music_playing  # nhạc lọt vào micro: mách trước các lệnh nhạc, sửa câu nghe lệch
            hint = (voice_cfg().get("music_hint") or "") if loud else ""
            text, seconds = await voice.listen_pcm(bytes(audio.buf), audio.sample_rate, audio.channels, hint)
            if loud and text and (fixed := correct_heard(text)) != text:
                log.info("Đang có nhạc: nghe thành \"%s\", hiểu là \"%s\"", text if brain.log_conversation else "…", fixed)
                text = fixed
            heard = "ok" if text else "not_heard"
        except VoiceError as e:
            log.warning("Nghe lỗi (%s): %s", e.code, e.text)
            heard = "voice_off" if e.code == "voice_off" else "not_heard"
    stt_ms = round((time.monotonic() - t0) * 1000, 1)
    await ws.send_text(Transcript(id=audio.id, text=text).model_dump_json())
    if brain.log_conversation:
        log.info("Nghe câu %s (%.1f giây ghi âm, %.0f ms): %s", audio.id, seconds, stt_ms, text or "(không rõ)")
    else:
        log.info("Nghe câu %s (%.1f giây ghi âm, %.0f ms, %d ký tự)", audio.id, seconds, stt_ms, len(text))

    if text:
        extra = {"input": "voice",
                 "timings": {"status_ms": status_ms, "stt_ms": stt_ms, "audio_seconds": round(seconds, 2)}}
        await handle_user_text(ws, UserText(type="user_text", id=audio.id, text=text), brain, session, base_url,
                               t0=t0, status_sent=True, extra=extra, job=job)
        return

    # Không nghe được gì: nhân vật nói câu xin nói lại, giữ nguyên tư thế (đang ngồi, đang nhảy thì vẫn vậy).
    cfg = voice_cfg()
    # Đang có nhạc: giảm nhạc rồi nhờ nói lại; nghe được câu sau thì trả nhạc về mức cũ (trong _answer).
    quiet = quiet_music(session.state) if heard == "not_heard" else None
    say = quiet[0] if quiet else (cfg.get("voice_off_text") if heard == "voice_off" else cfg.get("not_heard_text")) or \
        "Mình chưa nghe rõ, bạn nói lại giúp mình nhé?"
    timings: dict[str, Any] = {"status_ms": status_ms, "stt_ms": stt_ms, "audio_seconds": round(seconds, 2)}
    voice_url = await make_voice_url(ws.app.state, say, base_url, t0 + TURN_TIMEOUT, timings)
    # Bỏ trống action: nhân vật giữ nguyên việc đang làm.
    out = Reply(id=audio.id, text=say, commands=quiet[1] if quiet else [], voice_url=voice_url)
    if job is not None:
        job.committing = True
    await ws.send_text(out.model_dump_json())
    if quiet:
        before = session.state.volume
        session.state.apply(None, quiet[1])
        session.state.quiet_from = before
        log.info("Không nghe rõ vì có nhạc: giảm âm lượng từ %.2f xuống %.2f", before, session.state.volume)
    timings["total_ms"] = round((time.monotonic() - t0) * 1000, 1)
    write_turn({"id": audio.id, "received": f"(giọng nói: {heard})", "input": "voice", "sent": out.model_dump(),
                "outcome": "reply", "tools": [], "llm_calls": [], "fixes": [], "timings": timings},
               brain.log_conversation)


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
    audio: PendingAudio | None = None  # câu nói đang nhận (giữa audio_start và audio_end)
    # Các lượt chạy lần lượt trong hàng chờ, để vòng này vẫn đọc được interrupt trong lúc nhân vật đang nghĩ.
    turns = TurnQueue(drain_seconds=TURN_TIMEOUT + 5)
    try:
        while True:
            event = await ws.receive()
            if event["type"] == "websocket.disconnect":
                break
            raw = event.get("text")
            if raw is None:
                chunk = event.get("bytes")
                if chunk is None:
                    continue
                if audio is None:
                    log.warning("Bỏ qua khung âm thanh từ %s: chưa có audio_start", client)
                else:
                    audio.add(chunk)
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
                turns.add(Job(msg.id, lambda job, m=msg: handle_user_text(ws, m, brain, session, base_url, job=job)))
            elif isinstance(msg, Ping):
                log.info("Nhận ping (tạm thời chưa trả lời)")
            elif isinstance(msg, Interrupt):
                if audio is not None and audio.id == msg.id:
                    audio = None  # đang nói dở thì bỏ luôn câu nói đó
                    result = "dropped"
                else:
                    result = turns.interrupt(msg.id)
                log.info("Nhận interrupt cho lượt %s: %s", msg.id, {
                    "cancelled": "đã hủy lượt đang chạy",
                    "dropped": "đã bỏ lượt chưa chạy",
                    "too_late": "lượt đang gửi câu trả lời, không hủy kịp",
                    "none": "không có lượt nào đang chờ với id này",
                }[result])
            elif isinstance(msg, MusicEnded):
                turns.add(Job(None, lambda job: handle_music_ended(ws, session, brain)))
            elif isinstance(msg, AudioStart):
                if audio is not None:
                    log.warning("audio_start %s tới khi câu %s chưa có audio_end: bỏ câu cũ", msg.id, audio.id)
                max_bytes = int(float(AUDIO["max_seconds"]) * msg.sample_rate) * 2 * msg.channels
                audio = PendingAudio(msg.id, msg.sample_rate, msg.channels, max_bytes)
                log.info("audio_start %s (%d Hz, %d kênh)", msg.id, msg.sample_rate, msg.channels)
            elif isinstance(msg, AudioEnd):
                if audio is None or audio.id != msg.id:
                    log.warning("Bỏ qua audio_end %s: không có audio_start cùng id", msg.id)
                    continue
                done, audio = audio, None
                turns.add(Job(done.id, lambda job, a=done: handle_audio_end(ws, a, brain, session, base_url, job=job)))
    except WebSocketDisconnect:
        pass
    finally:
        await turns.close()  # làm nốt các lượt đã nhận trước khi lưu ký ức
        sessions.detach(host, session)
        log.info("Đóng kết nối %s (giữ phiên %.0f giây)", client, sessions.resume_seconds)
        # Cuối phiên: rút tối đa 5 sự kiện đáng nhớ về người dùng, lưu vào SQLite.
        try:
            await brain.remember_session(session.memory)
        except Exception:  # không để lỗi lúc lưu ký ức làm hỏng server
            log.exception("Lỗi khi lưu ký ức cuối phiên")
