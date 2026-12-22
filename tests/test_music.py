"""Kiểm tra công cụ nhạc: thư mục nhac/, Jamendo (mạng giả), điệu nhảy, lệnh trong reply, music_ended."""

import asyncio
import json
import random

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

import bo_nao.app as app_mod
from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.brain import Brain
from bo_nao.llm import LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.state import DANCES, CharacterState
from bo_nao.tools import TurnContext
from bo_nao.tools.music import (
    correct_heard,
    JamendoClient,
    LocalLibrary,
    MusicError,
    MusicFinder,
    PlayMusicTool,
    SetVolumeTool,
    StopMusicTool,
    Track,
    fold,
    license_name,
    strip_request,
)
from tests.conftest import FakeLLM, reply_json, tool_call
from tests.test_search import make_tool as make_search_tool

MUSIC_CFG = config.settings()["music"]

JAMENDO_OK = {
    "headers": {"status": "success", "code": 0, "error_message": "", "warnings": "", "results_count": 2},
    "results": [
        {"id": "1", "name": "Không có audio", "artist_name": "X", "audio": "", "license_ccurl": ""},
        {
            "id": "2",
            "name": "Calm Morning",
            "artist_name": "Lena Piano",
            "audio": "https://prod-1.storage.jamendo.com/?trackid=2&format=mp32",
            "license_ccurl": "http://creativecommons.org/licenses/by-nc-sa/3.0/",
            "musicinfo": {"tags": {"genres": ["classical", "piano"], "vartags": ["calm"]}},
        },
    ],
}


def run(coro):
    return asyncio.run(coro)


def make_library(tmp_path, meta=None, files=("Better Now - Post Malone.mp3", "Mưa Hồng - Trịnh Công Sơn.mp3")):
    for f in files:
        (tmp_path / f).write_bytes(b"ID3 khong phai mp3 that")
    if meta is not None:
        (tmp_path / "danh_sach.yaml").write_text(yaml.safe_dump(meta, allow_unicode=True), encoding="utf-8")
    return LocalLibrary(tmp_path, "/nhac", "Không rõ giấy phép, chỉ dùng cá nhân")


class Net:
    def __init__(self, handler=None):
        self.requests = []
        self.handler = handler or (lambda r: httpx.Response(200, json=JAMENDO_OK))

    def __call__(self, req):
        self.requests.append(req)
        return self.handler(req)


def jamendo(handler=None, client_id="cid-test"):
    net = Net(handler)
    j = JamendoClient(client_id, "https://api.jamendo.com/v3.0", 5, transport=httpx.MockTransport(net))
    j.net = net
    return j


def finder(tmp_path, meta=None, handler=None, files=None, seed=1):
    lib = make_library(tmp_path, meta, **({"files": files} if files is not None else {}))
    return MusicFinder(MUSIC_CFG, lib, jamendo(handler), random.Random(seed))


# ----- Khai báo đúng bản giao việc -----

def test_declarations_match_spec():
    play, stop, vol = PlayMusicTool(None), StopMusicTool(), SetVolumeTool()
    assert play.name == "play_music" and play.description == "Bật nhạc theo tên bài, nghệ sĩ hoặc tâm trạng"
    assert play.parameters["properties"]["query"]["description"] == "tên bài, nghệ sĩ hoặc tâm trạng (ví dụ: nhẹ nhàng, sôi động)"
    assert stop.name == "stop_music" and stop.description == "Dừng nhạc"
    assert vol.name == "set_volume" and vol.parameters["properties"]["level"]["description"] == "0 đến 1"
    assert play.controls and stop.controls and vol.controls  # bị khóa khi lượt đã tra internet


def test_fold_and_license_name():
    assert fold("Nhẹ Nhàng!") == "nhe nhang" and fold("Đà Lạt") == "da lat"
    assert license_name("http://creativecommons.org/licenses/by-nc-sa/3.0/") == \
        "CC BY-NC-SA 3.0 (http://creativecommons.org/licenses/by-nc-sa/3.0/)"
    assert license_name("") == ""


# ----- Thư mục nhac/ -----

def test_local_tracks_from_filename_and_list_file(tmp_path):
    meta = {"Better Now - Post Malone.mp3": {"the_loai": ["hiphop"], "tam_trang": ["sôi động"],
                                             "giay_phep": "Bản quyền Republic Records, chỉ dùng cá nhân"}}
    lib = make_library(tmp_path, meta)
    tracks = {t.title: t for t in lib.tracks()}
    better = tracks["Better Now"]
    assert better.artist == "Post Malone" and better.license == "Bản quyền Republic Records, chỉ dùng cá nhân"
    assert better.genres == ["hiphop"] and better.url == "/nhac/Better%20Now%20-%20Post%20Malone.mp3"
    mua = tracks["Mưa Hồng"]
    assert mua.artist == "Trịnh Công Sơn" and mua.license == "Không rõ giấy phép, chỉ dùng cá nhân"  # không giả định tự do


@pytest.mark.parametrize("query, title", [
    ("Better Now", "Better Now"), ("bật bài better now nhé", "Better Now"), ("Post Malone", "Better Now"),
    ("mưa hồng", "Mưa Hồng"), ("nhạc Trịnh Công Sơn", "Mưa Hồng"),
])
def test_local_find_by_name_or_artist(tmp_path, query, title):
    t = make_library(tmp_path).find(query, [])
    assert t is not None and t.title == title


def test_local_find_by_mood(tmp_path):
    lib = make_library(tmp_path, {"Mưa Hồng - Trịnh Công Sơn.mp3": {"tam_trang": ["nhẹ nhàng"]}})
    assert lib.find("nhẹ nhàng", ["nhẹ nhàng"]).title == "Mưa Hồng"
    assert lib.find("sôi động", ["sôi động"]) is None


def test_local_generic_request_plays_any(tmp_path):
    assert make_library(tmp_path).find("bật nhạc đi", []) is not None


def test_local_no_match_and_empty_folder(tmp_path):
    assert make_library(tmp_path).find("Taylor Swift", []) is None
    assert LocalLibrary(tmp_path / "khong-co").find("gì cũng được", []) is None


# ----- Jamendo -----

def test_jamendo_search_by_name():
    j = jamendo()
    t = run(j.match("calm morning", "Lena Piano"))
    p, p2 = (r.url.params for r in j.net.requests)
    assert p["client_id"] == "cid-test" and p["format"] == "json"
    assert (p["name"], p["artist_name"], p2["search"]) == ("calm morning", "Lena Piano", "calm morning Lena Piano")
    assert p["include"] == "musicinfo" and p["audioformat"] == "mp32"
    assert t.title == "Calm Morning" and t.artist == "Lena Piano" and t.source == "jamendo"
    assert t.url.startswith("https://") and t.license.startswith("CC BY-NC-SA 3.0")  # đọc từ dữ liệu bài
    assert t.genres == ["classical", "piano"]


def test_jamendo_search_by_mood_tags():
    j = jamendo()
    run(j.list_by_tags(["relaxing", "calm"]))
    p = j.net.requests[0].url.params
    assert p["fuzzytags"] == "relaxing calm" and "search" not in p


def test_jamendo_without_client_id_no_network():
    j = jamendo(client_id="")
    assert run(j.match("x", "")) is None and run(j.list_by_tags([])) == [] and j.net.requests == []


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(200, json={"headers": {"status": "failed", "code": 5, "error_message": "bad id"}, "results": []}),
    lambda r: httpx.Response(500, text="oops"),
    lambda r: (_ for _ in ()).throw(httpx.ConnectError("mất mạng")),
])
def test_jamendo_errors_raise(handler):
    with pytest.raises(MusicError):
        run(jamendo(handler).match("x", ""))


def test_jamendo_no_results():
    j = jamendo(lambda r: httpx.Response(200, json={"headers": {"code": 0}, "results": []}))
    assert run(j.match("xyz", "")) is None


# ----- Đúng bài người dùng nêu, không bật bài khác -----

def results(*songs):
    """Jamendo giả trả các bài (tên, nghệ sĩ, thể loại) cho mọi câu tìm, kể cả khi không khớp."""
    items = [{"name": n, "artist_name": a, "audio": f"https://x/{i}.mp3", "license_ccurl": "",
              "musicinfo": {"tags": {"genres": list(g), "vartags": []}}} for i, (n, a, *g) in enumerate(songs)]
    return lambda r: httpx.Response(200, json={"headers": {"code": 0}, "results": items})


@pytest.mark.parametrize("title, artist, songs", [
    # Những lần bật nhầm thật ngày 2026-12-19.
    ("Lạc trôi", "Sơn Tùng M-TP", [("Noi Vuc Noi Troi", "Tembelek")]),
    ("Shape of You", "Ed Sheeran", [("The Shape Of Hope", "Music-Panda"), ("podnebo prod. - shape of you | FREE", "podnebo prod.")]),
    ("Hello", "Adele", [("hello", "roughcopies"), ("Rays by Adele Vivari", "Adele Vivari")]),
    ("Wake Up", "Alexander Nakarada", [("Wake Up", "NxSG")]),
    ("", "Adele", [("Rays", "Adele Vivari")]),
    ("Shape of You", "", [("The Shape Of Hope", "Music-Panda")]),
])
def test_wrong_song_is_never_played(tmp_path, title, artist, songs):
    f = finder(tmp_path, handler=results(*songs))
    assert run(f.find(title=title, artist=artist)) is None
    said = f"{title} của {artist}" if title and artist else title or artist
    assert run(f.find(f"bật bài {said} đi")) is None  # LLM chỉ điền query thì cũng vậy


@pytest.mark.parametrize("args", [
    {"title": "Red Light", "artist": "Egor Budennyy"}, {"title": "red light", "artist": "egor budenny"},
    {"query": "Red Light của Egor Budennyy"}, {"query": "bật bài Red Light của Egor Budennyy nhé"}, {"title": "Red Light"},
])
def test_right_song_is_picked_even_when_listed_later(tmp_path, args):
    f = finder(tmp_path, handler=results(("Red", "Crispy Man"), ("LOW", "Egor Budennyy"), ("RED LIGHT (feat. An)", "Egor Budennyy")))
    t = run(f.find(**args))
    assert t.title == "RED LIGHT (feat. An)" and t.artist == "Egor Budennyy"


@pytest.mark.parametrize("query, title", [
    ("jazz thư giãn", {"Jazz Nhanh", "Jazz Êm"}),  # lỗi thật ngày 2026-12-21: ra bài lofi hip hop
    ("nhạc jazz", {"Jazz Nhanh", "Jazz Êm"}), ("nhạc hip hop", {"Lofi"}), ("rock buồn", {None}),
])
def test_named_genre_must_match(tmp_path, query, title):
    f = finder(tmp_path, files=[], handler=results(
        ("Lofi", "A", "hiphop", "relaxing"), ("Jazz Nhanh", "B", "jazz"), ("Jazz Êm", "C", "jazz", "lounge")))
    t = run(f.find(query))
    assert (t.title if t else None) in title


def test_named_genre_must_match_in_own_library(tmp_path):
    lib = make_library(tmp_path, {"A.mp3": {"ten": "A", "the_loai": ["pop"], "tam_trang": ["sôi động"]},
                                  "B.mp3": {"ten": "B", "the_loai": ["rock"]}}, files=["A.mp3", "B.mp3"])
    assert lib.find("rock sôi động", ["sôi động", "rock"], ["rock"]).title == "B"
    assert lib.find("jazz sôi động", ["sôi động", "jazz"], ["jazz"]) is None
    assert lib.find("sôi động", ["sôi động"]).title == "A"


def many(n=20, genre="pop"):
    return results(*((f"Bài {i}", f"Nghệ sĩ {i}", genre) for i in range(n)))


@pytest.mark.parametrize("query", ["nhạc pop", "bật nhạc đi", "", "sôi động", "bài khác"])
def test_same_request_gives_different_songs(tmp_path, query):
    """Lỗi thật ngày 2026-12-22: xin kiểu gì cũng ra đúng một bài đứng đầu bảng."""
    f = finder(tmp_path, files=[], handler=many())
    got = []
    for _ in range(12):
        t = run(f.find(query))
        f.played(t)
        got.append(t.title)
    assert len(set(got)) == 12


def test_own_songs_are_not_repeated_while_others_exist(tmp_path):
    f = finder(tmp_path, {"A.mp3": {"ten": "A", "the_loai": ["pop"], "tam_trang": ["sôi động"]}}, files=["A.mp3"], handler=many())
    got = []
    for q in ["sôi động", "nhạc pop", "bật nhạc đi", "sôi động"]:
        t = run(f.find(q))
        f.played(t)
        got.append(t.title)
    assert got[0] == "A" and "A" not in got[1:]
    assert run(f.find(title="A")).title == "A"  # nêu đích danh thì vẫn bật


def test_only_songs_available_are_reused(tmp_path):
    files = {"A.mp3": {"ten": "A"}, "B.mp3": {"ten": "B"}}
    f = finder(tmp_path, files, files=list(files), handler=lambda r: httpx.Response(500, text="oops"))
    got = []
    for _ in range(4):
        t = run(f.find("bật nhạc đi"))
        f.played(t)
        got.append(t.title)
    assert set(got[:2]) == {"A", "B"} and got[2:] == got[:2]


def test_genre_word_is_not_a_song_title(tmp_path):
    """Xin "nhạc bolero" không bật một bài khác loại chỉ vì nó tên là Bolero."""
    songs = [("Bolero", "X", "drumnbass"), *((f"B{i}", "Y", "bolero") for i in range(4))]
    assert run(finder(tmp_path, files=[], handler=results(*songs)).find("nhạc bolero")).title != "Bolero"


@pytest.mark.parametrize("said, args, stays", [
    ("bật nhạc rock đi", {"query": "Bài 0", "title": "Bài 0"}, False),
    ("đổi bài khác đi", {"query": "Bài 0 của Nghệ sĩ 0", "title": "Bài 0", "artist": "Nghệ sĩ 0"}, False),
    ("đổi bài khác đi", {"query": "bài khác"}, False),
    ("bật lại bài lúc nãy", {"query": "Bài 0", "title": "Bài 0"}, True),
    ("bật Bài 0 đi", {"query": "Bài 0", "title": "Bài 0"}, True),
])
def test_llm_filling_old_title_does_not_repeat_song(tmp_path, said, args, stays):
    f = finder(tmp_path, files=[], handler=many(genre="rock"))
    f.played(Track("Bài 0", "Nghệ sĩ 0", "https://x/0.mp3", "", "jamendo"))
    turn = TurnContext(user_text=said)
    run(PlayMusicTool(f).run(args, turn))
    assert (turn.commands[0]["title"] == "Bài 0") is stays


def test_every_genre_differs_without_own_files(tmp_path):
    """Lỗi thật ngày 2026-12-22 trên máy Windows: không có mp3, xin kiểu gì cũng ra bài đứng đầu Jamendo."""
    songs = [("Cosmic Inspiration", "ZaharVips", "futurebass", "acoustic"), *((f"{g}{i}", "X", g) for g in ("jazz", "hiphop", "pop") for i in range(5))]
    f = finder(tmp_path, files=[], handler=results(*songs))
    for q, g in [("nhạc jazz", "jazz"), ("hip hop", "hiphop"), ("hiphop", "hiphop"), ("nhạc pop", "pop")]:
        t = run(f.find(q))
        f.played(t)
        assert g in t.genres


@pytest.mark.parametrize("outputs", [
    [reply_json("Được rồi, mình đổi sang nhạc jazz ngay đây!")],  # nói suông, lỗi thật ngày 2026-12-22
    [LLMError("bad_response", "quá tải", 503)], [30],
])
def test_server_plays_music_itself_when_llm_does_not(tmp_path, monkeypatch, outputs):
    monkeypatch.setattr("bo_nao.brain.OWN_WAIT_SECONDS", 0.1)
    b = music_brain(tmp_path, FakeLLM(outputs))
    b.tools["play_music"] = PlayMusicTool(finder(tmp_path, files=[], handler=many(genre="jazz")))
    r = respond(b, "đổi sang nhạc jazz đi", CharacterState(music_playing=True, posture="dancing", current_action="hiphop"))
    assert [c["cmd"] for c in r.reply.commands] == ["play_music"]
    assert r.reply.commands[0]["title"] in r.reply.text and r.reply.action == "dance_rumba"


def test_server_plays_nothing_when_song_not_found(tmp_path):
    b = music_brain(tmp_path, FakeLLM([reply_json("Mình mở Lạc Trôi nha!")]))
    b.tools["play_music"] = PlayMusicTool(finder(tmp_path, files=[], handler=many()))
    r = respond(b, "mở bài Lạc Trôi đi", CharacterState())
    assert r.reply.commands == [] and "không tìm thấy Lạc Trôi" in r.reply.text


def test_other_song_keeps_last_mood(tmp_path):
    seen = []

    def handler(r):
        seen.append(r.url.params.get("fuzzytags"))
        return many(genre="jazz")(r)

    tool = PlayMusicTool(finder(tmp_path, files=[], handler=handler))
    run(tool.run({"query": "nhạc jazz"}, TurnContext(user_text="bật nhạc jazz")))
    run(tool.run({"query": "bài khác"}, TurnContext(user_text="đổi bài khác đi")))
    assert set(seen) == {"jazz"}


def test_song_list_is_kept_when_jamendo_blocks_us(tmp_path, monkeypatch):
    """Lỗi 429 thật ngày 2026-12-22: vẫn đổi được bài nhờ danh sách đã lấy."""
    calls = []

    def handler(r):
        calls.append(1)
        return many()(r) if len(calls) == 1 else httpx.Response(429, text="error code: 1015")

    f = finder(tmp_path, files=[], handler=handler)
    a = run(f.find("nhạc pop"))
    f.played(a)
    assert run(f.find("nhạc pop")).title != a.title and len(calls) == 1  # chưa hết hạn: không gọi lại
    monkeypatch.setattr("bo_nao.tools.music.LIST_KEEP_SECONDS", 0)
    assert run(f.find("nhạc pop")).title != a.title and len(calls) == 2
    with pytest.raises(MusicError, match="429"):
        run(f.find("nhạc rock"))


# ----- Tắt nhạc bằng giọng nói -----

@pytest.mark.parametrize("text", [
    "tắt nhạc", "Tắt nhạc đi.", "Mây ơi, tắt nhạc giúp mình với", "dừng nhạc lại", "ngưng bài hát này đi", "tắt cái nhạc đó đi",
    "đừng bật nhạc nữa", "thôi không nghe nhạc nữa", "nhạc tắt đi", "la la la tắt nhạc đi em ơi", "stop music",
])
@pytest.mark.parametrize("playing", [True, False])
def test_stop_order_runs_without_llm(tmp_path, text, playing):
    """Gemini quá tải (FakeLLM không có câu trả lời nào) thì vẫn tắt được."""
    state = CharacterState(posture="dancing", current_action="hiphop", music_playing=playing)
    r = respond(music_brain(tmp_path, FakeLLM([])), text, state)
    assert r.reply.commands == [{"cmd": "stop_music"}] and r.reply.action == "idle" and r.reply.text


@pytest.mark.parametrize("text", [
    "tắt đi", "Dừng lại", "thôi", "im lặng đi", "đủ rồi", "Mây ơi dừng lại đi",
    "Tắt nhạt đi", "Hình nhạc lại", "Tình nhạc lại",  # máy nghe nhầm, đo thật ngày 2026-12-22
])
def test_short_or_misheard_stop_only_while_playing(text):
    tool = StopMusicTool()
    on = CharacterState(posture="dancing", current_action="hiphop", music_playing=True)
    assert tool.wanted(text) and tool.instant(text, on)
    assert not tool.instant(text, CharacterState())


@pytest.mark.parametrize("text", [
    "đừng tắt nhạc", "bật nhạc đi", "nhạc hay quá", "tắt bài này rồi bật bài khác", "hết bài thì tắt nhạc nha", "10 phút nữa tắt nhạc",
    "mình vừa tắt nhạc xong", "thôi kể chuyện cười đi", "mở nhạc nhỏ lại", "tắt nhạc rồi kể chuyện đi", "dừng lại ở đây một chút rồi đi tiếp", "đúng nhạc mình thích",
])
def test_not_a_plain_stop_order(text):
    assert not StopMusicTool().instant(text, CharacterState(music_playing=True))


def test_stop_here_while_following_is_left_to_llm():
    assert not StopMusicTool().instant("dừng lại", CharacterState(music_playing=True, following=True))


def test_artist_only_and_genre_words(tmp_path):
    f = finder(tmp_path, handler=results(("Red", "Crispy Man", "rock"), ("Low", "Egor Budennyy", "lofi")))
    assert run(f.find(artist="Egor Budennyy")).title == "Low"
    assert run(f.find("nhạc của Egor Budennyy")).title == "Low"
    assert run(f.find("nhạc lofi")).title == "Low"
    assert run(f.find("nhạc dân ca")) is None


@pytest.mark.parametrize("args, title", [
    ({"title": "Better Now", "artist": "Post Malone"}, "Better Now"), ({"query": "Better Now của Post Malone"}, "Better Now"),
    ({"title": "better nao", "artist": "post malon"}, "Better Now"), ({"title": "Mưa Hồng"}, "Mưa Hồng"),
    ({"artist": "Trịnh Công Sơn"}, "Mưa Hồng"), ({"query": "nhạc của Trịnh Công Sơn"}, "Mưa Hồng"),
    ({"title": "Better Now", "artist": "Lady Gaga"}, None),
])
def test_local_song_matched_by_title_and_artist(tmp_path, args, title):
    t = run(finder(tmp_path, handler=results()).find(**args))
    assert (t.title if t else None) == title


@pytest.mark.parametrize("said, name", [
    ("bật cho mình bài Better Now nhé", "Better Now"), ("mở nhạc nhẹ nhàng đi", "nhẹ nhàng"), ("bài hát Mưa Hồng", "Mưa Hồng"),
    ("Em của ngày hôm qua", "Em của ngày hôm qua"), ("Thế giới của em", "Thế giới của em"), ("Đừng đi", "Đừng đi"), ("bật nhạc đi", ""),
    ("nghe Đi đu đưa đi", "Đi đu đưa"),
])
def test_strip_request_keeps_song_name(said, name):
    assert strip_request(said) == name


def test_title_containing_cua_is_tried_whole(tmp_path):
    f = finder(tmp_path, handler=results(), files=("Chuyện Của Mùa Đông - Hà Anh Tuấn.mp3",))
    assert run(f.find("bật bài Chuyện của mùa đông")).artist == "Hà Anh Tuấn"


def test_mood_in_title_field_still_finds_music(tmp_path):
    f = finder(tmp_path)
    assert run(f.find(title="nhẹ nhàng")).title == "Calm Morning"
    assert "fuzzytags" in f.jamendo.net.requests[0].url.params


def test_one_jamendo_search_failing_is_not_fatal(tmp_path):
    ok = results(("Red Light", "Egor Budennyy"))
    f = finder(tmp_path, handler=lambda r: httpx.Response(500) if "name" in r.url.params else ok(r))
    assert run(f.find(title="Red Light", artist="Egor Budennyy")).title == "Red Light"


def test_jamendo_names_are_unescaped(tmp_path):
    f = finder(tmp_path, handler=results(("Ting &amp; Tung", "A&#039;B")))
    t = run(f.find(title="Ting & Tung"))
    assert (t.title, t.artist) == ("Ting & Tung", "A'B")


def test_brain_song_not_found_no_music_no_dance(tmp_path):
    llm = FakeLLM([tool_call("play_music", query="24K Magic", title="24K Magic", artist="Bruno Mars"),
                   reply_json("Mình không có bài 24K Magic rồi, nghe nhạc sôi động nhé?", "hiphop")])
    r = respond(music_brain(tmp_path, llm, handler=results(("Magic", "Ai Đó"))), "bật bài 24K Magic của Bruno Mars", CharacterState())
    assert r.reply.commands == [] and r.reply.action is None
    assert "24K Magic" in r.reply.text  # tên bài có chữ số không bị coi là số liệu bịa


# ----- Thứ tự tìm và điệu nhảy -----

def test_local_first_then_jamendo(tmp_path):
    f = finder(tmp_path)
    assert run(f.find("Better Now")).source == "nhac_tu_co" and f.jamendo.net.requests == []
    t = run(f.find("nhẹ nhàng"))
    assert t.source == "jamendo"
    assert "relaxing" in f.jamendo.net.requests[0].url.params["fuzzytags"]


@pytest.mark.parametrize("genres, dance", [
    (["hiphop"], "hiphop"), (["rap", "pop"], "hiphop"), (["latin"], "dance_rumba"), (["reggaeton"], "dance_rumba"),
    (["rock"], "dance_passion"), (["electronic"], "dance_passion"), (["classical"], "dance_graceful"),
    (["Piano"], "dance_graceful"),
    # Bảng của bản giao việc V3.
    (["pop"], "dance_graceful"), (["ballad"], "dance_graceful"), (["country"], "dance_rumba"), (["đồng quê"], "dance_rumba"),
    (["hawaiian"], "dance_rumba"), (["R&B"], "dance_rumba"), (["rnb"], "dance_rumba"), (["jazz"], "dance_rumba"),
    (["boombap"], "hiphop"), (["trap"], "hiphop"), (["pop", "hiphop"], "hiphop"), (["pop", "electronic"], "dance_passion"),
])
def test_dance_by_genre(tmp_path, genres, dance):
    f = finder(tmp_path)
    assert f.dance_for(Track("a", "b", "u", "l", "jamendo", genres=genres)) == dance


def test_dance_random_when_genre_unknown(tmp_path):
    f = finder(tmp_path)
    picks = {f.dance_for(Track("a", "b", "u", "l", "jamendo")) for _ in range(40)}
    assert picks <= DANCES and len(picks) > 1


# ----- Công cụ -----

def test_play_tool_builds_command_with_network_address(tmp_path):
    tool = PlayMusicTool(finder(tmp_path, {"Better Now - Post Malone.mp3": {"the_loai": ["hiphop"]}}))
    turn = TurnContext(base_url="http://192.168.1.50:8000")
    out = run(tool.run({"query": "Better Now"}, turn))
    assert out["da_bat"] == {"ten_bai": "Better Now", "tac_gia": "Post Malone", "the_loai": "hiphop"}
    assert turn.commands == [{
        "cmd": "play_music", "title": "Better Now", "artist": "Post Malone",
        "url": "http://192.168.1.50:8000/nhac/Better%20Now%20-%20Post%20Malone.mp3",
        "license": "Không rõ giấy phép, chỉ dùng cá nhân",
    }]
    assert turn.action == "hiphop"
    assert "localhost" not in json.dumps(turn.commands)


def test_play_tool_not_found_is_honest(tmp_path):
    tool = PlayMusicTool(finder(tmp_path, handler=lambda r: httpx.Response(200, json={"headers": {"code": 0}, "results": []})))
    turn = TurnContext(base_url="http://192.168.1.50:8000")
    out = run(tool.run({"query": "bài không có thật xyz"}, turn))
    assert "Không tìm thấy" in out["loi"] and "gợi ý" in out["loi"]
    assert turn.commands == [] and turn.action is None


def test_play_tool_jamendo_error_is_honest(tmp_path):
    tool = PlayMusicTool(finder(tmp_path, handler=lambda r: httpx.Response(500)))
    turn = TurnContext(base_url="http://x")
    out = run(tool.run({"query": "nhẹ nhàng"}, turn))
    assert "loi" in out and turn.commands == []


def test_stop_and_volume_tools():
    turn = TurnContext(state=CharacterState(music_playing=True))
    assert run(StopMusicTool().run({}, turn)) == {"da_dung": True}
    assert turn.commands == [{"cmd": "stop_music"}] and turn.action == "idle"
    turn = TurnContext()
    assert run(SetVolumeTool().run({"level": 1.7}, turn)) == {"am_luong_moi": "100 phần trăm"}
    run(SetVolumeTool().run({"level": 0.35}, turn))
    assert turn.commands == [{"cmd": "set_volume", "level": 1.0}, {"cmd": "set_volume", "level": 0.35}]
    assert "loi" in run(SetVolumeTool().run({}, TurnContext()))


# ----- Brain: lệnh và điệu nhảy trong reply -----

def music_brain(tmp_path, llm, meta=None, handler=None):
    f = finder(tmp_path, meta, handler)
    return Brain(llm, config.persona(), tools=[PlayMusicTool(f), StopMusicTool(), SetVolumeTool()])


def respond(brain, text, state, base="http://192.168.1.50:8000"):
    return run(brain.respond(text, ShortTermMemory(), state, base_url=base))


def test_brain_play_adds_command_and_dance(tmp_path):
    llm = FakeLLM([tool_call("play_music", query="nhẹ nhàng"), reply_json("Mình bật Calm Morning của Lena Piano nha.", "idle")])
    r = respond(music_brain(tmp_path, llm), "Bật nhạc nhẹ nhàng đi", CharacterState())
    assert [c["cmd"] for c in r.reply.commands] == ["play_music"]
    assert r.reply.commands[0]["license"].startswith("CC BY-NC-SA")
    assert r.reply.action == "dance_graceful"  # classical/piano


def test_brain_drops_commands_llm_wrote_itself(tmp_path):
    fake = reply_json("Bật nè", "idle",
                      commands=[{"cmd": "play_music", "title": "A", "artist": "B", "url": "https://evil.example/x.mp3", "license": "CC"}])
    r = respond(music_brain(tmp_path, FakeLLM([fake])), "nhạc hay quá", CharacterState())
    assert r.reply.commands == [] and any("tự viết" in f for f in r.fixes)


def test_brain_stop_music_goes_idle(tmp_path):
    state = CharacterState(posture="dancing", current_action="hiphop", music_playing=True)
    llm = FakeLLM([tool_call("stop_music"), reply_json("Tắt rồi nha.", "hiphop")])
    r = respond(music_brain(tmp_path, llm), "Dừng nhạc đi", state)
    assert r.reply.commands == [{"cmd": "stop_music"}] and r.reply.action == "idle"


def test_brain_stop_music_while_sitting_keeps_sitting(tmp_path):
    state = CharacterState(posture="sitting", current_action="sit", music_playing=True)
    llm = FakeLLM([tool_call("stop_music"), reply_json("Tắt rồi nha.", "idle")])
    r = respond(music_brain(tmp_path, llm), "tắt nhạc đi", state)
    assert r.reply.commands == [{"cmd": "stop_music"}] and r.reply.action is None


def test_no_dance_when_music_could_not_play(tmp_path):
    llm = FakeLLM([tool_call("play_music", query="xyz"), reply_json("Không tìm thấy bài đó, mà mình nhảy nhé!", "dance_rumba")])
    r = respond(music_brain(tmp_path, llm, handler=lambda r: httpx.Response(200, json={"headers": {"code": 0}, "results": []})),
                "bật bài xyz rồi nhảy đi", CharacterState())
    assert r.reply.commands == [] and r.reply.action is None


def test_brain_volume(tmp_path):
    state = CharacterState(music_playing=True, volume=0.8)
    llm = FakeLLM([tool_call("set_volume", level=0.6), reply_json("Nhỏ lại rồi nè.")])
    brain = music_brain(tmp_path, llm)
    r = respond(brain, "nhỏ tiếng xuống chút", state)
    assert r.reply.commands == [{"cmd": "set_volume", "level": 0.6}]
    assert "80 phần trăm" in llm.calls[0]["system"]  # LLM biết âm lượng hiện tại


def test_prompt_shows_now_playing(tmp_path):
    state = CharacterState(music_playing=True, track={"title": "Better Now", "artist": "Post Malone", "license": "x"})
    llm = FakeLLM()
    respond(music_brain(tmp_path, llm), "bài này tên gì vậy", state)
    assert 'Đang phát bài "Better Now" của Post Malone' in llm.calls[0]["system"]


def test_music_locked_after_search(tmp_path):
    """Lượt đã tra internet: không bật nhạc (khóa bằng code)."""
    (tmp_path / "nhac").mkdir()
    f = finder(tmp_path / "nhac")
    llm = FakeLLM([tool_call("web_search", query="nhạc hot"), tool_call("play_music", query="Better Now"), reply_json("Bật nè")])
    brain = Brain(llm, config.persona(), tools=[make_search_tool(tmp_path), PlayMusicTool(f)])
    r = respond(brain, "Tìm bài nhạc hot nhất rồi bật đi", CharacterState())
    assert r.reply.commands == [] and r.reply.action not in DANCES


def test_state_remembers_music():
    s = CharacterState()
    s.apply("hiphop", [{"cmd": "play_music", "title": "A", "artist": "B", "url": "u", "license": "l"}])
    assert s.music_playing and s.posture == "dancing" and s.track["title"] == "A"
    s.apply("hiphop", [{"cmd": "set_volume", "level": 0.3}])
    assert s.volume == 0.3
    s.music_ended()
    assert not s.music_playing and s.track is None


# ----- Server: file nhạc, địa chỉ mạng, music_ended -----

@pytest.fixture
def music_server(tmp_path, monkeypatch):
    make_library(tmp_path, {"Better Now - Post Malone.mp3": {"the_loai": ["latin"]}})
    (tmp_path / "bi-mat.txt").write_text("không được tải", encoding="utf-8")
    monkeypatch.setitem(config.settings()["music"], "folder", str(tmp_path))
    monkeypatch.setattr(app_mod, "lan_ip", lambda: "192.168.1.50")
    llm = FakeLLM()
    app.state.brain = music_brain(tmp_path, llm)
    app.state.sessions = SessionStore()
    try:
        yield llm
    finally:
        app.state.brain = None
        app.state.sessions = None


def test_music_file_served_and_folder_protected(music_server):
    with TestClient(app) as c:
        r = c.get("/nhac/Better%20Now%20-%20Post%20Malone.mp3")
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
        assert c.get("/nhac/bi-mat.txt").status_code == 404
        assert c.get("/nhac/..%2F..%2Fconfig%2Fsettings.yaml").status_code == 404
        assert c.get("/nhac/khong-co.mp3").status_code == 404


def play_and_end(c, llm, ws_url="/ws"):
    llm.outputs = [tool_call("play_music", query="Better Now"), reply_json("Bật Better Now của Post Malone nè.", "idle")]
    with c.websocket_connect(ws_url) as ws:
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "Bật bài Better Now"}))
        assert ws.receive_json()["state"] == "thinking"
        reply = ws.receive_json()
        ws.send_text('{"type": "music_ended"}')
        ended = ws.receive_json()
        ws.send_text('{"type": "music_ended"}')  # không còn nhảy: không gửi gì
        llm.outputs = [reply_json("Ừ nè")]
        ws.send_text(json.dumps({"type": "user_text", "id": "t-2", "text": "ừ"}))
        after = [ws.receive_json(), ws.receive_json()]
    return reply, ended, after


def test_ws_play_uses_network_address_not_localhost(music_server):
    with TestClient(app) as c:
        reply, ended, after = play_and_end(c, music_server, "ws://localhost:8000/ws")
    cmd = reply["commands"][0]
    assert cmd["url"] == "http://192.168.1.50:8000/nhac/Better%20Now%20-%20Post%20Malone.mp3"
    assert reply["action"] == "dance_rumba"
    assert ended == {"type": "reply", "id": "server-1", "text": config.settings()["music"]["ended_text"], "action": "idle", "commands": []}
    assert after[0] == {"type": "status", "id": "t-2", "state": "thinking"}
    assert after[1]["id"] == "t-2" and "action" not in after[1]  # hết nhạc: không nhảy tiếp


def test_ws_phone_address_used_as_is(music_server):
    with TestClient(app) as c:
        reply, _, _ = play_and_end(c, music_server, "ws://192.168.1.77:8000/ws")
    assert reply["commands"][0]["url"].startswith("http://192.168.1.77:8000/nhac/")


def test_ws_stop_music_sends_idle(music_server):
    llm = music_server
    with TestClient(app) as c, c.websocket_connect("/ws") as ws:
        llm.outputs = [tool_call("play_music", query="Better Now"), reply_json("Bật nè")]
        ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "bật bài Better Now"}))
        ws.receive_json()
        assert ws.receive_json()["action"] == "dance_rumba"
        llm.outputs = [tool_call("stop_music"), reply_json("Tắt rồi nha", "dance_rumba")]
        ws.send_text(json.dumps({"type": "user_text", "id": "t-2", "text": "dừng nhạc đi"}))
        ws.receive_json()
        r = ws.receive_json()
    assert r["commands"] == [{"cmd": "stop_music"}] and r["action"] == "idle"


def test_music_tool_not_called_again_in_same_turn(tmp_path):
    """Sau khi bật nhạc, không cho gọi công cụ thêm vòng nữa (tránh gọi lặp làm chậm)."""
    llm = FakeLLM([tool_call("play_music", query="Better Now"), reply_json("Bật nè")])
    respond(music_brain(tmp_path, llm), "bật bài Better Now", CharacterState())
    assert llm.calls[0]["allow_tool_calls"] is True and llm.calls[1]["allow_tool_calls"] is False


def test_praising_song_does_not_offer_play_tool(tmp_path):
    llm = FakeLLM()
    respond(music_brain(tmp_path, llm), "Bài hay ghê", CharacterState(music_playing=True))
    assert llm.calls[0]["tools"] is None


def test_same_song_not_restarted(tmp_path):
    state = CharacterState(posture="dancing", current_action="hiphop", music_playing=True,
                           track={"title": "Better Now", "artist": "Post Malone", "license": "x"})
    llm = FakeLLM([tool_call("play_music", query="Better Now"), reply_json("Đang phát bài đó mà", "hiphop")])
    r = respond(music_brain(tmp_path, llm), "bật bài Better Now", state)
    assert r.reply.commands == [] and r.reply.action is None  # không bật lại, vẫn nhảy theo nhạc đang phát


@pytest.mark.parametrize("heard, order", [
    # Đo thật ngày 2026-12-22, giọng đọc trộn với nhạc to bằng hoặc hơn giọng; "Tất nhiên" là lỗi người dùng báo.
    *((h, "tắt nhạc") for h in ("Tất nhiên", "Tất nhạt", "Tức nhạc", "Ất nhạt", "Tức lạnh", "Tắt nhặt đi", "Hắt nhạc đi", "Phúc nhật đi",
                                "Tất nhiệt xuống", "Tắp nhạc đi", "Tắp nhạc", "Tất nhiên.", "Cắt nhạc đi", "Tắt nhập")),
    *((h, "dừng nhạc") for h in ("Đừng nhắc lại", "Đừng nghe lại", "Đừng nhạt lại", "Đừng nhập lại", "Hình nhạc lại", "Đừng nhạc lạy", "Dừng nhặt lại", "Dình nhật lại")),
    ("Đổi bày khác đi", "đổi bài khác"), ("Đổi bài Kathy", "đổi bài khác"), ("Nhở nhạc lại", "nhỏ nhạc lại"),
])
def test_misheard_orders_are_corrected(heard, order):
    assert correct_heard(heard) == order
    if order != "đổi bài khác" and order != "nhỏ nhạc lại":
        assert StopMusicTool().instant(order, CharacterState(music_playing=True))


@pytest.mark.parametrize("text", [
    "thích nhạc", "thích nhất", "phát nhạc đi", "hát nhạc đi", "bật nhạc đi", "nhạc hay quá", "hôm nay trời thế nào", "bạn tên là gì",
    "tắt nhạc rồi kể chuyện đi", "tất nhiên là mình thích rồi", "đừng nhìn mình", "đổi bài Lạc Trôi đi", "các nhạc sĩ", "đúng nhạc mình thích",
])
def test_other_sentences_are_not_corrected(text):
    assert correct_heard(text) == text


# ----- Đổi bài -----

NEXT_SONG = [
    "chuyển bài đi", "đổi bài", "bài khác đi", "bài tiếp theo", "bài kế tiếp đi", "qua bài mới đi", "sang bài khác", "next", "next bài",
    "skip bài này", "bỏ qua bài này", "bỏ bài này đi", "cho mình nghe bài khác", "mình không thích bài này, đổi bài khác đi",
    "bài này dở quá, chuyển bài đi", "tắt bài này bật bài khác đi", "có bài nào khác không", "bạn đổi bài khác được không", "thay nhạc đi",
    "Mây ơi, chuyển sang bài khác giúp mình", "đổi nhạc đi",
]


@pytest.mark.parametrize("text", NEXT_SONG)
def test_every_way_to_ask_for_another_song_changes_it(tmp_path, text):
    """Lỗi thật ngày 2026-12-23: "bài tiếp theo" thì AI nói đã bật mà không bật. Bài mới phải khác bài cũ và giữ đúng kiểu nhạc."""
    songs = [(f"J{i}", "X", "jazz") for i in range(4)] + [(f"P{i}", "Y", "pop") for i in range(9)]
    b = music_brain(tmp_path, FakeLLM([reply_json("Mình đổi bài rồi nha!")]))
    tool = PlayMusicTool(finder(tmp_path, files=[], handler=results(*songs)))
    b.tools["play_music"] = tool
    first = TurnContext(user_text="bật nhạc jazz")
    run(tool.run({"query": "nhạc jazz"}, first))
    old = first.commands[0]
    state = CharacterState(posture="dancing", current_action="dance_rumba", music_playing=True, track=dict(old))
    r = respond(b, text, state)
    new = [c for c in r.reply.commands if c["cmd"] == "play_music"]
    assert len(new) == 1 and new[0]["title"] != old["title"] and new[0]["title"].startswith("J")


@pytest.mark.parametrize("text", [
    "đừng đổi bài", "sao tự đổi bài vậy", "bạn vừa đổi bài hả", "đổi chủ đề đi", "chuyển chỗ khác đi", "bài này hay ghê", "đọc bài thơ khác đi",
])
def test_not_asking_for_another_song(text):
    assert not PlayMusicTool(None).must_run(text)


def test_naming_a_song_is_not_a_random_change(tmp_path):
    tool = PlayMusicTool(finder(tmp_path, files=[], handler=results(("Better Now", "Post Malone"), ("Khác", "Z"))))
    assert tool.must_run("đổi sang bài Better Now đi")
    turn = TurnContext(user_text="đổi sang bài Better Now đi")
    run(tool.run({"query": "Better Now", "title": "Better Now"}, turn))
    assert turn.commands[0]["title"] == "Better Now"
