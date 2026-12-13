"""Kiểm tra cổng kiểm tra đầu ra: đủ 6 việc, đúng thứ tự."""

import json

import pytest

from bo_nao.gate import BadOutput, check_output, clean_text
from bo_nao.state import CharacterState
from tests.conftest import reply_json

PLAY = {"cmd": "play_music", "title": "Bài A", "artist": "Ca sĩ B", "url": "https://x/a.mp3", "license": "CC BY"}


# ----- 1. Đọc JSON -----

@pytest.mark.parametrize("raw", ["không phải json", '{"text": "thiếu ngoặc"', "", "[]", '"chuỗi"', "null"])
def test_1_broken_json_is_rejected(raw):
    with pytest.raises(BadOutput):
        check_output(raw)


# ----- 2. Đủ trường, đúng kiểu -----

@pytest.mark.parametrize("raw", ['{"emotion": "happy", "action": "idle"}', '{"text": 5, "emotion": "happy", "action": "idle"}'])
def test_2_missing_or_wrong_text_is_rejected(raw):
    with pytest.raises(BadOutput):
        check_output(raw)


def test_2_missing_emotion_and_action_get_defaults():
    r = check_output('{"text": "Chào"}')
    assert (r.reply.emotion, r.reply.action) == ("neutral", "idle")
    assert len(r.fixes) == 2


def test_2_wrong_types_get_defaults():
    r = check_output('{"text": "Chào", "emotion": 3, "action": ["sit"], "commands": "play"}')
    assert (r.reply.emotion, r.reply.action, r.reply.commands) == ("neutral", "idle", [])


# ----- 3. Cảm xúc, hành động trong danh sách -----

def test_3_unknown_emotion_and_action_are_replaced_and_logged(caplog):
    with caplog.at_level("WARNING", logger="bo_nao.gate"):
        r = check_output(reply_json("Ok", "excited", "fly"))
    assert (r.reply.emotion, r.reply.action) == ("neutral", "idle")
    msgs = [x.getMessage() for x in caplog.records]
    assert any("excited" in m for m in msgs) and any("fly" in m for m in msgs)


def test_3_valid_values_untouched():
    r = check_output(reply_json("Hihi", "shy", "laugh"))
    assert (r.reply.emotion, r.reply.action, r.fixes) == ("shy", "laugh", [])


# ----- 4. Làm sạch text -----

def test_4_clean_text_removes_url_emoji_markdown():
    assert clean_text("**Xin chào** 😊 xem https://abc.com nhé #vui") == "Xin chào xem nhé vui"


def test_4_bare_domain_removed():
    assert clean_text("Theo vnexpress.net thì trời mưa.") == "Theo thì trời mưa."


def test_4_keeps_vietnamese_and_numbers():
    s = "Hôm nay 31 độ C, khả năng mưa 60 phần trăm, ăn phở không?"
    assert clean_text(s) == s


def test_4_long_text_cut_at_sentence_end():
    s = "Câu một ngắn thôi. " + "Câu hai rất dài " * 20 + "."
    assert clean_text(s) == "Câu một ngắn thôi."


def test_4_long_text_without_sentence_end_cut_at_word():
    out = clean_text("chữ " * 100)
    assert len(out) <= 200 and not out.endswith(" ")


def test_4_long_text_with_url_cleaned_and_cut():
    raw = reply_json("Xem chi tiết ở https://example.com/bai-viet nhé. " + "Nói dài dòng mãi " * 20)
    r = check_output(raw)
    assert "http" not in r.reply.text and "example" not in r.reply.text
    assert len(r.reply.text) <= 200
    assert r.reply.text == "Xem chi tiết ở nhé."


def test_4_text_empty_after_cleaning_is_rejected():
    with pytest.raises(BadOutput):
        check_output(reply_json("😊 https://x.com **"))


# ----- 5. Lệnh trong commands -----

def test_5_valid_commands_kept():
    raw = reply_json("Bật nhạc nhé", "happy", "dance_rumba", commands=[PLAY, {"cmd": "set_volume", "level": 0.5}])
    r = check_output(raw)
    assert [c["cmd"] for c in r.reply.commands] == ["play_music", "set_volume"]
    assert r.fixes == []


@pytest.mark.parametrize(
    "bad",
    [
        {"cmd": "open_door"},
        {"cmd": "turn_on_light", "device": "den"},
        {"no_cmd": 1},
        "play_music",
        {"cmd": "set_volume", "level": 2},
        {"cmd": "set_volume", "level": -0.5},
        {"cmd": "set_volume"},
        {"cmd": "play_music", "title": "Thiếu url"},
        {"cmd": "stop_music", "extra": "lạ"},
    ],
)
def test_5_bad_commands_dropped(bad):
    r = check_output(reply_json("Ok", commands=[bad, {"cmd": "stop_music"}]))
    assert r.reply.commands == [{"cmd": "stop_music"}]
    assert len(r.fixes) == 1


# ----- 6. Quy tắc nghiệp vụ -----

def test_6_no_dance_without_music_or_request():
    r = check_output(reply_json("Vui ghê", "happy", "hiphop"), "Hôm nay vui quá")
    assert r.reply.action == "idle"


def test_6_dance_allowed_when_user_asks():
    r = check_output(reply_json("Xem nè", "happy", "hiphop"), "Nhảy cho mình xem đi")
    assert r.reply.action == "hiphop"


def test_6_dance_allowed_when_music_playing_or_starting():
    s = CharacterState(music_playing=True)
    assert check_output(reply_json("Hay quá", "happy", "dance_rumba"), "bài này hay", s).reply.action == "dance_rumba"
    r = check_output(reply_json("Bật nè", "happy", "dance_graceful", commands=[PLAY]), "bật nhạc đi")
    assert r.reply.action == "dance_graceful"


def test_6_no_dance_when_stopping_music():
    s = CharacterState(posture="dancing", current_action="hiphop", music_playing=True)
    r = check_output(reply_json("Dừng nè", "neutral", "hiphop", commands=[{"cmd": "stop_music"}]), "tắt nhạc", s)
    assert r.reply.action == "idle"


def test_6_sitting_stays_seated_unless_asked_to_stand():
    s = CharacterState(posture="sitting", current_action="sit")
    assert check_output(reply_json("Ừ", "neutral", "idle"), "kể chuyện đi", s).reply.action == "sit"
    assert check_output(reply_json("Ừ", "neutral", "idle"), "đứng dậy đi", s).reply.action == "idle"


def test_6_dancing_with_music_keeps_dancing_unless_asked_to_stop():
    s = CharacterState(posture="dancing", current_action="dance_passion", music_playing=True)
    assert check_output(reply_json("Hay ha", "happy", "idle"), "bài gì vậy", s).reply.action == "dance_passion"
    assert check_output(reply_json("Ok", "neutral", "idle"), "thôi nghỉ đi", s).reply.action == "idle"


def test_6_dancing_without_music_stops_on_idle():
    s = CharacterState(posture="dancing", current_action="hiphop", music_playing=False)
    assert check_output(reply_json("Mệt ghê", "happy", "idle"), "hay quá", s).reply.action == "idle"


# ----- Trạng thái nhân vật -----

def test_state_follows_sent_actions():
    s = CharacterState()
    s.apply("sit", [])
    assert (s.posture, s.current_action) == ("sitting", "sit")
    s.apply("dance_rumba", [PLAY])
    assert (s.posture, s.music_playing) == ("dancing", True)
    s.apply("laugh", [{"cmd": "stop_music"}])
    assert (s.posture, s.current_action, s.music_playing) == ("standing", "idle", False)


def test_reply_json_for_history():
    r = check_output(reply_json("Chào", "shy", "laugh"))
    assert json.loads(r.reply.to_json()) == {"text": "Chào", "emotion": "shy", "action": "laugh"}
