"""Cổng kiểm tra cuối cùng: mọi đầu ra của LLM đi qua đây trước khi sang Unity.

Sáu việc, đúng thứ tự trong bản giao việc:
1. Đọc đầu ra thành JSON.
2. Kiểm tra đủ trường text, emotion, action và đúng kiểu.
3. emotion ngoài danh sách → neutral; action ngoài danh sách → idle (ghi log cảnh báo).
4. Làm sạch text: bỏ emoji, ký hiệu định dạng, địa chỉ web; cắt ở cuối câu nếu quá dài; không để rỗng.
5. Kiểm tra từng lệnh trong commands: cmd trong bảng lệnh, đủ trường, đúng khoảng giá trị.
6. Quy tắc nghiệp vụ: chỉ nhảy khi có nhạc hoặc được yêu cầu; đang ngồi/đang nhảy thì
   quyết định có gửi idle hay không theo trạng thái đã nhớ.

Lỗi không sửa được (JSON hỏng, thiếu text, text rỗng) ném BadOutput để thử lại hoặc báo lỗi.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter, ValidationError

from bo_nao.contract import ACTIONS, COMMANDS, EMOTIONS, REPLY_MAX_CHARS, Command
from bo_nao.state import DANCES, CharacterState

log = logging.getLogger("bo_nao.gate")

_URL = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|net|org|vn|io|info)(?:/\S*)?\b)", re.IGNORECASE)
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0000FE0F\U0000200D\U000020E3]"
)
_MARKDOWN = re.compile(r"[*_#`>~|\[\]]")
_SPACES = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")
_command_adapter: TypeAdapter[Any] = TypeAdapter(Command)

# Từ khóa trong câu người dùng (viết thường).
ASK_DANCE = ("nhảy", "múa", "quẩy", "dance")
ASK_STAND = ("đứng", "dậy", "stand", "get up")
ASK_STOP = ("dừng", "thôi", "ngừng", "stop")


class BadOutput(ValueError):
    """Đầu ra LLM không dùng được (JSON hỏng, thiếu trường text, text rỗng)."""


@dataclass
class CleanReply:
    text: str
    emotion: str
    action: str
    commands: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> str:
        """Dạng lưu vào lịch sử trò chuyện (không kèm commands)."""
        return json.dumps(
            {"text": self.text, "emotion": self.emotion, "action": self.action}, ensure_ascii=False
        )


@dataclass
class GateResult:
    reply: CleanReply
    fixes: list[str] = field(default_factory=list)  # những gì cổng đã sửa, để ghi log


def speakable_units(text: str) -> str:
    """Đổi ký hiệu khó đọc thành chữ: '31°C' → '31 độ C', '60%' → '60 phần trăm'."""
    text = re.sub(r"\s*°\s*C\b", " độ C", text)
    text = re.sub(r"\s*°\s*F\b", " độ F", text)
    text = re.sub(r"\s*°", " độ", text)
    text = re.sub(r"(\d)\s*%", r"\1 phần trăm", text)
    text = text.replace("%", " phần trăm")
    text = re.sub(r"(\d)\s*km/h\b", r"\1 ki lô mét mỗi giờ", text)
    return text


def clean_text(text: str, max_chars: int = REPLY_MAX_CHARS) -> str:
    text = speakable_units(text)
    text = _URL.sub("", text)
    text = _EMOJI.sub("", text)
    text = _MARKDOWN.sub("", text)
    text = _SPACES.sub(" ", text).strip()
    text = re.sub(r"\s+([,.!?…])", r"\1", text)
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    ends = [m.end() for m in _SENTENCE_END.finditer(head)]
    if ends:
        return head[: ends[-1]].strip()
    cut = head.rsplit(" ", 1)[0].rstrip(",;:- ")
    return (cut or head).strip()


def _asks(user_text: str, words: tuple[str, ...]) -> bool:
    t = user_text.lower()
    return any(w in t for w in words)


def check_output(raw: str, user_text: str = "", state: CharacterState | None = None) -> GateResult:
    state = state or CharacterState()
    fixes: list[str] = []

    def fix(msg: str) -> None:
        log.warning(msg)
        fixes.append(msg)

    # 1. Đọc JSON.
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        raise BadOutput(f"JSON hỏng: {e}") from e
    if not isinstance(data, dict):
        raise BadOutput("JSON không phải một đối tượng")

    # 2. Đủ trường, đúng kiểu.
    text = data.get("text")
    if not isinstance(text, str):
        raise BadOutput("Thiếu trường text hoặc text không phải chữ")
    emotion = data.get("emotion")
    if not isinstance(emotion, str):
        fix(f"Thiếu hoặc sai kiểu emotion ({emotion!r}), dùng neutral")
        emotion = "neutral"
    action = data.get("action")
    if not isinstance(action, str):
        fix(f"Thiếu hoặc sai kiểu action ({action!r}), dùng idle")
        action = "idle"
    raw_commands = data.get("commands", [])
    if not isinstance(raw_commands, list):
        fix(f"commands không phải danh sách ({type(raw_commands).__name__}), bỏ qua")
        raw_commands = []

    # 3. Cảm xúc, hành động phải nằm trong danh sách.
    if emotion not in EMOTIONS:
        fix(f"Cảm xúc lạ {emotion!r}, đổi thành neutral")
        emotion = "neutral"
    if action not in ACTIONS:
        fix(f"Hành động lạ {action!r}, đổi thành idle")
        action = "idle"

    # 4. Làm sạch text.
    cleaned = clean_text(text)
    if not cleaned:
        raise BadOutput("text rỗng sau khi làm sạch")
    if cleaned != text.strip():
        fix(f"Đã làm sạch text ({len(text)} → {len(cleaned)} ký tự)")

    # 5. Kiểm tra từng lệnh.
    commands: list[dict[str, Any]] = []
    for c in raw_commands:
        cmd = c.get("cmd") if isinstance(c, dict) else None
        if cmd not in COMMANDS:
            fix(f"Bỏ lệnh không có trong hợp đồng: {str(cmd)[:40]!r}")
            continue
        try:
            commands.append(_command_adapter.validate_python(c).model_dump())
        except ValidationError as e:
            fix(f"Bỏ lệnh {cmd} sai trường hoặc giá trị: {e.errors()[0].get('msg', '')}")

    # 6. Quy tắc nghiệp vụ.
    cmds = {c["cmd"] for c in commands}
    music_on = (state.music_playing or "play_music" in cmds) and "stop_music" not in cmds
    if action in DANCES and not music_on and not _asks(user_text, ASK_DANCE):
        fix(f"Không có nhạc và người dùng không bảo nhảy, đổi {action} thành idle")
        action = "idle"
    if action == "idle":
        if state.posture == "sitting" and not _asks(user_text, ASK_STAND):
            # Gửi idle lúc này sẽ làm nhân vật đứng dậy mà không có lý do.
            fix("Đang ngồi, người dùng chưa bảo đứng dậy: giữ sit")
            action = state.current_action
        elif state.posture == "dancing" and music_on and not _asks(user_text, ASK_STOP):
            fix("Đang nhảy theo nhạc, chưa có lý do dừng: giữ điệu nhảy")
            action = state.current_action

    return GateResult(CleanReply(cleaned, emotion, action, commands), fixes)
