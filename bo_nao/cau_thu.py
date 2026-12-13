"""Chạy bộ câu thử cố định qua LLM thật và ghi báo cáo dễ đọc.

Cách chạy (từ thư mục dự án):
    uv run python -m bo_nao.cau_thu
Tùy chọn:
    --model TEN_MO_HINH   thử một mô hình khác (không sửa config)
    --cho GIAY            nghỉ giữa hai câu, tránh vượt giới hạn gói miễn phí (mặc định 4)
    --file DUONG_DAN      dùng bộ câu khác (mặc định tests/cau_thu_20.txt)

Mỗi câu được hỏi riêng, bộ nhớ trống, để lần chạy nào cũng so sánh được với nhau.
Báo cáo ghi vào logs/cau_thu/ (thư mục logs/ không đưa lên git).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from bo_nao import config
from bo_nao.brain import Brain
from bo_nao.contract import CONTRACT, PROJECT_DIR
from bo_nao.gate import BadOutput
from bo_nao.llm import LLMError, make_llm_client
from bo_nao.log import log_dir
from bo_nao.memory import ShortTermMemory
from bo_nao.tools.search import make_search_tool
from bo_nao.tools.weather import WeatherService, WeatherTool

DEFAULT_FILE = PROJECT_DIR / "tests" / "cau_thu_20.txt"
TURN_TIMEOUT = CONTRACT["limits"]["reply_timeout_seconds"]


@dataclass
class Question:
    group: str
    text: str


@dataclass
class Result:
    question: Question
    seconds: float
    text: str = ""
    emotion: str = ""
    action: str = ""
    error: str = ""  # mã lỗi nếu thất bại
    attempts: int = 0  # số lần gọi LLM (2 nghĩa là lần đầu JSON hỏng)
    fixes: list[str] = field(default_factory=list)
    tokens_in: int | None = None
    tokens_out: int | None = None


def load_questions(path: Path) -> list[Question]:
    questions: list[Question] = []
    group = "(chưa có nhóm)"
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            name = line.lstrip("#").strip()
            # Tên nhóm là dòng ghi chú ngắn, không có dấu chấm câu ở cuối.
            if name and len(name) <= 40 and not name.endswith((".", ":")):
                group = name
            continue
        questions.append(Question(group, line))
    return questions


async def ask(brain: Brain, q: Question) -> Result:
    trace: dict[str, Any] = {}
    start = time.monotonic()
    try:
        g = await asyncio.wait_for(brain.respond(q.text, ShortTermMemory(), trace=trace), TURN_TIMEOUT)
        r = Result(q, time.monotonic() - start, g.reply.text, g.reply.emotion, g.reply.action, fixes=g.fixes)
    except asyncio.TimeoutError:
        r = Result(q, time.monotonic() - start, error="llm_timeout")
    except LLMError as e:
        r = Result(q, time.monotonic() - start, error=f"{e.kind}: {str(e)[:150]}")
    except BadOutput as e:
        r = Result(q, time.monotonic() - start, error=f"bad_output: {e}")
    calls = trace.get("llm_calls", [])
    r.attempts = len(calls)
    r.tokens_in = sum(c.get("tokens_in") or 0 for c in calls) or None
    r.tokens_out = sum(c.get("tokens_out") or 0 for c in calls) or None
    return r


async def run_all(brain: Brain, questions: list[Question], wait_seconds: float, show=print) -> list[Result]:
    results = []
    for i, q in enumerate(questions, 1):
        if i > 1 and wait_seconds > 0:
            await asyncio.sleep(wait_seconds)
        r = await ask(brain, q)
        mark = f"LỖI {r.error}" if r.error else f"{r.emotion}/{r.action}"
        show(f"[{i:2d}/{len(questions)}] {r.seconds:4.1f}s  {mark:<22} {q.text}")
        results.append(r)
    return results


def _cell(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ")


def render_report(results: list[Result], model: str, started: datetime) -> str:
    ok = [r for r in results if not r.error]
    # Chỉ tính những câu LLM có trả về chữ (bỏ câu lỗi mạng, quá giờ, giới hạn tốc độ).
    got_output = [r for r in results if r.attempts > 0 and not (r.error and not r.error.startswith("bad_output"))]
    first_try = [r for r in ok if r.attempts == 1]
    times = [r.seconds for r in results]
    lines = [
        f"# Kết quả {len(results)} câu thử",
        "",
        f"- Thời điểm: {started:%Y-%m-%d %H:%M}",
        f"- Mô hình: {model}",
        f"- Trả lời được: {len(ok)}/{len(results)}",
        f"- JSON hợp lệ ngay lần đầu: {len(first_try)}/{len(got_output)} câu có phản hồi",
        f"- Câu cổng kiểm tra phải sửa: {sum(1 for r in ok if r.fixes)}",
    ]
    if times:
        lines.append(
            f"- Thời gian trả lời: trung bình {statistics.mean(times):.1f} giây, "
            f"nhanh nhất {min(times):.1f}, chậm nhất {max(times):.1f}"
        )
    lines += [
        "",
        "| # | Nhóm | Câu hỏi | Câu trả lời | Cảm xúc | Hành động | Thời gian |",
        "|---|------|---------|-------------|---------|-----------|-----------|",
    ]
    for i, r in enumerate(results, 1):
        answer = f"**LỖI** {r.error}" if r.error else r.text
        lines.append(
            f"| {i} | {_cell(r.question.group)} | {_cell(r.question.text)} | {_cell(answer)} "
            f"| {r.emotion or '-'} | {r.action or '-'} | {r.seconds:.1f} giây |"
        )
    notes = [(i, r) for i, r in enumerate(results, 1) if r.fixes or r.attempts > 1]
    if notes:
        lines += ["", "## Ghi chú", ""]
        for i, r in notes:
            if r.attempts > 1:
                lines.append(f"- Câu {i}: phải gọi LLM {r.attempts} lần (lần đầu trả JSON hỏng).")
            for f in r.fixes:
                lines.append(f"- Câu {i}: cổng kiểm tra đã sửa: {f}")
    lines += ["", "Đọc bằng mắt: giọng có nhất quán không, cảm xúc và hành động có hợp câu không, có bịa số liệu không.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Chạy bộ câu thử cố định qua LLM thật.")
    ap.add_argument("--model", help="tên mô hình muốn thử (mặc định lấy từ config/settings.yaml)")
    ap.add_argument("--cho", type=float, default=4, help="số giây nghỉ giữa hai câu (mặc định 4)")
    ap.add_argument("--file", type=Path, default=DEFAULT_FILE, help="file câu thử")
    args = ap.parse_args(argv)

    # Cảnh báo của cổng kiểm tra đã có trong báo cáo, không in lẫn vào màn hình.
    logging.getLogger("bo_nao").addHandler(logging.NullHandler())
    logging.getLogger("bo_nao").propagate = False
    config.load_env()
    s = config.settings()
    llm_cfg = dict(s["llm"])
    if args.model:
        llm_cfg["model"] = args.model
    questions = load_questions(args.file)
    started = datetime.now()
    print(f"Chạy {len(questions)} câu với mô hình {llm_cfg['model']}, nghỉ {args.cho:g} giây giữa các câu…")

    async def go() -> list[Result]:
        llm = make_llm_client(llm_cfg)
        tools = [
            WeatherTool(WeatherService(config.location())),
            make_search_tool(s["search"], s.get("timezone", "Asia/Ho_Chi_Minh")),
        ]
        try:
            brain = Brain(llm, config.persona(), tz_name=s.get("timezone", "Asia/Ho_Chi_Minh"), tools=tools)
            return await run_all(brain, questions, args.cho)
        finally:
            await llm.aclose()
            for t in tools:
                await t.aclose()

    results = asyncio.run(go())
    out_dir = log_dir() / "cau_thu"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_model = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in llm_cfg["model"])
    out = out_dir / f"{started:%Y%m%d-%H%M%S}_{safe_model}.md"
    out.write_text(render_report(results, llm_cfg["model"], started), encoding="utf-8")
    print(f"\nĐã ghi báo cáo: {out.relative_to(PROJECT_DIR) if out.is_relative_to(PROJECT_DIR) else out}")


if __name__ == "__main__":
    main()
