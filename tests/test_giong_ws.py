"""Mốc 7: giọng nói qua WebSocket (audio_start, khung âm thanh, audio_end → transcript, reply có voice_url).

Dùng bộ nghe, bộ đọc giả: không cần mô hình thật.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from bo_nao import app as app_mod
from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.brain import Brain
from bo_nao.contract import AUDIO, Reply, parse_incoming
from bo_nao.giong import SAMPLE_RATE, SpeechToText, TextToSpeech, VoiceFiles, VoiceService, to_wav
from tests.conftest import FakeLLM, reply_json
from tests.test_giong import CFG, FakeSTT, FakeTTS, service


def pcm(seconds=1.0, rate=SAMPLE_RATE, amp=0.3, channels=1) -> bytes:
    """Âm thanh PCM 16 bit thô (không có phần đầu WAV), như Unity gửi."""
    t = np.arange(int(seconds * rate)) / rate
    x = (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    if channels == 2:
        x = np.repeat(x, 2)
    return x.tobytes()


class LenSTT(SpeechToText):
    """Ghi lại số mẫu nhận được."""

    def __init__(self):
        self.lengths: list[int] = []

    def transcribe(self, samples):
        self.lengths.append(len(samples))
        return "bật nhạc đi"


class BrokenTTS(TextToSpeech):
    def synthesize(self, text):
        raise RuntimeError("hỏng")


class SlowTTS(TextToSpeech):
    def synthesize(self, text):
        time.sleep(1.5)
        return to_wav(np.zeros(1600, dtype=np.float32))


@pytest.fixture
def setup(tmp_path):
    """Trả hàm dựng server với bộ nghe, bộ đọc tùy chọn; voice=False là tắt phần giọng."""
    clients = []

    def _make(stt=None, tts=None, voice=True, llm=None):
        llm = llm or FakeLLM()
        app.state.brain = Brain(llm, config.persona())
        app.state.sessions = SessionStore()
        app.state.voice = service(stt or FakeSTT(), tts or FakeTTS()) if voice else None
        app.state.voice_files = VoiceFiles(tmp_path / "giong")
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        if not voice:
            app.state.voice = None
        return c, llm

    yield _make
    for c in clients:
        c.__exit__(None, None, None)
    app.state.brain = app.state.sessions = app.state.voice = app.state.voice_files = None


def speak(ws, msg_id, audio: bytes, chunk=3200, **start):
    ws.send_text(json.dumps({"type": "audio_start", "id": msg_id, "format": "pcm16",
                             "sample_rate": SAMPLE_RATE, "channels": 1, **start}))
    for i in range(0, len(audio), chunk):
        ws.send_bytes(audio[i:i + chunk])
    ws.send_text(json.dumps({"type": "audio_end", "id": msg_id}))


def test_voice_turn_sends_status_transcript_then_reply_with_voice_url(setup):
    c, llm = setup()
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-002", pcm(2.0))
        assert ws.receive_json() == {"type": "status", "id": "t-002", "state": "thinking"}
        assert ws.receive_json() == {"type": "transcript", "id": "t-002", "text": "hôm nay trời thế nào"}
        reply = ws.receive_json()
    assert reply["type"] == "reply" and reply["id"] == "t-002" and reply["text"] == "Chào bạn nha!"
    assert reply["voice_url"].startswith("http") and "/giong/" in reply["voice_url"]
    # LLM nhận đúng chữ nghe được, như một user_text.
    assert llm.calls[-1]["messages"][-1].text == "hôm nay trời thế nào"
    # Unity tải được file giọng.
    r = c.get("/giong/" + reply["voice_url"].rsplit("/", 1)[1])
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"


def test_voice_turn_is_remembered_like_text(setup):
    c, llm = setup()
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-1", pcm(1.0))
        for _ in range(3):
            ws.receive_json()
        ws.send_text(json.dumps({"type": "user_text", "id": "t-2", "text": "còn ngày mai?"}))
        ws.receive_json(), ws.receive_json()
    texts = [m.text for m in llm.calls[-1]["messages"]]
    assert "hôm nay trời thế nào" in texts and texts[-1] == "còn ngày mai?"


def test_typed_text_reply_also_gets_voice_url(setup):
    c, _ = setup()
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "chào"}))
        ws.receive_json()
        assert ws.receive_json()["voice_url"].endswith(".wav")


def test_tts_reads_cleaned_reply_text(setup):
    tts = FakeTTS()
    c, _ = setup(tts=tts, llm=FakeLLM([reply_json("Trời 31°C nha!")]))
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "trời sao"}))
        ws.receive_json()
        assert ws.receive_json()["text"] == "Trời 31 độ C nha!"
    assert tts.texts == ["Trời 31 độ C nha!"]


def test_silence_sends_empty_transcript_and_ask_again_without_llm(setup):
    stt = FakeSTT()
    c, llm = setup(stt=stt)
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-3", pcm(2.0, amp=0.0))
        assert ws.receive_json()["type"] == "status"
        assert ws.receive_json() == {"type": "transcript", "id": "t-3", "text": ""}
        reply = ws.receive_json()
    assert reply["text"] == CFG["not_heard_text"] and "action" not in reply and reply["voice_url"]
    assert stt.calls == 0 and llm.calls == []


def test_not_heard_keeps_current_posture(setup):
    c, _ = setup(stt=FakeSTT(), llm=FakeLLM([reply_json("Mình ngồi nhé", action="sit")]))
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "ngồi xuống đi"}))
        ws.receive_json(), ws.receive_json()
        speak(ws, "t-2", pcm(1.0, amp=0.0))
        ws.receive_json(), ws.receive_json()
        assert "action" not in ws.receive_json()  # không tự đứng dậy chỉ vì không nghe rõ


def test_voice_off_sends_empty_transcript_and_type_instead(setup):
    c, llm = setup(voice=False)
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-4", pcm(1.0))
        assert ws.receive_json()["type"] == "status"
        assert ws.receive_json() == {"type": "transcript", "id": "t-4", "text": ""}
        reply = ws.receive_json()
    assert reply["text"] == CFG["voice_off_text"] and "voice_url" not in reply
    assert llm.calls == []


def test_no_voice_url_key_when_tts_fails(setup):
    c, _ = setup(tts=BrokenTTS())
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "chào"}))
        ws.receive_json()
        raw = ws.receive_text()
    assert "voice_url" not in raw and json.loads(raw)["text"] == "Chào bạn nha!"


def test_slow_tts_is_skipped_after_timeout(setup, monkeypatch):
    monkeypatch.setattr(app_mod, "voice_cfg", lambda: {**CFG, "reply_voice_timeout_seconds": 0.3})
    c, _ = setup(tts=SlowTTS())
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "chào"}))
        ws.receive_json()
        t = time.monotonic()
        reply = ws.receive_json()
    assert "voice_url" not in reply and time.monotonic() - t < 1.4


def test_abandoned_sentence_does_not_delay_the_next():
    """Câu hết giờ khi còn chờ trong hàng thì không đọc nữa."""
    class Slow(TextToSpeech):
        said = []

        def synthesize(self, text):
            self.said.append(text)
            time.sleep(0.3)
            return b"wav"

    tts = Slow()
    voice = VoiceService(CFG, None, tts)

    async def go():
        first = asyncio.create_task(voice.speak("một"))
        await asyncio.sleep(0.05)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(voice.speak("hai"), 0.05)
        assert await voice.speak("ba") == b"wav"
        await first

    asyncio.run(go())
    assert tts.said == ["một", "ba"]


def test_voice_waits_long_enough_for_slow_windows_machine():
    """Lỗi thật 2026-12-21: đọc câu 111 chữ cái mất hơn 5 giây nên mất giọng dù lượt còn dư giờ."""
    assert config.settings()["voice"]["reply_voice_timeout_seconds"] >= 8


def test_reply_voice_can_be_turned_off(setup, monkeypatch):
    monkeypatch.setattr(app_mod, "voice_cfg", lambda: {**CFG, "reply_voice": False})
    tts = FakeTTS()
    c, _ = setup(tts=tts)
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "chào"}))
        ws.receive_json()
        assert "voice_url" not in ws.receive_json()
    assert tts.texts == []


def test_long_speech_only_first_30_seconds_heard(setup):
    stt = LenSTT()
    c, _ = setup(stt=stt)
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-5", pcm(31.0), chunk=64000)
        assert [ws.receive_json()["type"] for _ in range(3)] == ["status", "transcript", "reply"]
    assert stt.lengths == [AUDIO["max_seconds"] * SAMPLE_RATE]


def test_48k_stereo_is_converted_to_16k_mono(setup):
    stt = LenSTT()
    c, _ = setup(stt=stt)
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-6", pcm(2.0, rate=48000, channels=2), sample_rate=48000, channels=2)
        [ws.receive_json() for _ in range(3)]
    assert stt.lengths == [2 * SAMPLE_RATE]


def test_stray_audio_messages_are_ignored_without_disconnect(setup):
    c, _ = setup()
    with c.websocket_connect("/ws") as ws:
        ws.send_bytes(pcm(0.5))  # khung âm thanh khi chưa có audio_start
        ws.send_text(json.dumps({"type": "audio_end", "id": "x"}))  # audio_end lạc
        ws.send_text(json.dumps({"type": "audio_start", "id": "y", "format": "mp3"}))  # sai định dạng
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "chào"}))
        assert ws.receive_json() == {"type": "status", "id": "t-1", "state": "thinking"}
        assert ws.receive_json()["id"] == "t-1"


def test_new_audio_start_replaces_unfinished_one(setup):
    stt = LenSTT()
    c, _ = setup(stt=stt)
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "audio_start", "id": "a"}))
        ws.send_bytes(pcm(3.0))
        speak(ws, "b", pcm(1.0))
        msgs = [ws.receive_json() for _ in range(3)]
    assert {m["id"] for m in msgs} == {"b"} and stt.lengths == [SAMPLE_RATE]


def test_status_comes_before_slow_transcription(setup):
    c, _ = setup(stt=FakeSTT(delay=1.5))
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-7", pcm(1.0))
        t = time.monotonic()
        assert ws.receive_json()["type"] == "status"
        assert time.monotonic() - t < 1.0  # hợp đồng: status trong 1 giây
        assert ws.receive_json()["type"] == "transcript"


def test_contract_messages():
    assert parse_incoming('{"type": "audio_start", "id": "t", "format": "pcm16", "sample_rate": 16000, '
                          '"channels": 1, "la": 1}').sample_rate == 16000
    assert parse_incoming('{"type": "audio_start", "id": "t"}').channels == 1  # mặc định theo contract.json
    assert parse_incoming('{"type": "audio_start", "id": "t", "format": "mp3"}') is None
    assert parse_incoming('{"type": "audio_end"}') is None
    # Reply không có voice_url thì không gửi trường đó (không gửi null).
    r = Reply(id="t", text="Chào", action="idle")
    assert "voice_url" not in r.model_dump_json() and "voice_url" not in r.model_dump()
    with pytest.raises(ValueError):
        Reply(id="t", text="Chào", action="idle", voice_url="file:///etc/passwd")


def test_voice_files_expire_and_reject_odd_names(tmp_path):
    now = [1000.0]
    files = VoiceFiles(tmp_path, keep_minutes=1, clock=lambda: now[0])
    name = files.save(b"RIFFxxxx")
    assert files.path(name) == tmp_path / name
    for bad in ("../x.wav", "abc.wav", name.replace(".wav", ".mp3")):
        assert files.path(bad) is None
    # Hết hạn: không phục vụ nữa, lần lưu sau thì xóa.
    os.utime(tmp_path / name, (900.0, 900.0))
    assert files.path(name) is None
    files.save(b"RIFFyyyy")
    assert not (tmp_path / name).exists()
    (tmp_path / "cua_nguoi_dung.txt").write_text("giữ", encoding="utf-8")
    os.utime(tmp_path / "cua_nguoi_dung.txt", (1.0, 1.0))
    files.cleanup()
    assert (tmp_path / "cua_nguoi_dung.txt").exists()  # chỉ xóa file do server tạo


def test_voice_file_route_404(setup):
    c, _ = setup()
    assert c.get("/giong/khong-co.wav").status_code == 404
    assert c.get("/giong/" + "0" * 32 + ".wav").status_code == 404


def test_turn_log_records_voice_timings(setup):
    from tests.test_websocket import last_turn_record

    c, _ = setup(stt=FakeSTT(delay=0.3))
    with c.websocket_connect("/ws") as ws:
        speak(ws, "t-8", pcm(1.0))
        [ws.receive_json() for _ in range(3)]
    t = last_turn_record()["timings"]
    # stt_ms gồm 0,3 giây nghe giả; chừa 50 ms vì đồng hồ Windows đo thô (đo ra 297 ms trên Windows).
    assert t["status_ms"] < 200 and t["stt_ms"] >= 250 and "tts_ms" in t and t["audio_seconds"] == 1.0


class HintSTT(SpeechToText):
    def __init__(self, said):
        self.said, self.hints = said, []

    def transcribe(self, samples, hint=""):
        self.hints.append(hint)
        return self.said


@pytest.mark.parametrize("playing", [True, False])
def test_misheard_stop_order_while_music_is_playing(setup, playing):
    """Lỗi thật ngày 2026-12-22: nhạc đang phát, nói "tắt nhạc" máy nghe thành "tất nhiên"."""
    stt = HintSTT("Tất nhiên")
    c, _ = setup(stt=stt)
    app.state.brain = make_music_brain_for_voice()
    with c.websocket_connect("/ws") as ws:
        if playing:
            ws.send_text(json.dumps({"type": "user_text", "id": "t-0", "text": "bật nhạc đi"}))
            while ws.receive_json()["type"] != "reply":
                pass
        speak(ws, "t-1", pcm(1.0))
        ws.receive_json()
        heard, reply = ws.receive_json(), ws.receive_json()
    assert heard["text"] == ("tắt nhạc" if playing else "Tất nhiên")
    assert reply["commands"] == ([{"cmd": "stop_music"}] if playing else [])
    assert bool(stt.hints[-1]) is playing


def make_music_brain_for_voice():
    from bo_nao.tools import Tool
    from bo_nao.tools.music import StopMusicTool

    class Play(Tool):
        name, description, parameters, status_state, controls = "play_music", "", {"type": "object", "properties": {}}, None, True

        def instant(self, user_text, state):
            return "bật nhạc" in user_text

        def wanted(self, user_text, used_last_turn=False):
            return "bật nhạc" in user_text

        async def run(self, args, turn=None):
            turn.commands.append({"cmd": "play_music", "title": "A", "artist": "B", "url": "https://x/a.mp3", "license": "CC"})
            return {}

        def template_reply(self, args, result):
            return "Mình bật nhé."

    return Brain(FakeLLM(), config.persona(), tools=[Play(), StopMusicTool()])


def test_hint_echo_is_not_a_sentence():
    voice = VoiceService(CFG, HintSTT("Tắt nhạc đi, đổi bài khác."), None)
    text, _ = asyncio.run(voice.listen_samples(np.full(16000, 0.2, dtype=np.float32), "Tắt nhạc đi, đổi bài khác."))
    assert text == ""


# ----- Không nghe rõ lúc nhạc đang phát: tự giảm nhạc, nghe được rồi thì trả lại -----

class ListSTT(SpeechToText):
    def __init__(self, *said):
        self.said = list(said)

    def transcribe(self, samples, hint=""):
        return self.said.pop(0)


def voice_dialogue(setup, *said, llm=None, volume=0.8, playing=True):
    """Nói lần lượt các câu trong lúc nhạc đang phát, trả các câu trả lời và trạng thái cuối."""
    c, _ = setup(stt=ListSTT(*said))
    brain = make_music_brain_for_voice()
    brain.llm = llm or FakeLLM()
    app.state.brain = brain
    session = app_mod.new_session()
    session.state.music_playing, session.state.volume = playing, volume
    app.state.sessions.take = lambda host: session
    out = []
    with c.websocket_connect("/ws") as ws:
        for i in range(len(said)):
            speak(ws, f"t-{i}", pcm(1.0))
            while (m := ws.receive_json())["type"] not in ("reply", "error"):
                pass
            out.append(m)
    return out, session.state


def test_not_heard_over_music_turns_it_down_then_back(setup):
    (a, b), state = voice_dialogue(setup, "", "hôm nay của bạn thế nào")
    assert a["commands"] == [{"cmd": "set_volume", "level": 0.15}]
    assert "không nghe rõ" in a["text"] and "giảm nhỏ nhạc" in a["text"] and "action" not in a and a["voice_url"]
    assert b["commands"] == [{"cmd": "set_volume", "level": 0.8}]
    assert state.volume == 0.8 and state.quiet_from is None


def test_not_heard_twice_stays_quiet(setup):
    (a, b, c), state = voice_dialogue(setup, "", "", "bạn khỏe không")
    assert a["commands"] and b["commands"] == [] and "giảm nhỏ" not in b["text"]
    assert c["commands"] == [{"cmd": "set_volume", "level": 0.8}]


def test_stop_after_turning_down_restores_volume_for_next_song(setup):
    (_, b), state = voice_dialogue(setup, "", "tắt nhạc đi")
    assert b["commands"] == [{"cmd": "stop_music"}, {"cmd": "set_volume", "level": 0.8}]
    assert not state.music_playing and state.volume == 0.8


def test_llm_saying_not_heard_also_turns_music_down(setup):
    llm = FakeLLM([reply_json("Mình nghe chưa rõ, bạn nói lại nha?")])
    (a,), state = voice_dialogue(setup, "ka la bô xì", llm=llm)
    assert a["commands"] == [{"cmd": "set_volume", "level": 0.15}] and "giảm nhỏ nhạc" in a["text"]
    assert state.quiet_from == 0.8


@pytest.mark.parametrize("volume, playing", [(0.8, False), (0.1, True)])
def test_not_turned_down_without_music_or_when_already_low(setup, volume, playing):
    (a,), state = voice_dialogue(setup, "", volume=volume, playing=playing)
    assert a["commands"] == [] and state.volume == volume and state.quiet_from is None


def test_failed_turn_keeps_music_low_until_heard(setup):
    from bo_nao.llm import LLMError

    llm = FakeLLM([LLMError("bad_response", "quá tải", 503), reply_json("Mình khỏe.")])
    (_, b, c), state = voice_dialogue(setup, "", "bạn khỏe không", "bạn khỏe không", llm=llm)
    assert b["type"] == "error" and c["commands"] == [{"cmd": "set_volume", "level": 0.8}]
