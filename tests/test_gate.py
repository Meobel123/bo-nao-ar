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

@pytest.mark.parametrize("raw", ['{, "action": "idle"}', '{"text": 5, "action": "idle"}'])
def test_2_missing_or_wrong_text_is_rejected(raw):
    with pytest.raises(BadOutput):
        check_output(raw)


@pytest.mark.parametrize("raw", ['{"text": "Chào"}', '{"text": "Chào", "action": null}', '{"text": "Chào", "action": ""}'])
def test_2_missing_action_means_no_change(raw):
    r = check_output(raw)
    assert r.reply.action is None and r.fixes == []


def test_2_wrong_types_are_dropped():
    r = check_output('{"text": "Chào", "action": ["sit"], "commands": "play"}')
    assert (r.reply.action, r.reply.commands) == (None, []) and len(r.fixes) == 2


# ----- 3. Hành động trong danh sách -----

@pytest.mark.parametrize("action", ["fly", "think"])
def test_3_unknown_action_is_dropped_and_logged(caplog, action):
    with caplog.at_level("WARNING", logger="bo_nao.gate"):
        r = check_output(reply_json("Ok", action))
    assert r.reply.action is None and any(action in x.getMessage() for x in caplog.records)


@pytest.mark.parametrize("action", ["laugh", "happy", "sad", "waving", "walk", "sit"])
def test_3_valid_values_untouched(action):
    r = check_output(reply_json("Hihi", action))
    assert (r.reply.action, r.fixes) == (action, [])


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
    raw = reply_json("Bật nhạc nhé", "dance_rumba", commands=[PLAY, {"cmd": "set_volume", "level": 0.5}])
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

SIT = dict(posture="sitting", current_action="sit")
DANCE = dict(posture="dancing", current_action="hiphop", music_playing=True)
DANCE_NO_MUSIC = dict(posture="dancing", current_action="hiphop")
FOLLOW = dict(following=True)


@pytest.mark.parametrize("state, said, llm, sent", [
    # Nhảy: cần có nhạc hoặc được yêu cầu.
    ({}, "Hôm nay vui quá", "hiphop", None),
    ({}, "Nhảy cho mình xem đi", "hiphop", "hiphop"),
    ({"music_playing": True}, "bài này hay", "dance_rumba", "dance_rumba"),
    ({}, "đừng nhảy nữa", "hiphop", None),
    # Đang đứng: không gửi idle thừa, chỉ gửi khi bảo dừng đi bộ.
    ({}, "kể chuyện đi", "idle", None),
    ({}, "dừng lại đi", "idle", "idle"),
    # Đang ngồi: không đứng dậy, không chen hành động một lần, trừ khi được bảo.
    (SIT, "kể chuyện đi", "idle", None),
    (SIT, "kể chuyện cười đi", "laugh", None),
    (SIT, "tạm biệt nha", "waving", None),
    (SIT, "vui ghê", "happy", None),
    (SIT, "ngồi thêm chút nữa", "sit", None),
    (SIT, "nhớ bạn ghê", "walk", None),
    (SIT, "đứng dậy đi", "idle", "idle"),
    (SIT, "đứng dậy đi", None, "idle"),
    (SIT, "đứng dậy đi", "happy", "idle"),
    (SIT, "đừng đứng dậy nha", None, None),
    (SIT, "lại đây với mình", "walk", "walk"),
    (SIT, "nhảy đi", "dance_rumba", "dance_rumba"),
    # Đang nhảy theo nhạc: giữ điệu nhảy.
    (DANCE, "bài gì vậy", "idle", None),
    (DANCE, "nhảy đẹp ghê", "happy", None),
    (DANCE, "hay ha", "hiphop", None),
    (DANCE, "hay ha", "sit", None),
    (DANCE, "ngồi nghỉ đi", "sit", "sit"),
    (DANCE, "thôi nghỉ đi", "idle", "idle"),
    (DANCE, "đừng nhảy nữa", None, "idle"),
    (DANCE, "đổi điệu nhảy khác đi", "dance_rumba", "dance_rumba"),
    (DANCE_NO_MUSIC, "hay quá", "idle", "idle"),
    (DANCE_NO_MUSIC, "hay quá", None, None),
    # Đang đi theo: idle và sit sẽ tắt đi theo, nên chỉ gửi khi được bảo.
    (FOLLOW, "kể chuyện đi", "idle", None),
    (FOLLOW, "kể chuyện đi", "walk", None),
    (FOLLOW, "kể chuyện đi", "sit", None),
    (FOLLOW, "ngồi xuống đi", "sit", "sit"),
    (FOLLOW, "vui ghê", "happy", "happy"),
])
def test_6_actions_do_not_interrupt_each_other(state, said, llm, sent):
    assert check_output(reply_json("Ừ", llm), said, CharacterState(**state)).reply.action == sent


def test_6_dance_allowed_when_music_starting():
    r = check_output(reply_json("Bật nè", "dance_graceful", commands=[PLAY]), "bật nhạc đi")
    assert r.reply.action == "dance_graceful"


# ----- Trạng thái nhân vật -----

def test_state_follows_sent_actions():
    s = CharacterState()
    s.apply("sit", [])
    assert (s.posture, s.current_action) == ("sitting", "sit")
    s.apply("dance_rumba", [PLAY])
    assert (s.posture, s.music_playing) == ("dancing", True)
    s.apply("laugh", [{"cmd": "stop_music"}])
    assert (s.posture, s.current_action, s.music_playing) == ("standing", "idle", False)


def test_state_unchanged_without_action():
    s = CharacterState(**DANCE)
    s.apply(None, [{"cmd": "set_volume", "level": 0.5}])
    assert (s.posture, s.current_action, s.volume) == ("dancing", "hiphop", 0.5)


@pytest.mark.parametrize("action, still", [("idle", False), ("sit", False), ("hiphop", False), ("happy", True), (None, True)])
def test_state_what_turns_following_off(action, still):
    s = CharacterState(**SIT)
    s.apply(None, [{"cmd": "follow", "enabled": True}])
    assert s.posture == "standing" and s.following
    s.apply(action, [])
    assert s.following is still


def test_reply_json_for_history():
    assert json.loads(check_output(reply_json("Chào", "laugh")).reply.to_json()) == {"text": "Chào", "action": "laugh"}
    assert json.loads(check_output(reply_json("Chào")).reply.to_json()) == {"text": "Chào"}
