"""Công cụ đi theo (lệnh follow, hợp đồng 0.4.0): bật hoặc tắt chế độ nhân vật đi theo người dùng.

Mặc định là tắt, chỉ bật khi người dùng nói "đi theo". Khoảng cách 2 mét do Unity tự giữ.
Khác với action walk: walk là đi lại gần một lần rồi dừng.
"""

from __future__ import annotations

import re
from typing import Any

from bo_nao.tools import Tool, TurnContext


_WHO = r"(?:mình|tôi|tớ|tao|anh|chị|em)\b(?! (?:nghĩ|biết|thấy|hiểu|nhớ|là))"
# Bảo thẳng, câu bắt đầu bằng lời bảo: "đi theo mình đi", "bạn ơi đi theo mình". Kể chuyện ("con chó đi theo mình") thì không.
ORDER_ON = re.compile(
    r"^(?:(?:\S+ ơi|bạn|này|nào|hãy|giờ|cứ|đứng dậy|đứng lên|rồi|và)\s+)*(?:(?:đi|bám) )?theo " + _WHO + r"(?! (?:à|hả|không|chưa))", re.I)
ORDER_OFF = re.compile(r"(?:đừng|thôi|ngừng|dừng|ngưng|không cần|khỏi)(?: có)?(?: (?:đi|bám))? theo", re.I)
ORDER_HALT = re.compile(r"(?:dừng|đứng) (?:lại|yên)|(?:đừng|thôi|ngừng|dừng) đi(?: nữa)?$|^stop\b", re.I)


class FollowTool(Tool):
    name = "follow"
    description = "Bật hoặc tắt chế độ đi theo người dùng liên tục"
    parameters = {
        "type": "object",
        "properties": {"enabled": {"type": "boolean", "description": "true: bắt đầu đi theo; false: thôi đi theo"}},
        "required": ["enabled"],
    }
    status_state = None
    controls = True  # chỉ theo lời người dùng: bị khóa trong lượt đã tra internet
    # "theo mình nghĩ" là nêu ý kiến, không phải bảo đi theo.
    triggers = re.compile(
        r"đi theo|bám theo|đi cùng|(thôi|đừng|ngừng|dừng) theo|theo (mình|tôi|tớ|anh|chị|em)\b(?! (nghĩ|biết|thấy|hiểu|nhớ))"
        r"|(dừng|đứng) (lại|yên)|(đừng|thôi|ngừng|dừng) đi|follow|\bstop\b",
        re.I,
    )
    prompt_hint = (
        "follow: gọi với enabled true khi người dùng bảo đi theo họ, enabled false khi họ bảo thôi đi theo hoặc dừng lại "
        "lúc bạn đang đi theo. Phải gọi công cụ thì mới đi theo thật, đừng chỉ nói. "
        "Người dùng chỉ bảo lại gần một lần thì KHÔNG gọi, dùng action walk."
    )

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        turn = turn or TurnContext()
        enabled = args.get("enabled")
        if not isinstance(enabled, bool):
            return {"loi": "Chưa rõ là bật hay tắt đi theo. Hãy hỏi lại người dùng."}
        turn.commands.append({"cmd": "follow", "enabled": enabled})
        return {"dang_di_theo": enabled}

    def direct_commands(self, user_text: str, state: Any) -> list[dict[str, Any]]:
        """Gemini hay nói "mình đi theo bạn đây" mà không gọi công cụ (thử thật 2026-12-21), nên server tự nhận câu bảo thẳng."""
        following = getattr(state, "following", False)
        parts = [p.strip() for p in re.split(r"[,.!?;…]+", user_text) if p.strip()]
        if any(ORDER_OFF.search(p) for p in parts) or (following and any(ORDER_HALT.search(p) for p in parts)):
            return [{"cmd": "follow", "enabled": False}] if following else []
        if any(ORDER_ON.search(p) for p in parts) and not following:
            return [{"cmd": "follow", "enabled": True}]
        return []

    def template_reply(self, args: dict[str, Any], result: dict[str, Any]) -> str | None:
        if "loi" in result:
            return "Bạn muốn mình đi theo hay dừng lại nè?"
        return "Được, mình đi theo bạn nhé." if result.get("dang_di_theo") else "Mình dừng lại ở đây nha."


def make_tools(env) -> list[Tool]:
    """Cắm vào server (xem bo_nao/tools/registry.py)."""
    return [FollowTool()]
