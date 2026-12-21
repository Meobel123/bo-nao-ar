"""Công cụ 3: phát nhạc (play_music, stop_music, set_volume).

- Điện thoại phát nhạc: server chỉ chọn bài rồi gửi lệnh play_music (title, artist, url, license) trong commands.
- Tìm trong thư mục nhac/ trước (file mp3 tự có, thông tin ở nhac/danh_sach.yaml), không thấy thì tìm trên Jamendo.
- Trường license đọc từ dữ liệu từng bài, không giả định cả kho dùng tự do.
- Người dùng nêu tên bài hoặc nghệ sĩ thì chỉ bật bài KHỚP đúng yêu cầu; kho không có thì nói thật, không bật bài khác.
- Kèm một điệu nhảy theo thể loại, ngẫu nhiên nếu không biết.
- Đây là công cụ ĐIỀU KHIỂN (controls = True): bị khóa trong lượt đã tra internet.

Jamendo (đọc ngày 2026-12-13): GET https://api.jamendo.com/v3.0/tracks/?client_id=...&format=json
Lỗi báo trong headers.code (0 là thành công; 5 client_id sai; 6 quá giới hạn).
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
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


def main_title(title: str) -> str:
    """Tên bài đã bỏ phần phụ: 'Wake Up (feat. An) [Remix]' → 'wake up'."""
    base = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title)
    base = re.sub(r"\s(feat|ft)\.?\s.*$", " ", base, flags=re.I)
    return fold(base) or fold(title)


def _alike(a: str, b: str, least: float) -> bool:
    """Gần như giống nhau (chịu được một lỗi nghe nhầm nhỏ). Chuỗi ngắn thì phải giống hẳn."""
    a, b = a.replace(" ", ""), b.replace(" ", "")
    return a == b or (min(len(a), len(b)) >= 6 and SequenceMatcher(None, a, b).ratio() >= least)


def same_title(want: str, title: str) -> bool:
    w = fold(want)
    return bool(w) and w in (fold(title), main_title(title))


def same_artist(want: str, artist: str) -> bool:
    w, a = fold(want), fold(artist)
    return bool(w) and bool(a) and _alike(w, a, 0.88)


def split_request(query: str) -> tuple[str, str]:
    """'bật bài Better Now của Post Malone' → ('Better Now', 'Post Malone'). Không tách được: ('', '')."""
    query = unicodedata.normalize("NFC", query)
    m = re.match(r"(.*?)\s+(?:của|cua|by|do)\s+(.+)$", query.strip(), re.I) or re.match(r"(.+?)\s+[-–]\s+(.+)$", query.strip())
    if not m:
        return "", ""
    return strip_request(m.group(1)), strip_request(m.group(2))


# Phần thừa quanh tên bài. So bằng chữ có dấu: bỏ dấu thì "nhẹ" lẫn với "nhé", "thế" lẫn với "the".
_ASK_HEAD = re.compile(
    r"^\s*(?:(?:hãy|bật|mở|phát|play|nghe|cho|giúp)\b\s*(?:(?:cho|giúp)?\s*(?:mình|tôi|tớ|em|anh|chị)\s+)?)+", re.I)
_SONG_NOUN = re.compile(r"^\s*(?:một\s+)?(?:bài hát|bài nhạc|ca khúc|bài|nhạc|song)(?:\s+|$)", re.I)
_ASK_TAIL = re.compile(r"(?:\s+(?:đi|nha|nhé|với|giúp mình|cho mình|cho mình nghe))+\s*[.!?]*$", re.I)


def strip_request(text: str) -> str:
    """'bật cho mình bài Better Now nhé' → 'Better Now'. Tên bài đứng một mình thì giữ nguyên."""
    text = unicodedata.normalize("NFC", text).strip()
    out = _ASK_HEAD.sub("", text)
    asked = out != text
    out = _SONG_NOUN.sub("", out)
    return (_ASK_TAIL.sub("", " " + out) if asked else out).strip()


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

    def find(self, query: str, mood_words: list[str], genres: list[str] | None = None) -> Track | None:
        """genres: người dùng nêu thể loại thì bài tìm theo tâm trạng phải đúng thể loại đó."""
        want_genres = {fold(g) for g in genres or []}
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
            if fold(t.title) and f" {fold(t.title)} " in f" {q} ":
                score += 10
            if words:
                hits = sum(1 for w in words if w in name.split())
                if hits == len(words):
                    score += 5 + hits
            track_moods = {fold(x) for x in t.moods} | {fold(g) for g in t.genres}
            if want_genres:
                if want_genres & track_moods:
                    score += 3 + any(fold(m) in track_moods for m in mood_words)
            elif mood_words and any(fold(m) in track_moods for m in mood_words):
                score += 3
            if score > best_score:
                best, best_score = t, score
        return best

    def match(self, title: str, artist: str) -> Track | None:
        """Bài khớp đúng tên bài và nghệ sĩ người dùng nêu (thiếu cái nào thì chỉ so cái còn lại)."""
        found = []
        for t in self.tracks():
            if title:
                w, name = fold(title), fold(t.title)
                part = len(w.split()) >= 2 and f" {w} " in f" {name} "  # nói tắt tên bài dài
                if not (same_title(title, t.title) or part or _alike(w, main_title(t.title), 0.85)):
                    continue
            if artist:
                w, a = set(fold(artist).split()), set(fold(t.artist).split())
                if not (w and w <= a) and not _alike(fold(artist), fold(t.artist), 0.8):
                    continue
            found.append(t)
        if title:  # tên giống hẳn được ưu tiên hơn tên gần giống
            found.sort(key=lambda t: not same_title(title, t.title))
            return found[0] if found else None
        return random.choice(found) if found else None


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

    async def _fetch(self, **search: Any) -> list[Track]:
        params: dict[str, Any] = {
            "client_id": self._client_id,
            "format": "json",
            "limit": 20,
            "include": "musicinfo",
            "audioformat": "mp32",
            **search,
        }
        try:
            r = await self._http.get(self._url, params=params)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise MusicError(f"Không gọi được Jamendo: {type(e).__name__}") from e
        head = data.get("headers", {}) if isinstance(data, dict) else {}
        if r.status_code >= 400 or head.get("code", 0) != 0:
            # Không ghi params (có client_id).
            raise MusicError(f"Jamendo báo lỗi {r.status_code}/{head.get('code')}: {str(head.get('error_message'))[:150]}")
        out = []
        for item in data.get("results", []):
            audio = item.get("audio")
            if not isinstance(audio, str) or not audio.startswith("http"):
                continue
            tags_info = (item.get("musicinfo") or {}).get("tags") or {}
            out.append(Track(
                # Jamendo trả tên dạng HTML ("A &amp; B").
                title=html.unescape(str(item.get("name") or "")).strip() or "Không rõ tên",
                artist=html.unescape(str(item.get("artist_name") or "")).strip() or "Không rõ tác giả",
                url=audio,
                license=license_name(item.get("license_ccurl")) or "Không rõ giấy phép (Jamendo)",
                source="jamendo",
                genres=[str(g) for g in tags_info.get("genres", [])],
                moods=[str(v) for v in tags_info.get("vartags", [])],
            ))
        return out

    async def _fetch_all(self, *searches: dict[str, Any]) -> list[Track]:
        """Tìm nhiều kiểu cùng lúc. Chỉ báo lỗi khi mọi kiểu đều lỗi."""
        results = await asyncio.gather(*(self._fetch(**s) for s in searches), return_exceptions=True)
        ok = [r for r in results if not isinstance(r, BaseException)]
        if not ok:
            raise results[0]
        return [t for r in ok for t in r]

    async def find_by_tags(self, tags: list[str], genres: list[str] | None = None) -> Track | None:
        """Bài được nghe nhiều trong tháng, theo thẻ tâm trạng (không có thẻ: bài nào cũng được).
        Có genres ("jazz thư giãn") thì bài phải đúng thể loại; tâm trạng chỉ để chọn trong số đó.
        (fuzzytags của Jamendo là "có một trong các thẻ", nên không gộp thể loại với tâm trạng.)"""
        if not self._client_id:
            return None
        if genres:
            want = {fold(g) for g in genres}
            found = [t for t in await self._fetch(order="popularity_month", fuzzytags=" ".join(genres))
                     if want & {fold(g) for g in t.genres + t.moods}]
            mood = {fold(t) for t in tags} - want
            return next((t for t in found if mood & {fold(g) for g in t.genres + t.moods}), found[0] if found else None)
        search = {"fuzzytags": " ".join(tags)} if tags else {}  # dạng rock+pop trong tài liệu
        found = await self._fetch(order="popularity_month", **search)
        return found[0] if found else None

    async def match(self, title: str, artist: str) -> Track | None:
        """Bài khớp đúng tên bài và nghệ sĩ. Jamendo hay trả cả bài gần giống, nên luôn so lại từng bài."""
        if not self._client_id or not (title or artist):
            return None
        exact = {k: v for k, v in (("name", title), ("artist_name", artist)) if v}
        found = await self._fetch_all(exact, {"search": f"{title} {artist}".strip()})
        for t in found:
            if (not title or same_title(title, t.title)) and (not artist or same_artist(artist, t.artist)):
                return t
        return None

    async def match_words(self, query: str) -> Track | None:
        """Chỉ có vài từ, không rõ là gì: phải đúng là tên bài, đúng là nghệ sĩ, hoặc đúng là thể loại của bài."""
        words = {w for w in fold(query).split() if w not in FILLER}
        if not self._client_id or not words:
            return None
        found = await self._fetch_all({"name": query}, {"search": query})
        for t in found:
            if same_title(query, t.title) or same_artist(query, t.artist):
                return t
        for t in found:
            if words <= {w for g in t.genres + t.moods for w in fold(g).split()}:
                return t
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
        self.genre_moods = set(cfg.get("genre_moods") or [])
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

    async def find(self, query: str = "", title: str = "", artist: str = "") -> Track | None:
        """Tìm bài. Có tên bài hoặc nghệ sĩ thì chỉ trả bài khớp đúng, không có thì None (không thay bằng bài khác)."""
        title, artist = title.strip(), artist.strip()
        moods = {fold(m) for m in self.moods}
        if title and fold(strip_request(title)) in moods:
            query, title = title, ""  # LLM để tâm trạng vào ô tên bài
        if title or artist:
            return await self._find_exact([(title, artist)])
        words, tags = self.mood_of(query)
        split = split_request(query)
        if any(split) and split[1]:
            # Tên bài cũng có thể chứa chữ "của": thử cả câu trước, rồi tới "bài … của …".
            whole = (strip_request(query), "")
            return await self._find_exact([whole, ("", split[1]) if fold(split[0]) in moods else split])
        genres = [t for w in words if w in self.genre_moods for t in self.moods[w]]
        track = self.local.find(query, words, genres)
        if track:
            return track
        name = strip_request(query)
        if words or not name:
            return await self.jamendo.find_by_tags(tags, genres)
        return await self.jamendo.match_words(name)

    async def _find_exact(self, wants: list[tuple[str, str]]) -> Track | None:
        for want in wants:
            if track := self.local.match(*want):
                return track
        results = await asyncio.gather(*(self.jamendo.match(*w) for w in wants), return_exceptions=True)
        for r in results:
            if isinstance(r, Track):
                return r
        for r in results:
            if isinstance(r, BaseException):
                raise r
        return None

    def dance_for(self, track: Track) -> str:
        # "pop" quá chung, nhiều bài gắn kèm thể loại khác (pop + hiphop): xét thể loại kia trước.
        genres = sorted((fold(g) for g in track.genres), key=lambda g: g == "pop") + [fold(m) for m in track.moods]
        for g in genres:  # thể loại đầu tiên khớp được thì dùng
            for dance, keys in self.dance_by_genre.items():
                if g in keys:
                    return dance
        return self.rng.choice(sorted(DANCES))


# ----- Công cụ -----

# Không dùng chữ "bài" đứng riêng: "bài hay ghê" là khen bài, không phải nhờ bật nhạc.
MUSIC_WORDS = r"nhạc|bài hát|bài khác|bài nữa|đổi bài|bật|mở|phát|nghe|playlist|music|song|play"


# Bảo bật nhạc rõ ràng, động từ ở đầu câu. "Chơi bài" là đánh bài nên "chơi" phải đi với "nhạc".
ASK_PLAY = re.compile(
    r"^\W*(?:(?:mây|bạn|em|ơi|à|này|ok|okay|rồi|giờ|vậy|thì|hãy|làm ơn|giúp|mình|tôi|cho|muốn)\W+)*"
    r"(?:(?:bật|mở|phát)\b.*\b(?:nhạc|bài)|(?:chơi|nghe)\b.*\b(?:nhạc|bài hát))\b",
    re.I,
)
NOT_PLAY = re.compile(r"\b(?:đừng|không|gì|nào|sao|thích|to lên|to hơn|to ra|nhỏ|lớn|âm lượng|volume|tắt|dừng|ngừng)\b", re.I)


class PlayMusicTool(Tool):
    name = "play_music"
    description = "Bật nhạc theo tên bài, nghệ sĩ hoặc tâm trạng"
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "tên bài, nghệ sĩ hoặc tâm trạng (ví dụ: nhẹ nhàng, sôi động)",
            },
            "title": {"type": "string", "description": "tên bài, nếu người dùng nêu đúng một bài"},
            "artist": {"type": "string", "description": "tên ca sĩ hoặc nghệ sĩ, nếu người dùng nêu"},
        },
        "required": ["query"],
    }
    status_state = None  # Unity đã nhận "thinking"; hợp đồng không có trạng thái riêng cho nhạc
    controls = True
    triggers = re.compile(MUSIC_WORDS, re.I)
    prompt_hint = (
        "play_music: CHỈ gọi khi người dùng nhờ bật nhạc, mở hoặc đổi bài. query là tên bài, nghệ sĩ hoặc tâm trạng. "
        "Người dùng nêu tên bài hay nghệ sĩ thì điền thêm title, artist, viết đúng như họ nói. "
        "Người dùng khen bài, hỏi về bài đang phát hay nói chuyện khác thì KHÔNG gọi. "
        "Bật được thì nói ngắn gọn tên bài và tác giả (để ghi công), không đọc địa chỉ web; "
        "nhân vật sẽ tự nhảy theo nhạc. Không tìm thấy thì nói thật là không có bài đó, không nói là đã bật, "
        "rồi gợi ý nghe nhạc theo tâm trạng."
    )

    skipped_text = "Mình chưa bật được nhạc, bạn nói lại tên bài hoặc tâm trạng muốn nghe giúp mình nhé."

    def __init__(self, finder: MusicFinder):
        self.finder = finder

    def must_run(self, user_text: str) -> bool:
        return bool(ASK_PLAY.search(user_text)) and not NOT_PLAY.search(user_text)

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        turn = turn or TurnContext()
        query, title, artist = (str(args.get(k) or "").strip()[:100] for k in ("query", "title", "artist"))
        try:
            track = await self.finder.find(query, title, artist)
        except MusicError as e:
            log.warning("Tìm nhạc lỗi: %s", e)
            return {"loi": "Chưa tìm được nhạc lúc này (kho nhạc trên mạng lỗi). Hãy nói thật và đề nghị thử lại sau."}
        if track is None:
            want = f"{title} của {artist}" if title and artist else title or artist or query
            return {"loi": f"Không tìm thấy '{want}' (kho chỉ có nhạc trên máy và nhạc độc lập Jamendo). Chưa bật bài nào. "
                           "Hãy nói thật và gợi ý bài hoặc tâm trạng khác.", "khong_co": want}
        state = turn.state
        now = getattr(state, "track", None) or {}
        if getattr(state, "music_playing", False) and (now.get("title"), now.get("artist")) == (track.title, track.artist):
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

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        if result.get("khong_co"):
            return f"Mình không tìm thấy {result['khong_co']}. Bạn thử bài khác hoặc nói tâm trạng muốn nghe nhé."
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
    triggers = re.compile(r"\b(tắt|dừng|ngừng|thôi|stop|đủ rồi|im|tạm dừng|pause)\b|" + MUSIC_WORDS, re.I)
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
    # Khớp nguyên chữ: "buồn" có chứa "ồn" (lỗi thật ngày 2026-12-21).
    triggers = re.compile(r"\b(âm lượng|nhỏ|to lên|to hơn|to ra|lớn|vặn|tiếng|volume|ồn|ầm)\b", re.I)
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
