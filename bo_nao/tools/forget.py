"""Công cụ quên: người dùng bảo "quên chuyện đó đi" thì xóa thật ký ức trong SQLite.

Câu bảo xóa HẾT ("xóa hết những gì em nhớ") không cần công cụ: Brain nhận ra bằng từ khóa và xóa trước khi gọi LLM.
"""

from __future__ import annotations

from typing import Any

from bo_nao.ky_uc import FORGET_WORDS, MemoryStore, fold, keywords
from bo_nao.tools import Tool, TurnContext

ALL_WORDS = {"tat ca", "het", "toan bo", "moi thu", "tat ca ky uc", "het tat ca"}


class ForgetMemoryTool(Tool):
    name = "forget_memory"
    description = "Xóa hẳn ký ức về một chuyện khi người dùng bảo quên chuyện đó"
    parameters = {
        "type": "object",
        "properties": {
            "about": {
                "type": "string",
                "description": "chuyện cần quên, viết rõ bằng vài từ (ví dụ: con mèo tên Mướp), hoặc 'tất cả'",
            }
        },
        "required": ["about"],
    }
    status_state = None
    prompt_hint = (
        "forget_memory: gọi khi người dùng bảo quên hoặc đừng nhớ một chuyện. about là chuyện đó viết rõ ra "
        "(\"chuyện đó\" thì xem lại câu trước để biết là chuyện gì). Sau khi xóa, xác nhận ngắn gọn là đã quên, "
        "không nhắc lại nội dung chuyện đó."
    )
    triggers = FORGET_WORDS
    # Xóa dữ liệu chỉ theo lời người dùng: bị khóa trong lượt đã tra internet.
    controls = True

    def __init__(self, store: MemoryStore):
        self.store = store

    async def run(self, args: dict[str, Any], turn: TurnContext | None = None) -> dict[str, Any]:
        about = str(args.get("about", "")).strip()
        memory = getattr(turn, "memory", None)
        if fold(about) in ALL_WORDS:
            n = self.store.delete_all()
            if memory is not None:
                memory.forget_session()
                memory.skip_next_extract = True
            return {"da_xoa_het": n}
        if not keywords(about):
            return {"loi": "Chưa rõ cần quên chuyện gì. Hỏi lại người dùng muốn quên chuyện nào."}
        found = self.store.matching(about)
        deleted = self.store.delete([f.id for f in found])
        if memory is not None:
            # Chuyện vừa kể trong phiên này chưa kịp lưu: ghi lại để lúc cuối phiên không lưu nó.
            memory.forget_topics.append(about)
            memory.skip_next_extract = True
            # Bỏ khỏi lịch sử phiên các lượt nói về chuyện đó, để trong phiên này nhân vật cũng không nhắc lại.
            want = keywords(about)

            def about_it(t) -> bool:
                return len(want & keywords(t.user + " " + t.reply_json)) / len(want) >= 0.6

            memory.turns = [t for t in memory.turns if not about_it(t)]
            memory.unextracted = [t for t in memory.unextracted if not about_it(t)]
        return {"da_xoa": deleted, "ghi_chu": "Đã quên, từ nay không nhớ chuyện này nữa. Đừng nhắc lại nội dung."}


def make_tools(env) -> list[Tool]:
    """Cắm vào server (xem bo_nao/tools/registry.py). Chỉ có khi dùng bộ nhớ dài hạn."""
    return [ForgetMemoryTool(env.memory_store)] if env.memory_store is not None else []
