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


# ----- Đếm JSON đúng, trung vị, token, chi phí, so sánh nhiều mô hình -----

from bo_nao.cau_thu import Question, Result, Run, render_comparison, stats  # noqa: E402
from tests.conftest import tool_call  # noqa: E402


def test_tool_round_is_not_counted_as_broken_json():
    """Câu thời tiết: một vòng gọi công cụ rồi JSON đúng → vẫn là "đúng ngay lần đầu"."""
    from bo_nao import config
    from bo_nao.brain import Brain
    from tests.test_tool_flow import weather_tool

    llm = FakeLLM([tool_call("get_weather", location="Hà Nội"), reply_json("Hà Nội hôm nay mát nha")])
    brain = Brain(llm, config.persona(), tools=[weather_tool()])
    q = Question("Hỏi thông tin", "Hôm nay trời Hà Nội thế nào?")
    r = asyncio.run(ask(brain, q))
    assert not r.error and r.attempts == 2 and r.tool_rounds == 1 and r.json_failures == 0
    md = render_report([r], "m", datetime(2026, 12, 15))
    assert "JSON hợp lệ ngay lần đầu: 1/1" in md and "có 1 vòng gọi công cụ" in md


def test_broken_json_then_fixed_is_not_first_try(make_brain):
    llm = FakeLLM(["{hỏng", reply_json("Ok")])
    r = asyncio.run(ask(make_brain(llm), load_questions(DEFAULT_FILE)[0]))
    assert r.json_failures == 1 and not r.error
    md = render_report([r], "m", datetime(2026, 12, 15))
    assert "JSON hợp lệ ngay lần đầu: 0/1" in md and "bị cổng kiểm tra từ chối 1 lần" in md


def res(seconds, error="", tin=1000, tout=100, think=0, text="Chào"):
    q = Question("g", f"câu {seconds}")
    return Result(q, seconds, "" if error else text, "" if error else "happy", "" if error else "idle",
                  error=error, attempts=0 if error and not error.startswith("bad") else 1,
                  tokens_in=tin, tokens_out=tout, tokens_thinking=think)


def test_median_tokens_and_cost():
    rs = [res(1.0), res(2.0), res(10.0, think=50), res(4.0)]
    st = stats(rs, {"vao": 0.25, "ra": 1.5})
    assert st["median"] == 3.0 and st["tokens_in"] == 4000 and st["tokens_out"] == 450
    assert abs(st["cost"] - (4000 * 0.25 + 450 * 1.5) / 1e6) < 1e-12
    md = render_report(rs, "m", datetime(2026, 12, 15), {"vao": 0.25, "ra": 1.5})
    assert "trung vị 3.0 giây" in md and "4000 vào, 450 ra" in md and "đô la" in md
    assert "chưa có giá" in render_report(rs, "m", datetime(2026, 12, 15))


def test_comparison_table_has_every_model_and_side_by_side_answers():
    a = Run("mo-hinh-a", [res(1.0, text="Chào A"), res(2.0, text="Vui A")])
    b = Run("mo-hinh-b", [res(3.0, error="llm_timeout"), res(4.0, text="Vui B")])
    c = Run("mo-hinh-sai", [], stopped="bad_response: 404")
    md = render_comparison([a, b, c], datetime(2026, 12, 15, 9, 0), {"mo-hinh-a": {"vao": 1, "ra": 1}})
    assert "| mo-hinh-a | 2/2 | 2/2 |" in md and "| mo-hinh-b | 1/2 | 1/1 |" in md
    assert "mo-hinh-sai | **không chạy được**: bad_response: 404" in md
    assert "Chào A (happy/idle, 1.0 giây)" in md and "**LỖI** llm_timeout" in md and "Vui B" in md
    assert "chưa có giá" in md  # mô hình b không có giá


def test_run_all_stops_when_model_cannot_be_called(make_brain):
    err = LLMError("bad_response", "Gemini báo lỗi 404")
    llm = FakeLLM([err, err, err, err, err])
    qs = load_questions(DEFAULT_FILE)
    rs = asyncio.run(run_all(make_brain(llm), qs, 0, show=lambda *_: None, stop_after_errors=3))
    assert len(rs) == 3 and all(r.error for r in rs)
