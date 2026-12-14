"""Nghe và nói bằng giọng (tùy chọn), chạy ngay trên máy:

- Nghe: file ghi âm WAV → chữ, bằng whisper.cpp (thư viện pywhispercpp).
- Nói: chữ → file WAV, bằng VieNeu-TTS v3 Turbo (thư viện vieneu, giọng có sẵn như "Thục Đoan")
  hoặc Piper (thư viện piper-tts). Chọn bằng `tts_engine` trong config/settings.yaml.

Tải mô hình về thư mục mo_hinh/ (một lần):  uv run python -m bo_nao.giong tai
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import sys
import threading
import time
import uuid
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from bo_nao.contract import PROJECT_DIR
from bo_nao.gate import clean_text

log = logging.getLogger("bo_nao.giong")

SAMPLE_RATE = 16000  # whisper cần 16 kHz mono

HF = "https://huggingface.co"


@dataclass(frozen=True)
class ModelFile:
    path: str  # tương đối từ thư mục dự án
    url: str
    size: int
    sha256: str = ""  # mã kiểm tra do Hugging Face công bố (trống: chỉ kiểm tra kích thước)


MODEL_FILES = [
    ModelFile(
        "mo_hinh/ggml-large-v3-turbo-q5_0.bin",
        f"{HF}/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
        574041195,
        "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
    ),
    ModelFile(
        "mo_hinh/vi_VN-vais1000-medium.onnx",
        f"{HF}/rhasspy/piper-voices/resolve/main/vi/vi_VN/vais1000/medium/vi_VN-vais1000-medium.onnx",
        63221984,
        "0567643f67b8329a46b3f0b549befc58e1e7e21ef558677768068d23a41d8471",
    ),
    ModelFile(
        "mo_hinh/vi_VN-vais1000-medium.onnx.json",
        f"{HF}/rhasspy/piper-voices/resolve/main/vi/vi_VN/vais1000/medium/vi_VN-vais1000-medium.onnx.json",
        6197,
    ),
]


class VoiceError(Exception):
    """code: bad_audio | too_long | voice_off | bad_text. text: câu tiếng Việt cho người dùng."""

    STATUS = {"bad_audio": 400, "bad_text": 400, "too_long": 413, "voice_off": 503}

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code
        self.text = text

    @property
    def status(self) -> int:
        return self.STATUS.get(self.code, 500)


# ----- Đọc file WAV -----

def read_wav(data: bytes, max_seconds: float) -> np.ndarray:
    """WAV 16 bit PCM (mono/stereo, tần số bất kỳ) → mảng float32 16 kHz mono, giá trị -1..1."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if width != 2 or channels not in (1, 2) or rate < 8000:
                raise VoiceError("bad_audio", "File ghi âm phải là WAV 16 bit, một hoặc hai kênh.")
            if frames / rate > max_seconds:
                raise VoiceError("too_long", f"Ghi âm dài quá, tối đa {max_seconds:g} giây.")
            raw = w.readframes(frames)
    except (wave.Error, EOFError) as e:
        raise VoiceError("bad_audio", "Không đọc được file ghi âm, cần file WAV.") from e
    return pcm_to_samples(raw, rate, channels)


def pcm_to_samples(raw: bytes, rate: int, channels: int) -> np.ndarray:
    """PCM 16 bit (little-endian, xen kẽ các kênh) → mảng float32 16 kHz mono, giá trị -1..1."""
    if channels not in (1, 2) or rate < 8000:
        raise VoiceError("bad_audio", "Âm thanh phải là PCM 16 bit, một hoặc hai kênh, từ 8 kHz trở lên.")
    usable = len(raw) - len(raw) % (2 * channels)  # bỏ nửa khung lẻ ở cuối (nếu có)
    samples = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32) / 32768.0
    if channels == 2:
        samples = samples.reshape(-1, 2).mean(axis=1)
    if rate != SAMPLE_RATE and len(samples):
        n = int(round(len(samples) * SAMPLE_RATE / rate))
        samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples).astype(np.float32)
    return samples


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples**2))) if len(samples) else 0.0


def to_wav(samples: np.ndarray, rate: int = SAMPLE_RATE) -> bytes:
    """Mảng float -1..1 → file WAV 16 bit mono (dùng trong test và để thử)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def _fold(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


# ----- Bộ nghe, bộ đọc -----

class SpeechToText(ABC):
    @abstractmethod
    def transcribe(self, samples: np.ndarray) -> str:
        """samples: float32 16 kHz mono. Chạy chặn (gọi trong luồng riêng)."""

    def load(self) -> None:
        """Nạp mô hình trước (để lần nói đầu không chậm)."""


class TextToSpeech(ABC):
    @abstractmethod
    def synthesize(self, text: str) -> bytes:
        """Trả về file WAV. Chạy chặn (gọi trong luồng riêng)."""

    def load(self) -> None:
        pass


class WhisperCppSTT(SpeechToText):
    def __init__(self, model_path: Path, language: str = "vi", threads: int = 4):
        self.model_path = model_path
        self.language = language
        self.threads = threads
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        if not self.model_path.is_file():
            raise VoiceError("voice_off", "Chưa có mô hình nghe. Chạy: uv run python -m bo_nao.giong tai")
        from pywhispercpp.model import Model

        t0 = time.monotonic()
        self._model = Model(
            str(self.model_path), n_threads=self.threads, language=self.language,
            print_progress=False, print_realtime=False, print_timestamps=False, no_context=True,
        )
        log.info("Đã nạp mô hình nghe %s (%.1f giây)", self.model_path.name, time.monotonic() - t0)

    def transcribe(self, samples: np.ndarray) -> str:
        self.load()
        segments = self._model.transcribe(samples)
        return " ".join(s.text.strip() for s in segments)


class PiperTTS(TextToSpeech):
    def __init__(self, voice_path: Path, speed: float = 1.0):
        self.voice_path = voice_path
        self.speed = speed
        self._voice = None

    def load(self) -> None:
        if self._voice is not None:
            return
        if not self.voice_path.is_file() or not Path(str(self.voice_path) + ".json").is_file():
            raise VoiceError("voice_off", "Chưa có giọng đọc. Chạy: uv run python -m bo_nao.giong tai")
        from piper_tts import PiperVoice

        t0 = time.monotonic()
        self._voice = PiperVoice.load(self.voice_path)
        log.info("Đã nạp giọng đọc %s (%.1f giây)", self.voice_path.name, time.monotonic() - t0)

    def synthesize(self, text: str) -> bytes:
        self.load()
        from piper_tts import SynthesisConfig

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            # speed > 1 là nói nhanh hơn; Piper dùng length_scale (độ dài âm), nên lấy nghịch đảo.
            self._voice.synthesize_wav(text, w, syn_config=SynthesisConfig(length_scale=1 / self.speed))
        return buf.getvalue()


class VieNeuTTS(TextToSpeech):
    """VieNeu-TTS v3 Turbo chạy bằng ONNX trên CPU (không cần PyTorch), âm thanh 48 kHz.

    Mô hình tải từ Hugging Face (pnnbao-ump/VieNeu-TTS-v3-Turbo) vào cache_dir trong thư mục dự án.
    """

    def __init__(self, cache_dir: Path, voice: str = "Thục Đoan", temperature: float = 0.8):
        self.cache_dir = cache_dir
        self.voice = voice
        self.temperature = temperature
        self._tts = None

    @staticmethod
    def use_cache(cache_dir: Path, offline: bool) -> None:
        """Cho thư viện huggingface_hub tải và đọc mô hình trong thư mục dự án, không gửi thống kê."""
        os.environ["HF_HUB_CACHE"] = str(cache_dir)
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        if offline:
            os.environ["HF_HUB_OFFLINE"] = "1"  # đã tải đủ: không gọi mạng nữa
        else:
            os.environ.pop("HF_HUB_OFFLINE", None)

    def load(self, offline: bool = True) -> None:
        if self._tts is not None:
            return
        if offline and not any(self.cache_dir.glob("models--pnnbao-ump--VieNeu-TTS-v3-Turbo*")):
            raise VoiceError("voice_off", "Chưa có giọng đọc VieNeu. Chạy: uv run python -m bo_nao.giong tai")
        self.use_cache(self.cache_dir, offline)
        try:
            from vieneu import Vieneu
        except ImportError as e:
            raise VoiceError("voice_off", "Chưa cài thư viện vieneu.") from e
        t0 = time.monotonic()
        tts = Vieneu()
        names = {vid for _, vid in tts.list_preset_voices()}
        if self.voice not in names:
            raise VoiceError("voice_off", f"Không có giọng {self.voice!r}. Các giọng: {', '.join(sorted(names))}")
        self._tts = tts
        log.info("Đã nạp giọng đọc VieNeu, giọng %s (%.1f giây)", self.voice, time.monotonic() - t0)

    def synthesize(self, text: str) -> bytes:
        self.load()
        audio = self._tts.infer(text, voice=self.voice, temperature=self.temperature)
        return to_wav(np.asarray(audio, dtype=np.float32), int(self._tts.sample_rate))


class VoiceService:
    """Hai việc nghe và nói, mỗi việc một lúc chỉ chạy một lần (mô hình nặng, không chạy song song)."""

    def __init__(self, cfg: dict[str, Any], stt: SpeechToText | None, tts: TextToSpeech | None):
        self.cfg = cfg
        self.stt = stt
        self.tts = tts
        self.max_seconds = float(cfg.get("max_seconds", 30))
        self.max_bytes = int(float(cfg.get("max_upload_mb", 3)) * 1024 * 1024)
        self.silence_rms = float(cfg.get("silence_rms", 0.005))
        self.max_chars = int(cfg.get("max_chars", 300))
        self.hallucinations = {_fold(h) for h in cfg.get("hallucinations", [])}
        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()

    def preload(self) -> None:
        """Nạp sẵn mô hình lúc server khởi động. Thiếu mô hình thì chỉ ghi log."""
        for name, engine in (("nghe", self.stt), ("đọc", self.tts)):
            if engine is None:
                continue
            try:
                engine.load()
            except VoiceError as e:
                log.warning("Chưa dùng được phần %s: %s", name, e.text)
            except Exception:
                log.exception("Lỗi khi nạp mô hình %s", name)

    async def listen(self, data: bytes) -> tuple[str, float]:
        """File WAV → (chữ, số giây ghi âm). Im lặng hoặc câu whisper tự bịa thì trả chữ rỗng."""
        if self.stt is None:
            raise VoiceError("voice_off", "Phần nghe đang tắt.")
        if len(data) > self.max_bytes:
            raise VoiceError("too_long", "File ghi âm lớn quá.")
        return await self.listen_samples(read_wav(data, self.max_seconds))

    async def listen_pcm(self, raw: bytes, rate: int = SAMPLE_RATE, channels: int = 1) -> tuple[str, float]:
        """Âm thanh PCM 16 bit gửi qua WebSocket → (chữ, số giây). Dài quá max_seconds thì chỉ nghe phần đầu."""
        if self.stt is None:
            raise VoiceError("voice_off", "Phần nghe đang tắt.")
        keep = int(self.max_seconds * rate) * 2 * channels
        return await self.listen_samples(pcm_to_samples(raw[:keep], rate, channels))

    async def listen_samples(self, samples: np.ndarray) -> tuple[str, float]:
        if self.stt is None:
            raise VoiceError("voice_off", "Phần nghe đang tắt.")
        seconds = len(samples) / SAMPLE_RATE
        if seconds < 0.2 or rms(samples) < self.silence_rms:
            return "", seconds

        def run() -> str:
            with self._stt_lock:
                return self.stt.transcribe(samples)

        text = " ".join((await asyncio.to_thread(run)).split())
        if _fold(text) in self.hallucinations or not _fold(text):
            return "", seconds
        return text, seconds

    async def speak(self, text: str) -> bytes:
        """Câu → file WAV. Đổi ký hiệu khó đọc thành chữ, bỏ địa chỉ web trước khi đọc."""
        if self.tts is None:
            raise VoiceError("voice_off", "Phần đọc đang tắt.")
        text = (text or "").strip()
        if not text:
            raise VoiceError("bad_text", "Không có chữ để đọc.")
        if len(text) > self.max_chars:
            raise VoiceError("bad_text", f"Câu dài quá, tối đa {self.max_chars} ký tự.")
        text = clean_text(text, self.max_chars)
        if not text:
            raise VoiceError("bad_text", "Không có chữ để đọc.")

        def run() -> bytes:
            with self._tts_lock:
                return self.tts.synthesize(text)

        return await asyncio.to_thread(run)


class VoiceFiles:
    """File giọng đọc cho trường voice_url: lưu ở data/giong/, tên ngẫu nhiên, tự xóa sau keep_minutes phút."""

    NAME = re.compile(r"^[0-9a-f]{32}\.wav$")

    def __init__(self, folder: Path, keep_minutes: float = 60, clock=time.time):
        self.folder = folder
        self.keep_seconds = keep_minutes * 60
        self.clock = clock

    def save(self, wav: bytes) -> str:
        """Lưu file, trả tên file (ví dụ 3f2a….wav). Xóa luôn các file đã quá hạn."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.cleanup()
        name = f"{uuid.uuid4().hex}.wav"
        tmp = self.folder / (name + ".dang_ghi")
        tmp.write_bytes(wav)
        tmp.replace(self.folder / name)
        return name

    def path(self, name: str) -> Path | None:
        """Đường dẫn file theo tên; None nếu tên lạ, file không có hoặc đã quá hạn."""
        if not self.NAME.match(name):
            return None
        p = self.folder / name
        if not p.is_file() or self.clock() - p.stat().st_mtime > self.keep_seconds:
            return None
        return p

    def cleanup(self) -> int:
        """Xóa các file giọng đã quá hạn (chỉ file do server tạo, đúng mẫu tên). Trả số file đã xóa."""
        if not self.folder.is_dir():
            return 0
        now, n = self.clock(), 0
        for p in self.folder.iterdir():
            if (self.NAME.match(p.name) or p.name.endswith(".dang_ghi")) and now - p.stat().st_mtime > self.keep_seconds:
                p.unlink(missing_ok=True)
                n += 1
        return n


def model_path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else PROJECT_DIR / path


def make_voice_service(cfg: dict[str, Any]) -> VoiceService | None:
    if not cfg.get("enabled", False):
        return None
    stt = WhisperCppSTT(model_path(cfg["stt_model"]), cfg.get("language", "vi"), int(cfg.get("threads", 4)))
    return VoiceService(cfg, stt, make_tts(cfg))


def make_tts(cfg: dict[str, Any]) -> TextToSpeech:
    engine = cfg.get("tts_engine", "piper")
    if engine == "vieneu":
        v = cfg.get("vieneu") or {}
        return VieNeuTTS(model_path(v.get("cache_dir", "mo_hinh/hf_cache")), v.get("voice", "Thục Đoan"),
                         float(v.get("temperature", 0.8)))
    if engine == "piper":
        return PiperTTS(model_path(cfg["tts_voice"]), float(cfg.get("speed", 1.0)))
    raise ValueError(f"tts_engine không hợp lệ: {engine!r} (chọn vieneu hoặc piper)")


# ----- Tải mô hình -----

def download(files: list[ModelFile] = MODEL_FILES, root: Path = PROJECT_DIR, client=None) -> list[str]:
    """Tải các file chưa có. Ghi ra file tạm, kiểm tra kích thước và mã sha256 rồi mới đổi tên."""
    import httpx

    done = []
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=120))
    try:
        for f in files:
            dest = root / f.path
            if dest.is_file() and dest.stat().st_size == f.size:
                print(f"Đã có: {f.path}")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".dang_tai")
            sha = hashlib.sha256()
            got = 0
            print(f"Đang tải {f.path} ({f.size / 1e6:.0f} MB)…")
            with client.stream("GET", f.url) as r:
                r.raise_for_status()
                with open(tmp, "wb") as out:
                    last = 0.0
                    for chunk in r.iter_bytes(1 << 20):
                        out.write(chunk)
                        sha.update(chunk)
                        got += len(chunk)
                        if time.monotonic() - last > 2:
                            last = time.monotonic()
                            print(f"  {got / 1e6:.0f} / {f.size / 1e6:.0f} MB", flush=True)
            if got != f.size or (f.sha256 and sha.hexdigest() != f.sha256):
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"File {f.path} tải về không khớp (kích thước hoặc mã kiểm tra), đã bỏ.")
            tmp.replace(dest)
            done.append(f.path)
            print(f"Xong: {f.path}")
    finally:
        if own:
            client.close()
    return done


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if argv[:1] != ["tai"]:
        print("Cách dùng: uv run python -m bo_nao.giong tai   (tải mô hình nghe và giọng đọc vào mo_hinh/)")
        return 1
    from bo_nao import config

    cfg = config.settings().get("voice", {})
    try:
        download()
        if cfg.get("tts_engine") == "vieneu":
            # VieNeu tự tải mô hình của nó (khoảng 580 MB) lần đầu được nạp.
            print("Đang tải giọng đọc VieNeu (khoảng 580 MB, lần đầu)…", flush=True)
            tts = make_tts(cfg)
            tts.load(offline=False)
            print("Xong: giọng đọc VieNeu")
    except Exception as e:  # mất mạng, file hỏng…
        print(f"Tải không được: {e}")
        return 1
    print("Đã đủ mô hình. Khởi động lại server để dùng.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
