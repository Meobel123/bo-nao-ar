"""Kiểm tra công cụ thời tiết: bảng mã WMO, tóm tắt, bộ nhớ tạm, lỗi mạng (mạng giả, không gọi Open-Meteo thật)."""

import asyncio
import json
import re
import unicodedata

import httpx
import pytest

from bo_nao import config
from bo_nao.tools.weather import (
    UNKNOWN_WEATHER,
    WMO_VI,
    Place,
    WeatherService,
    WeatherTool,
    degrees,
    describe_wmo,
    percent,
)

# Danh sách mã trên trang tài liệu Open-Meteo (mục WMO Weather interpretation codes).
DOC_CODES = [0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
             80, 81, 82, 85, 86, 95, 96, 97, 99]

FORECAST = {
    "current": {"temperature_2m": 33.9, "apparent_temperature": 36.1, "relative_humidity_2m": 45,
                "precipitation": 0.1, "precipitation_probability": 51, "weather_code": 53, "wind_speed_10m": 12.9},
    "daily": {"time": ["2026-12-13", "2026-12-14", "2026-12-15"], "weather_code": [53, 80, 0],
              "temperature_2m_max": [36.1, 35.0, 33.2], "temperature_2m_min": [25.6, 25.1, -0.4],
              "precipitation_probability_max": [80, 60, 5]},
}
GEO_HANOI = {"results": [
    {"name": "Hà Nội", "admin1": "Hanoi", "country": "Việt Nam", "latitude": 21.0245, "longitude": 105.84117, "timezone": "Asia/Bangkok"},
    {"name": "Hà Nội", "admin1": "Ninh Binh", "country": "Việt Nam", "latitude": 20.47, "longitude": 106.02, "timezone": "Asia/Bangkok"},
]}


def run(coro):
    return asyncio.run(coro)


class Net:
    """Mạng giả: ghi lại các yêu cầu, trả lời theo hàm handler."""

    def __init__(self, handler=None):
        self.requests: list[httpx.Request] = []
        self.handler = handler or self.ok

    @staticmethod
    def ok(req):
        if "geocoding" in req.url.host:
            name = req.url.params["name"]
            return httpx.Response(200, json=GEO_HANOI if "Hà Nội" in name else {"generationtime_ms": 0.1})
        return httpx.Response(200, json=FORECAST)

    def __call__(self, req):
        self.requests.append(req)
        return self.handler(req)


def service(net, clock=None) -> WeatherService:
    kw = {"clock": clock} if clock else {}
    return WeatherService(config.location(), transport=httpx.MockTransport(net), retry_delay=0, **kw)


# ----- Bảng mã thời tiết WMO -----

def test_wmo_table_covers_every_code_in_docs():
    assert sorted(WMO_VI) == DOC_CODES


@pytest.mark.parametrize("code", DOC_CODES)
def test_wmo_descriptions_are_plain_vietnamese(code):
    text = WMO_VI[code]
    assert text and text == text.strip()
    assert not re.search(r"[0-9%°*#]", text)  # đọc thành tiếng được
    assert unicodedata.normalize("NFD", text) != text or "đ" in text  # là tiếng Việt có dấu


@pytest.mark.parametrize(
    "code, expected",
    [(0, "trời quang"), (3, "trời nhiều mây, u ám"), (61, "mưa nhỏ"), (63, "mưa vừa"), (65, "mưa to"),
     (80, "mưa rào nhẹ"), (95, "có dông"), (99, "dông kèm mưa đá to"), ("61", "mưa nhỏ"), (61.0, "mưa nhỏ")],
)
def test_wmo_known_codes(code, expected):
    assert describe_wmo(code) == expected


@pytest.mark.parametrize("code", [4, 50, 100, -1, None, "abc"])
def test_wmo_unknown_codes(code):
    assert describe_wmo(code) == UNKNOWN_WEATHER


def test_rain_codes_say_rain_and_storm_codes_say_storm():
    assert all("mưa" in WMO_VI[c] for c in (51, 53, 55, 61, 63, 65, 80, 81, 82))
    assert all("dông" in WMO_VI[c] for c in (95, 96, 97, 99))


# ----- Số viết bằng chữ -----

@pytest.mark.parametrize("v, s", [(31, "31 độ C"), (31.6, "32 độ C"), (0.2, "0 độ C"), (-2.4, "âm 2 độ C")])
def test_degrees(v, s):
    assert degrees(v) == s


def test_percent():
    assert percent(60) == "60 phần trăm" and percent(59.6) == "60 phần trăm"


# ----- Tóm tắt nhỏ cho LLM -----

def test_summary_is_small_and_speakable():
    place = Place("Thành phố Hồ Chí Minh", 10.82, 106.63, "Asia/Ho_Chi_Minh")
    s = WeatherService.summarize(place, FORECAST, days=1)
    assert s == {
        "noi": "Thành phố Hồ Chí Minh",
        "bay_gio": {"troi": "mưa phùn vừa", "nhiet_do": "34 độ C", "cam_giac_nhu": "36 độ C", "kha_nang_mua": "51 phần trăm"},
        "hom_nay": {"troi": "mưa phùn vừa", "cao_nhat": "36 độ C", "thap_nhat": "26 độ C", "kha_nang_mua": "80 phần trăm"},
        "ngay_mai": {"troi": "mưa rào nhẹ", "cao_nhat": "35 độ C", "thap_nhat": "25 độ C", "kha_nang_mua": "60 phần trăm"},
    }
    dumped = json.dumps(s, ensure_ascii=False)
    assert "°" not in dumped and "%" not in dumped
    assert "45" not in dumped and "12" not in dumped and "13" not in dumped  # không đưa độ ẩm, gió, lượng mưa mm


def test_summary_three_days():
    place = Place("X", 0, 0, "UTC")
    s = WeatherService.summarize(place, FORECAST, days=3)
    assert s["ngay_kia"]["thap_nhat"] == "âm 0 độ C" or s["ngay_kia"]["thap_nhat"] == "0 độ C"
    assert s["ngay_kia"]["troi"] == "trời quang"


# ----- Nơi mặc định và tìm địa điểm -----

@pytest.mark.parametrize("loc", [None, "", "  ", "Thành phố Hồ Chí Minh", "Hồ Chí Minh", "TP HCM", "TP.HCM", "Sài Gòn", "Ho Chi Minh City", "Quận 10, TP HCM", "quận 1 hcm", "ở đây"])
def test_default_location_recognised(loc):
    assert service(Net()).is_default(loc)


@pytest.mark.parametrize("loc", ["Hà Nội", "Đà Nẵng", "Cần Thơ", "Huế"])
def test_other_locations_not_default(loc):
    assert not service(Net()).is_default(loc)


def test_default_location_needs_no_geocoding_and_uses_config():
    net = Net()
    summary, cached = run(service(net).get(None, 1))
    assert summary["noi"] == "Thành phố Hồ Chí Minh" and not cached
    assert len(net.requests) == 1
    p = net.requests[0].url.params
    assert net.requests[0].url.host == "api.open-meteo.com"
    assert p["latitude"] == "10.82302" and p["longitude"] == "106.62965"
    assert p["timezone"] == "Asia/Ho_Chi_Minh"
    assert p["current"] == "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,precipitation_probability,weather_code,wind_speed_10m"
    assert p["daily"] == "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
    assert p["forecast_days"] == "2"


def test_named_location_geocoded_first_result_and_noted():
    net = Net()
    summary, _ = run(service(net).get("Hà Nội", 2))
    geo = net.requests[0]
    assert geo.url.host == "geocoding-api.open-meteo.com"
    assert geo.url.params["language"] == "vi" and geo.url.params["name"] == "Hà Nội"
    assert summary["noi"] == "Hà Nội, Việt Nam"  # bỏ "Hanoi" trùng
    assert "nhắc tên" in summary["ghi_chu"]
    fc = net.requests[1].url.params
    assert fc["latitude"] == "21.0245" and fc["timezone"] == "Asia/Bangkok"


def test_unknown_place_returns_error_for_llm():
    tool = WeatherTool(service(Net()))
    out = run(tool.run({"location": "Xyzabcqwe"}))
    assert set(out) == {"loi"} and "Không tìm thấy" in out["loi"]


def test_days_clamped_to_1_to_3():
    net = Net()
    tool = WeatherTool(service(net))
    run(tool.run({"days": 10}))
    assert net.requests[-1].url.params["forecast_days"] == "3"
    run(tool.run({"days": "abc", "location": "Hà Nội"}))
    assert net.requests[-1].url.params["forecast_days"] == "2"


# ----- Bộ nhớ tạm 10 đến 15 phút theo địa điểm -----

def test_forecast_cached_per_location():
    now = {"t": 0.0}
    net = Net()
    svc = service(net, clock=lambda: now["t"])
    assert 10 * 60 <= svc.cache_seconds <= 15 * 60
    run(svc.get(None, 1))
    now["t"] = 11 * 60
    _, cached = run(svc.get("Sài Gòn", 1))
    assert cached and len(net.requests) == 1
    run(svc.get("Hà Nội", 1))  # nơi khác: gọi mới
    assert len(net.requests) == 3
    now["t"] = 11 * 60 + svc.cache_seconds + 1
    _, cached = run(svc.get(None, 1))
    assert not cached and len(net.requests) == 4


# ----- Lỗi mạng: chờ tối đa 5 giây, thử lại một lần, rồi nói thật -----

def test_timeout_is_5_seconds_and_retry_once():
    svc = service(Net())
    assert svc.timeout == 5
    assert svc._http.timeout.read == 5


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("mất mạng"), httpx.ReadTimeout("chậm"), httpx.ConnectTimeout("chậm")],
)
def test_network_error_retries_once_then_tells_truth(error):
    def down(req):
        raise error

    net = Net(down)
    out = run(WeatherTool(service(net)).run({}))
    assert len(net.requests) == 2  # lần đầu + thử lại một lần
    assert set(out) == {"loi"}
    assert "Chưa lấy được thời tiết" in out["loi"] and "không đoán" in out["loi"]


def test_server_error_retries_once():
    net = Net(lambda req: httpx.Response(500, text="lỗi"))
    out = run(WeatherTool(service(net)).run({}))
    assert len(net.requests) == 2 and "loi" in out


def test_recovers_if_retry_succeeds():
    calls = {"n": 0}

    def flaky(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("chập chờn")
        return httpx.Response(200, json=FORECAST)

    out = run(WeatherTool(service(Net(flaky))).run({}))
    assert "loi" not in out and out["bay_gio"]["nhiet_do"] == "34 độ C"


def test_bad_json_from_open_meteo_is_error():
    out = run(WeatherTool(service(Net(lambda req: httpx.Response(200, json={"error": True})))).run({}))
    assert "loi" in out


def test_total_time_budget():
    async def slow_get(*a, **k):
        await asyncio.sleep(1)

    svc = service(Net())
    svc.total_budget = 0.05
    svc.get = slow_get
    out = run(WeatherTool(svc).run({}))
    assert "loi" in out and "quá lâu" in out["loi"]


# ----- Khai báo công cụ đúng như bản giao việc -----

def test_tool_declaration_matches_spec():
    t = WeatherTool(service(Net()))
    assert t.name == "get_weather"
    assert t.description == "Lấy thời tiết hiện tại và dự báo vài ngày tới"
    props = t.parameters["properties"]
    assert props["location"]["description"] == "tên địa điểm, bỏ trống nếu là nơi mặc định"
    assert props["days"]["description"] == "1 đến 3"
    assert "required" not in t.parameters  # cả hai đều không bắt buộc
    assert t.status_state == "checking_weather"
    assert "Thành phố Hồ Chí Minh" in t.prompt_hint
