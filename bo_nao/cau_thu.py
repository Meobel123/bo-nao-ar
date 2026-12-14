"""Chạy bộ câu thử cố định qua LLM thật và ghi báo cáo dễ đọc.

Cách chạy (từ thư mục dự án):
    uv run python -m bo_nao.cau_thu
Tùy chọn:
    --model TEN_MO_HINH   thử một mô hình khác (không sửa config). Lặp lại để so nhiều mô hình:
                          --model a --model b → mỗi mô hình một báo cáo, thêm file so_sanh_….md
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
import sys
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
from bo_nao.tools.registry import ToolEnv, make_tools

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
    attempts: int = 0  # số lần gọi LLM, kể cả vòng gọi công cụ
    json_failures: int = 0  # số lần đầu ra bị cổng kiểm tra từ chối (JSON hỏng, thiếu trường…)
    tool_rounds: int = 0  # số vòng gọi công cụ (thời tiết, tra cứu…)
    fixes: list[str] = field(default_factory=list)
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_thinking: int | None = None


@dataclass
class Run:
    """Kết quả chạy bộ câu thử với một mô hình."""
    model: str
    results: list[Result]
    stopped: str = ""  # lý do dừng sớm (mô hình không gọi được)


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
    r.json_failures = sum(1 for c in calls if c.get("gate_error"))
    r.tool_rounds = sum(1 for c in calls if c.get("tool_calls"))
    r.tokens_in = sum(c.get("tokens_in") or 0 for c in calls) or None
    r.tokens_out = sum(c.get("tokens_out") or 0 for c in calls) or None
    r.tokens_thinking = sum(c.get("tokens_thinking") or 0 for c in calls) or None
    return r


def got_output(r: Result) -> bool:
    """LLM có trả về chữ (không tính câu lỗi mạng, quá giờ, giới hạn tốc độ)."""
    return r.attempts > 0 and not (r.error and not r.error.startswith("bad_output"))


def first_try_ok(r: Result) -> bool:
    """JSON hợp lệ ngay lần đầu: không lần nào bị cổng kiểm tra từ chối. Vòng gọi công cụ không tính là lỗi."""
    return got_output(r) and not r.error and r.json_failures == 0


async def run_all(brain: Brain, questions: list[Question], wait_seconds: float, show=print,
                  stop_after_errors: int | None = None) -> list[Result]:
    """Hỏi lần lượt từng câu. stop_after_errors=n: n câu đầu đều lỗi thì dừng (mô hình không gọi được)."""
    results = []
    for i, q in enumerate(questions, 1):
        if stop_after_errors and len(results) == stop_after_errors and all(r.error for r in results):
            show(f"Dừng: {stop_after_errors} câu đầu đều lỗi ({results[-1].error[:120]})")
            break
        if i > 1 and wait_seconds > 0:
            await asyncio.sleep(wait_seconds)
        r = await ask(brain, q)
        mark = f"LỖI {r.error}" if r.error else f"{r.emotion}/{r.action}"
        show(f"[{i:2d}/{len(questions)}] {r.seconds:4.1f}s  {mark:<22} {q.text}")
        results.append(r)
    return results


def _cell(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ")


def stats(results: list[Result], price: dict[str, float] | None = None) -> dict[str, Any]:
    """Số liệu tóm tắt một lần chạy. price: {"vao": đô la/1 triệu token vào, "ra": đô la/1 triệu token ra}."""
    times = [r.seconds for r in results]
    tin = sum(r.tokens_in or 0 for r in results)
    tout = sum((r.tokens_out or 0) + (r.tokens_thinking or 0) for r in results)  # token suy nghĩ tính như token ra
    cost = None
    if price and "vao" in price and "ra" in price:
        cost = (tin * float(price["vao"]) + tout * float(price["ra"])) / 1_000_000
    return {
        "n": len(results),
        "ok": sum(1 for r in results if not r.error),
        "got_output": sum(1 for r in results if got_output(r)),
        "first_try": sum(1 for r in results if first_try_ok(r)),
        "fixed": sum(1 for r in results if not r.error and r.fixes),
        "timeouts": sum(1 for r in results if r.error == "llm_timeout"),
        "median": statistics.median(times) if times else None,
        "mean": statistics.mean(times) if times else None,
        "min": min(times) if times else None,
        "max": max(times) if times else None,
        "tokens_in": tin,
        "tokens_out": tout,
        "cost": cost,
    }


def money(cost: float | None) -> str:
    return "chưa có giá" if cost is None else f"{cost:.4f} đô la"


def render_report(results: list[Result], model: str, started: datetime,
                  price: dict[str, float] | None = None) -> str:
    st = stats(results, price)
    lines = [
        f"# Kết quả {len(results)} câu thử",
        "",
        f"- Thời điểm: {started:%Y-%m-%d %H:%M}",
        f"- Mô hình: {model}",
        f"- Trả lời được: {st['ok']}/{st['n']}",
        f"- JSON hợp lệ ngay lần đầu: {st['first_try']}/{st['got_output']} câu có phản hồi "
        "(vòng gọi công cụ không tính là lỗi)",
        f"- Câu cổng kiểm tra phải sửa: {st['fixed']}",
    ]
    if st["n"]:
        lines.append(
            f"- Thời gian trả lời: trung vị {st['median']:.1f} giây, trung bình {st['mean']:.1f}, "
            f"nhanh nhất {st['min']:.1f}, chậm nhất {st['max']:.1f}"
        )
        lines.append(
            f"- Token: {st['tokens_in']} vào, {st['tokens_out']} ra (kể cả suy nghĩ); "
            f"chi phí ước tính theo giá gói trả phí: {money(st['cost'])}"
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
    notes = [(i, r) for i, r in enumerate(results, 1) if r.fixes or r.json_failures or r.tool_rounds]
    if notes:
        lines += ["", "## Ghi chú", ""]
        for i, r in notes:
            if r.tool_rounds:
                lines.append(f"- Câu {i}: có {r.tool_rounds} vòng gọi công cụ.")
            if r.json_failures:
                lines.append(f"- Câu {i}: đầu ra bị cổng kiểm tra từ chối {r.json_failures} lần, phải hỏi lại.")
            for f in r.fixes:
                lines.append(f"- Câu {i}: cổng kiểm tra đã sửa: {f}")
    lines += ["", "Đọc bằng mắt: giọng có nhất quán không, cảm xúc và hành động có hợp câu không, có bịa số liệu không.", ""]
    return "\n".join(lines)


def render_comparison(runs: list[Run], started: datetime, prices: dict[str, Any] | None = None,
                      turns_per_day: int = 50) -> str:
    """Bảng so sánh nhiều mô hình, rồi câu trả lời của các mô hình cạnh nhau để đọc bằng mắt."""
    prices = prices or {}
    lines = [
        f"# So sánh mô hình ({started:%Y-%m-%d %H:%M})",
        "",
        "Mỗi mô hình chạy cùng bộ câu thử, mỗi câu hỏi riêng với bộ nhớ trống. "
        f"Chi phí theo giá gói trả phí; \"mỗi tháng\" là ước tính {turns_per_day} lượt mỗi ngày.",
        "",
        "| Mô hình | Trả lời được | JSON đúng ngay lần đầu | Cổng phải sửa | Trung vị | Trung bình | Chậm nhất "
        "| Quá 15 giây | Token vào / ra | Chi phí bộ câu | Mỗi tháng |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for run in runs:
        st = stats(run.results, prices.get(run.model))
        if not st["n"]:
            lines.append(f"| {run.model} | **không chạy được**: {_cell(run.stopped)} |  |  |  |  |  |  |  |  |  |")
            continue
        month = None if st["cost"] is None else st["cost"] / st["n"] * turns_per_day * 30
        stopped = f" (dừng sớm: {_cell(run.stopped)})" if run.stopped else ""
        lines.append(
            f"| {run.model} | {st['ok']}/{st['n']}{stopped} | {st['first_try']}/{st['got_output']} | {st['fixed']} "
            f"| {st['median']:.1f} giây | {st['mean']:.1f} giây | {st['max']:.1f} giây | {st['timeouts']} "
            f"| {st['tokens_in']} / {st['tokens_out']} | {money(st['cost'])} | {money(month)} |"
        )
    questions = max((run.results for run in runs), key=len, default=[])
    if questions:
        lines += ["", "## Câu trả lời cạnh nhau", "",
                  "| # | Câu hỏi | " + " | ".join(run.model for run in runs) + " |",
                  "|---|---|" + "---|" * len(runs)]
        for i, base in enumerate(questions):
            cells = []
            for run in runs:
                if i >= len(run.results):
                    cells.append("-")
                    continue
                r = run.results[i]
                cells.append(f"**LỖI** {_cell(r.error[:80])}" if r.error else
                             f"{_cell(r.text)} ({r.emotion}/{r.action}, {r.seconds:.1f} giây)")
            lines.append(f"| {i + 1} | {_cell(base.question.text)} | " + " | ".join(cells) + " |")
    lines += ["", "Đọc bằng mắt: mô hình nào nói tiếng Việt tự nhiên, đúng giọng nhân vật, chọn cảm xúc và hành động hợp câu.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Chạy bộ câu thử cố định qua LLM thật.")
    ap.add_argument("--model", action="append",
                    help="tên mô hình muốn thử (mặc định lấy từ config/settings.yaml); lặp lại để so nhiều mô hình")
    ap.add_argument("--cho", type=float, default=4, help="số giây nghỉ giữa hai câu (mặc định 4)")
    ap.add_argument("--file", type=Path, default=DEFAULT_FILE, help="file câu thử")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    # Cảnh báo của cổng kiểm tra đã có trong báo cáo, không in lẫn vào màn hình.
    logging.getLogger("bo_nao").addHandler(logging.NullHandler())
    logging.getLogger("bo_nao").propagate = False
    config.load_env()
    s = config.settings()
    test_cfg = s.get("cau_thu", {}) or {}
    prices = test_cfg.get("gia", {}) or {}
    thinking = test_cfg.get("muc_suy_nghi", {}) or {}
    models = args.model or [s["llm"]["model"]]
    questions = load_questions(args.file)
    started = datetime.now()
    out_dir = log_dir() / "cau_thu"
    out_dir.mkdir(parents=True, exist_ok=True)
    runs: list[Run] = []
    for model in models:
        llm_cfg = {**s["llm"], "model": model, "fallback_model": None}  # đo đúng mô hình này, không đổi sang dự phòng
        if model in thinking:
            llm_cfg["thinking_level"] = thinking[model]  # mô hình không nhận mức mặc định
        print(f"\nChạy {len(questions)} câu với mô hình {model} (suy nghĩ: {llm_cfg.get('thinking_level')}), "
              f"nghỉ {args.cho:g} giây giữa các câu…")

        async def go(cfg=llm_cfg) -> list[Result]:
            llm = make_llm_client(cfg)
            # Không dùng bộ nhớ dài hạn khi chạy thử, để không ghi ký ức giả vào data/.
            tools = make_tools(ToolEnv(s, s.get("timezone", "Asia/Ho_Chi_Minh")))
            try:
                brain = Brain(llm, config.persona(), tz_name=s.get("timezone", "Asia/Ho_Chi_Minh"), tools=tools)
                return await run_all(brain, questions, args.cho, stop_after_errors=3)
            finally:
                await llm.aclose()
                for t in tools:
                    await t.aclose()

        results = asyncio.run(go())
        stopped = results[-1].error if len(results) < len(questions) and results else ""
        runs.append(Run(model, results, stopped))
        safe_model = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in model)
        out = out_dir / f"{started:%Y%m%d-%H%M%S}_{safe_model}.md"
        out.write_text(render_report(results, model, started, prices.get(model)), encoding="utf-8")
        print(f"Đã ghi báo cáo: {_show_path(out)}")
    if len(runs) > 1:
        out = out_dir / f"so_sanh_{started:%Y%m%d-%H%M%S}.md"
        out.write_text(render_comparison(runs, started, prices), encoding="utf-8")
        print(f"\nĐã ghi bảng so sánh: {_show_path(out)}")


def _show_path(p: Path) -> Path:
    return p.relative_to(PROJECT_DIR) if p.is_relative_to(PROJECT_DIR) else p


if __name__ == "__main__":
    main()
