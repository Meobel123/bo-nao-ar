"""Tự tìm và tạo các công cụ trong thư mục bo_nao/tools/.

Thêm một công cụ mới (ví dụ control_device cho đèn, quạt) chỉ cần tạo một file trong bo_nao/tools/
có hàm `make_tools(env: ToolEnv) -> list[Tool]`. Không phải sửa app.py, brain.py hay prompt.py:
- server tự gọi make_tools lúc khởi động (trả [] nếu chưa cấu hình, ví dụ chưa có config/devices.yaml);
- `controls = True` là tự bị khóa trong lượt đã tra internet;
- `status_state` (ví dụ "controlling_device") được gửi cho Unity trước khi chạy, phải có trong contract.json;
- `prompt_hint` tự được ghép vào lời nhắc; dòng "chưa có công cụ…" trong prompt.py tự mất khi công cụ có mặt.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from dataclasses import dataclass
from typing import Any

import bo_nao.tools as tools_pkg
from bo_nao.contract import CONTRACT
from bo_nao.tools import Tool

log = logging.getLogger("bo_nao.tools")


@dataclass
class ToolEnv:
    """Những gì công cụ cần lúc khởi tạo."""

    settings: dict[str, Any]  # config/settings.yaml
    tz_name: str = "Asia/Ho_Chi_Minh"
    memory_store: Any = None  # bộ nhớ dài hạn (None: không dùng, ví dụ khi chạy bộ 20 câu thử)


def tool_modules() -> list[str]:
    """Tên các file công cụ trong bo_nao/tools/ (trừ file khung), theo thứ tự chữ cái."""
    return sorted(m.name for m in pkgutil.iter_modules(tools_pkg.__path__) if m.name != "registry")


def check_tool(tool: Tool) -> None:
    """Công cụ cắm vào phải khớp hợp đồng với Unity."""
    states = CONTRACT["status_states"]
    if tool.status_state is not None and tool.status_state not in states:
        raise ValueError(f"Công cụ {tool.name}: status_state {tool.status_state!r} không có trong contract.json")
    if not tool.name or not tool.description or tool.parameters.get("type") != "object":
        raise ValueError(f"Công cụ {tool.name!r} thiếu tên, mô tả hoặc khuôn tham số")


def make_tools(env: ToolEnv, modules: list[str] | None = None) -> list[Tool]:
    out: list[Tool] = []
    for name in modules if modules is not None else tool_modules():
        mod = importlib.import_module(f"bo_nao.tools.{name}")
        factory = getattr(mod, "make_tools", None)
        if factory is None:
            continue
        for tool in factory(env):
            check_tool(tool)
            if any(t.name == tool.name for t in out):
                raise ValueError(f"Hai công cụ trùng tên {tool.name}")
            out.append(tool)
    log.info("Công cụ: %s", ", ".join(t.name for t in out) or "(không có)")
    return out
