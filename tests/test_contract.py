"""Kiểm tra contract.json và khuôn các tin theo hợp đồng giao tiếp."""

import json

import pytest
from pydantic import ValidationError

from bo_nao.contract import (
    ACTIONS,
    COMMANDS,
    CONTRACT,
    EMOTIONS,
    ERROR_CODES,
    STATUS_STATES,
    Error,
    Interrupt,
    MusicEnded,
    Ping,
    PlayMusic,
    Reply,
    SetVolume,
    Status,
    StopMusic,
    UserText,
    parse_incoming,
)

# ----- contract.json khớp bảng trong đặc tả -----

def test_emotions_match_spec():
    assert EMOTIONS == {"neutral", "happy", "sad", "angry", "surprised", "shy"}


def test_actions_match_spec():
    assert ACTIONS == {
        "idle", "think", "laugh", "sad", "sit",
        "dance_graceful", "dance_rumba", "dance_passion", "hiphop",
    }


def test_action_kinds_match_spec():
    kinds = {name: a["kind"] for name, a in CONTRACT["actions"].items()}
    assert kinds["idle"] == "idle"
    assert {kinds[a] for a in ("think", "laugh", "sad")} == {"once"}
    assert kinds["sit"] == "hold"
    assert {kinds[a] for a in ("dance_graceful", "dance_rumba", "dance_passion", "hiphop")} == {"loop"}


def test_commands_match_spec():
    assert COMMANDS == {"play_music", "stop_music", "set_volume"}
    assert CONTRACT["commands"]["play_music"]["fields"] == ["title", "artist", "url", "license"]
    assert CONTRACT["commands"]["stop_music"]["fields"] == []
    assert CONTRACT["commands"]["set_volume"]["ranges"]["level"] == [0, 1]


def test_command_models_cover_contract():
    model_cmds = {m.model_fields["cmd"].default for m in (PlayMusic, StopMusic, SetVolume)}
    assert model_cmds == COMMANDS


def test_states_and_error_codes():
    assert STATUS_STATES == {"thinking", "checking_weather", "searching", "controlling_device"}
    assert ERROR_CODES == {"llm_timeout", "rate_limited", "offline", "bad_output"}


# ----- Tin từ Unity gửi lên -----

@pytest.mark.parametrize(
    "raw, cls",
    [
        ('{"type": "user_text", "id": "t-001", "text": "Hôm nay trời thế nào nhỉ?"}', UserText),
        ('{"type": "interrupt", "id": "t-001"}', Interrupt),
        ('{"type": "music_ended"}', MusicEnded),
        ('{"type": "ping"}', Ping),
    ],
)
def test_parse_four_valid_types(raw, cls):
    assert isinstance(parse_incoming(raw), cls)


def test_user_text_keeps_vietnamese_and_id():
    msg = parse_incoming('{"type": "user_text", "id": "t-042", "text": "Chào bạn nhé"}')
    assert msg.id == "t-042"
    assert msg.text == "Chào bạn nhé"


def test_unknown_fields_are_ignored():
    msg = parse_incoming('{"type": "user_text", "id": "t-1", "text": "hi", "lang": "vi", "x": [1]}')
    assert isinstance(msg, UserText)
    assert parse_incoming('{"type": "ping", "ts": 123}') is not None


@pytest.mark.parametrize(
    "raw",
    [
        "đây không phải JSON",
        "",
        "[]",
        '"user_text"',
        "null",
        '{"text": "thiếu type"}',
        '{"type": "loai_la"}',
        '{"type": "user_text", "text": "thiếu id"}',
        '{"type": "user_text", "id": "t-1"}',
        '{"type": "user_text", "id": "", "text": "id rỗng"}',
        '{"type": "user_text", "id": 5, "text": "id là số"}',
        '{"type": "interrupt"}',
    ],
)
def test_malformed_incoming_returns_none(raw):
    assert parse_incoming(raw) is None


# ----- Tin từ server gửi xuống -----

def test_reply_serializes_like_contract_example():
    r = Reply(id="t-001", text="Chào bạn", emotion="happy", action="idle")
    assert json.loads(r.model_dump_json()) == {
        "type": "reply", "id": "t-001", "text": "Chào bạn",
        "emotion": "happy", "action": "idle", "commands": [],
    }


def test_reply_with_play_music_command():
    r = Reply(
        id="t-002", text="Bật nhạc nhé", emotion="happy", action="dance_graceful",
        commands=[{"cmd": "play_music", "title": "A", "artist": "B", "url": "https://x", "license": "CC BY"}],
    )
    assert json.loads(r.model_dump_json())["commands"][0]["cmd"] == "play_music"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"emotion": "excited"},
        {"action": "fly"},
        {"text": ""},
        {"text": "a" * 201},
        {"commands": [{"cmd": "open_door"}]},
        {"commands": [{"cmd": "set_volume", "level": 1.5}]},
        {"commands": [{"cmd": "set_volume", "level": -0.1}]},
        {"commands": [{"cmd": "play_music", "title": "A"}]},
        {"extra_field": 1},
    ],
)
def test_reply_rejects_values_outside_contract(kwargs):
    base = {"id": "t-1", "text": "ok", "emotion": "neutral", "action": "idle"}
    with pytest.raises(ValidationError):
        Reply(**{**base, **kwargs})


def test_status_rejects_unknown_state():
    assert Status(id="t-1", state="thinking").state == "thinking"
    with pytest.raises(ValidationError):
        Status(id="t-1", state="sleeping")


def test_error_requires_known_code_and_text():
    assert Error(id="t-1", code="llm_timeout", text="Bạn nói lại giúp mình nhé?").code == "llm_timeout"
    with pytest.raises(ValidationError):
        Error(id="t-1", code="boom", text="x")
    with pytest.raises(ValidationError):
        Error(id="t-1", code="offline", text="")
