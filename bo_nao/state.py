"""Trạng thái nhân vật mà server phải nhớ.

Hành động "giữ nguyên" (sit) và "lặp" (nhảy) kéo dài cho tới khi server gửi
action: idle, nên server phải biết nhân vật đang ngồi, đang nhảy hay đang đứng.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from bo_nao.contract import CONTRACT

Posture = Literal["standing", "sitting", "dancing"]

ACTION_KINDS: dict[str, str] = {name: a["kind"] for name, a in CONTRACT["actions"].items()}
DANCES: frozenset[str] = frozenset(n for n, k in ACTION_KINDS.items() if k == "loop")
HOLDS: frozenset[str] = frozenset(n for n, k in ACTION_KINDS.items() if k == "hold")


@dataclass
class CharacterState:
    posture: Posture = "standing"
    current_action: str = "idle"  # hành động đang kéo dài (sit / điệu nhảy) hoặc idle
    music_playing: bool = False

    def apply(self, action: str, commands: list[dict[str, Any]]) -> None:
        """Cập nhật sau khi đã gửi một reply cho Unity."""
        for c in commands:
            if c.get("cmd") == "play_music":
                self.music_playing = True
            elif c.get("cmd") == "stop_music":
                self.music_playing = False
        kind = ACTION_KINDS.get(action, "idle")
        if kind == "hold":
            self.posture, self.current_action = "sitting", action
        elif kind == "loop":
            self.posture, self.current_action = "dancing", action
        else:
            # idle, hoặc hành động "một lần" (diễn xong tự về idle).
            self.posture, self.current_action = "standing", "idle"

    def music_ended(self) -> None:
        self.music_playing = False
