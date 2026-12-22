"""Câu trả lời thời tiết theo mẫu: đã có số liệu mà LLM không kịp viết câu trả lời (LLM giả, mạng giả)."""

import asyncio
import time

import httpx
import pytest

from bo_nao import brain as brain_mod
from bo_nao.llm import LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.state import DANCES, CharacterState
from bo_nao.tools.music import PlayMusicTool, SetVolumeTool, StopMusicTool
from bo_nao.tools.weather import guess_place, template_text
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
    assert template_text(DATA, 1) == ("Hà Nội bây giờ mưa phùn vừa, 17 độ C. Hôm nay 16 đến 18 độ C, "
                                      "dễ mưa, nhớ mang ô nhé.")
    assert template_text(DATA, 2) == "Ở Hà Nội, ngày mai có mây rải rác, âm 2 đến 20 độ C, khả năng mưa 10 phần trăm."
    assert template_text(DATA, 3) == ("Ở Hà Nội, ngày mai có mây rải rác, âm 2 đến 20 độ C; "
                                      "ngày kia mưa to, 15 đến 19 độ C.")
    assert all(len(template_text(DATA, d)) <= 100 for d in (1, 2, 3))  # ngắn để kịp tạo giọng đọc


def test_place_name_is_short_and_readable():
    assert template_text({**DATA, "noi": "\u00d0à Lạt, Lam Dong, Việt Nam"}, 2).startswith("Ở Đà Lạt, ngày mai")


def test_text_missing_data():
    assert template_text({"noi": "Huế"}, 1) is None
    assert template_text({k: v for k, v in DATA.items() if k != "ngay_kia"}, 3) is None
    no_now = template_text({**DATA, "bay_gio": {"troi": "không rõ tình trạng trời"}}, 1)
    assert no_now == "Ở Hà Nội, hôm nay mưa phùn vừa, 16 đến 18 độ C, dễ mưa, nhớ mang ô nhé."


def test_slow_second_call_uses_template_and_leaves_time_for_voice():
    start = time.monotonic()
    r, trace = ask(FakeLLM([tool_call(days=1), 30]), seconds_left=brain_mod.TEMPLATE_RESERVE_SECONDS + 0.2)
    assert time.monotonic() - start < 1
    assert r.reply.text.startswith("Thành phố Hồ Chí Minh bây giờ mưa phùn vừa, 34 độ C.")
    assert "26 đến 36 độ C" in r.reply.text and r.reply.commands == []
    assert trace["template"] is True and trace["llm_calls"][1]["error"] == "cancelled"
    assert any("câu mẫu" in f for f in r.fixes)


@pytest.mark.parametrize("second", [[LLMError("bad_response", "quá tải", 503)], ["hỏng", "vẫn hỏng"]])
def test_failed_second_call_uses_template(second):
    r, trace = ask(FakeLLM([tool_call(days=1), *second]))
    assert "34 độ C" in r.reply.text and trace["template"] is True


def test_template_ready_does_not_wait_for_retries(monkeypatch):
    monkeypatch.setattr(brain_mod, "TEMPLATE_WAIT_SECONDS", 0.2)
    start = time.monotonic()
    r, trace = ask(FakeLLM([tool_call(days=1), 30]), seconds_left=20)
    assert trace["template"] is True and time.monotonic() - start < 1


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
    assert r.reply.action is None  # giữ nguyên đang ngồi


# ----- Lấy thời tiết sẵn trong lúc chờ LLM -----

@pytest.mark.parametrize("text, place", [
    ("Thời tiết ở Đà Lạt thì sao bạn?", "Đà Lạt"), ("Thời tiết ở Hà Nội", "Hà Nội"), ("Thời tiết Huế thế nào", "Huế"),
    ("Còn Thành phố Vinh thì sao?", "Vinh"), ("Thời tiết hôm nay thế nào?", None), ("Trời ơi nóng quá", None),
    ("Ở nhà mình trời mưa", None),
])
def test_guess_place(text, place):
    assert guess_place(text) == place


def slow_net(seconds):
    from tests.test_weather import Net

    async def handler(req):
        await asyncio.sleep(seconds)
        return Net.ok(req)

    return handler


class SlowFirst(FakeLLM):
    """Lần gọi đầu mất 0,3 giây rồi đòi xem thời tiết."""

    async def complete(self, *a, **k):
        if not self.calls:
            await asyncio.sleep(0.3)
        return await super().complete(*a, **k)


def make_slow_tool(seconds):
    import httpx as h

    from bo_nao import config
    from bo_nao.tools.weather import WeatherService, WeatherTool

    seen = []
    inner = slow_net(seconds)

    async def handler(req):
        seen.append(req)
        return await inner(req)

    return WeatherTool(WeatherService(config.location(), transport=h.MockTransport(handler), retry_delay=0)), seen


def test_weather_fetched_while_waiting_for_model():
    tool, seen = make_slow_tool(0.2)
    _, trace = ask(SlowFirst([tool_call(days=1), reply_json("Nóng nha.")]), tool)
    assert trace["tools"][0]["seconds"] < 0.1 and len(seen) == 1  # đã có sẵn, không gọi mạng lần nữa


def test_wrong_guess_still_gets_the_right_place():
    tool, seen = make_slow_tool(0)
    r, trace = ask(FakeLLM([tool_call(location="Hà Nội", days=1), LLMError("timeout", "chậm")]), tool)
    assert r.reply.text.startswith("Hà Nội bây giờ")  # đoán nơi mặc định, LLM hỏi Hà Nội


# ----- Nhạc -----

SLOW = LLMError("timeout", "chậm")


def play(tmp_path, text, call, state=None, **kw):
    state = state or CharacterState()
    return respond(music_brain(tmp_path, FakeLLM([call, SLOW]), **kw), text, state), state


def test_play_music_template_still_plays_and_dances(tmp_path):
    r, _ = play(tmp_path, "bật bài Mưa Hồng đi", tool_call("play_music", query="Mưa Hồng"))
    assert r.reply.text == "Mình bật bài Mưa Hồng của Trịnh Công Sơn cho bạn nghe nha."
    assert [c["cmd"] for c in r.reply.commands] == ["play_music"]
    assert r.reply.action in DANCES


def test_play_music_template_without_artist():
    song = {"da_bat": {"ten_bai": "Mưa", "tac_gia": "Không rõ tác giả"}}
    assert PlayMusicTool(None).template_reply({}, song) == "Mình bật bài Mưa cho bạn nghe nha."


def test_play_music_not_found_template_is_honest(tmp_path):
    r, _ = play(tmp_path, "bật nhạc bài xyz", tool_call("play_music", query="xyzxyz"),
                handler=lambda req: httpx.Response(500))
    assert "chưa bật được" in r.reply.text and r.reply.commands == []
    assert r.reply.action is None


def test_stop_and_volume_templates(tmp_path):
    state = CharacterState()
    state.apply("dance_graceful", [{"cmd": "play_music", "url": "http://x/a.mp3", "title": "A", "artist": "B", "license": "C"}])
    r, _ = play(tmp_path, "tắt nhạc đi", tool_call("stop_music"), state)
    assert r.reply.text == "Mình tắt nhạc rồi nha." and r.reply.action == "idle"
    assert [c["cmd"] for c in r.reply.commands] == ["stop_music"]
    r, _ = play(tmp_path, "nhỏ tiếng xuống", tool_call("set_volume", level=0.4))
    assert r.reply.text == "Mình chỉnh âm lượng thành 40 phần trăm rồi nha."
    assert r.reply.commands == [{"cmd": "set_volume", "level": 0.4}]


# ----- Lỗi thật ngày 2026-12-21: trả lời lạc đề khi Gemini quá tải -----

@pytest.mark.parametrize("text", ["làm sao để bỏ một con voi vào tủ lạnh", "vì sao trời mưa", "Mưa là gì?"])
def test_weather_template_never_answers_knowledge_question(text):
    """AI gọi nhầm công cụ thời tiết rồi quá tải: báo lỗi, không đọc thời tiết."""
    brain = brain_with(FakeLLM([tool_call(days=1), LLMError("bad_response", "quá tải", 503)]), weather_tool())
    with pytest.raises(LLMError):
        asyncio.run(brain.respond(text, ShortTermMemory()))


@pytest.mark.parametrize("text, asks", [
    ("bỏ con voi vào tủ lạnh", False), ("trời ơi mệt quá", False), ("mặt trời to cỡ nào", False), ("sếp mình nóng tính", False),
    ("hôm nay trời thế nào", True), ("có lạnh không", True), ("mai mưa không", True), ("Hà Nội nóng không", True), ("mang áo mưa không?", True),
])
def test_weather_offered_only_for_weather(text, asks):
    assert weather_tool().wanted(text) is asks


@pytest.mark.parametrize("text, volume, stop", [
    ("hôm nay mình buồn", False, False), ("mình thầm thích bạn ấy", False, False), ("đi xem phim không", False, False),
    ("ồn quá", True, False), ("nhỏ nhạc xuống chút", True, True), ("im đi", False, True), ("cho to lên", True, False),
])
def test_music_tools_match_whole_words(text, volume, stop):
    assert SetVolumeTool().wanted(text) is volume and StopMusicTool().wanted(text) is stop


# ----- Lỗi thật ngày 2026-12-21: AI hứa suông mà không gọi công cụ -----

def test_promise_without_tool_is_nudged_once():
    """"Để mình xem thời tiết đã nhé" rồi thôi: server nhắc, AI xem thật."""
    llm = FakeLLM([reply_json("Để mình xem thời tiết đã nhé."), tool_call(days=2), reply_json("Mai có mưa, mang dù nha.")])
    trace = {}
    r = asyncio.run(brain_with(llm, weather_tool()).respond("ngày mai nên đem dù hay đem nón ra đường", ShortTermMemory(), trace=trace))
    assert r.reply.text == "Mai có mưa, mang dù nha."
    assert [t["name"] for t in trace["tools"]] == ["get_weather"] and trace["llm_calls"][0]["nudge"] == "get_weather"


def test_promise_twice_becomes_honest_reply():
    llm = FakeLLM([reply_json("Để mình xem đã nhé."), reply_json("Mình đang xem nè.")])
    r = asyncio.run(brain_with(llm, weather_tool()).respond("mai có mưa không", ShortTermMemory()))
    assert "chưa xem được" in r.reply.text


@pytest.mark.parametrize("text, must", [
    ("ngay mai nên đem dù hay đem nón ra đường", True), ("vậy thời tiết ngày mai thế nào", True), ("mai có mưa không", True),
    ("có cần mang ô không", True), ("tại sao nắng vàng mà trời lại xanh", False), ("bạn thích thời tiết thế nào", False),
    ("hôm qua có mưa không", False), ("thời tiết đẹp ghê", False), ("mình quên mang dù rồi", False), ("mang ô tô đi rửa không", False),
])
def test_weather_must_run(text, must):
    assert weather_tool().must_run(text) is must


@pytest.mark.parametrize("text, must", [
    ("chơi nhạc jazz thư giãn đi bạn", True), ("Mây ơi, bật nhạc đi", True), ("cho mình nghe nhạc nhẹ", True), ("mở bài Lạc Trôi", True),
    # Lỗi thật ngày 2026-12-22: AI nói "mình đổi ngay đây" mà không bật, bài cũ cứ phát tiếp.
    ("đổi sang nhạc jazz đi", True), ("đổi sang jazz đi", True), ("chơi jazz đi", True), ("bật hip hop đi", True), ("mở hip-hop đi", True),
    ("mình muốn nghe jazz", True), ("nhạc thư giãn đi", True), ("jazz đi", True), ("Bật nhạc jazz được không?", True),
    ("chuyển qua nhạc nhẹ nhàng", True), ("nghe thư giãn ghê", False), ("nhẹ nhàng thôi mà", False), ("chơi vui quá", False),
    ("đổi chủ đề đi", False), ("nhạc rock ồn quá", False),
    ("chơi bài với mình đi", False), ("đừng bật nhạc", False), ("bạn thích nghe nhạc gì", False), ("mở nhạc nhỏ lại", False),
    ("bài này hay ghê", False), ("hôm qua mình chơi nhạc với bạn bè", False),
])
def test_music_must_run(text, must):
    assert PlayMusicTool(None).must_run(text) is must


@pytest.mark.parametrize("text", ["ngay mai nên đem dù hay đem nón ra đường", "có nên đội mũ không"])
def test_carry_words_offer_weather(text):
    assert weather_tool().wanted(text)


@pytest.mark.parametrize("text", ["mặc dù mệt nhưng vui", "mang ô tô đi rửa", "đội mũ bảo hiểm vào"])
def test_similar_words_do_not_offer_weather(text):
    assert not weather_tool().wanted(text)
