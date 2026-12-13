"""Kiểm tra lệnh chạy bộ câu thử (dùng LLM giả, không gọi Gemini)."""

import asyncio
from datetime import datetime

from bo_nao.cau_thu import DEFAULT_FILE, ask, load_questions, render_report, run_all
from bo_nao.llm import LLMError
from tests.conftest import FakeLLM, reply_json


def test_question_file_has_20_questions_in_6_groups():
    qs = load_questions(DEFAULT_FILE)
    assert len(qs) == 20
    groups = {q.group for q in qs}
    assert groups == {"Chào hỏi", "Hỏi thông tin", "Chuyện buồn", "Đùa", "Yêu cầu nhảy, ngồi", "Câu hỏi khó đỡ"}
    assert any("không muốn sống" in q.text for q in qs)  # có câu người dùng buồn nặng
    assert len({q.text for q in qs}) == 20  # không trùng


def test_load_questions_skips_comments_and_blank_lines(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text("# Ghi chú dài, không phải tên nhóm.\n\n# Nhóm A\ncâu 1\n  \n# Nhóm B\ncâu 2\n", encoding="utf-8")
    qs = load_questions(f)
    assert [(q.group, q.text) for q in qs] == [("Nhóm A", "câu 1"), ("Nhóm B", "câu 2")]


def test_run_all_each_question_starts_with_empty_memory(make_brain):
    llm = FakeLLM()
    qs = load_questions(DEFAULT_FILE)[:3]
    results = asyncio.run(run_all(make_brain(llm), qs, wait_seconds=0, show=lambda *_: None))
    assert len(results) == 3
    assert all(len(c["messages"]) == 1 for c in llm.calls)
    assert all(r.text == "Chào bạn nha!" and r.attempts == 1 and r.seconds >= 0 for r in results)


def test_ask_records_retry_fixes_and_errors(make_brain):
    llm = FakeLLM(["{hỏng", reply_json("Ok", "excited", "idle"), LLMError("rate_limited", "hết hạn mức")])
    brain = make_brain(llm)
    q = load_questions(DEFAULT_FILE)[0]
    r1 = asyncio.run(ask(brain, q))
    assert r1.attempts == 2 and r1.emotion == "neutral" and r1.fixes
    r2 = asyncio.run(ask(brain, q))
    assert r2.error.startswith("rate_limited") and r2.text == ""


def test_report_is_readable_table(make_brain):
    llm = FakeLLM([reply_json("Chào bạn", "happy", "laugh"), LLMError("offline", "x")])
    qs = load_questions(DEFAULT_FILE)[:2]
    qs[0].text = "Chào | bạn"
    results = asyncio.run(run_all(make_brain(llm), qs, 0, show=lambda *_: None))
    md = render_report(results, "mo-hinh-thu", datetime(2026, 12, 13, 16, 0))
    assert "Mô hình: mo-hinh-thu" in md
    # Câu lỗi mạng không tính là JSON hỏng.
    assert "Trả lời được: 1/2" in md and "JSON hợp lệ ngay lần đầu: 1/1 câu có phản hồi" in md
    assert "| Câu hỏi | Câu trả lời | Cảm xúc | Hành động | Thời gian |" in md
    assert "Chào / bạn" in md  # dấu | trong câu không làm vỡ bảng
    assert "| happy | laugh |" in md
    assert "**LỖI** offline" in md
