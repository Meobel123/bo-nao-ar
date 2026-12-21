"""Cổng kiểm tra cuối cùng: mọi đầu ra của LLM đi qua đây trước khi sang Unity.

Sáu việc, đúng thứ tự trong bản giao việc:
1. Đọc đầu ra thành JSON.
2. Kiểm tra có text đúng kiểu; action (nếu có) và commands đúng kiểu.
3. action ngoài danh sách thì bỏ trường đó, nghĩa là không đổi gì (ghi log cảnh báo).
4. Làm sạch text: bỏ emoji, ký hiệu định dạng, địa chỉ web; cắt ở cuối câu nếu quá dài; không để rỗng.
5. Kiểm tra từng lệnh trong commands: cmd trong bảng lệnh, đủ trường, đúng khoảng giá trị.
6. Quy tắc nghiệp vụ (hàm decide_action): chỉ nhảy khi có nhạc hoặc được yêu cầu; chỉ gửi idle khi cần
   đứng dậy, dừng nhảy, dừng đi; đang ngồi hoặc đang nhảy thì không chen hành động "một lần" vào.

Lỗi không sửa được (JSON hỏng, thiếu text, text rỗng) ném BadOutput để thử lại hoặc báo lỗi.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter, ValidationError

from bo_nao.contract import ACTIONS, COMMANDS, REPLY_MAX_CHARS, Command
from bo_nao.state import DANCES, HOLDS, ONCE, CharacterState

log = logging.getLogger("bo_nao.gate")

_URL = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|net|org|vn|io|info)(?:/\S*)?\b)", re.IGNORECASE)
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0000FE0F\U0000200D\U000020E3]"
)
_MARKDOWN = re.compile(r"[*_#`>~|\[\]]")
_SPACES = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")
_command_adapter: TypeAdapter[Any] = TypeAdapter(Command)

# Người dùng bảo nhân vật làm gì (tìm trong câu nói).
ASK_DANCE = re.compile(r"nhảy|múa|quẩy|dance", re.I)
ASK_STAND = re.compile(r"\bđứng\b|\bdậy (đi|nào|thôi|nha|nhé)|stand up|get up", re.I)
ASK_STOP = re.compile(r"dừng|thôi|ngừng|stop", re.I)
ASK_SIT = re.compile(r"ngồi|nghỉ|\bsit\b", re.I)
ASK_COME = re.compile(r"lại (gần|đây)|(đến|tới|qua|sang|ra) đây|(đến|tới) gần|đi bộ|bước|come (here|closer)|walk", re.I)
ASK_HALT = re.compile(r"(dừng|đứng) (lại|yên)|(đừng|thôi|ngừng|dừng) (đi|bước)|\bstop\b", re.I)
# Bảo thẳng, không cần AI chọn idle: "đứng dậy đi", "thôi nhảy đi". Câu có "đừng", "không" ở ngay trước thì không tính.
ORDER_STAND = re.compile(r"(?<!đừng )(?<!không )(?<!khỏi )(đứng (dậy|lên)|stand up|get up)", re.I)
ORDER_STOP_DANCE = re.compile(r"(?<!đừng )(?<!không )(dừng|ngừng|thôi|đừng|ngưng) (nhảy|múa)|stop dancing", re.I)


class BadOutput(ValueError):
    """Đầu ra LLM không dùng được (JSON hỏng, thiếu trường text, text rỗng)."""


@dataclass
class CleanReply:
    text: str
    action: str | None = None  # None: không đổi gì, trường action không được gửi
    commands: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> str:
        """Dạng lưu vào lịch sử trò chuyện (không kèm commands)."""
        out = {"text": self.text} if self.action is None else {"text": self.text, "action": self.action}
        return json.dumps(out, ensure_ascii=False)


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


def decide_action(
    action: str | None, user_text: str, state: CharacterState, music_on: bool
) -> tuple[str | None, str]:
    """Quy tắc nghiệp vụ cho hành động: (hành động sẽ gửi hoặc None, lý do nếu đã sửa).

    Các hành động không cắt ngang nhau: đang ngồi, đang nhảy thì giữ nguyên cho tới khi người dùng bảo đổi.
    """
    busy = state.posture != "standing"
    doing = "ngồi" if state.posture == "sitting" else "nhảy"
    dancing_on = state.posture == "dancing" and music_on
    # "Đừng nhảy nữa" có chữ "nhảy" nhưng không phải bảo nhảy.
    stop_dance = bool(ORDER_STOP_DANCE.search(user_text))
    asks_dance = bool(ASK_DANCE.search(user_text)) and not stop_dance

    if (state.posture == "sitting" and ORDER_STAND.search(user_text) and action not in DANCES and action != "walk") or (
        state.posture == "dancing" and stop_dance and action not in HOLDS
    ):
        return "idle", "" if action == "idle" else f"Người dùng bảo thôi {doing}: gửi idle"
    if action is None:
        return None, ""

    if action in DANCES:
        if stop_dance:
            return None, f"Người dùng bảo đừng nhảy: bỏ {action}"
        if not music_on and not asks_dance:
            return None, f"Không có nhạc và người dùng không bảo nhảy: bỏ {action}"
        if busy and not asks_dance:
            return None, "" if action == state.current_action else f"Đang {doing}, người dùng không bảo nhảy: bỏ {action}"
        return action, ""
    if action in HOLDS:
        if action == state.current_action:
            return None, ""  # đang ngồi sẵn: gửi lại sẽ làm Unity diễn lại động tác ngồi xuống
        if (dancing_on or state.following) and not ASK_SIT.search(user_text):
            return None, f"Đang {'nhảy' if dancing_on else 'đi theo'}, người dùng không bảo ngồi: bỏ {action}"
        return action, ""
    if action == "walk":
        if state.following:
            return None, "Đang đi theo người dùng rồi: bỏ walk"
        if busy and not ASK_COME.search(user_text):
            return None, f"Đang {doing}, người dùng không bảo lại gần: bỏ walk"
        return action, ""
    if action in ONCE:
        return (None, f"Đang {doing}: không chen {action}") if busy else (action, "")

    # idle: chỉ gửi khi thật sự cần đứng dậy, dừng nhảy hoặc dừng đi bộ.
    if state.posture == "sitting":
        ok = bool(ASK_STAND.search(user_text))
    elif state.posture == "dancing":
        ok = not music_on or bool(ASK_STOP.search(user_text) or ASK_STAND.search(user_text))
    else:
        ok = bool(ASK_HALT.search(user_text))
    return ("idle", "") if ok else (None, f"Chưa có lý do {'thôi ' + doing if busy else 'gửi idle'}: bỏ idle")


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
    action = data.get("action") or None  # thiếu, null hoặc rỗng đều là "không đổi gì"
    if action is not None and not isinstance(action, str):
        fix(f"Sai kiểu action ({action!r}), bỏ")
        action = None
    raw_commands = data.get("commands", [])
    if not isinstance(raw_commands, list):
        fix(f"commands không phải danh sách ({type(raw_commands).__name__}), bỏ qua")
        raw_commands = []

    # 3. Hành động phải nằm trong danh sách (think do Unity tự làm nên cũng không được gửi).
    if action is not None and action not in ACTIONS:
        fix(f"Hành động lạ {action!r}, bỏ")
        action = None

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
    action, why = decide_action(action, user_text, state, music_on)
    if why:
        fix(why)

    return GateResult(CleanReply(cleaned, action, commands), fixes)
