"""Kiểm tra tự đổi sang mô hình dự phòng (mạng giả, không gọi Gemini thật)."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.contract import CONTRACT
from bo_nao.llm import ChatMessage, FallbackLLMClient, GeminiClient, LLMError, make_llm_client, should_fall_back
from tests.test_llm import ok_response

MSG = [ChatMessage("user", "Chào bạn")]


class Net:
    """Máy chủ Gemini giả: trả lời theo tên mô hình trong đường dẫn, đếm số lần gọi mỗi mô hình."""

    def __init__(self, **by_model):
        self.by_model = by_model  # tên mô hình → hàm (req) -> Response, hoặc mã HTTP
        self.calls: list[str] = []

    async def __call__(self, req: httpx.Request):
        model = req.url.path.split("/models/")[1].split(":")[0]
        self.calls.append(model)
        h = self.by_model.get(model, 200)
        if callable(h):
            r = h(req)
            return await r if asyncio.iscoroutine(r) else r
        if h == 200:
            return ok_response(json.dumps({"text": f"Mình là {model}", "action": "idle"}))
        return httpx.Response(h, json={"error": {"code": h, "message": "giả"}})


def gem(model, net, retries=0):
    return GeminiClient(model, "KHOA-GIA", "https://example.test/v1beta", rate_limit_retries=retries,
                        transport=httpx.MockTransport(net))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pair(net, switch_after=6.5, clock=None):
    return FallbackLLMClient(gem("chinh", net), gem("du-phong", net, retries=2), switch_after_seconds=switch_after,
                             cooldown_seconds=300, clock=clock or Clock())


def run(coro):
    return asyncio.run(coro)


def test_primary_ok_uses_primary_only():
    net = Net()
    r = run(pair(net).complete("s", MSG))
    assert r.model == "chinh" and net.calls == ["chinh"]


@pytest.mark.parametrize("status", [429, 500, 503])
def test_rate_limit_or_overload_switches_to_fallback(status):
    net = Net(chinh=status)
    r = run(pair(net).complete("s", MSG))
    assert r.model == "du-phong" and "du-phong" in r.text
    assert net.calls == ["chinh", "du-phong"]  # không ngồi chờ thử lại mô hình chính


def test_slow_primary_switches_after_limit():
    async def slow(req):
        await asyncio.sleep(1)
        return ok_response()

    net = Net(chinh=slow)
    start = asyncio.run(_timed(pair(net, switch_after=0.1).complete("s", MSG)))
    r, seconds = start
    assert r.model == "du-phong" and seconds < 0.8


async def _timed(coro):
    loop = asyncio.get_running_loop()
    t = loop.time()
    r = await coro
    return r, loop.time() - t


@pytest.mark.parametrize("status", [400, 403, 404])
def test_our_own_errors_do_not_switch(status):
    net = Net(chinh=status)
    with pytest.raises(LLMError) as e:
        run(pair(net).complete("s", MSG))
    assert e.value.kind == "bad_response" and e.value.status == status and net.calls == ["chinh"]


def test_offline_does_not_switch():
    def down(req):
        raise httpx.ConnectError("mất mạng")

    net = Net(chinh=down, **{"du-phong": down})
    with pytest.raises(LLMError) as e:
        run(pair(net).complete("s", MSG))
    assert e.value.kind == "offline" and net.calls == ["chinh"]


def test_missing_key_does_not_switch():
    net = Net()
    c = FallbackLLMClient(GeminiClient("chinh", "", "https://example.test/v1beta", transport=httpx.MockTransport(net)),
                          gem("du-phong", net))
    with pytest.raises(LLMError) as e:
        run(c.complete("s", MSG))
    assert e.value.kind == "config" and net.calls == []


def test_fallback_also_failing_raises_its_error():
    net = Net(chinh=503, **{"du-phong": 503})
    with pytest.raises(LLMError) as e:
        run(pair(net).complete("s", MSG))
    assert e.value.status == 503 and net.calls == ["chinh", "du-phong"]


def test_cooldown_then_primary_again():
    clock = Clock()
    net = Net(chinh=429)
    c = pair(net, clock=clock)
    run(c.complete("s", MSG))
    net.by_model["chinh"] = 200  # mô hình chính đã hết bị chặn, nhưng chưa hết 5 phút
    clock.t += 200
    assert run(c.complete("s", MSG)).model == "du-phong"
    assert net.calls == ["chinh", "du-phong", "du-phong"]  # không hỏi lại mô hình chính trong lúc chờ
    clock.t += 101
    assert run(c.complete("s", MSG)).model == "chinh"


def test_fallback_overloaded_during_cooldown_tries_primary():
    """Lỗi gặp thật trên Windows ngày 2026-12-15: đang dùng dự phòng thì dự phòng báo 503."""
    net = Net(chinh=503)
    c = pair(net)
    run(c.complete("s", MSG))
    net.by_model.update({"chinh": 200, "du-phong": 503})
    net.calls.clear()
    assert run(c.complete("s", MSG)).model == "chinh"
    assert net.calls == ["du-phong", "chinh"]
    assert not c.primary_blocked()
    net.calls.clear()
    assert run(c.complete("s", MSG)).model == "chinh" and net.calls == ["chinh"]  # dùng lại mô hình chính luôn


def test_slow_fallback_during_cooldown_tries_primary():
    async def slow(req):
        await asyncio.sleep(1)
        return ok_response()

    net = Net(chinh=503)
    c = pair(net, switch_after=0.1)
    run(c.complete("s", MSG))
    net.by_model.update({"chinh": 200, "du-phong": slow})
    r, seconds = run(_timed(c.complete("s", MSG)))
    assert r.model == "chinh" and seconds < 0.8


def test_both_down_during_cooldown_raises_and_stays_on_fallback():
    net = Net(chinh=503)
    c = pair(net)
    run(c.complete("s", MSG))
    net.by_model["du-phong"] = 503
    net.calls.clear()
    with pytest.raises(LLMError) as e:
        run(c.complete("s", MSG))
    assert e.value.status == 503 and net.calls == ["du-phong", "chinh"] and c.primary_blocked()


def after(seconds, model):
    async def h(req):
        await asyncio.sleep(seconds)
        return ok_response(json.dumps({"text": model, "action": "idle"}))

    return h


def test_slow_primary_still_wins_if_it_answers_first():
    """Hỏi thêm dự phòng nhưng không bỏ mô hình chính: ai xong trước thì dùng."""
    net = Net(chinh=after(0.2, "chinh"), **{"du-phong": after(2, "du-phong")})
    c = pair(net, switch_after=0.05)
    r, seconds = run(_timed(c.complete("s", MSG)))
    assert r.model == "chinh" and seconds < 1 and net.calls == ["chinh", "du-phong"]
    assert not c.primary_blocked()


def test_fallback_error_keeps_waiting_for_slow_primary():
    net = Net(chinh=after(0.3, "chinh"), **{"du-phong": 503})
    assert run(pair(net, switch_after=0.05).complete("s", MSG)).model == "chinh"


def test_cancelled_turn_cancels_both_calls():
    ended = []

    async def hang(req):
        try:
            await asyncio.sleep(30)
        finally:
            ended.append(req.url.path.split("/models/")[1].split(":")[0])

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(pair(Net(chinh=hang, **{"du-phong": hang}), switch_after=0.05).complete("s", MSG), 0.2)

    run(go())
    assert sorted(ended) == ["chinh", "du-phong"]


def flaky(*codes):
    """Trả lần lượt từng mã HTTP, hết thì trả lời được."""
    left = list(codes)
    return lambda req: httpx.Response(left.pop(0), json={}) if left else ok_response()


def retrying(net, **kw):
    return FallbackLLMClient(gem("chinh", net), gem("du-phong", net), switch_after_seconds=0.5,
                             retry_for_seconds=kw.pop("retry_for_seconds", 5), retry_pause_seconds=0.02, **kw)


def test_both_overloaded_then_recovered_is_asked_again():
    """Lỗi thật 2026-12-21: cả hai báo 503 sau 2 giây là lượt hỏng luôn dù còn hơn 10 giây."""
    net = Net(chinh=flaky(503, 503), **{"du-phong": 503})
    assert run(retrying(net).complete("s", MSG)).model == "chinh"
    assert net.calls.count("chinh") == 3


def test_retries_are_limited():
    net = Net(chinh=503, **{"du-phong": 503})
    with pytest.raises(LLMError) as e:
        run(retrying(net).complete("s", MSG))
    assert e.value.status == 503 and net.calls.count("chinh") == net.calls.count("du-phong") == 3


def test_no_retry_after_window_or_for_quota():
    net = Net(chinh=503, **{"du-phong": 503})
    with pytest.raises(LLMError):
        run(retrying(net, retry_for_seconds=0.01).complete("s", MSG))
    assert net.calls == ["chinh", "du-phong"]
    net = Net(chinh=429, **{"du-phong": 429})  # hết lượt: hỏi lại chỉ tốn thêm lượt
    with pytest.raises(LLMError):
        run(retrying(net).complete("s", MSG))
    assert net.calls == ["chinh", "du-phong"]


def test_retry_while_other_model_hangs():
    """Lượt t-010 thật: một mô hình treo, mô hình kia báo 503 rồi hồi phục."""
    net = Net(chinh=after(5, "chinh"), **{"du-phong": flaky(503)})
    r, seconds = run(_timed(retrying(net).complete("s", MSG)))
    assert r.model == "du-phong" and seconds < 1.5


def test_should_fall_back_rules():
    assert should_fall_back(LLMError("rate_limited", "x", 429))
    assert should_fall_back(LLMError("timeout", "x"))
    assert should_fall_back(LLMError("bad_response", "x", 503))
    assert not should_fall_back(LLMError("bad_response", "x", 403))
    assert not should_fall_back(LLMError("bad_response", "không đọc được"))  # không có mã HTTP
    assert not should_fall_back(LLMError("offline", "x"))
    assert not should_fall_back(LLMError("config", "x"))


def test_make_llm_client_reads_fallback_from_config(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "x")
    cfg = config.settings()["llm"]
    c = make_llm_client(cfg)
    assert isinstance(c, FallbackLLMClient)
    assert c.primary.model == cfg["model"] and c.fallback.model == cfg["fallback_model"]
    assert c.primary.rate_limit_retries == 0 and c.fallback.rate_limit_retries == cfg["rate_limit_retries"]
    assert c.switch_after_seconds == cfg["switch_after_seconds"] < 15
    assert c.retry_for_seconds == cfg["retry_for_seconds"] < CONTRACT["limits"]["reply_timeout_seconds"]
    assert isinstance(make_llm_client({**cfg, "fallback_model": ""}), GeminiClient)
    assert isinstance(make_llm_client({**cfg, "fallback_model": None}), GeminiClient)
    assert isinstance(make_llm_client({**cfg, "fallback_model": cfg["model"]}), GeminiClient)


def test_turn_log_records_which_model_answered(make_brain):
    from tests.test_websocket import last_turn_record

    net = Net(chinh=503)
    app.state.brain = make_brain(pair(net))
    app.state.sessions = SessionStore()
    try:
        with TestClient(app) as client, client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "user_text", "id": "m1", "text": "Chào bạn"}))
            assert ws.receive_json()["type"] == "status"
            reply = ws.receive_json()
    finally:
        app.state.brain = None
        app.state.sessions = None
    assert reply["type"] == "reply" and reply["text"] == "Mình là du-phong"
    assert set(reply) == {"type", "id", "text", "commands"}  # LLM chọn idle lúc đang đứng: không gửi action
    assert last_turn_record()["llm_calls"][-1]["model"] == "du-phong"
