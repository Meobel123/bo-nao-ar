"""Kiểm tra interrupt: Unity báo người dùng nói chen, server hủy lượt đang xử lý (LLM giả)."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from bo_nao.app import SessionStore, app
from bo_nao.turn_queue import Job, TurnQueue
from tests.conftest import FakeLLM, reply_json
from tests.test_websocket import last_turn_record


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def ws(llm, make_brain):
    app.state.brain = make_brain(llm)
    app.state.sessions = SessionStore()
    try:
        with TestClient(app) as c, c.websocket_connect("/ws") as conn:
            yield conn
    finally:
        app.state.brain = None
        app.state.sessions = None


def turn_records(n, wait=2.0):
    """n dòng cuối của logs/turns.jsonl (chờ một chút: server ghi sau khi đã gửi tin)."""
    import logging
    import time
    from pathlib import Path

    # Đọc đúng file mà server đang ghi (thư mục log tạm của lần chạy test).
    f = Path(next(h.baseFilename for h in logging.getLogger("bo_nao.turns").handlers if hasattr(h, "baseFilename")))
    end = time.monotonic() + wait
    while time.monotonic() < end:
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        if len(lines) >= n and json.loads(lines[-1]).get("id") == "t-2":
            break
        time.sleep(0.02)
    return [json.loads(x) for x in lines[-n:]]


def send(ws, **msg):
    ws.send_text(json.dumps(msg, ensure_ascii=False))


def say(ws, msg_id, text="Chào bạn"):
    send(ws, type="user_text", id=msg_id, text=text)


def test_interrupt_cancels_running_turn_and_nothing_is_sent(ws, llm):
    llm.outputs = [2.0, reply_json("Câu sau")]  # câu đầu: AI nghĩ 2 giây
    say(ws, "t-1", "Kể chuyện dài đi")
    assert ws.receive_json() == {"type": "status", "id": "t-1", "state": "thinking"}
    send(ws, type="interrupt", id="t-1")
    say(ws, "t-2", "Thôi, chào bạn")
    # Tin kế tiếp là của t-2: t-1 không có reply, không có error.
    assert ws.receive_json() == {"type": "status", "id": "t-2", "state": "thinking"}
    reply = ws.receive_json()
    assert reply["type"] == "reply" and reply["id"] == "t-2" and reply["text"] == "Câu sau"
    # Lượt bị hủy không vào bộ nhớ: câu t-2 chỉ thấy chính nó.
    assert [m.text for m in llm.calls[-1]["messages"]] == ["Thôi, chào bạn"]


def test_interrupted_turn_is_logged(ws, llm):
    llm.outputs = [2.0]
    say(ws, "t-1")
    ws.receive_json()
    send(ws, type="interrupt", id="t-1")
    send(ws, type="ping")
    say(ws, "t-2")
    ws.receive_json(), ws.receive_json()
    records = turn_records(2)
    assert records[0]["id"] == "t-1" and records[0]["outcome"] == "interrupted" and "sent" not in records[0]
    call = records[0]["llm_calls"][0]  # lần gọi bị hủy vẫn ghi đã chờ bao lâu
    assert call["error"] == "cancelled" and call["seconds"] >= 0
    assert records[1]["id"] == "t-2" and records[1]["outcome"] == "reply"


def test_interrupt_drops_turn_still_waiting(ws, llm):
    llm.outputs = [0.5, reply_json("Không được thấy câu này"), reply_json("Câu ba")]
    say(ws, "t-1")
    say(ws, "t-2")  # còn chờ trong hàng vì t-1 chưa xong
    send(ws, type="interrupt", id="t-2")
    assert ws.receive_json()["id"] == "t-1"  # status t-1
    assert ws.receive_json()["id"] == "t-1"  # reply t-1 vẫn gửi bình thường
    say(ws, "t-3")
    status, reply = ws.receive_json(), ws.receive_json()
    assert status["id"] == "t-3" and reply["id"] == "t-3"
    assert reply["text"] == "Không được thấy câu này"  # t-2 không gọi AI, nên đầu ra kế tiếp thuộc về t-3
    assert len(llm.calls) == 2


def test_interrupt_unknown_id_changes_nothing(ws, llm):
    send(ws, type="interrupt", id="khong-co")
    say(ws, "t-1")
    assert ws.receive_json()["type"] == "status"
    assert ws.receive_json()["type"] == "reply"


def test_turns_still_run_in_order(ws, llm):
    llm.outputs = [0.3, reply_json("Hai")]
    say(ws, "t-1")
    say(ws, "t-2")
    got = [ws.receive_json() for _ in range(4)]
    assert [(m["type"], m["id"]) for m in got] == [("status", "t-1"), ("reply", "t-1"), ("status", "t-2"), ("reply", "t-2")]


def test_interrupt_while_speaking_drops_the_audio(ws, llm):
    send(ws, type="audio_start", id="v-1", format="pcm16", sample_rate=16000, channels=1)
    ws.send_bytes(b"\x00\x00" * 1600)
    send(ws, type="interrupt", id="v-1")
    send(ws, type="audio_end", id="v-1")  # không còn câu nói nào: bỏ qua
    say(ws, "t-2")
    assert ws.receive_json() == {"type": "status", "id": "t-2", "state": "thinking"}
    assert ws.receive_json()["id"] == "t-2"


def test_interrupt_too_late_once_reply_is_being_sent():
    async def go():
        q = TurnQueue()
        started = asyncio.Event()
        finished = []

        async def run(job):
            job.committing = True  # đang gửi câu trả lời
            started.set()
            await asyncio.sleep(0.05)
            finished.append(job.id)

        q.add(Job("t-1", run))
        await started.wait()
        result = q.interrupt("t-1")
        await q.close()
        return result, finished

    result, finished = asyncio.run(go())
    assert result == "too_late" and finished == ["t-1"]


def test_queue_close_finishes_pending_jobs():
    async def go():
        q = TurnQueue()
        done = []

        async def run(job):
            await asyncio.sleep(0.01)
            done.append(job.id)

        for i in range(3):
            q.add(Job(f"t-{i}", run))
        await q.close()
        return done

    assert asyncio.run(go()) == ["t-0", "t-1", "t-2"]
