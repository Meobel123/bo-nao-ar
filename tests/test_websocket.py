"""Kiểm tra đường WebSocket /ws đúng hợp đồng giao tiếp và bảng xử lý lỗi, với LLM giả."""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from bo_nao import app as app_module
from bo_nao.app import ERROR_TEXTS, SessionStore, app
from bo_nao.contract import Error, Reply
from bo_nao.llm import GeminiClient, LLMError
from bo_nao.log import log_dir
from tests.conftest import FakeLLM, reply_json


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def client(llm, make_brain):
    app.state.brain = make_brain(llm)
    app.state.sessions = SessionStore()
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.state.brain = None
        app.state.sessions = None


@pytest.fixture
def ws(client):
    with client.websocket_connect("/ws") as conn:
        yield conn


def say(ws, msg_id, text="Hôm nay trời thế nào nhỉ?", **extra):
    ws.send_text(json.dumps({"type": "user_text", "id": msg_id, "text": text, **extra}, ensure_ascii=False))


def expect_status(ws, msg_id):
    start = time.monotonic()
    status = ws.receive_json()
    assert time.monotonic() - start < 1.0
    assert status == {"type": "status", "id": msg_id, "state": "thinking"}


def expect_turn(ws, msg_id, text="Chào bạn nha!", emotion="happy", action="idle", commands=None):
    """Một lượt đúng hợp đồng: status thinking rồi reply, cùng id."""
    expect_status(ws, msg_id)
    assert ws.receive_json() == {
        "type": "reply", "id": msg_id, "text": text,
        "emotion": emotion, "action": action, "commands": commands or [],
    }


def expect_error(ws, msg_id, code):
    expect_status(ws, msg_id)
    assert ws.receive_json() == {"type": "error", "id": msg_id, "code": code, "text": ERROR_TEXTS[code]}


def last_turn_record() -> dict:
    lines = (log_dir() / "turns.jsonl").read_text(encoding="utf-8").strip().splitlines()
    return json.loads(lines[-1])


# ----- Luồng bình thường -----

def test_test_page_is_served():
    with TestClient(app) as c:
        r = c.get("/")
    assert r.status_code == 200
    assert "Trang thử bộ não AR" in r.text


def test_user_text_gets_status_then_llm_reply_with_same_id(ws):
    say(ws, "t-001")
    expect_turn(ws, "t-001")


def test_reply_uses_llm_output(ws, llm):
    llm.outputs = [reply_json("Mình ngồi đây nhé.", "neutral", "sit")]
    say(ws, "t-001", text="ngồi xuống đi")
    expect_turn(ws, "t-001", "Mình ngồi đây nhé.", "neutral", "sit")


def test_history_is_sent_on_next_turn(ws, llm):
    say(ws, "t-001", text="Mình tên Lan.")
    expect_turn(ws, "t-001")
    say(ws, "t-002", text="Mình tên gì?")
    expect_turn(ws, "t-002")
    msgs = llm.calls[-1]["messages"]
    assert [m.role for m in msgs] == ["user", "model", "user"]
    assert msgs[0].text == "Mình tên Lan." and msgs[2].text == "Mình tên gì?"


def test_status_arrives_fast_even_if_llm_is_slow(ws, llm):
    llm.outputs = [0.5]
    say(ws, "t-001")
    expect_turn(ws, "t-001")


# ----- Yêu cầu chính: LLM giả trả lần lượt các đầu ra xấu -----

BAD_OUTPUTS = [
    # (các đầu ra của LLM giả trong một lượt, mong đợi gửi sang Unity)
    (["{json hỏng", reply_json("Thử lại được rồi")], ("Thử lại được rồi", "happy", "idle")),  # JSON hỏng → thử lại 1 lần
    (reply_json("Ồ thế à", "excited", "idle"), ("Ồ thế à", "neutral", "idle")),  # cảm xúc lạ
    (reply_json("Ừ", "happy", "moonwalk"), ("Ừ", "happy", "idle")),  # hành động lạ
    (
        reply_json("Bạn xem ở https://tin.vn/abc nhé. " + "Mình kể thêm cho bạn nghe chuyện dài lắm " * 8),
        ("Bạn xem ở nhé.", "happy", "idle"),
    ),  # text quá dài, có địa chỉ web
    (
        reply_json("Mình mở cửa nhé", "happy", "idle", commands=[{"cmd": "unlock_door"}, {"cmd": "set_volume", "level": 9}]),
        ("Mình mở cửa nhé", "happy", "idle"),
    ),  # lệnh không có trong hợp đồng, lệnh sai giá trị
    ('{"text": "Thiếu hai trường"}', ("Thiếu hai trường", "neutral", "idle")),  # thiếu trường
]


def test_sequence_of_bad_outputs_never_reaches_unity(ws, llm):
    llm.outputs = [x for o, _ in BAD_OUTPUTS for x in (o if isinstance(o, list) else [o])]
    for i, (_, expected) in enumerate(BAD_OUTPUTS, start=1):
        msg_id = f"t-{i:03d}"
        say(ws, msg_id, text="kể gì đó đi")
        expect_status(ws, msg_id)
        out = ws.receive_json()
        # Bất kể đầu ra xấu thế nào, tin gửi đi luôn hợp lệ theo hợp đồng.
        (Reply if out["type"] == "reply" else Error).model_validate(out)
        assert out["id"] == msg_id
        assert out["type"] == "reply"
        assert (out["text"], out["emotion"], out["action"]) == expected
        assert out["commands"] == []
    assert llm.outputs == []  # đã dùng hết: đúng 1 lần thử lại cho JSON hỏng


def test_text_missing_twice_sends_bad_output_error(ws, llm):
    llm.outputs = ['{"emotion": "happy"}', '{"action": "idle"}']
    say(ws, "t-1")
    expect_error(ws, "t-1", "bad_output")
    assert len(llm.calls) == 2


# ----- Bảng xử lý lỗi -----

def test_broken_json_retries_once_with_error_note(ws, llm):
    llm.outputs = ["không phải json", reply_json("Giờ ổn rồi")]
    say(ws, "t-1")
    expect_turn(ws, "t-1", "Giờ ổn rồi")
    assert "không hợp lệ" in llm.calls[1]["messages"][-1].text


def test_broken_json_twice_sends_bad_output_error(ws, llm):
    llm.outputs = ["không phải json", "{vẫn hỏng"]
    say(ws, "t-1")
    expect_error(ws, "t-1", "bad_output")


def test_over_15_seconds_sends_llm_timeout(ws, llm, monkeypatch):
    monkeypatch.setattr(app_module, "TURN_TIMEOUT", 0.2)  # thay cho 15 giây để test chạy nhanh
    llm.outputs = [2]
    say(ws, "t-1")
    expect_error(ws, "t-1", "llm_timeout")


def test_turn_timeout_is_15_seconds():
    assert app_module.TURN_TIMEOUT == 15


@pytest.mark.parametrize(
    "kind, code",
    [
        ("rate_limited", "rate_limited"),
        ("offline", "offline"),
        ("timeout", "llm_timeout"),
        ("bad_response", "bad_output"),
        ("config", "bad_output"),
    ],
)
def test_llm_errors_map_to_contract_error_codes(ws, llm, kind, code):
    llm.outputs = [LLMError(kind, "x")]
    say(ws, "t-010")
    expect_error(ws, "t-010", code)


def test_real_client_network_down_sends_offline(client, monkeypatch):
    """Dùng GeminiClient thật với mạng giả bị đứt: phải ra error offline."""
    def down(req):
        raise httpx.ConnectError("mất mạng")

    gem = GeminiClient("m", "KHOA-GIA", "https://example.test", transport=httpx.MockTransport(down))
    app.state.brain.llm = gem
    with client.websocket_connect("/ws") as ws:
        say(ws, "t-1")
        expect_error(ws, "t-1", "offline")


def test_real_client_429_retries_then_rate_limited(client, monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr("bo_nao.llm.asyncio.sleep", no_sleep)
    calls = {"n": 0}

    def limited(req):
        calls["n"] += 1
        return httpx.Response(429, json={})

    app.state.brain.llm = GeminiClient("m", "KHOA-GIA", "https://example.test", transport=httpx.MockTransport(limited))
    with client.websocket_connect("/ws") as ws:
        say(ws, "t-1")
        expect_error(ws, "t-1", "rate_limited")
    assert calls["n"] == 3


def test_failed_turn_is_not_remembered(ws, llm):
    llm.outputs = [LLMError("offline", "x")]
    say(ws, "t-1", text="câu lỗi")
    expect_error(ws, "t-1", "offline")
    say(ws, "t-2", text="câu sau")
    expect_turn(ws, "t-2")
    assert [m.text for m in llm.calls[-1]["messages"]] == ["câu sau"]


@pytest.mark.parametrize(
    "raw",
    ["đây không phải JSON", "[1, 2, 3]", '{"type": "loai_la"}', '{"type": "user_text", "text": "thiếu id"}', '{"no_type": true}'],
)
def test_malformed_unity_messages_ignored_without_disconnect(ws, raw):
    ws.send_text(raw)
    say(ws, "t-200")
    expect_turn(ws, "t-200")


def test_binary_message_is_ignored(ws):
    ws.send_bytes(b"\x00\x01")
    say(ws, "t-300")
    expect_turn(ws, "t-300")


def test_malformed_message_is_logged(ws, caplog):
    with caplog.at_level("WARNING", logger="bo_nao.ws"):
        ws.send_text("đây không phải JSON")
        say(ws, "t-400")
        expect_turn(ws, "t-400")
    assert any("sai khuôn" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("raw", ['{"type": "ping"}', '{"type": "interrupt", "id": "t-001"}', '{"type": "music_ended"}'])
def test_other_known_types_send_nothing_and_keep_connection(ws, raw):
    ws.send_text(raw)
    say(ws, "t-100")
    expect_turn(ws, "t-100")


def test_unknown_fields_in_user_text_are_ignored(ws):
    say(ws, "t-007", lang="vi", confidence=0.9)
    expect_turn(ws, "t-007")


# ----- Rớt mạng: giữ phiên khoảng 5 phút -----

def test_reconnect_keeps_history_and_state(client, llm):
    llm.outputs = [reply_json("Ngồi nè", "neutral", "sit")]
    with client.websocket_connect("/ws") as a:
        say(a, "t-1", text="Mình tên Lan, ngồi xuống đi")
        expect_turn(a, "t-1", "Ngồi nè", "neutral", "sit")
    with client.websocket_connect("/ws") as b:
        llm.outputs = [reply_json("Bạn là Lan", "happy", "idle")]
        say(b, "t-2", text="mình tên gì")
        # Vẫn nhớ đang ngồi: idle không có lý do bị giữ thành sit.
        expect_turn(b, "t-2", "Bạn là Lan", "happy", "sit")
    assert llm.calls[-1]["messages"][0].text == "Mình tên Lan, ngồi xuống đi"


def test_session_expires_after_resume_window():
    now = {"t": 0.0}
    store = SessionStore(resume_seconds=300, clock=lambda: now["t"])
    s = app_module.new_session()
    store.detach("1.2.3.4", s)
    now["t"] = 299
    assert store.take("1.2.3.4") is s
    store.detach("1.2.3.4", s)
    now["t"] = 299 + 301
    assert store.take("1.2.3.4") is None


def test_sessions_are_separate_per_ip():
    store = SessionStore()
    s = app_module.new_session()
    store.detach("1.1.1.1", s)
    assert store.take("2.2.2.2") is None
    assert store.take("1.1.1.1") is s


def test_music_ended_updates_state(client, llm):
    llm.outputs = [
        reply_json("Bật nè", "happy", "dance_rumba",
                   commands=[{"cmd": "play_music", "title": "A", "artist": "B", "url": "https://x", "license": "CC BY"}]),
        reply_json("Hay ha", "happy", "idle"),
        reply_json("Hết rồi", "neutral", "idle"),
    ]
    with client.websocket_connect("/ws") as ws:
        say(ws, "t-1", text="bật nhạc đi")
        expect_status(ws, "t-1")
        assert ws.receive_json()["action"] == "dance_rumba"
        say(ws, "t-2", text="bài này hay ghê")
        expect_turn(ws, "t-2", "Hay ha", "happy", "dance_rumba")  # đang có nhạc: tiếp tục nhảy
        ws.send_text('{"type": "music_ended"}')
        say(ws, "t-3", text="ừ")
        expect_turn(ws, "t-3", "Hết rồi", "neutral", "idle")  # hết nhạc: được đứng lại


# ----- Nhật ký từng lượt -----

def test_turn_log_has_required_fields(ws, llm):
    llm.outputs = ["{hỏng", reply_json("Ok nè", "excited", "idle")]
    say(ws, "t-log", text="câu thử log")
    expect_turn(ws, "t-log", "Ok nè", "neutral", "idle")
    rec = last_turn_record()
    assert rec["id"] == "t-log"
    assert rec["received"] == "câu thử log"
    assert rec["tools"] == []
    assert [c["raw"] for c in rec["llm_calls"]] == ["{hỏng", reply_json("Ok nè", "excited", "idle")]
    assert "gate_error" in rec["llm_calls"][0]
    assert rec["fixes"] and "excited" in rec["fixes"][0]
    assert rec["sent"]["text"] == "Ok nè" and rec["sent"]["emotion"] == "neutral"
    assert rec["outcome"] == "reply"
    for k in ("status_ms", "llm_ms", "total_ms"):
        assert k in rec["timings"]
    assert all("seconds" in c and "gate_seconds" in c for c in rec["llm_calls"])


def test_turn_log_records_errors(ws, llm):
    llm.outputs = [LLMError("offline", "x")]
    say(ws, "t-err")
    expect_error(ws, "t-err", "offline")
    rec = last_turn_record()
    assert rec["outcome"] == "error:offline" and rec["llm_calls"][0]["error"] == "offline"


def test_log_conversation_off_hides_content(ws, llm):
    app.state.brain.log_conversation = False
    llm.outputs = [reply_json("Bí mật của bạn an toàn", "happy", "fly")]
    say(ws, "t-priv", text="đây là chuyện riêng tư")
    expect_status(ws, "t-priv")
    ws.receive_json()
    rec = last_turn_record()
    whole = json.dumps(rec, ensure_ascii=False)
    assert "riêng tư" not in whole and "Bí mật" not in whole
    assert rec["received"] == "[ẩn]" and rec["sent"]["text"] == "[ẩn]"
    assert rec["llm_calls"][0]["raw"] == "[ẩn]"
    assert rec["llm_calls"][0]["tokens_in"] is not None  # số liệu vẫn ghi
    server_log = (log_dir() / "server.log").read_text(encoding="utf-8")
    assert "riêng tư" not in server_log


def test_api_key_never_written_to_logs(client, monkeypatch):
    secret = "AIzaSy-KHOA-BI-MAT-KHONG-DUOC-GHI-123"

    def handler(req):
        assert req.headers["x-goog-api-key"] == secret
        return httpx.Response(403, text='{"error": {"code": 403, "message": "bị từ chối"}}')

    app.state.brain.llm = GeminiClient("m", secret, "https://example.test", transport=httpx.MockTransport(handler))
    with client.websocket_connect("/ws") as ws:
        say(ws, "t-key")
        expect_error(ws, "t-key", "bad_output")
    for f in log_dir().iterdir():
        assert secret not in f.read_text(encoding="utf-8"), f.name
