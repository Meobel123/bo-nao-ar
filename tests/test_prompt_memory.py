"""Kiểm tra persona.yaml, lời nhắc hệ thống, bộ nhớ ngắn hạn và Brain."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bo_nao import config
from bo_nao.contract import ACTIONS, CONTRACT
from bo_nao.gate import BadOutput
from bo_nao.llm import LLMError
from bo_nao.memory import ShortTermMemory
from bo_nao.prompt import build_system_prompt, reply_schema
from tests.conftest import FakeLLM, reply_json

NOW = datetime(2026, 12, 13, 20, 5, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))


# ----- persona.yaml -----

def test_persona_has_required_parts():
    p = config.persona()
    for key in ("name", "self_pronoun", "user_pronoun", "voice", "likes", "dislikes", "rules", "examples"):
        assert p.get(key), f"persona.yaml thiếu {key}"


def test_persona_examples_valid_and_cover_crisis():
    examples = config.persona()["examples"]
    assert 6 <= len(examples) <= 10
    for ex in examples:
        r = ex["reply"]
        assert "emotion" not in r and r.get("action") in ACTIONS | {None}
        assert 0 < len(r["text"]) <= 200
    crisis = [ex for ex in examples if "không muốn sống" in ex["user"]]
    assert crisis and "hỗ trợ" in crisis[0]["reply"]["text"]
    used = {ex["reply"].get("action") for ex in examples}
    assert {"waving", "happy", "laugh", "sad", "sit", "walk", None} <= used


def test_persona_is_short():
    text = (config.CONFIG_DIR / "persona.yaml").read_text(encoding="utf-8")
    assert len(text.split()) < 800


# ----- Lời nhắc hệ thống -----

def test_system_prompt_has_five_parts_in_order():
    s = build_system_prompt(config.persona(), CONTRACT, NOW, "Asia/Ho_Chi_Minh")
    heads = ["# 1. Tính cách", "# 2. Hành động hợp lệ", "# 3. Ngày giờ hiện tại",
             "# 4. Ký ức về người dùng", "# 5. Công cụ"]
    positions = [s.index(h) for h in heads]
    assert positions == sorted(positions)
    assert "Tóm tắt phần đầu" not in s


def test_system_prompt_contents():
    p = config.persona()
    s = build_system_prompt(p, CONTRACT, NOW, "Asia/Ho_Chi_Minh")
    assert p["name"] in s
    assert all(r in s for r in p["rules"])
    assert all(a in s for a in ACTIONS) and "- think" not in s and "emotion" not in s
    assert "20:05, Chủ Nhật ngày 13 tháng 12 năm 2026" in s
    assert "Asia/Ho_Chi_Minh" in s
    assert "Chưa có ký ức" in s and "chưa có công cụ" in s.lower()


def test_summary_goes_after_the_five_parts():
    s = build_system_prompt(config.persona(), CONTRACT, NOW, "Asia/Ho_Chi_Minh", conversation_summary="Người dùng tên Lan.")
    assert s.index("# 5. Công cụ") < s.index("Tóm tắt phần đầu") < s.index("Người dùng tên Lan.")


def test_reply_schema_enums_come_from_contract():
    sch = reply_schema(CONTRACT)
    assert "emotion" not in sch["properties"]
    assert set(sch["properties"]["action"]["enum"]) == ACTIONS
    assert sch["required"] == ["text"]


# ----- Bộ nhớ ngắn hạn -----

def fill(mem, n):
    for i in range(n):
        mem.add(f"câu {i}", reply_json(f"đáp {i}"))


def test_memory_messages_alternate_roles():
    m = ShortTermMemory()
    fill(m, 2)
    msgs = m.messages_with("mới")
    assert [x.role for x in msgs] == ["user", "model", "user", "model", "user"]
    assert msgs[-1].text == "mới"


def test_no_summary_until_over_max_turns():
    m = ShortTermMemory(max_turns=20, keep_recent_turns=10)
    fill(m, 20)
    assert not m.needs_summary()
    llm = FakeLLM()
    asyncio.run(m.summarize(llm))
    assert llm.calls == [] and len(m.turns) == 20


def test_summarize_old_turns_keeps_recent():
    m = ShortTermMemory(max_turns=20, keep_recent_turns=10)
    fill(m, 21)
    llm = FakeLLM(["Người dùng đã nói 11 câu đầu."])
    asyncio.run(m.summarize(llm))
    assert m.summary == "Người dùng đã nói 11 câu đầu."
    assert [t.user for t in m.turns] == [f"câu {i}" for i in range(11, 21)]
    sent = llm.calls[0]["messages"][0].text
    assert "câu 0" in sent and "câu 10" in sent and "câu 11" not in sent
    assert llm.calls[0]["schema"] is None


def test_second_summary_includes_previous_summary():
    m = ShortTermMemory(max_turns=20, keep_recent_turns=10)
    m.summary = "Tóm tắt cũ: tên Lan."
    fill(m, 21)
    llm = FakeLLM(["mới"])
    asyncio.run(m.summarize(llm))
    assert "tên Lan" in llm.calls[0]["messages"][0].text


def test_summary_failure_keeps_history():
    m = ShortTermMemory(max_turns=20, keep_recent_turns=10)
    fill(m, 21)
    asyncio.run(m.summarize(FakeLLM([LLMError("offline", "x")])))
    assert len(m.turns) == 21 and m.summary == ""


def test_bad_memory_settings_rejected():
    with pytest.raises(ValueError):
        ShortTermMemory(max_turns=10, keep_recent_turns=10)


# ----- Brain -----

def test_brain_retries_once_after_bad_json(make_brain):
    llm = FakeLLM(["hỏng", reply_json("Được rồi")])
    r = asyncio.run(make_brain(llm).respond("chào", ShortTermMemory()))
    assert r.reply.text == "Được rồi"
    assert len(llm.calls) == 2
    assert "không hợp lệ" in llm.calls[1]["messages"][-1].text


def test_brain_gives_up_after_two_bad_outputs(make_brain):
    llm = FakeLLM(["hỏng", "vẫn hỏng", reply_json()])
    with pytest.raises(BadOutput):
        asyncio.run(make_brain(llm).respond("chào", ShortTermMemory()))
    assert len(llm.calls) == 2


def test_brain_sends_schema_and_system_prompt(make_brain):
    llm = FakeLLM()
    asyncio.run(make_brain(llm).respond("chào", ShortTermMemory()))
    call = llm.calls[0]
    assert call["schema"] == reply_schema(CONTRACT)
    assert call["system"].startswith("# 1. Tính cách")
