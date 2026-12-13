"""Kiểm tra đường WebSocket /ws đúng hợp đồng giao tiếp (giai đoạn 1)."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from bo_nao.app import PLACEHOLDER_TEXT, app


@pytest.fixture
def ws():
    with TestClient(app) as client, client.websocket_connect("/ws") as conn:
        yield conn


def say(ws, msg_id, text="Hôm nay trời thế nào nhỉ?", **extra):
    ws.send_text(json.dumps({"type": "user_text", "id": msg_id, "text": text, **extra}, ensure_ascii=False))


def expect_turn(ws, msg_id):
    """Một lượt đúng hợp đồng: status thinking rồi reply, cùng id."""
    start = time.monotonic()
    status = ws.receive_json()
    assert time.monotonic() - start < 1.0
    assert status == {"type": "status", "id": msg_id, "state": "thinking"}
    reply = ws.receive_json()
    assert reply == {
        "type": "reply",
        "id": msg_id,
        "text": PLACEHOLDER_TEXT,
        "emotion": "happy",
        "action": "idle",
        "commands": [],
    }


def test_test_page_is_served():
    with TestClient(app) as client:
        r = client.get("/")
    assert r.status_code == 200
    assert "Trang thử bộ não AR" in r.text


def test_user_text_gets_status_then_reply_with_same_id(ws):
    say(ws, "t-001")
    expect_turn(ws, "t-001")


def test_several_turns_keep_their_own_ids(ws):
    for i in range(1, 4):
        say(ws, f"t-00{i}", text=f"câu số {i}")
        expect_turn(ws, f"t-00{i}")


def test_unknown_fields_in_user_text_are_ignored(ws):
    say(ws, "t-007", lang="vi", confidence=0.9)
    expect_turn(ws, "t-007")


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "ping"}',
        '{"type": "interrupt", "id": "t-001"}',
        '{"type": "music_ended"}',
    ],
)
def test_other_known_types_send_nothing_and_keep_connection(ws, raw):
    ws.send_text(raw)
    # Nếu server có gửi gì cho tin trên, tin đầu nhận được sẽ không phải status của t-100.
    say(ws, "t-100")
    expect_turn(ws, "t-100")


@pytest.mark.parametrize(
    "raw",
    [
        "đây không phải JSON",
        "[1, 2, 3]",
        '{"type": "loai_la"}',
        '{"type": "user_text", "text": "thiếu id"}',
        '{"no_type": true}',
    ],
)
def test_malformed_messages_are_ignored_without_disconnect(ws, raw):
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
