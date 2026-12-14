"""Kiểm tra công cụ trò chuyện bằng dòng lệnh: nối WebSocket thật tới server chạy với LLM giả."""

import asyncio
import socket
import threading
import time

import pytest
import uvicorn

from bo_nao import chat_cli
from bo_nao.app import SessionStore, app
from bo_nao.chat_cli import format_message, run
from bo_nao.llm import LLMError
from tests.conftest import FakeLLM, reply_json


@pytest.fixture
def server(make_brain):
    """Chạy server thật ở một cổng trống, dùng LLM giả. Trả về (url, llm)."""
    llm = FakeLLM()
    app.state.brain = make_brain(llm)
    app.state.sessions = SessionStore()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    try:
        yield f"ws://127.0.0.1:{port}/ws", llm
    finally:
        srv.should_exit = True
        t.join(5)
        sock.close()
        app.state.brain = None
        app.state.sessions = None


def chat(url, questions=None, lines=None):
    out: list[str] = []
    feed = iter(lines or [])

    def read_line():
        try:
            return next(feed)
        except StopIteration:
            raise EOFError

    code = asyncio.run(run(url, questions, show=out.append, read_line=read_line))
    return code, "\n".join(out)


def test_question_prints_text_emotion_action(server):
    url, llm = server
    llm.outputs = [reply_json("Chào bạn, hôm nay thế nào?", "happy", "laugh")]
    code, out = chat(url, ["Chào bạn"])
    assert code == 0
    assert "Bạn: Chào bạn" in out and "… đang nghĩ" in out
    assert "Mây: Chào bạn, hôm nay thế nào?" in out
    assert "cảm xúc: happy   hành động: laugh" in out
    assert "giây)" in out  # có in thời gian trả lời


def test_several_questions_keep_one_conversation(server):
    url, llm = server
    code, out = chat(url, ["Mình tên Lan", "Mình tên gì?"])
    assert code == 0 and out.count("Mây:") == 2
    assert len(llm.calls[1]["messages"]) == 3  # câu thứ hai thấy cả câu thứ nhất


def test_error_is_shown_and_exit_code_is_1(server):
    url, llm = server
    llm.outputs = [LLMError("rate_limited", "hết lượt")]
    code, out = chat(url, ["Chào"])
    assert code == 1 and "LỖI [rate_limited]" in out


def test_interactive_lines_and_slash_commands(server):
    url, llm = server
    code, out = chat(url, lines=["", "/ping", "Chào nha", "/lung-tung", "/het-nhac", "/thoat", "không tới"])
    assert code == 0
    assert "(đã gửi ping)" in out and "Mây: Chào bạn nha!" in out
    assert "Lệnh có:" in out and "(đã báo nhạc hết)" in out
    assert "không tới" not in out  # đã thoát trước dòng này
    assert len(llm.calls) == 1


def test_server_not_running_gives_clear_hint():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    code, out = chat(f"ws://127.0.0.1:{port}/ws", ["Chào"])
    assert code == 1 and "Không nối được" in out and "uv run python -m bo_nao" in out


def test_format_reply_with_commands_and_voice():
    m = {"type": "reply", "id": "x", "text": "Mở nhạc nè", "emotion": "happy", "action": "dance_graceful",
         "commands": [{"cmd": "play_music", "title": "Bài A", "artist": "Ca sĩ", "url": "http://a/b.mp3",
                       "license": "CC"}, {"cmd": "stop_music"}],
         "voice_url": "http://192.168.1.5:8000/giong/abc.wav"}
    s = format_message(m)
    assert "lệnh: play_music" in s and '"title": "Bài A"' in s and "lệnh: stop_music" in s
    assert "giọng đọc: http://192.168.1.5:8000/giong/abc.wav" in s
    assert "server tự gửi" in format_message({**m, "id": "server-1"})
    assert format_message({"type": "status", "id": "x", "state": "checking_weather"}) == "  … đang xem thời tiết"
    assert format_message({"type": "transcript", "id": "x", "text": ""}) == "  (nghe được: (im lặng))"
    assert format_message(m, raw=True).startswith('{"type": "reply"')


def test_default_url_uses_port_from_env(monkeypatch):
    monkeypatch.setenv("PORT", "8123")
    assert chat_cli.default_url() == "ws://localhost:8123/ws"
    monkeypatch.delenv("PORT")
    assert chat_cli.default_url() == "ws://localhost:8000/ws"
