"""Câu trả lời thời tiết theo mẫu: đã có số liệu mà LLM không kịp viết câu trả lời (LLM giả, mạng giả)."""

import asyncio
import time

import httpx
import pytest

from bo_nao import brain as brain_mod
from bo_nao.llm import LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.state import DANCES, CharacterState
from bo_nao.tools.music import PlayMusicTool
from bo_nao.tools.weather import template_text
from tests.conftest import FakeLLM, reply_json, tool_call
from tests.test_music import music_brain, respond
from tests.test_tool_flow import brain_with, network_down, weather_tool

DATA = {
    "noi": "Hà Nội, Việt Nam",
    "bay_gio": {"troi": "mưa phùn vừa", "nhiet_do": "17 độ C"},
    "hom_nay": {"troi": "mưa phùn vừa", "thap_nhat": "16 độ C", "cao_nhat": "18 độ C", "kha_nang_mua": "100 phần trăm"},
    "ngay_mai": {"troi": "có mây rải rác", "thap_nhat": "âm 2 độ C", "cao_nhat": "20 độ C", "kha_nang_mua": "10 phần trăm"},
    "ngay_kia": {"troi": "mưa to", "thap_nhat": "15 độ C", "cao_nhat": "19 độ C", "kha_nang_mua": "90 phần trăm"},
}


def ask(llm, tool=None, seconds_left=None, **kw):
    trace = {}
    deadline = None if seconds_left is None else time.monotonic() + seconds_left
    r = asyncio.run(brain_with(llm, tool or weather_tool()).respond(
        "trời thế nào", ShortTermMemory(), trace=trace, deadline=deadline, **kw))
    return r, trace


def test_text_today_tomorrow_and_after():
    assert template_text(DATA, 1) == ("Hà Nội bây giờ mưa phùn vừa, 17 độ C. Hôm nay từ 16 đến 18 độ C, "
                                      "khả năng mưa 100 phần trăm. Bạn nhớ mang ô nhé.")
    assert template_text(DATA, 2) == "Ở Hà Nội, ngày mai có mây rải rác, từ âm 2 đến 20 độ C, khả năng mưa 10 phần trăm."
    both = template_text(DATA, 3)
    assert "ngày mai có mây" in both and "ngày kia mưa to, từ 15 đến 19 độ C" in both and both.endswith("mang ô nhé.")
    assert len(both) <= 200


def test_place_name_is_short_and_readable():
    assert template_text({**DATA, "noi": "\u00d0à Lạt, Lam Dong, Việt Nam"}, 2).startswith("Ở Đà Lạt, ngày mai")


def test_text_missing_data():
    assert template_text({"noi": "Huế"}, 1) is None
    assert template_text({k: v for k, v in DATA.items() if k != "ngay_kia"}, 3) is None
    no_now = template_text({**DATA, "bay_gio": {"troi": "không rõ tình trạng trời"}}, 1)
    assert no_now.startswith("Ở Hà Nội: Hôm nay mưa phùn vừa, từ 16") and "không rõ" not in no_now


def test_slow_second_call_uses_template_and_leaves_time_for_voice():
    start = time.monotonic()
    r, trace = ask(FakeLLM([tool_call(days=1), 30]), seconds_left=brain_mod.TEMPLATE_RESERVE_SECONDS + 0.2)
    assert time.monotonic() - start < 1
    assert r.reply.text.startswith("Thành phố Hồ Chí Minh bây giờ mưa phùn vừa, 34 độ C.")
    assert "từ 26 đến 36 độ C" in r.reply.text and r.reply.commands == []
    assert trace["template"] is True and trace["llm_calls"][1]["error"] == "cancelled"
    assert any("câu mẫu" in f for f in r.fixes)


@pytest.mark.parametrize("second", [[LLMError("bad_response", "quá tải", 503)], ["hỏng", "vẫn hỏng"]])
def test_failed_second_call_uses_template(second):
    r, trace = ask(FakeLLM([tool_call(days=1), *second]))
    assert "34 độ C" in r.reply.text and trace["template"] is True


def test_model_answer_used_when_in_time():
    r, trace = ask(FakeLLM([tool_call(days=1), reply_json("Nóng lắm nha bạn ơi.")]))
    assert r.reply.text == "Nóng lắm nha bạn ơi." and "template" not in trace


def test_no_template_when_weather_failed():
    with pytest.raises(LLMError):
        ask(FakeLLM([tool_call(days=1), LLMError("timeout", "chậm")]), weather_tool(network_down))


def test_no_template_when_first_call_fails():
    with pytest.raises(LLMError):
        ask(FakeLLM([LLMError("timeout", "chậm")]))


def test_template_keeps_sitting():
    state = CharacterState()
    state.apply("sit", [])
    r, _ = ask(FakeLLM([tool_call(days=1), LLMError("timeout", "chậm")]), state=state)
    assert r.reply.action == "sit"


# ----- Nhạc -----

SLOW = LLMError("timeout", "chậm")


def play(tmp_path, text, call, state=None, **kw):
    state = state or CharacterState()
    return respond(music_brain(tmp_path, FakeLLM([call, SLOW]), **kw), text, state), state


def test_play_music_template_still_plays_and_dances(tmp_path):
    r, _ = play(tmp_path, "bật bài Mưa Hồng đi", tool_call("play_music", query="Mưa Hồng"))
    assert r.reply.text == "Mình bật bài Mưa Hồng của Trịnh Công Sơn cho bạn nghe nha."
    assert [c["cmd"] for c in r.reply.commands] == ["play_music"]
    assert r.reply.action in DANCES and r.reply.emotion == "happy"


def test_play_music_template_without_artist():
    song = {"da_bat": {"ten_bai": "Mưa", "tac_gia": "Không rõ tác giả"}}
    assert PlayMusicTool(None).template_reply({}, song) == "Mình bật bài Mưa cho bạn nghe nha."


def test_play_music_not_found_template_is_honest(tmp_path):
    r, _ = play(tmp_path, "bật nhạc bài xyz", tool_call("play_music", query="xyzxyz"),
                handler=lambda req: httpx.Response(500))
    assert "chưa bật được" in r.reply.text and r.reply.commands == []
    assert r.reply.action == "idle" and r.reply.emotion == "neutral"


def test_stop_and_volume_templates(tmp_path):
    state = CharacterState()
    state.apply("dance_graceful", [{"cmd": "play_music", "url": "http://x/a.mp3", "title": "A", "artist": "B", "license": "C"}])
    r, _ = play(tmp_path, "tắt nhạc đi", tool_call("stop_music"), state)
    assert r.reply.text == "Mình tắt nhạc rồi nha." and r.reply.action == "idle"
    assert [c["cmd"] for c in r.reply.commands] == ["stop_music"]
    r, _ = play(tmp_path, "nhỏ tiếng xuống", tool_call("set_volume", level=0.4))
    assert r.reply.text == "Mình chỉnh âm lượng thành 40 phần trăm rồi nha."
    assert r.reply.commands == [{"cmd": "set_volume", "level": 0.4}]
