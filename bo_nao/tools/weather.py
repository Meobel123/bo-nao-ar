"""Công cụ 1: thời tiết, dùng Open-Meteo (miễn phí, phi thương mại, giấy phép CC BY 4.0).

Tài liệu (đọc ngày 2026-12-13):
- Dự báo: https://open-meteo.com/en/docs  (GET https://api.open-meteo.com/v1/forecast)
- Tìm địa điểm: https://open-meteo.com/en/docs/geocoding-api  (GET https://geocoding-api.open-meteo.com/v1/search)

Chỉ đưa cho LLM một bản tóm tắt nhỏ, số đã viết kèm chữ ("31 độ C", "60 phần trăm").
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from itertools import takewhile
from typing import Any, Callable

import httpx

from bo_nao.tools import Tool, TurnContext

log = logging.getLogger("bo_nao.weather")

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
CURRENT_VARS = [
    "temperature_2m",
    "apparent_temperature",
    "relative_humidity_2m",
    "precipitation",
    "precipitation_probability",
    "weather_code",
    "wind_speed_10m",
]
DAILY_VARS = ["weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max"]

# Bảng mã thời tiết WMO (theo trang tài liệu Open-Meteo) → tiếng Việt. Viết cố định, không để LLM tự đoán.
WMO_VI: dict[int, str] = {
    0: "trời quang",
    1: "trời quang, ít mây",
    2: "có mây rải rác",
    3: "trời nhiều mây, u ám",
    45: "có sương mù",
    48: "sương mù đóng băng",
    51: "mưa phùn nhẹ",
    53: "mưa phùn vừa",
    55: "mưa phùn dày",
    56: "mưa phùn lạnh buốt nhẹ",
    57: "mưa phùn lạnh buốt dày",
    61: "mưa nhỏ",
    63: "mưa vừa",
    65: "mưa to",
    66: "mưa lạnh buốt nhẹ",
    67: "mưa lạnh buốt to",
    71: "tuyết rơi nhẹ",
    73: "tuyết rơi vừa",
    75: "tuyết rơi dày",
    77: "mưa tuyết hạt",
    80: "mưa rào nhẹ",
    81: "mưa rào vừa",
    82: "mưa rào rất to",
    85: "mưa tuyết rào nhẹ",
    86: "mưa tuyết rào to",
    95: "có dông",
    96: "dông kèm mưa đá nhẹ",
    97: "dông mạnh",
    99: "dông kèm mưa đá to",
}
UNKNOWN_WEATHER = "không rõ tình trạng trời"
DAY_NAMES = ["hom_nay", "ngay_mai", "ngay_kia"]


def _norm(s: str) -> str:
    """Bỏ dấu, khoảng trắng, chữ hoa để so tên: 'Hà Nội' == 'Hanoi'."""
    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    return "".join(ch for ch in s if ch.isalnum() and not unicodedata.combining(ch))


def describe_wmo(code: Any) -> str:
    try:
        return WMO_VI.get(int(code), UNKNOWN_WEATHER)
    except (TypeError, ValueError):
        return UNKNOWN_WEATHER


def degrees(value: Any) -> str:
    """31.6 → '32 độ C'; -2.4 → 'âm 2 độ C'."""
    n = round(float(value))
    return f"âm {-n} độ C" if n < 0 else f"{n} độ C"


def percent(value: Any) -> str:
    return f"{round(float(value))} phần trăm"


class WeatherError(Exception):
    """kind: not_found (không có nơi này) | unavailable (lỗi mạng, Open-Meteo lỗi)."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Place:
    name: str  # tên để nhân vật nói, ví dụ "Hà Nội, Việt Nam"
    latitude: float
    longitude: float
    timezone: str
    note: str = ""  # ví dụ: có nhiều nơi trùng tên


class WeatherService:
    def __init__(
        self,
        location_cfg: dict[str, Any],
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        retry_delay: float = 0.5,
    ):
        d = location_cfg["default"]
        w = location_cfg.get("weather", {})
        self.default = Place(d["name"], float(d["latitude"]), float(d["longitude"]), d["timezone"])
        self.aliases = {a.lower().strip() for a in d.get("aliases", [])} | {d["name"].lower()}
        self.cache_seconds = float(w.get("cache_minutes", 12)) * 60
        self.timeout = float(w.get("timeout_seconds", 5))
        self.total_budget = float(w.get("total_budget_seconds", 9))
        self.retry_delay = retry_delay
        self.clock = clock
        self._http = httpx.AsyncClient(timeout=self.timeout, transport=transport)
        self._forecast_cache: dict[tuple, tuple[float, dict]] = {}
        self._place_cache: dict[str, tuple[float, Place | None]] = {}

    # ----- Gọi mạng: chờ tối đa timeout giây, lỗi thì thử lại đúng một lần -----

    async def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in (1, 2):
            try:
                r = await self._http.get(url, params=params)
                r.raise_for_status()
                return r.json()
            except (httpx.HTTPError, ValueError) as e:
                last = e
                log.warning("Open-Meteo lỗi lần %d: %s", attempt, type(e).__name__)
                if attempt == 1:
                    await asyncio.sleep(self.retry_delay)
        raise WeatherError("unavailable", f"Không lấy được dữ liệu: {type(last).__name__}")

    # ----- Địa điểm -----

    def is_default(self, location: str | None) -> bool:
        if not location or not location.strip():
            return True
        loc = location.lower().strip().rstrip(".")
        if loc in self.aliases:
            return True
        # "Quận 1, TP.HCM", "Sài Gòn, Việt Nam"… đều hiểu là nơi mặc định (Open-Meteo không tìm được tên quận).
        if any(a in loc for a in self.aliases if len(a) >= 6):
            return True
        return bool(re.search(r"(^|[\s,.])hcm($|[\s,.])", loc))

    async def find_place(self, location: str) -> Place:
        key = location.lower().strip()
        cached = self._place_cache.get(key)
        if cached and self.clock() - cached[0] < 24 * 3600:
            if cached[1] is None:
                raise WeatherError("not_found", f"Không tìm thấy {location}")
            return cached[1]
        params = {"name": location.strip(), "count": 5, "language": "vi", "format": "json"}
        data = await self._get_json(GEOCODING_URL, params)
        results = data.get("results") or []
        if not results and "," in location:
            # "Huế, Việt Nam" → thử lại với phần trước dấu phẩy.
            params["name"] = location.split(",")[0].strip()
            results = (await self._get_json(GEOCODING_URL, params)).get("results") or []
        if not results:
            self._place_cache[key] = (self.clock(), None)
            raise WeatherError("not_found", f"Không tìm thấy {location}")
        r = results[0]
        parts = [r.get("name")]
        if r.get("admin1") and _norm(r["admin1"]) != _norm(r.get("name", "")):
            parts.append(r["admin1"])  # bỏ phần trùng, ví dụ "Hà Nội" và "Hanoi"
        if r.get("country"):
            parts.append(r["country"])
        name = ", ".join(p for p in parts if p)
        note = ""
        if len(results) > 1:
            note = f"Có {len(results)} nơi trùng hoặc gần giống tên này, đã chọn {name}. Hãy nhắc tên nơi này khi trả lời."
        place = Place(name, float(r["latitude"]), float(r["longitude"]), r.get("timezone") or self.default.timezone, note)
        self._place_cache[key] = (self.clock(), place)
        return place

    # ----- Dự báo -----

    async def forecast(self, place: Place, days: int) -> tuple[dict[str, Any], bool]:
        """Trả (dữ liệu thô, có lấy từ bộ nhớ tạm không)."""
        key = (round(place.latitude, 2), round(place.longitude, 2), max(days, 2))  # 1 và 2 ngày: cùng một yêu cầu
        cached = self._forecast_cache.get(key)
        if cached and self.clock() - cached[0] < self.cache_seconds:
            return cached[1], True
        params = {
            "latitude": place.latitude,
            "longitude": place.longitude,
            "current": ",".join(CURRENT_VARS),
            "daily": ",".join(DAILY_VARS),
            "timezone": place.timezone,
            "forecast_days": max(days, 2),  # luôn lấy hôm nay và ngày mai
        }
        data = await self._get_json(FORECAST_URL, params)
        if "current" not in data or "daily" not in data:
            raise WeatherError("unavailable", "Dữ liệu Open-Meteo thiếu phần current hoặc daily")
        self._forecast_cache[key] = (self.clock(), data)
        return data, False

    @staticmethod
    def summarize(place: Place, data: dict[str, Any], days: int) -> dict[str, Any]:
        """Bản tóm tắt nhỏ cho LLM: tên nơi, trời, nhiệt độ, cảm giác như, khả năng mưa, cao/thấp từng ngày."""
        cur = data["current"]
        now: dict[str, str] = {"troi": describe_wmo(cur.get("weather_code"))}
        if cur.get("temperature_2m") is not None:
            now["nhiet_do"] = degrees(cur["temperature_2m"])
        if cur.get("apparent_temperature") is not None:
            now["cam_giac_nhu"] = degrees(cur["apparent_temperature"])
        if cur.get("precipitation_probability") is not None:
            now["kha_nang_mua"] = percent(cur["precipitation_probability"])
        out: dict[str, Any] = {"noi": place.name, "bay_gio": now}
        daily = data["daily"]
        for i, key in enumerate(DAY_NAMES[: max(days, 2)]):
            try:
                day = {
                    "troi": describe_wmo(daily["weather_code"][i]),
                    "cao_nhat": degrees(daily["temperature_2m_max"][i]),
                    "thap_nhat": degrees(daily["temperature_2m_min"][i]),
                }
                p = daily.get("precipitation_probability_max", [None] * (i + 1))[i]
                if p is not None:
                    day["kha_nang_mua"] = percent(p)
            except (KeyError, IndexError, TypeError, ValueError):
                break
            out[key] = day
        if place.note:
            out["ghi_chu"] = place.note
        return out

    async def get(self, location: str | None, days: int = 1) -> tuple[dict[str, Any], bool]:
        days = min(max(int(days or 1), 1), 3)
        place = self.default if self.is_default(location) else await self.find_place(location or "")
        data, cached = await self.forecast(place, days)
        return self.summarize(place, data, days), cached

    async def aclose(self) -> None:
        await self._http.aclose()


def _range(day: dict[str, str]) -> str:
    return f"{day['thap_nhat'].removesuffix(' độ C')} đến {day['cao_nhat']}"


def _rain(day: dict[str, str]) -> str:
    """Phần mưa của câu mẫu. Dễ mưa thì dặn mang ô thay cho con số, để câu ngắn, kịp tạo giọng đọc."""
    p = day.get("kha_nang_mua")
    if not p:
        return ""
    return ", dễ mưa, nhớ mang ô nhé" if int(p.split()[0]) >= 60 else f", khả năng mưa {p}"


def template_text(result: dict[str, Any], days: int = 1) -> str | None:
    """Câu nói ngắn theo mẫu từ bản tóm tắt thời tiết: chỉ ghép số liệu có sẵn, không đoán gì thêm."""
    # "Ðà Lạt, Lam Dong, Việt Nam" → "Đà Lạt": tỉnh của Open-Meteo hay thiếu dấu, đọc lên nghe lạ.
    # Open-Meteo có chỗ viết Ð (chữ Iceland) thay cho Đ.
    place = str(result.get("noi", "")).split(",")[0].strip().replace("\u00d0", "Đ").replace("\u00f0", "đ")
    wanted = {1: ["hom_nay"], 2: ["ngay_mai"], 3: ["ngay_mai", "ngay_kia"]}[min(max(days, 1), 3)]
    if not place or any(k not in result for k in wanted):
        return None

    def sky(day: dict[str, str]) -> str:
        return "" if day["troi"] == UNKNOWN_WEATHER else f"{day['troi']}, "

    chosen = [result[k] for k in wanted]
    if days >= 3:
        return f"Ở {place}, " + "; ".join(
            f"{name} {sky(d)}{_range(d)}" for name, d in zip(("ngày mai", "ngày kia"), chosen)) + "."
    if days == 2:
        return f"Ở {place}, ngày mai {sky(chosen[0])}{_range(chosen[0])}{_rain(chosen[0])}."
    now = result.get("bay_gio", {})
    parts = [p for p in (now.get("troi"), now.get("nhiet_do")) if p and p != UNKNOWN_WEATHER]
    if not parts:
        return f"Ở {place}, hôm nay {sky(chosen[0])}{_range(chosen[0])}{_rain(chosen[0])}."
    return f"{place} bây giờ {', '.join(parts)}. Hôm nay {_range(chosen[0])}{_rain(chosen[0])}."


PLACE_IN_TEXT = re.compile(r"\b(?:ở|tại|còn|thế|tiết|trời)\s+(?=(?:thành phố\s+|tỉnh\s+)?(\w+(?:\s+\w+){0,4}))", re.I)


def guess_place(text: str) -> str | None:
    """Đoán tên nơi viết hoa trong câu nói ("Thời tiết ở Đà Lạt thì sao" → "Đà Lạt"). None: nơi mặc định."""
    for m in PLACE_IN_TEXT.finditer(text):
        name = list(takewhile(lambda w: w[0].isupper(), m.group(1).split()))
        if name:
            return " ".join(name)
    return None


CARRY = r"(?:mang|đem|cầm|đội|che)(?: theo)? (?:ô(?! tô)|dù|nón(?! bảo hiểm)|mũ(?! bảo hiểm))"
# Hỏi thời tiết rõ ràng: bắt buộc phải xem số liệu thật.
ASK_WEATHER = re.compile(
    r"\b(?:thời tiết\b.*\b(?:thế nào|ra sao|sao|không|gì|bao nhiêu)|trời (?:thế nào|ra sao)|(?:mưa|nắng) (?:không|hông|ko)|"
    rf"(?:nên|có cần|cần)\b.*\b{CARRY}|{CARRY}\b.*\b(?:không|hông|ko))\b",
    re.I,
)
NOT_NOW = re.compile(r"\b(?:thích|hôm qua|hôm trước|hồi)\b", re.I)


class WeatherTool(Tool):
    # Khai báo đúng như bản giao việc.
    name = "get_weather"
    description = "Lấy thời tiết hiện tại và dự báo vài ngày tới"
    parameters = {
        "type": "object",
        "properties": {
            "location": {"type": "string", "description": "tên địa điểm, bỏ trống nếu là nơi mặc định"},
            "days": {"type": "integer", "description": "1 đến 3", "minimum": 1, "maximum": 3},
        },
    }
    status_state = "checking_weather"
    triggers = re.compile(
        # Không dùng "mây" đứng riêng vì nhân vật tên Mây.
        # Khớp nguyên chữ, bỏ các cụm không nói về thời tiết: tủ lạnh, mặt trời, trời ơi, nước nóng…
        r"\b(thời tiết|thoi tiet|(?<!bầu )(?<!mặt )(?<!chân )trời(?! ơi| đất)|mưa|nắng|(?<!nước )nóng(?! tính| lòng)|"
        r"(?<!tủ )(?<!máy )(?<!ngăn )lạnh(?! lùng)|rét|oi bức|nồm|"
        r"nhiệt độ|độ C|bão|giông|dông|sấm|gió|sương|độ ẩm|nhiều mây|có mây|"
        rf"{CARRY}|áo mưa|áo khoác|"
        r"weather|rain|sunny|temperature|hot|cold)\b",
        re.I,
    )

    def __init__(self, service: WeatherService):
        self.service = service
        self._tasks: set[asyncio.Task] = set()
        self.prompt_hint = (
            f"get_weather: CHỈ gọi khi câu người dùng vừa nói hỏi về thời tiết, trời mưa nắng, nóng lạnh, có cần mang ô. "
            "Câu chào hỏi, tâm sự hay chuyện khác thì KHÔNG gọi, kể cả khi trước đó vừa nói về thời tiết. "
            f"Nơi mặc định là {service.default.name}; nếu người dùng không nói nơi nào thì để trống location. "
            "Nếu người dùng nói nơi khác, ghi tên nơi đó bằng tiếng Việt có dấu (ví dụ: Hà Nội, Đà Nẵng, Thành phố Hồ Chí Minh). "
            "Hỏi ngày mai thì days là 2, ngày kia thì days là 3. "
            "Chỉ dùng đúng số liệu công cụ trả về, giữ nguyên chữ số và đơn vị như trong kết quả (31 độ C, 60 phần trăm), nhắc tên nơi. "
            "Kết quả có trường loi thì nói thật là chưa lấy được thời tiết, tuyệt đối không đoán số."
        )

    def _key(self, location: str | None, days: int) -> tuple[str, int]:
        return ("" if self.service.is_default(location) else _norm(location or ""), max(days, 2))

    def prefetch(self, user_text: str, turn: TurnContext) -> None:
        """Lấy sẵn thời tiết nơi đoán được trong câu nói, cùng lúc với lần hỏi LLM đầu tiên.
        Đoán sai thì chỉ thừa một yêu cầu, công cụ vẫn lấy đúng nơi LLM yêu cầu."""
        place, days = guess_place(user_text), 3 if re.search(r"ngày kia|(3|ba) ngày", user_text, re.I) else 1

        async def fetch() -> WeatherError | None:
            try:
                await self.service.get(place, days)
            except WeatherError as e:
                return e
            return None

        task = asyncio.create_task(fetch())
        self._tasks.add(task)  # giữ tham chiếu để việc không bị dọn giữa chừng
        task.add_done_callback(self._tasks.discard)
        turn.prefetched[(self.name, *self._key(place, days))] = task

    async def _get(self, location: str | None, days: int, turn: TurnContext | None) -> tuple[dict[str, Any], bool]:
        task = turn.prefetched.get((self.name, *self._key(location, min(max(days, 1), 3)))) if turn else None
        if task is not None:
            error = await asyncio.shield(task)
            if error is not None:
                raise error  # vừa thử (kể cả thử lại) xong, không gọi thêm
        return await self.service.get(location, days)  # đã lấy sẵn thì có ngay từ bộ nhớ tạm

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        location = args.get("location")
        if location is not None and not isinstance(location, str):
            location = str(location)
        try:
            days = int(args.get("days") or 1)
        except (TypeError, ValueError):
            days = 1
        try:
            summary, cached = await asyncio.wait_for(
                self._get(location, days, turn), timeout=self.service.total_budget
            )
        except WeatherError as e:
            if e.kind == "not_found":
                return {"loi": f"Không tìm thấy địa điểm '{location}'. Hãy nói thật là không tìm thấy nơi này và hỏi lại tên."}
            return {"loi": "Chưa lấy được thời tiết lúc này. Hãy nói thật là chưa lấy được, tuyệt đối không đoán số liệu."}
        except asyncio.TimeoutError:
            return {"loi": "Lấy thời tiết quá lâu. Hãy nói thật là chưa lấy được, tuyệt đối không đoán số liệu."}
        summary["_cached"] = cached  # chỉ để ghi log, được bỏ trước khi đưa cho LLM
        return summary

    skipped_text = "Mình chưa xem được thời tiết, bạn hỏi lại giúp mình nhé."

    def must_run(self, user_text: str) -> bool:
        return bool(ASK_WEATHER.search(user_text)) and not NOT_NOW.search(user_text) and self.template_fits(user_text)

    def template_fits(self, user_text: str) -> bool:
        # "Vì sao trời mưa?", "làm sao để…" là hỏi kiến thức, đọc số liệu hôm nay là lạc đề.
        return not re.search(r"\b(vì sao|tại sao|làm sao|sao lại|là gì|như thế nào mà|nghĩa là)\b", user_text, re.I)

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        try:
            return template_text(result, int(args.get("days") or 1))
        except (KeyError, TypeError, ValueError):
            return None

    async def aclose(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await self.service.aclose()


def make_tools(env) -> list[Tool]:
    """Cắm vào server (xem bo_nao/tools/registry.py)."""
    from bo_nao import config

    return [WeatherTool(WeatherService(config.location()))]
