"""Công cụ 3: phát nhạc (play_music, stop_music, set_volume).

- Điện thoại phát nhạc: server chỉ chọn bài rồi gửi lệnh play_music (title, artist, url, license) trong commands.
- Tìm trong thư mục nhac/ trước (file mp3 tự có, thông tin ở nhac/danh_sach.yaml), không thấy thì tìm trên Jamendo.
- Trường license đọc từ dữ liệu từng bài, không giả định cả kho dùng tự do.
- Kèm một điệu nhảy theo thể loại, ngẫu nhiên nếu không biết.
- Đây là công cụ ĐIỀU KHIỂN (controls = True): bị khóa trong lượt đã tra internet.

Jamendo (đọc ngày 2026-12-13): GET https://api.jamendo.com/v3.0/tracks/?client_id=...&format=json
Lỗi báo trong headers.code (0 là thành công; 5 client_id sai; 6 quá giới hạn).
"""

from __future__ import annotations

import logging
import os
import random
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx
import yaml

from bo_nao.contract import PROJECT_DIR
from bo_nao.state import DANCES
from bo_nao.tools import Tool, TurnContext

log = logging.getLogger("bo_nao.music")

LIST_FILE = "danh_sach.yaml"
# Từ thừa trong câu tìm ("bật cho mình bài ... nhé") bỏ đi trước khi so tên bài.
FILLER = {
    "bat", "mo", "phat", "cho", "minh", "toi", "em", "ban", "nghe", "mot", "bai", "hat", "nhac", "di", "nha",
    "nhe", "giup", "voi", "cua", "nao", "gi", "the", "loai", "kieu", "hay", "song", "music", "play", "track",
}


def fold(text: Any) -> str:
    """Chữ thường, bỏ dấu, chỉ giữ chữ và số: 'Nhẹ Nhàng!' → 'nhe nhang'."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFD", text.lower().replace("đ", "d").replace("Đ", "d"))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9&]+", s))


def license_name(url: Any) -> str:
    """'http://creativecommons.org/licenses/by-nc-sa/3.0/' → 'CC BY-NC-SA 3.0 (http://...)'."""
    if not isinstance(url, str) or not url.strip():
        return ""
    m = re.search(r"creativecommons\.org/licenses/([a-z-]+)/([\d.]+)", url)
    if m:
        return f"CC {m.group(1).upper()} {m.group(2)} ({url.strip()})"
    return url.strip()


@dataclass
class Track:
    title: str
    artist: str
    url: str  # bài tự có: đường dẫn tương đối, ví dụ /nhac/Bai.mp3; Jamendo: địa chỉ đầy đủ
    license: str
    source: str  # "nhac_tu_co" | "jamendo"
    genres: list[str] = field(default_factory=list)
    moods: list[str] = field(default_factory=list)

    def command(self, base_url: str = "") -> dict[str, Any]:
        url = self.url if self.url.startswith("http") else base_url.rstrip("/") + self.url
        return {"cmd": "play_music", "title": self.title, "artist": self.artist, "url": url, "license": self.license}


class MusicError(Exception):
    pass


# ----- Nhạc tự có trong nhac/ -----

class LocalLibrary:
    def __init__(self, folder: Path, url_path: str = "/nhac", default_license: str = "Không rõ giấy phép, chỉ dùng cá nhân"):
        self.folder = folder
        self.url_path = "/" + url_path.strip("/")
        self.default_license = default_license

    def _meta(self) -> dict[str, Any]:
        path = self.folder / LIST_FILE
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as e:
            log.warning("Không đọc được %s: %s", path.name, type(e).__name__)
            return {}

    @staticmethod
    def _tags(path: Path) -> dict[str, str]:
        """Thẻ thông tin trong file mp3 (nếu có)."""
        try:
            from mutagen.mp3 import EasyMP3

            tags = EasyMP3(path).tags or {}
            return {k: (v[0] if isinstance(v, list) and v else str(v)) for k, v in tags.items()}
        except Exception:  # file hỏng hoặc không phải mp3: chỉ dùng tên file
            return {}

    def tracks(self) -> list[Track]:
        if not self.folder.is_dir():
            return []
        meta = self._meta()
        out = []
        for path in sorted(self.folder.glob("*.mp3")):
            m = meta.get(path.name) or {}
            if not isinstance(m, dict):
                m = {}
            tags = self._tags(path)
            stem_title, _, stem_artist = path.stem.partition(" - ")

            def as_list(v: Any) -> list[str]:
                if isinstance(v, str):
                    return [v] if v.strip() else []
                return [str(x) for x in v] if isinstance(v, list) else []

            out.append(
                Track(
                    title=str(m.get("ten") or tags.get("title") or stem_title).strip(),
                    artist=str(m.get("tac_gia") or tags.get("artist") or stem_artist or "Không rõ tác giả").strip(),
                    url=f"{self.url_path}/{quote(path.name)}",
                    license=str(m.get("giay_phep") or tags.get("copyright") or self.default_license).strip(),
                    source="nhac_tu_co",
                    genres=as_list(m.get("the_loai")) or as_list(tags.get("genre")),
                    moods=as_list(m.get("tam_trang")),
                )
            )
        return out

    def find(self, query: str, mood_words: list[str]) -> Track | None:
        tracks = self.tracks()
        if not tracks:
            return None
        q = fold(query)
        words = [w for w in q.split() if w not in FILLER and len(w) > 1]
        if not words and not mood_words:
            return random.choice(tracks)  # "bật nhạc đi": bài nào cũng được
        best, best_score = None, 0
        for t in tracks:
            name = fold(f"{t.title} {t.artist}")
            score = 0
            if fold(t.title) and fold(t.title) in q:
                score += 10
            if words:
                hits = sum(1 for w in words if w in name.split())
                if hits == len(words):
                    score += 5 + hits
            track_moods = {fold(x) for x in t.moods} | {fold(g) for g in t.genres}
            if mood_words and any(fold(m) in track_moods for m in mood_words):
                score += 3
            if score > best_score:
                best, best_score = t, score
        return best


# ----- Jamendo -----

class JamendoClient:
    def __init__(self, client_id: str | None, api_base: str, timeout: float = 5.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._client_id = client_id or ""
        self._url = api_base.rstrip("/") + "/tracks/"
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport)

    @property
    def ready(self) -> bool:
        return bool(self._client_id)

    async def find(self, query: str, tags: list[str]) -> Track | None:
        if not self._client_id:
            return None
        params: dict[str, Any] = {
            "client_id": self._client_id,
            "format": "json",
            "limit": 10,
            "include": "musicinfo",
            "audioformat": "mp32",
        }
        if tags:
            params["fuzzytags"] = " ".join(tags)  # dạng rock+pop trong tài liệu
            params["order"] = "popularity_month"
        else:
            params["search"] = query
        try:
            r = await self._http.get(self._url, params=params)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise MusicError(f"Không gọi được Jamendo: {type(e).__name__}") from e
        head = data.get("headers", {}) if isinstance(data, dict) else {}
        if r.status_code >= 400 or head.get("code", 0) != 0:
            # Không ghi params (có client_id).
            raise MusicError(f"Jamendo báo lỗi {r.status_code}/{head.get('code')}: {str(head.get('error_message'))[:150]}")
        for item in data.get("results", []):
            audio = item.get("audio")
            if not isinstance(audio, str) or not audio.startswith("http"):
                continue
            tags_info = (item.get("musicinfo") or {}).get("tags") or {}
            return Track(
                title=str(item.get("name") or "Không rõ tên").strip(),
                artist=str(item.get("artist_name") or "Không rõ tác giả").strip(),
                url=audio,
                license=license_name(item.get("license_ccurl")) or "Không rõ giấy phép (Jamendo)",
                source="jamendo",
                genres=[str(g) for g in tags_info.get("genres", [])],
                moods=[str(v) for v in tags_info.get("vartags", [])],
            )
        return None

    async def aclose(self) -> None:
        await self._http.aclose()


# ----- Chọn bài và điệu nhảy -----

class MusicFinder:
    def __init__(self, cfg: dict[str, Any], local: LocalLibrary, jamendo: JamendoClient, rng: random.Random | None = None):
        self.moods: dict[str, list[str]] = {k: list(v) for k, v in (cfg.get("moods") or {}).items()}
        self.dance_by_genre: dict[str, list[str]] = {
            k: [fold(g) for g in v] for k, v in (cfg.get("dance_by_genre") or {}).items() if k in DANCES
        }
        self.local = local
        self.jamendo = jamendo
        self.rng = rng or random.Random()

    def mood_of(self, query: str) -> tuple[list[str], list[str]]:
        """(các từ tâm trạng tìm thấy trong câu, thẻ tiếng Anh tương ứng)."""
        q = f" {fold(query)} "
        words, tags = [], []
        for mood, mood_tags in self.moods.items():
            if f" {fold(mood)} " in q:
                words.append(mood)
                tags += [t for t in mood_tags if t not in tags]
        return words, tags

    async def find(self, query: str) -> Track | None:
        words, tags = self.mood_of(query)
        track = self.local.find(query, words)
        if track:
            return track
        return await self.jamendo.find(query, tags)

    def dance_for(self, track: Track) -> str:
        genres = [fold(g) for g in track.genres] + [fold(m) for m in track.moods]
        for g in genres:  # thể loại đầu tiên khớp được thì dùng
            for dance, keys in self.dance_by_genre.items():
                if g in keys:
                    return dance
        return self.rng.choice(sorted(DANCES))


# ----- Công cụ -----

# Không dùng chữ "bài" đứng riêng: "bài hay ghê" là khen bài, không phải nhờ bật nhạc.
MUSIC_WORDS = r"nhạc|bài hát|bài khác|bài nữa|đổi bài|bật|mở|phát|nghe|playlist|music|song|play"


class PlayMusicTool(Tool):
    name = "play_music"
    description = "Bật nhạc theo tên bài, nghệ sĩ hoặc tâm trạng"
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "tên bài, nghệ sĩ hoặc tâm trạng (ví dụ: nhẹ nhàng, sôi động)",
            }
        },
        "required": ["query"],
    }
    status_state = None  # Unity đã nhận "thinking"; hợp đồng không có trạng thái riêng cho nhạc
    controls = True
    triggers = re.compile(MUSIC_WORDS, re.I)
    prompt_hint = (
        "play_music: CHỈ gọi khi người dùng nhờ bật nhạc, mở hoặc đổi bài. query là tên bài, nghệ sĩ hoặc tâm trạng. "
        "Người dùng khen bài, hỏi về bài đang phát hay nói chuyện khác thì KHÔNG gọi. "
        "Bật được thì nói ngắn gọn tên bài và tác giả (để ghi công), không đọc địa chỉ web; "
        "nhân vật sẽ tự nhảy theo nhạc. Không tìm thấy thì nói thật và gợi ý bài hoặc tâm trạng khác."
    )

    def __init__(self, finder: MusicFinder):
        self.finder = finder

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        turn = turn or TurnContext()
        query = str(args.get("query") or "").strip()[:100]
        try:
            track = await self.finder.find(query)
        except MusicError as e:
            log.warning("Tìm nhạc lỗi: %s", e)
            return {"loi": "Chưa tìm được nhạc lúc này (kho nhạc trên mạng lỗi). Hãy nói thật và đề nghị thử lại sau."}
        if track is None:
            return {"loi": f"Không tìm thấy bài nào hợp với '{query}'. Hãy nói thật và gợi ý bài hoặc tâm trạng khác."}
        state = turn.state
        if getattr(state, "music_playing", False) and (getattr(state, "track", None) or {}).get("title") == track.title:
            return {"dang_phat": {"ten_bai": track.title, "tac_gia": track.artist},
                    "ghi_chu": "Bài này đang phát rồi, không bật lại từ đầu."}
        if not track.url.startswith("http") and not turn.base_url:
            return {"loi": "Chưa biết địa chỉ mạng của máy để gửi nhạc. Hãy nói thật là chưa bật được."}
        turn.commands.append(track.command(turn.base_url))
        turn.action = self.finder.dance_for(track)
        return {
            "da_bat": {"ten_bai": track.title, "tac_gia": track.artist, "the_loai": ", ".join(track.genres) or "không rõ"},
            "nguon": "nhạc tự có trên máy" if track.source == "nhac_tu_co" else "Jamendo (nhạc Creative Commons)",
            "luu_y": "Nói ngắn gọn đã bật bài gì của ai. Không đọc địa chỉ web.",
        }

    template_emotion = "happy"

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        if "loi" in result:
            return "Mình chưa bật được nhạc bạn muốn. Bạn thử nói tên bài hoặc tâm trạng khác nhé."
        song = result.get("da_bat") or result.get("dang_phat")
        if not song:
            return None
        artist = song.get("tac_gia") or ""
        name = f"bài {song['ten_bai']}" + (f" của {artist}" if artist and artist != "Không rõ tác giả" else "")
        return f"Mình bật {name} cho bạn nghe nha." if "da_bat" in result else f"Mình đang phát {name} rồi đó."

    async def aclose(self) -> None:
        await self.finder.jamendo.aclose()


class StopMusicTool(Tool):
    name = "stop_music"
    description = "Dừng nhạc"
    parameters = {"type": "object", "properties": {}}
    status_state = None
    controls = True
    triggers = re.compile(r"tắt|dừng|ngừng|thôi|stop|đủ rồi|im |im$|tạm dừng|pause|" + MUSIC_WORDS, re.I)
    prompt_hint = "stop_music: gọi khi người dùng bảo dừng, tắt nhạc. Nhân vật sẽ thôi nhảy."

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        turn = turn or TurnContext()
        playing = bool(getattr(turn.state, "music_playing", False))
        turn.commands.append({"cmd": "stop_music"})
        turn.action = "idle"
        return {"da_dung": True} if playing else {"da_dung": True, "ghi_chu": "Lúc này vốn không có nhạc đang phát."}

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        return "Lúc này không có nhạc đang phát mà." if "ghi_chu" in result else "Mình tắt nhạc rồi nha."


class SetVolumeTool(Tool):
    name = "set_volume"
    description = "Chỉnh âm lượng nhạc"
    parameters = {
        "type": "object",
        "properties": {"level": {"type": "number", "description": "0 đến 1", "minimum": 0, "maximum": 1}},
        "required": ["level"],
    }
    status_state = None
    controls = True
    triggers = re.compile(r"âm lượng|nhỏ|to lên|to hơn|to ra|lớn|vặn|tiếng|volume|ồn|ầm", re.I)
    prompt_hint = (
        "set_volume: gọi khi người dùng bảo chỉnh to nhỏ. level từ 0 đến 1. "
        "Người dùng chỉ nói 'nhỏ xuống' hay 'to lên' thì giảm hoặc tăng khoảng 0.2 so với âm lượng hiện tại."
    )

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        turn = turn or TurnContext()
        try:
            level = float(args.get("level"))
        except (TypeError, ValueError):
            return {"loi": "Thiếu mức âm lượng (0 đến 1)."}
        level = round(min(max(level, 0.0), 1.0), 2)
        turn.commands.append({"cmd": "set_volume", "level": level})
        return {"am_luong_moi": f"{round(level * 100)} phần trăm"}

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        level = result.get("am_luong_moi")
        return f"Mình chỉnh âm lượng thành {level} rồi nha." if level else None


def make_music_tools(cfg: dict[str, Any], transport: httpx.AsyncBaseTransport | None = None) -> list[Tool]:
    """Tạo 3 công cụ nhạc theo mục `music` của config/settings.yaml. Client ID Jamendo đọc từ .env."""
    j = cfg.get("jamendo") or {}
    jamendo = JamendoClient(
        os.environ.get(j.get("client_id_env", "JAMENDO_CLIENT_ID")),
        j.get("api_base", "https://api.jamendo.com/v3.0"),
        float(j.get("timeout_seconds", 5)),
        transport=transport,
    )
    if not jamendo.ready:
        log.info("Chưa có JAMENDO_CLIENT_ID trong .env: chỉ tìm nhạc trong thư mục %s/", cfg.get("folder", "nhac"))
    local = LocalLibrary(
        PROJECT_DIR / cfg.get("folder", "nhac"),
        cfg.get("url_path", "/nhac"),
        cfg.get("default_license", "Không rõ giấy phép, chỉ dùng cá nhân"),
    )
    finder = MusicFinder(cfg, local, jamendo)
    return [PlayMusicTool(finder), StopMusicTool(), SetVolumeTool()]


def music_folder(cfg: dict[str, Any]) -> Path:
    return PROJECT_DIR / cfg.get("folder", "nhac")


def is_local_host(host: str) -> bool:
    h = (urlparse(f"//{host}").hostname or "").lower()
    return h in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "") or h.startswith("127.")


def make_tools(env) -> list[Tool]:
    """Cắm vào server (xem bo_nao/tools/registry.py)."""
    return make_music_tools(env.settings["music"])
