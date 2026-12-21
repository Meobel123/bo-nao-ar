"""Hợp đồng giao tiếp với Unity: đọc contract.json và định nghĩa khuôn các tin.

Mọi tin gửi xuống Unity phải được dựng bằng các model ở đây, để không bao giờ
lọt ra hành động, trạng thái hay lệnh nằm ngoài contract.json.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
    ValidationError,
    field_validator,
)

PROJECT_DIR = Path(__file__).resolve().parent.parent
CONTRACT_PATH = PROJECT_DIR / "contract.json"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


CONTRACT = load_contract()
# Hành động server được gửi. Loại "auto" (think) do Unity tự làm khi nhận status.
ACTIONS: frozenset[str] = frozenset(n for n, a in CONTRACT["actions"].items() if a["kind"] != "auto")
COMMANDS: frozenset[str] = frozenset(CONTRACT["commands"])
STATUS_STATES: frozenset[str] = frozenset(CONTRACT["status_states"])
ERROR_CODES: frozenset[str] = frozenset(CONTRACT["error_codes"])
REPLY_MAX_CHARS: int = CONTRACT["limits"]["reply_max_chars"]
AUDIO: dict[str, Any] = CONTRACT["audio"]


def _check_in(value: str, allowed: frozenset[str], what: str) -> str:
    if value not in allowed:
        raise ValueError(f"{what} '{value}' không có trong contract.json")
    return value


# ---------------------------------------------------------------------------
# Tin từ Unity gửi lên. Trường lạ bị bỏ qua (quy tắc chung của hợp đồng).
# ---------------------------------------------------------------------------

class _Incoming(BaseModel):
    model_config = ConfigDict(extra="ignore")


class UserText(_Incoming):
    type: Literal["user_text"]
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class Interrupt(_Incoming):
    type: Literal["interrupt"]
    id: str = Field(min_length=1)


class MusicEnded(_Incoming):
    type: Literal["music_ended"]


class Ping(_Incoming):
    type: Literal["ping"]


class AudioStart(_Incoming):
    """Bắt đầu một câu nói. Sau tin này là các khung nhị phân PCM 16 bit, rồi audio_end cùng id."""
    type: Literal["audio_start"]
    id: str = Field(min_length=1)
    format: Literal["pcm16"] = "pcm16"
    sample_rate: int = Field(default=AUDIO["sample_rate"], ge=8000, le=48000)
    channels: int = Field(default=AUDIO["channels"], ge=1, le=2)


class AudioEnd(_Incoming):
    type: Literal["audio_end"]
    id: str = Field(min_length=1)


IncomingMessage = Annotated[
    Union[UserText, Interrupt, MusicEnded, Ping, AudioStart, AudioEnd], Field(discriminator="type")
]
_incoming_adapter: TypeAdapter[IncomingMessage] = TypeAdapter(IncomingMessage)


def parse_incoming(raw: str) -> UserText | Interrupt | MusicEnded | Ping | AudioStart | AudioEnd | None:
    """Đọc một tin văn bản từ Unity. Trả None nếu tin sai khuôn hoặc loại lạ."""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return _incoming_adapter.validate_python(data)
    except ValidationError:
        return None


# ---------------------------------------------------------------------------
# Tin từ server gửi xuống. Không cho trường lạ, kiểm tra theo contract.json.
# ---------------------------------------------------------------------------

class _Outgoing(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Follow(_Outgoing):
    cmd: Literal["follow"] = "follow"
    enabled: StrictBool


class PlayMusic(_Outgoing):
    cmd: Literal["play_music"] = "play_music"
    title: str = Field(min_length=1)
    artist: str = Field(min_length=1)
    url: str = Field(min_length=1)
    license: str = Field(min_length=1)


class StopMusic(_Outgoing):
    cmd: Literal["stop_music"] = "stop_music"


class SetVolume(_Outgoing):
    cmd: Literal["set_volume"] = "set_volume"
    level: float = Field(ge=0, le=1)


Command = Annotated[Union[Follow, PlayMusic, StopMusic, SetVolume], Field(discriminator="cmd")]


class Status(_Outgoing):
    type: Literal["status"] = "status"
    id: str = Field(min_length=1)
    state: str

    @field_validator("state")
    @classmethod
    def _state_in_contract(cls, v: str) -> str:
        return _check_in(v, STATUS_STATES, "Trạng thái")


class Reply(_Outgoing):
    type: Literal["reply"] = "reply"
    id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=REPLY_MAX_CHARS)
    # Bỏ trống nghĩa là không đổi gì (đang ngồi, đang nhảy thì giữ nguyên); khi đó trường này không được gửi.
    action: str | None = None
    commands: list[Command] = Field(default_factory=list)
    # Tùy chọn: địa chỉ file giọng đọc (wav). Không có thì Unity chỉ hiện phụ đề, và trường này không được gửi.
    voice_url: str | None = Field(default=None, pattern=r"^https?://")

    def model_dump(self, **kw: Any) -> dict[str, Any]:
        kw.setdefault("exclude_none", True)
        return super().model_dump(**kw)

    def model_dump_json(self, **kw: Any) -> str:
        kw.setdefault("exclude_none", True)
        return super().model_dump_json(**kw)

    @field_validator("action")
    @classmethod
    def _action_in_contract(cls, v: str | None) -> str | None:
        return None if v is None else _check_in(v, ACTIONS, "Hành động")


class Error(_Outgoing):
    type: Literal["error"] = "error"
    id: str = Field(min_length=1)
    code: str
    text: str = Field(min_length=1, max_length=REPLY_MAX_CHARS)

    @field_validator("code")
    @classmethod
    def _code_in_contract(cls, v: str) -> str:
        return _check_in(v, ERROR_CODES, "Mã lỗi")


class Transcript(_Outgoing):
    """Chữ server nghe được từ một câu nói (audio_start … audio_end). Rỗng là không nghe rõ."""
    type: Literal["transcript"] = "transcript"
    id: str = Field(min_length=1)
    text: str = Field(max_length=1000)
