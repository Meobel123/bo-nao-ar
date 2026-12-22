"""Trạng thái nhân vật mà server phải nhớ.

Hành động "giữ nguyên" (sit) và "lặp" (nhảy) kéo dài cho tới khi server gửi
action: idle, nên server phải biết nhân vật đang ngồi, đang nhảy hay đang đứng.
Câu trả lời không có action nghĩa là giữ nguyên việc đang làm.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from bo_nao.contract import CONTRACT

Posture = Literal["standing", "sitting", "dancing"]

ACTION_KINDS: dict[str, str] = {name: a["kind"] for name, a in CONTRACT["actions"].items()}
DANCES: frozenset[str] = frozenset(n for n, k in ACTION_KINDS.items() if k == "loop")
ONCE: frozenset[str] = frozenset(n for n, k in ACTION_KINDS.items() if k == "once")
HOLDS: frozenset[str] = frozenset(n for n, k in ACTION_KINDS.items() if k == "hold")


@dataclass
class CharacterState:
    posture: Posture = "standing"
    current_action: str = "idle"  # hành động đang kéo dài (sit / điệu nhảy) hoặc idle
    following: bool = False  # đang bật chế độ đi theo liên tục (lệnh follow)
    music_playing: bool = False
    track: dict[str, str] | None = None  # bài đang phát: title, artist, license
    volume: float = 1.0  # âm lượng gửi lần cuối (chưa chỉnh lần nào thì coi là 1)
    quiet_from: float | None = None  # đang tạm giảm nhạc để nghe người dùng: âm lượng trước khi giảm

    def apply(self, action: str | None, commands: list[dict[str, Any]]) -> None:
        """Cập nhật sau khi đã gửi một reply cho Unity."""
        for c in commands:
            if c.get("cmd") == "play_music":
                self.music_playing = True
                self.track = {k: str(c.get(k, "")) for k in ("title", "artist", "license")}
            elif c.get("cmd") == "stop_music":
                self.music_playing = False
                self.track = None
            elif c.get("cmd") == "set_volume":
                self.volume = float(c.get("level", self.volume))
                self.quiet_from = None
            elif c.get("cmd") == "follow":
                self.following = bool(c.get("enabled"))
                if self.following:  # muốn đi theo thì phải đứng dậy, thôi nhảy
                    self.posture, self.current_action = "standing", "idle"
        if action is None:
            return
        kind = ACTION_KINDS.get(action, "idle")
        if kind != "once":
            self.following = False  # idle, sit và các điệu nhảy tự tắt chế độ đi theo (chủ dự án chốt 2026-12-21)
        if kind == "hold":
            self.posture, self.current_action = "sitting", action
        elif kind == "loop":
            self.posture, self.current_action = "dancing", action
        else:
            # idle, hoặc hành động "một lần" (diễn xong tự về idle).
            self.posture, self.current_action = "standing", "idle"

    def music_ended(self) -> None:
        self.music_playing = False
        self.track = None

    def describe_posture(self) -> str:
        """Một câu cho lời nhắc: nhân vật đang làm gì."""
        if self.posture == "sitting":
            return "Bạn đang ngồi."
        if self.posture == "dancing":
            return "Bạn đang nhảy."
        return "Bạn đang đi theo người dùng." if self.following else "Bạn đang đứng, không đi theo người dùng."

    def describe_music(self) -> str:
        """Một dòng cho lời nhắc: đang phát gì, âm lượng bao nhiêu."""
        vol = f"âm lượng {round(self.volume * 100)} phần trăm"
        if self.music_playing and self.track:
            return f"Đang phát bài \"{self.track['title']}\" của {self.track['artist']}, {vol}."
        if self.music_playing:
            return f"Đang phát nhạc, {vol}."
        return f"Không có nhạc đang phát, {vol}."
