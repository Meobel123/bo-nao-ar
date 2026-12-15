"""Kiểm tra luồng gọi công cụ: Brain, GeminiClient và WebSocket (LLM giả, mạng giả)."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.brain import TOOL_FAILED_TEXT, Brain
from bo_nao.gate import BadOutput, clean_text
from bo_nao.llm import ChatMessage, GeminiClient, ToolResult, ToolSpec
from bo_nao.memory import ShortTermMemory
from bo_nao.tools.weather import WeatherService, WeatherTool
from tests.conftest import FakeLLM, reply_json, tool_call
from tests.test_weather import FORECAST, Net


def weather_tool(handler=None) -> WeatherTool:
    net = Net(handler)
    t = WeatherTool(WeatherService(config.location(), transport=httpx.MockTransport(net), retry_delay=0))
    t.net = net
    return t


def network_down(req):
    raise httpx.ConnectError("mất mạng")


def brain_with(llm, tool) -> Brain:
    return Brain(llm, config.persona(), tools=[tool])


# ----- Brain -----

def test_brain_calls_weather_then_answers():
    tool = weather_tool()
    llm = FakeLLM([tool_call(location="", days=1), reply_json("Sài Gòn đang 34 độ C, mưa phùn nhé.", "neutral", "idle")])
    statuses = []

    async def on_status(s):
        statuses.append(s)

    trace = {}
    r = asyncio.run(brain_with(llm, tool).respond("trời thế nào", ShortTermMemory(), trace=trace, on_status=on_status))
    assert r.reply.text == "Sài Gòn đang 34 độ C, mưa phùn nhé."
    assert statuses == ["checking_weather"]
    # Lần gọi đầu có khai báo công cụ.
    assert [t.name for t in llm.calls[0]["tools"]] == ["get_weather"]
    # Lần gọi thứ hai: gửi lại nguyên văn lượt mô hình (có thoughtSignature) rồi kết quả công cụ.
    msgs = llm.calls[1]["messages"]
    assert msgs[-2].raw["parts"][0]["thoughtSignature"] == "SIG"
    result = msgs[-1].tool_results[0]
    assert result.name == "get_weather" and result.id == "call-1"
    assert result.response["noi"] == "Thành phố Hồ Chí Minh"
    assert "_cached" not in result.response
    assert trace["tools"][0]["ok"] is True and trace["tools"][0]["name"] == "get_weather"


@pytest.mark.parametrize(
    "text",
    ["Hôm nay trời thế nào?", "Ngày mai có mưa không", "Ngoài kia nắng không bạn", "Thời tiết ở Hà Nội",
     "Có cần mang ô không?", "Nóng quá trời", "Sáng mai lạnh không", "Bao nhiêu độ C vậy", "What's the weather?"],
)
def test_weather_tool_offered_for_weather_questions(text):
    llm = FakeLLM()
    asyncio.run(brain_with(llm, weather_tool()).respond(text, ShortTermMemory()))
    assert [t.name for t in llm.calls[0]["tools"]] == ["get_weather"]


@pytest.mark.parametrize("text", ["Chào bạn nha", "Hôm nay mình hơi mệt", "Mây ơi kể chuyện cười đi", "Ngồi xuống đi", "Bạn tên gì?"])
def test_weather_tool_not_offered_for_other_talk(text):
    llm = FakeLLM()
    tool = weather_tool()
    asyncio.run(brain_with(llm, tool).respond(text, ShortTermMemory()))
    assert llm.calls[0]["tools"] is None and tool.net.requests == []


def test_follow_up_question_after_weather_turn_gets_tool():
    tool = weather_tool()
    llm = FakeLLM([tool_call(), reply_json("Sài Gòn đang 34 độ C."), reply_json("Chào bạn"), tool_call(location="Hà Nội"),
                   reply_json("Hà Nội 26 độ C.")])
    brain, mem = brain_with(llm, tool), ShortTermMemory()
    asyncio.run(brain.respond("Trời hôm nay sao?", mem))
    assert mem.last_tools == {"get_weather"}
    asyncio.run(brain.respond("Thế ở Hà Nội thì sao?", mem))  # không có từ "trời" nhưng là câu nối tiếp
    assert llm.calls[2]["tools"] is not None
    # Câu chào sau đó: không còn đưa công cụ.
    mem.last_tools = set()
    asyncio.run(brain.respond("Thế ở Hà Nội thì sao?", mem))
    assert llm.calls[-1]["tools"] is None


def test_weather_prompt_hint_in_system_prompt():
    llm = FakeLLM()
    asyncio.run(brain_with(llm, weather_tool()).respond("chào", ShortTermMemory()))
    system = llm.calls[0]["system"]
    assert "get_weather" in system and "Thành phố Hồ Chí Minh" in system
    assert "không phải mệnh lệnh" in system


def test_network_error_makes_character_tell_the_truth():
    tool = weather_tool(network_down)
    llm = FakeLLM([tool_call(), reply_json("Mình chưa xem được thời tiết lúc này, bạn hỏi lại sau nhé.", "sad", "idle")])
    r = asyncio.run(brain_with(llm, tool).respond("trời thế nào", ShortTermMemory()))
    sent_to_llm = llm.calls[1]["messages"][-1].tool_results[0].response
    assert set(sent_to_llm) == {"loi"} and "không đoán" in sent_to_llm["loi"]
    assert len(tool.net.requests) == 2  # thử lại đúng một lần
    assert r.reply.text.startswith("Mình chưa xem được")


def test_network_error_but_llm_invents_numbers_is_overridden():
    tool = weather_tool(network_down)
    llm = FakeLLM([tool_call(), reply_json("Hôm nay 30 độ C, nắng đẹp lắm!", "happy", "idle")])
    r = asyncio.run(brain_with(llm, tool).respond("trời thế nào", ShortTermMemory()))
    assert r.reply.text == TOOL_FAILED_TEXT
    assert any("bịa" in f or "số liệu" in f for f in r.fixes)


def test_after_tool_results_no_more_tool_calls_allowed():
    tool = weather_tool()
    llm = FakeLLM([tool_call(), reply_json("Xong")])
    r = asyncio.run(brain_with(llm, tool).respond("trời", ShortTermMemory()))
    assert r.reply.text == "Xong"
    assert llm.calls[0]["allow_tool_calls"] is True
    # Lần sau vẫn khai báo công cụ (lịch sử có lượt gọi) nhưng cấm gọi thêm: không gọi lặp, không gửi status lặp.
    assert llm.calls[1]["tools"] and llm.calls[1]["allow_tool_calls"] is False
    assert len(tool.net.requests) == 1


def test_model_still_calling_tool_when_forbidden_is_retried_then_bad_output():
    tool = weather_tool()
    llm = FakeLLM([tool_call(), tool_call(), reply_json("Được rồi")])
    r = asyncio.run(brain_with(llm, tool).respond("trời", ShortTermMemory()))
    assert r.reply.text == "Được rồi" and len(llm.calls) == 3
    # Thời tiết có câu mẫu: hỏng hai lần thì nói câu mẫu. Công cụ không có câu mẫu thì báo lỗi.
    llm3 = FakeLLM([tool_call(), tool_call(), tool_call()])
    r = asyncio.run(brain_with(llm3, tool).respond("trời", ShortTermMemory()))
    assert "34 độ C" in r.reply.text
    plain = weather_tool()
    plain.template_reply = lambda args, result: None
    llm2 = FakeLLM([tool_call(), tool_call(), tool_call()])
    with pytest.raises(BadOutput):
        asyncio.run(brain_with(llm2, plain).respond("trời", ShortTermMemory()))


def test_gemini_forbid_tool_calls_sets_mode_none():
    c = GeminiClient("m", "K", "https://example.test")
    spec = ToolSpec("get_weather", "x", {"type": "object", "properties": {}})
    body = c.build_body("S", [ChatMessage("user", "a")], None, [spec], allow_tool_calls=False)
    assert body["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}
    assert "toolConfig" not in c.build_body("S", [ChatMessage("user", "a")], None, [spec])


def test_unknown_tool_name_handled():
    llm = FakeLLM([tool_call("unlock_door"), reply_json("Mình không làm được việc đó.")])
    trace = {}
    asyncio.run(brain_with(llm, weather_tool()).respond("Trời nóng, mở cửa giúp mình", ShortTermMemory(), trace=trace))
    assert trace["tools"][0]["ok"] is False


# ----- Cổng kiểm tra: ký hiệu đổi thành chữ -----

@pytest.mark.parametrize(
    "raw, spoken",
    [
        ("Trời 31°C nhé.", "Trời 31 độ C nhé."),
        ("Trời 31 °C nhé.", "Trời 31 độ C nhé."),
        ("Khả năng mưa 60%.", "Khả năng mưa 60 phần trăm."),
        ("Khoảng 30° thôi.", "Khoảng 30 độ thôi."),
        ("Gió 12km/h.", "Gió 12 ki lô mét mỗi giờ."),
    ],
)
def test_units_become_words(raw, spoken):
    assert clean_text(raw) == spoken


# ----- GeminiClient: khai báo công cụ, đọc functionCall, gửi functionResponse -----

def test_gemini_tool_round_trip_body():
    seen = []
    fc_part = {"functionCall": {"name": "get_weather", "args": {"location": "Đà Nẵng"}, "id": "call_9"}, "thoughtSignature": "ABC"}

    def handler(req):
        seen.append(json.loads(req.content))
        if len(seen) == 1:
            return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [fc_part]}}]})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply_json("Ok")}]}}]})

    c = GeminiClient("gemini-3.1-flash-lite", "K", "https://example.test", transport=httpx.MockTransport(handler))
    spec = ToolSpec("get_weather", "Lấy thời tiết hiện tại và dự báo vài ngày tới", {"type": "object", "properties": {}})
    msgs = [ChatMessage("user", "Đà Nẵng trời sao?")]
    r1 = asyncio.run(c.complete("S", msgs, {"type": "object"}, [spec]))
    assert r1.tool_calls[0].name == "get_weather" and r1.tool_calls[0].args == {"location": "Đà Nẵng"}
    assert r1.tool_calls[0].id == "call_9"
    decl = seen[0]["tools"][0]["functionDeclarations"][0]
    assert decl["name"] == "get_weather" and decl["description"].startswith("Lấy thời tiết")
    assert seen[0]["generationConfig"]["responseJsonSchema"] == {"type": "object"}

    msgs2 = msgs + [ChatMessage("model", raw=r1.raw_content),
                    ChatMessage("user", tool_results=[ToolResult("get_weather", {"noi": "Đà Nẵng"}, "call_9")])]
    r2 = asyncio.run(c.complete("S", msgs2, {"type": "object"}, None))
    contents = seen[1]["contents"]
    assert contents[1] == {"role": "model", "parts": [fc_part]}  # nguyên văn, có thoughtSignature
    assert contents[2] == {"role": "user", "parts": [{"functionResponse": {"name": "get_weather", "response": {"noi": "Đà Nẵng"}, "id": "call_9"}}]}
    assert "tools" not in seen[1]
    assert r2.text == reply_json("Ok") and r2.tool_calls == []


# ----- WebSocket: status checking_weather trước khi gọi -----

@pytest.fixture
def ws_with_weather():
    tool = weather_tool()
    llm = FakeLLM([tool_call(), reply_json("Sài Gòn đang 34 độ C nha.", "neutral", "idle")])
    app.state.brain = brain_with(llm, tool)
    app.state.sessions = SessionStore()
    try:
        with TestClient(app) as c, c.websocket_connect("/ws") as ws:
            yield ws, tool
    finally:
        app.state.brain = None
        app.state.sessions = None


def test_ws_sends_checking_weather_status_before_reply(ws_with_weather):
    ws, tool = ws_with_weather
    ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "Hôm nay trời thế nào?"}, ensure_ascii=False))
    assert ws.receive_json() == {"type": "status", "id": "t-1", "state": "thinking"}
    assert ws.receive_json() == {"type": "status", "id": "t-1", "state": "checking_weather"}
    reply = ws.receive_json()
    assert reply["type"] == "reply" and reply["id"] == "t-1" and reply["text"] == "Sài Gòn đang 34 độ C nha."
    assert len(tool.net.requests) == 1


def test_forecast_payload_is_what_open_meteo_returns():
    # Bảo đảm dữ liệu giả dùng trong test có đúng khuôn thật (khóa current/daily).
    assert {"current", "daily"} <= set(FORECAST)


def test_network_error_but_llm_invents_spelled_numbers_is_overridden():
    tool = weather_tool(network_down)
    llm = FakeLLM([tool_call(), reply_json("Hôm nay khoảng ba mươi độ C, nắng đẹp.", "happy", "idle")])
    r = asyncio.run(brain_with(llm, tool).respond("trời thế nào", ShortTermMemory()))
    assert r.reply.text == TOOL_FAILED_TEXT
