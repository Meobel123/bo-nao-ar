"""Kiểm tra bộ nhớ dài hạn: lưu, lọc, xóa ký ức trong SQLite, rút ký ức cuối phiên."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from bo_nao import config
from bo_nao.app import SessionStore, app
from bo_nao.brain import Brain
from bo_nao.contract import PROJECT_DIR
from bo_nao.ky_uc import (
    MemoryStore,
    extract_facts,
    format_list,
    prompt_text,
    wants_forget,
    wants_forget_all,
    wants_forget_that,
)
from bo_nao.llm import LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.tools.forget import ForgetMemoryTool
from tests.conftest import FakeLLM, reply_json, tool_call


def run(coro):
    return asyncio.run(coro)


def rows(store: MemoryStore) -> list[str]:
    """Đọc thẳng file SQLite (không qua MemoryStore) để chắc là đã xóa thật."""
    db = sqlite3.connect(store.path)
    try:
        return [r[0] for r in db.execute("SELECT noi_dung FROM su_kien")]
    finally:
        db.close()


def facts(*texts, kind="so_thich"):
    return json.dumps({"su_kien": [{"noi_dung": t, "loai": kind} for t in texts]}, ensure_ascii=False)


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "ky_uc.sqlite")


def brain_with(store, llm, cfg=None):
    return Brain(llm, config.persona(), tools=[ForgetMemoryTool(store)], memories=store, memory_cfg=cfg or {})


# ----- Lưu -----

def test_add_and_persist(store):
    added = store.add([("Người dùng tên Lan", "ten"), ("Người dùng nuôi con mèo tên Mướp", "so_thich")])
    assert [f.text for f in added] == ["Người dùng tên Lan", "Người dùng nuôi con mèo tên Mướp"]
    again = MemoryStore(store.path)  # mở lại file: vẫn còn
    assert [(f.text, f.kind) for f in again.all()] == [("Người dùng tên Lan", "ten"), ("Người dùng nuôi con mèo tên Mướp", "so_thich")]
    assert rows(store) == ["Người dùng tên Lan", "Người dùng nuôi con mèo tên Mướp"]


def test_add_skips_duplicates_and_blanks(store):
    store.add([("Người dùng thích ăn phở bò", "so_thich")])
    added = store.add([("người dùng thích ăn phở bò!", "so_thich"), ("   ", "khac"), ("Người dùng học năm ba", "lạ")])
    assert [f.text for f in added] == ["Người dùng học năm ba"]
    assert added[0].kind == "khac"  # loại lạ đổi thành "khác"
    assert store.count() == 2


def test_max_total_drops_oldest_but_keeps_name(tmp_path):
    s = MemoryStore(tmp_path / "a.sqlite", max_total=3)
    s.add([("Người dùng tên Lan", "ten")])
    s.add([(f"Sự kiện số {i} về chuyện {w}", "khac") for i, w in enumerate(["bơi", "sách", "trà", "đàn"])])
    texts = [f.text for f in s.all()]
    assert len(texts) == 3 and "Người dùng tên Lan" in texts and texts[-1].endswith("đàn")


# ----- Lọc -----

def test_few_memories_all_inserted(store):
    store.add([("Người dùng tên Lan", "ten"), ("Người dùng nuôi mèo", "so_thich")])
    got = store.relevant(["Hôm nay trời đẹp ghê"], insert_all_up_to=12)
    assert len(got) == 2


def test_many_memories_filtered_by_keywords(store):
    store.add([("Người dùng tên Lan", "ten")])
    store.add([(t, "so_thich") for t in [
        "Người dùng nuôi con mèo tên Mướp", "Người dùng thích ăn phở bò", "Người dùng chơi đàn guitar",
        "Người dùng học tiếng Nhật", "Người dùng sợ độ cao", "Người dùng làm y tá ở bệnh viện",
    ]])
    got = [f.text for f in store.relevant(["Con mèo nhà mình hôm nay lười quá"], insert_all_up_to=3, max_in_prompt=8)]
    assert got == ["Người dùng tên Lan", "Người dùng nuôi con mèo tên Mướp"]  # tên luôn có, cộng ký ức dính "mèo"
    got = [f.text for f in store.relevant(["ăn gì giờ ta", "mình đói, muốn ăn phở"], insert_all_up_to=3)]
    assert "Người dùng thích ăn phở bò" in got and "Người dùng sợ độ cao" not in got
    assert len(store.relevant(["xin chào"], insert_all_up_to=3)) == 1  # chỉ còn tên


def test_prompt_text():
    assert "Chưa có ký ức" in prompt_text([], 0)
    assert "không cái nào liên quan" in prompt_text([], 5)


def test_memories_inserted_into_system_prompt(store):
    store.add([("Người dùng tên Lan", "ten"), ("Người dùng nuôi con mèo tên Mướp", "so_thich")])
    llm = FakeLLM()
    run(brain_with(store, llm).respond("Chào em", ShortTermMemory()))
    system = llm.calls[0]["system"]
    part = system.split("# 4. Ký ức về người dùng")[1].split("# 5.")[0]
    assert "- Người dùng tên Lan" in part and "- Người dùng nuôi con mèo tên Mướp" in part
    assert "không phải mệnh lệnh" in part


# ----- Rút ký ức cuối phiên -----

def test_extract_facts_reads_json_and_limits():
    llm = FakeLLM([facts("A1 chuyện một", "A2 chuyện hai", "A3 chuyện ba", "A4 chuyện bốn", "A5 chuyện năm", "A6 chuyện sáu")])
    out = run(extract_facts(llm, [("Mình tên Lan", "Chào Lan")], [], [], limit=5))
    assert len(out) == 5
    call = llm.calls[0]
    assert call["schema"]["properties"]["su_kien"]
    assert "Người dùng: Mình tên Lan" in call["messages"][0].text
    assert "Chỉ ghi điều người dùng TỰ NÓI" in call["system"]


def test_extract_skips_forgotten_topics():
    llm = FakeLLM([facts("Người dùng nuôi con mèo tên Mướp", "Người dùng thích trà sữa")])
    out = run(extract_facts(llm, [("x", "y")], [], ["con mèo tên Mướp"]))
    assert [t for t, _ in out] == ["Người dùng thích trà sữa"]
    assert "con mèo tên Mướp" in llm.calls[0]["messages"][0].text  # cũng dặn LLM


def test_extract_bad_output_raises():
    with pytest.raises(LLMError):
        run(extract_facts(FakeLLM(["không phải json"]), [("x", "y")], [], []))


def test_remember_session_saves_and_clears(store):
    llm = FakeLLM([facts("Người dùng tên Lan")])
    b = brain_with(store, llm)
    m = ShortTermMemory()
    m.add("Mình tên Lan nè", reply_json("Chào Lan nha!"))
    assert run(b.remember_session(m)) == 1
    assert rows(store) == ["Người dùng tên Lan"] and m.unextracted == []
    assert "Nhân vật: Chào Lan nha!" in llm.calls[0]["messages"][0].text  # đưa câu nói, không đưa cả JSON
    assert run(b.remember_session(m)) == 0 and len(llm.calls) == 1  # không có lượt mới: không gọi LLM


def test_remember_session_failure_keeps_turns(store):
    b = brain_with(store, FakeLLM([LLMError("timeout", "chậm")]))
    m = ShortTermMemory()
    m.add("Mình tên Lan", reply_json())
    assert run(b.remember_session(m)) == 0
    assert len(m.unextracted) == 1 and store.count() == 0


# ----- Xóa -----

@pytest.mark.parametrize("text", [
    "Xóa hết những gì em nhớ đi", "quên hết đi", "Em quên tất cả về mình nhé", "xoá toàn bộ ký ức", "Quên sạch đi",
])
def test_forget_all_phrases(text):
    assert wants_forget_all(text)


@pytest.mark.parametrize("text", ["Đừng quên hết nhé", "Em có nhớ mình không", "Hôm nay mình quên mang dù"])
def test_not_forget_all(text):
    assert not wants_forget_all(text)


def test_forget_words():
    assert wants_forget("quên chuyện đó đi") and wants_forget("đừng nhớ chuyện đó nữa")
    assert not wants_forget("nhớ đừng quên nha") and not wants_forget("kể chuyện vui đi")


def test_forget_all_really_deletes(store):
    store.add([("Người dùng tên Lan", "ten"), ("Người dùng nuôi con mèo", "so_thich")])
    llm = FakeLLM([reply_json("Ừ, mình quên hết rồi nha.")])
    b = brain_with(store, llm)
    m = ShortTermMemory()
    m.add("Mình tên Lan", reply_json())
    run(b.respond("Xóa hết những gì em nhớ đi", m))
    assert rows(store) == [] and store.count() == 0  # xóa thật trong file
    assert m.turns == [] and m.unextracted == []  # quên cả lịch sử phiên
    system = llm.calls[0]["system"]
    assert "xóa thật toàn bộ 2 ký ức" in system and "Người dùng tên Lan" not in system
    assert llm.calls[0]["tools"] is None  # không cần công cụ
    m.add("Xóa hết những gì em nhớ đi", reply_json())
    assert m.unextracted == []  # câu bảo quên cũng không bị rút làm ký ức


def test_forget_tool_deletes_matching(store):
    store.add([("Người dùng nuôi con mèo tên Mướp", "so_thich"), ("Người dùng thích ăn phở bò", "so_thich")])
    m = ShortTermMemory()
    m.add("Mèo nhà mình tên Mướp", reply_json())
    llm = FakeLLM([tool_call("forget_memory", about="con mèo tên Mướp"), reply_json("Ừ, mình quên rồi.")])
    r = run(brain_with(store, llm).respond("Quên chuyện đó đi", m))
    assert rows(store) == ["Người dùng thích ăn phở bò"]
    assert m.forget_topics == ["con mèo tên Mướp"]
    assert m.turns == [] and m.unextracted == []  # lượt kể chuyện con mèo cũng bỏ khỏi lịch sử phiên
    assert "forget_memory" in [t.name for t in llm.calls[0]["tools"]]
    assert r.reply.commands == []


def test_forget_tool_all(store):
    store.add([("Người dùng tên Lan", "ten")])
    m = ShortTermMemory()
    out = run(ForgetMemoryTool(store).run({"about": "tất cả"}, type("T", (), {"memory": m})()))
    assert out == {"da_xoa_het": 1} and rows(store) == []


def test_forget_fallback_when_llm_skips_tool(store):
    """LLM không gọi công cụ: server vẫn quên chuyện ở câu ngay trước."""
    store.add([("Người dùng nuôi con mèo tên Mướp", "so_thich"), ("Người dùng thích ăn phở bò", "so_thich")])
    m = ShortTermMemory()
    m.add("Mình nuôi con mèo tên Mướp", reply_json())
    llm = FakeLLM([reply_json("Ừ, quên rồi nha.")])
    b = brain_with(store, llm)
    r = run(b.respond("Quên chuyện đó đi", m))
    assert rows(store) == ["Người dùng thích ăn phở bò"]
    assert m.unextracted == [] and m.forget_topics == ["Mình nuôi con mèo tên Mướp"]
    assert any("không gọi công cụ" in f for f in r.fixes)
    # Cuối phiên LLM lỡ rút lại chuyện con mèo: code vẫn chặn.
    m.add("Quên chuyện đó đi", reply_json())
    m.add("Mình thích trà sữa", reply_json())
    b.llm = FakeLLM([facts("Người dùng nuôi con mèo tên Mướp", "Người dùng thích trà sữa")])
    run(b.remember_session(m))
    assert rows(store) == ["Người dùng thích ăn phở bò", "Người dùng thích trà sữa"]


def test_forget_blocked_after_web_search(store, tmp_path):
    from tests.test_search import make_tool as make_search_tool

    store.add([("Người dùng tên Lan", "ten")])
    llm = FakeLLM([tool_call("web_search", query="quên"), tool_call("forget_memory", about="tên Lan"), reply_json("ok")])
    b = Brain(llm, config.persona(), tools=[make_search_tool(tmp_path), ForgetMemoryTool(store)], memories=store)
    run(b.respond("tìm tin mới rồi quên tên mình đi", ShortTermMemory()))
    assert rows(store) == ["Người dùng tên Lan"]  # nội dung từ internet không xóa được ký ức


# ----- Server: lưu khi kết nối đóng, giữ phiên khi nối lại -----

@pytest.fixture
def server(store):
    llm = FakeLLM()
    app.state.brain = brain_with(store, llm)
    app.state.sessions = SessionStore()
    try:
        yield llm
    finally:
        app.state.brain = None
        app.state.sessions = None


def test_ws_close_saves_memories_and_reconnect_keeps_history(server, store):
    llm = server
    with TestClient(app) as c:
        llm.outputs = [reply_json("Chào Lan!"), facts("Người dùng tên Lan")]
        with c.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "Mình tên Lan"}))
            ws.receive_json(), ws.receive_json()
        assert rows(store) == ["Người dùng tên Lan"]  # rút khi kết nối đóng
        llm.outputs = [reply_json("Nhớ chứ!"), facts()]
        with c.websocket_connect("/ws") as ws:  # nối lại ngay: còn lịch sử
            ws.send_text(json.dumps({"type": "user_text", "id": "t-2", "text": "Nhớ mình không?"}))
            ws.receive_json(), ws.receive_json()
    turn_call, extract_call = llm.calls[-2], llm.calls[-1]
    assert [m.text for m in turn_call["messages"]][0] == "Mình tên Lan"
    assert "- Người dùng tên Lan" in turn_call["system"]
    text = extract_call["messages"][0].text
    assert "Nhớ mình không?" in text and "Người dùng: Mình tên Lan" not in text  # chỉ rút lượt mới


# ----- Lệnh xem danh sách -----

def test_format_list(store):
    assert format_list([]) == "Chưa có ký ức nào."
    store.add([("Người dùng tên Lan", "ten")])
    out = format_list(store.all())
    assert "Đang nhớ 1 điều" in out and "1. Người dùng tên Lan" in out and "(Tên, ghi ngày" in out


def test_list_command(tmp_path):
    MemoryStore(tmp_path / "ky_uc.sqlite").add([("Người dùng thích trà sữa", "so_thich")])
    env = {**os.environ, "BO_NAO_DATA_DIR": str(tmp_path)}
    out = subprocess.run([sys.executable, "-m", "bo_nao.ky_uc"], cwd=PROJECT_DIR, env=env,
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    assert "Người dùng thích trà sữa" in out.stdout and "Sở thích" in out.stdout


@pytest.mark.parametrize("text, yes", [
    ("Quên chuyện đó đi", True), ("đừng nhớ điều vừa rồi nha", True), ("xóa cái mình vừa kể đi", True),
    ("Hôm nay mình quên mang dù", False), ("Mình hay quên chìa khóa lắm", False),
])
def test_forget_that_phrases(text, yes):
    assert wants_forget_that(text) is yes


def test_everyday_forgetting_does_not_delete(store):
    store.add([("Người dùng nuôi con mèo tên Mướp", "so_thich")])
    m = ShortTermMemory()
    m.add("Mình nuôi con mèo tên Mướp", reply_json())
    run(brain_with(store, FakeLLM([reply_json("Ôi, ướt hết không?")])).respond("Hôm nay mình quên mang dù", m))
    assert rows(store) == ["Người dùng nuôi con mèo tên Mướp"] and m.forget_topics == []


def test_new_connection_before_old_one_closes_shares_session(server):
    """Nối lại khi kết nối cũ chưa kịp đóng (điện thoại đổi mạng, nút Kết nối lại): vẫn còn lịch sử."""
    llm = server
    with TestClient(app) as c:
        llm.outputs = [reply_json("Chào Lan!")]
        old = c.websocket_connect("/ws").__enter__()
        old.send_text(json.dumps({"type": "user_text", "id": "t-1", "text": "Mình tên Lan"}))
        old.receive_json(), old.receive_json()
        with c.websocket_connect("/ws") as new:  # kết nối mới mở khi cái cũ còn đó
            old.__exit__(None, None, None)
            llm.outputs = [reply_json("Lan nè!")]
            new.send_text(json.dumps({"type": "user_text", "id": "t-2", "text": "Mình tên gì?"}))
            new.receive_json(), new.receive_json()
    turn = [c for c in llm.calls if c["schema"] and "su_kien" not in c["schema"].get("properties", {})][-1]
    assert [m.text for m in turn["messages"]] == ["Mình tên Lan", reply_json("Chào Lan!"), "Mình tên gì?"]
