"""Kiểm tra nghe và nói: đọc WAV, lọc im lặng, hai đường /nghe và /noi (bộ nghe, bộ đọc giả)."""

import asyncio
import io
import logging
import threading
import time
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.brain import Brain
from bo_nao.giong import (
    MODEL_FILES,
    SAMPLE_RATE,
    PiperTTS,
    SpeechToText,
    TextToSpeech,
    VoiceError,
    VoiceService,
    WhisperCppSTT,
    download,
    make_voice_service,
    model_path,
    read_wav,
    to_wav,
)
from tests.conftest import FakeLLM

CFG = config.settings()["voice"]


def tone(seconds=1.0, rate=SAMPLE_RATE, amp=0.3, channels=1) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    x = (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    if channels == 2:
        x = np.repeat(x, 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())
    return buf.getvalue()


class FakeSTT(SpeechToText):
    def __init__(self, text="hôm nay trời thế nào", delay=0.0):
        self.text = text
        self.delay = delay
        self.calls = 0
        self.running = 0
        self.max_running = 0
        self._lock = threading.Lock()

    def transcribe(self, samples):
        with self._lock:
            self.calls += 1
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        time.sleep(self.delay)
        with self._lock:
            self.running -= 1
        return f"  {self.text}  "


class FakeTTS(TextToSpeech):
    def __init__(self):
        self.texts = []

    def synthesize(self, text):
        self.texts.append(text)
        return to_wav(np.zeros(1600, dtype=np.float32))


def service(stt=None, tts=None, **over):
    return VoiceService({**CFG, **over}, stt if stt is not None else FakeSTT(), tts if tts is not None else FakeTTS())


def run(coro):
    return asyncio.run(coro)


# ----- Đọc WAV -----

def test_read_wav_16k_mono():
    s = read_wav(tone(1.0), 30)
    assert s.dtype == np.float32 and len(s) == 16000 and 0.2 < np.abs(s).max() <= 0.31


def test_read_wav_44k_stereo_converted():
    s = read_wav(tone(2.0, rate=44100, channels=2), 30)
    assert abs(len(s) - 32000) <= 1


@pytest.mark.parametrize("data", [b"", b"khong phai wav", b"RIFF1234WAVEfmt "])
def test_read_wav_rejects_garbage(data):
    with pytest.raises(VoiceError) as e:
        read_wav(data, 30)
    assert e.value.code == "bad_audio" and e.value.status == 400


def test_read_wav_rejects_8bit():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(1), w.setframerate(16000), w.writeframes(b"\x80" * 1600)
    with pytest.raises(VoiceError):
        read_wav(buf.getvalue(), 30)


def test_read_wav_too_long():
    with pytest.raises(VoiceError) as e:
        read_wav(tone(31.0), 30)
    assert e.value.code == "too_long" and e.value.status == 413


# ----- Nghe -----

def test_listen_returns_clean_text():
    stt = FakeSTT("hôm   nay trời   thế nào")
    text, seconds = run(service(stt).listen(tone(1.5)))
    assert text == "hôm nay trời thế nào" and seconds == 1.5 and stt.calls == 1


def test_silence_skips_model():
    stt = FakeSTT()
    text, _ = run(service(stt).listen(to_wav(np.zeros(16000, dtype=np.float32))))
    assert text == "" and stt.calls == 0


@pytest.mark.parametrize("fake", ["Hẹn gặp lại các bạn trong những video tiếp theo.", "Cảm ơn các bạn đã theo dõi!", "...", " "])
def test_hallucinations_dropped(fake):
    text, _ = run(service(FakeSTT(fake)).listen(tone(1.0)))
    assert text == ""


@pytest.mark.parametrize("fake", [
    "Hãy subscribe cho kênh La La School Để không bỏ lỡ những video hấp dẫn",  # gặp thật ngày 2026-12-15
    "Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn.",
    "Các bạn hãy đăng ký kênh để ủng hộ kênh của mình nhé.",  # hai câu này gặp thật ngày 2026-12-16
    "Cảm ơn các bạn đã theo dõi và hẹn gặp lại.",
])
def test_hallucinated_subscribe_any_channel_dropped(fake):
    assert run(service(FakeSTT(fake)).listen(tone(1.0)))[0] == ""


@pytest.mark.parametrize("said", ["Tôi có hỏi về La La School đâu?", "Cảm ơn bạn nha", "Hẹn gặp lại bạn ngày mai",
                                  "Bật video tiếp theo đi"])
def test_real_sentences_kept(said):
    assert run(service(FakeSTT(said)).listen(tone(1.0)))[0] == said


def test_upload_too_big():
    with pytest.raises(VoiceError) as e:
        run(service(max_upload_mb=0.01).listen(tone(1.0)))
    assert e.value.code == "too_long"


def test_one_transcription_at_a_time():
    stt = FakeSTT(delay=0.05)
    svc = service(stt)

    async def both():
        return await asyncio.gather(svc.listen(tone(0.5)), svc.listen(tone(0.5)))

    assert [t for t, _ in run(both())] == ["hôm nay trời thế nào"] * 2
    assert stt.max_running == 1


# ----- Đọc -----

def test_speak_cleans_text():
    tts = FakeTTS()
    wav = run(service(tts=tts).speak("Hôm nay 31°C, độ ẩm 60%, xem thêm https://vi.wikipedia.org nha"))
    assert wav[:4] == b"RIFF"
    said = tts.texts[0]
    assert "31 độ C" in said and "60 phần trăm" in said and "http" not in said and "°" not in said


@pytest.mark.parametrize("text", ["", "   ", "x" * 301])
def test_speak_rejects_bad_text(text):
    with pytest.raises(VoiceError) as e:
        run(service().speak(text))
    assert e.value.code == "bad_text"


def test_missing_models_say_so(tmp_path):
    svc = VoiceService(CFG, WhisperCppSTT(tmp_path / "khong_co.bin"), PiperTTS(tmp_path / "khong_co.onnx"))
    for coro in (svc.listen(tone(1.0)), svc.speak("chào")):
        with pytest.raises(VoiceError) as e:
            run(coro)
        assert e.value.code == "voice_off" and "bo_nao.giong tai" in e.value.text
    svc.preload()  # thiếu mô hình: chỉ ghi log, không làm hỏng server


def test_voice_disabled():
    assert make_voice_service({**CFG, "enabled": False}) is None


# ----- Hai đường web -----

@pytest.fixture
def server():
    stt, tts = FakeSTT(), FakeTTS()
    app.state.brain = Brain(FakeLLM(), config.persona())
    app.state.sessions = SessionStore()
    app.state.voice = service(stt, tts)
    try:
        with TestClient(app) as c:
            yield c, stt, tts
    finally:
        app.state.brain = app.state.sessions = app.state.voice = None


def test_nghe_route(server):
    c, stt, _ = server
    r = c.post("/nghe", content=tone(2.0), headers={"Content-Type": "audio/wav"})
    assert r.status_code == 200 and r.json() == {"text": "hôm nay trời thế nào", "seconds": 2.0}


def test_nghe_route_errors(server):
    c, _, _ = server
    r = c.post("/nghe", content=b"rac", headers={"Content-Type": "audio/wav"})
    assert r.status_code == 400 and r.json()["error"] == "bad_audio" and r.json()["text"]
    r = c.post("/nghe", content=tone(31.0), headers={"Content-Type": "audio/wav"})
    assert r.status_code == 413 and r.json()["error"] == "too_long"


def test_noi_route(server):
    c, _, tts = server
    r = c.post("/noi", json={"text": "Trời 31°C nha"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert tts.texts == ["Trời 31 độ C nha"]
    assert c.post("/noi", json={"chu": "x"}).json()["error"] == "bad_text"
    assert c.post("/noi", content=b"khong phai json").status_code == 400


def test_routes_when_voice_off():
    app.state.brain = Brain(FakeLLM(), config.persona())
    app.state.sessions = SessionStore()
    app.state.voice = None
    try:
        with TestClient(app) as c:
            app.state.voice = None  # như khi tắt trong cấu hình
            assert c.post("/nghe", content=tone(1.0)).json()["error"] == "voice_off"
            r = c.post("/noi", json={"text": "chào"})
            assert r.status_code == 503 and r.json()["error"] == "voice_off"
    finally:
        app.state.brain = app.state.sessions = app.state.voice = None


def test_transcript_not_logged_when_conversation_logging_off(server, caplog):
    c, _, _ = server
    app.state.brain.log_conversation = False
    with caplog.at_level(logging.INFO, logger="bo_nao.ws"):
        c.post("/nghe", content=tone(1.0), headers={"Content-Type": "audio/wav"})
    assert "trời thế nào" not in caplog.text and "Nghe" in caplog.text


# ----- Tải mô hình -----

def test_download_checks_and_skips(tmp_path):
    import hashlib

    import httpx

    body = b"du lieu mo hinh"
    good = type(MODEL_FILES[0])("mo_hinh/a.bin", "https://x/a.bin", len(body), hashlib.sha256(body).hexdigest())
    bad = type(MODEL_FILES[0])("mo_hinh/b.bin", "https://x/b.bin", len(body), "0" * 64)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)))
    assert download([good], tmp_path, client) == ["mo_hinh/a.bin"]
    assert (tmp_path / "mo_hinh/a.bin").read_bytes() == body
    assert download([good], tmp_path, client) == []  # đã có thì bỏ qua
    with pytest.raises(RuntimeError):
        download([bad], tmp_path, client)
    assert not (tmp_path / "mo_hinh/b.bin").exists() and not list((tmp_path / "mo_hinh").glob("*.dang_tai"))


# ----- Mô hình thật (chỉ chạy khi đã tải) -----

HAVE_MODELS = all(model_path(f.path).is_file() for f in MODEL_FILES)


@pytest.mark.skipif(not HAVE_MODELS, reason="Chưa tải mô hình (uv run python -m bo_nao.giong tai)")
def test_real_models_round_trip():
    """Piper đọc một câu, whisper nghe lại: phải ra gần đúng câu gốc."""
    svc = make_voice_service(CFG)
    wav = run(svc.speak("Hôm nay trời nắng đẹp, mình đi dạo công viên nhé."))
    text, seconds = run(svc.listen(wav))
    words = set(text.lower().replace(",", " ").replace(".", " ").split())
    assert seconds > 1 and len(words & {"hôm", "nay", "trời", "nắng", "đẹp", "đi", "dạo", "công", "viên"}) >= 6, text


# ----- Chọn bộ đọc -----

def test_tts_engine_choice(tmp_path):
    from bo_nao.giong import VieNeuTTS, make_tts

    t = make_tts({**CFG, "tts_engine": "vieneu", "vieneu": {"voice": "Thục Đoan", "cache_dir": str(tmp_path)}})
    assert isinstance(t, VieNeuTTS) and t.voice == "Thục Đoan"
    assert isinstance(make_tts({**CFG, "tts_engine": "piper"}), PiperTTS)
    with pytest.raises(ValueError):
        make_tts({**CFG, "tts_engine": "la"})
    assert CFG["tts_engine"] == "vieneu" and CFG["vieneu"]["voice"] == "Thục Đoan"  # giọng người dùng đã chọn


def test_vieneu_missing_model_says_so(tmp_path):
    from bo_nao.giong import VieNeuTTS

    svc = VoiceService(CFG, FakeSTT(), VieNeuTTS(tmp_path / "trong"))
    with pytest.raises(VoiceError) as e:
        run(svc.speak("chào"))
    assert e.value.code == "voice_off" and "bo_nao.giong tai" in e.value.text


HAVE_VIENEU = any(model_path("mo_hinh/hf_cache").glob("models--pnnbao-ump--VieNeu-TTS-v3-Turbo*"))


@pytest.mark.skipif(not (HAVE_VIENEU and HAVE_MODELS), reason="Chưa tải mô hình VieNeu")
def test_real_vieneu_thuc_doan():
    """Giọng Thục Đoan đọc một câu: file WAV 48 kHz, whisper nghe lại gần đúng."""
    from bo_nao.giong import make_tts

    tts = make_tts(CFG)
    wav = tts.synthesize("Chào bạn, hôm nay mình đi dạo công viên nhé.")
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 48000 and w.getnframes() / 48000 > 1
    text, _ = run(service(WhisperCppSTT(model_path(CFG["stt_model"]))).listen(wav))
    words = set(text.lower().replace(",", " ").replace(".", " ").split())
    assert len(words & {"chào", "bạn", "hôm", "nay", "mình", "đi", "dạo", "công", "viên"}) >= 7, text
