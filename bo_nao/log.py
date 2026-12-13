"""Ghi log.

- logs/server.log: nhật ký chạy chung (dễ đọc).
- logs/turns.jsonl: mỗi lượt trò chuyện một dòng JSON (tin nhận, công cụ, đầu ra thô,
  đầu ra sau khi sửa, thời gian từng bước). Không bao giờ ghi khóa API.

Đặt biến môi trường BO_NAO_LOG_DIR để ghi vào thư mục khác (test dùng cách này).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from bo_nao.contract import PROJECT_DIR

HIDDEN = "[ẩn]"
_configured = False
turn_log = logging.getLogger("bo_nao.turns")


def log_dir() -> Path:
    return Path(os.getenv("BO_NAO_LOG_DIR") or PROJECT_DIR / "logs")


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.FileHandler(d / "server.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logger = logging.getLogger("bo_nao")
    logger.setLevel(logging.INFO)
    logger.addHandler(file_handler)
    logger.addHandler(console)

    turns_handler = logging.FileHandler(d / "turns.jsonl", encoding="utf-8")
    turns_handler.setFormatter(logging.Formatter("%(message)s"))
    turn_log.addHandler(turns_handler)
    turn_log.propagate = False  # không lặp lại vào server.log
    turn_log.setLevel(logging.INFO)
    _configured = True


def write_turn(record: dict[str, Any], log_conversation: bool) -> None:
    """Ghi một lượt vào turns.jsonl. log_conversation=False thì ẩn mọi nội dung trò chuyện."""
    rec = dict(record)
    rec["time"] = datetime.now().astimezone().isoformat(timespec="milliseconds")
    if not log_conversation:
        rec["received"] = HIDDEN
        rec["llm_calls"] = [
            {k: (HIDDEN if k in ("raw", "tool_calls") else v) for k, v in c.items()} for c in rec.get("llm_calls", [])
        ]
        rec["tools"] = [
            {k: (HIDDEN if k in ("args", "result") else v) for k, v in t.items()} for t in rec.get("tools", [])
        ]
        rec["fixes"] = [HIDDEN] * len(rec.get("fixes", []))
        if isinstance(rec.get("sent"), dict) and "text" in rec["sent"]:
            rec["sent"] = {**rec["sent"], "text": HIDDEN}
    turn_log.info(json.dumps(rec, ensure_ascii=False))
