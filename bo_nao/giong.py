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


def _phrase_pattern(phrase: str) -> re.Pattern:
    """Câu whisper hay bịa → mẫu so cả câu, không kể hoa thường và dấu câu. Dấu * thay cho chữ bất kỳ, kể cả không có chữ nào."""
    return re.compile(".*".join(re.escape(_fold(part)) for part in phrase.split("*")))


# ----- Bộ nghe, bộ đọc -----

class SpeechToText(ABC):
    @abstractmethod
    def transcribe(self, samples: np.ndarray, hint: str = "") -> str:
        """samples: float32 16 kHz mono. Chạy chặn (gọi trong luồng riêng).
        hint: câu mách trước để máy nghe nghiêng về các từ này (ví dụ lệnh nhạc lúc nhạc đang phát)."""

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

    def transcribe(self, samples: np.ndarray, hint: str = "") -> str:
        self.load()
        segments = self._model.transcribe(samples, initial_prompt=hint)  # luôn đặt, vì thư viện nhớ giá trị lần trước
        return " ".join(s.text.strip() for s in segments)


# Mô hình large-v3-turbo cho faster-whisper, khóa đúng một phiên bản (mã commit) trên Hugging Face.
# Tải bằng download() (có tiến độ, kiểm tra mã sha256) thay vì thư viện huggingface_hub:
# ngày 2026-12-15 trên Windows, huggingface_hub tải đứng yên ở 4 MB, không báo gì.
FW_DIR = "mo_hinh/faster-whisper-large-v3-turbo"
_FW_URL = f"{HF}/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
FW_FILES = [
    ModelFile(f"{FW_DIR}/{name}", f"{_FW_URL}/{name}", size, sha)
    for name, size, sha in [
        ("model.bin", 1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
        ("config.json", 2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
        ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("tokenizer.json", 2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
        ("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
    ]
]


# Bản nén (int8) của giọng VieNeu, khoảng 166 MB, cùng phiên bản với bản thường đang dùng.
# Chỉ gồm phần nặng nhất; giọng có sẵn và bộ giải mã âm thanh vẫn lấy ở mo_hinh/hf_cache.
VIENEU_INT8_DIR = "mo_hinh/vieneu-int8"
_INT8_URL = f"{HF}/pnnbao-ump/VieNeu-TTS-v3-Turbo/resolve/b5daee790bf7f94da74232259b4d8388dd2b80a7/onnx_int8"
VIENEU_INT8_FILES = [
    ModelFile(f"{VIENEU_INT8_DIR}/{name}", f"{_INT8_URL}/{name}", size, sha)
    for name, size, sha in [
        ("config.json", 2152, "a9f8d9c4b4736448ab355d1a98cfe48f5e39aecf2916c37b0806c228612e9a2d"),
        ("tokenizer.json", 22320, "6cc6bcbe380b8c37bd9f2514e37c5dfa3e00e122c6e3125dae5c4afe48e39158"),
        ("vieneu_acoustic_cached.onnx", 7207223, "f631e3387c788c3d8b9a5ac5df94952af5bc4c4d1049ff8a751e76a246fff2d4"),
        ("vieneu_backbone_shared.data", 103891968, "bb683925f7c8d826fadca4f8a0252ae4d5fc5b7837c14f6857e18f4c6666588d"),
        ("vieneu_decode_step.onnx", 1062040, "2c5b30bd8ccb751c58d651f44c074df10c4113efd08719adaa8e3dec6a6ce2ca"),
        ("vieneu_prefill.onnx", 1090823, "c6a80dabf67c820de798f8deb7d4e0f37d81b5d76e33fbe20ab5a67f2d371f4e"),
        ("vieneu_v3_heads.npz", 52219622, "fb22484baa424bbb775133a6e5f0d00d6299b2b256fbe3312a864b85b9aed01e"),
    ]
]


def have_files(files: list[ModelFile], root: Path) -> bool:
    """Đã tải đủ các file, đúng kích thước."""
    return all((root / f.path).is_file() and (root / f.path).stat().st_size == f.size for f in files)


def auto_threads() -> int:
    """Số luồng cho whisper.cpp khi cấu hình ghi "auto": số nhân máy trừ 2, trong khoảng 4 đến 8."""
    return max(4, min(8, (os.cpu_count() or 4) - 2))


_nvidia_dirs: list[str] | None = None


def add_nvidia_dll_dirs() -> list[str]:
    """Trên Windows: chỉ cho Python chỗ để thư viện card NVIDIA (cuBLAS, cuDNN) do uv cài trong .venv.

    Các gói nvidia-cublas-cu12, nvidia-cudnn-cu12 để file .dll trong site-packages/nvidia/<tên>/bin,
    Windows không tự tìm ở đó. Máy khác Windows: không làm gì.
    """
    global _nvidia_dirs
    if _nvidia_dirs is not None:
        return _nvidia_dirs
    _nvidia_dirs = []
    if sys.platform != "win32":
        return _nvidia_dirs
    import importlib.util

    spec = importlib.util.find_spec("nvidia")
    for base in (spec.submodule_search_locations or []) if spec else []:
        for sub in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
            d = Path(base) / sub / "bin"
            if d.is_dir():
                os.add_dll_directory(str(d))
                _nvidia_dirs.append(str(d))
    if _nvidia_dirs:
        os.environ["PATH"] = os.pathsep.join(_nvidia_dirs + [os.environ.get("PATH", "")])
    return _nvidia_dirs


def cuda_available() -> bool:
    """Có card NVIDIA dùng được và đã cài faster-whisper (chỉ cài trên Windows) hay không."""
    add_nvidia_dll_dirs()
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:  # chưa cài thư viện, không có driver NVIDIA…
        return False


class FasterWhisperSTT(SpeechToText):
    """Nghe bằng faster-whisper trên card NVIDIA (máy Windows). Cùng mô hình large-v3-turbo như whisper.cpp.

    Mô hình (5 file, khoảng 1,6 GB, FW_FILES) tải bằng hàm download() vào FW_DIR trong thư mục dự án.
    """

    def __init__(self, root: Path = PROJECT_DIR, language: str = "vi", device: str = "cuda",
                 compute_type: str = "float16", beam_size: int = 5, files: list[ModelFile] = FW_FILES,
                 vad_threshold: float = 0.35):
        """vad_threshold: lọc tiếng người trước khi nghe (0 là tắt). Không lọc thì whisper hay bịa câu từ tiếng ồn."""
        self.vad_threshold = vad_threshold
        self.root = root
        self.files = files
        self.language = language
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self._model = None

    @property
    def model_dir(self) -> Path:
        return self.root / FW_DIR

    def downloaded(self) -> bool:
        return have_files(self.files, self.root)

    def download(self) -> list[str]:
        return download(self.files, self.root)

    def load(self) -> None:
        if self._model is not None:
            return
        add_nvidia_dll_dirs()
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise VoiceError("voice_off", "Chưa cài thư viện faster-whisper (chỉ có trên Windows). Chạy: uv sync") from e
        if not self.downloaded():
            raise VoiceError("voice_off", "Chưa có mô hình nghe faster-whisper. Chạy: uv run python -m bo_nao.giong tai")
        t0 = time.monotonic()
        model = WhisperModel(str(self.model_dir), device=self.device, compute_type=self.compute_type)
        # Câu đầu tiên trên card chậm hơn hẳn (khởi tạo); nghe thử 1 giây im lặng để lượt thật không phải chờ.
        list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language=self.language, beam_size=1)[0])
        self._model = model
        log.info("Đã nạp mô hình nghe faster-whisper large-v3-turbo trên %s (%.1f giây)", self.device,
                 time.monotonic() - t0)

    def transcribe(self, samples: np.ndarray, hint: str = "") -> str:
        self.load()
        options: dict[str, Any] = {}
        if self.vad_threshold > 0:
            options = {"vad_filter": True, "vad_parameters": {
                "threshold": self.vad_threshold, "min_silence_duration_ms": 1000, "speech_pad_ms": 400}}
        if hint:
            options["initial_prompt"] = hint
        segments, _ = self._model.transcribe(
            samples, language=self.language, beam_size=self.beam_size, condition_on_previous_text=False, **options,
        )
        return " ".join(s.text.strip() for s in segments)


class FirstWorkingSTT(SpeechToText):
    """Dùng bộ nghe chính; nạp không được (thiếu thư viện card, thiếu mô hình…) thì dùng bộ dự phòng."""

    def __init__(self, primary: SpeechToText, backup: SpeechToText):
        self.primary = primary
        self.backup = backup
        self.active: SpeechToText | None = None

    def load(self) -> None:
        if self.active is not None:
            return
        try:
            self.primary.load()
            self.active = self.primary
        except Exception as e:
            why = e.text if isinstance(e, VoiceError) else repr(e)
            log.warning("Không dùng được bộ nghe trên card NVIDIA (%s). Dùng whisper.cpp trên CPU (chậm hơn).", why)
            self.backup.load()
            self.active = self.backup

    def transcribe(self, samples: np.ndarray, hint: str = "") -> str:
        self.load()
        return self.active.transcribe(samples, hint) if hint else self.active.transcribe(samples)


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

    def __init__(self, cache_dir: Path, voice: str = "Thục Đoan", temperature: float = 0.8,
                 precision: str = "fp32", root: Path = PROJECT_DIR, threads: int = 0):
        """precision: fp32 (bản thường), int8 (bản nén, nhanh hơn), auto (Windows: int8, máy khác: fp32)."""
        if precision == "auto":
            precision = "int8" if sys.platform == "win32" else "fp32"
        if precision not in ("fp32", "int8"):
            raise ValueError(f"precision không hợp lệ: {precision!r} (chọn auto, fp32 hoặc int8)")
        self.precision = precision
        self.root = root
        self.threads = threads  # 0: thư viện tự chọn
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
        kind, options = "bản thường", {}
        if self.precision == "int8":
            if have_files(VIENEU_INT8_FILES, self.root):
                kind = "bản nén"
                options = {"backend": "onnx", "device": "cpu", "onnx_dir": str(self.root / VIENEU_INT8_DIR)}
            else:
                log.warning("Chưa có giọng bản nén, dùng bản thường (chậm hơn). Chạy: uv run python -m bo_nao.giong tai")
        if self.threads > 0:
            options["threads"] = self.threads
        tts = Vieneu(**options)
        names = {vid for _, vid in tts.list_preset_voices()}
        if self.voice not in names:
            raise VoiceError("voice_off", f"Không có giọng {self.voice!r}. Các giọng: {', '.join(sorted(names))}")
        self._tts = tts
        log.info("Đã nạp giọng đọc VieNeu %s, giọng %s (%.1f giây)", kind, self.voice, time.monotonic() - t0)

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
        self.hallucinations = [_phrase_pattern(h) for h in cfg.get("hallucinations", [])]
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

    async def listen_pcm(self, raw: bytes, rate: int = SAMPLE_RATE, channels: int = 1, hint: str = "") -> tuple[str, float]:
        """Âm thanh PCM 16 bit gửi qua WebSocket → (chữ, số giây). Dài quá max_seconds thì chỉ nghe phần đầu."""
        if self.stt is None:
            raise VoiceError("voice_off", "Phần nghe đang tắt.")
        keep = int(self.max_seconds * rate) * 2 * channels
        return await self.listen_samples(pcm_to_samples(raw[:keep], rate, channels), hint)

    async def listen_samples(self, samples: np.ndarray, hint: str = "") -> tuple[str, float]:
        if self.stt is None:
            raise VoiceError("voice_off", "Phần nghe đang tắt.")
        seconds = len(samples) / SAMPLE_RATE
        if seconds < 0.2 or rms(samples) < self.silence_rms:
            return "", seconds

        def run() -> str:
            with self._stt_lock:
                return self.stt.transcribe(samples, hint) if hint else self.stt.transcribe(samples)

        text = " ".join((await asyncio.to_thread(run)).split())
        folded = _fold(text)
        if hint and folded == _fold(hint):
            return "", seconds  # chỉ có nhạc: máy nghe chép lại nguyên câu mách
        if not folded or any(p.fullmatch(folded) for p in self.hallucinations):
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

        gave_up = threading.Event()

        def run() -> bytes:
            with self._tts_lock:
                if gave_up.is_set():  # hết giờ khi còn đang chờ câu trước: đọc nữa chỉ làm chậm câu sau
                    return b""
                return self.tts.synthesize(text)

        try:
            return await asyncio.to_thread(run)
        except asyncio.CancelledError:
            gave_up.set()
            raise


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
    return VoiceService(cfg, make_stt(cfg), make_tts(cfg))


def stt_engine(cfg: dict[str, Any]) -> str:
    """Bộ nghe sẽ dùng. "auto": có card NVIDIA và faster-whisper thì faster_whisper, không thì whispercpp."""
    engine = cfg.get("stt_engine", "whispercpp")
    if engine == "auto":
        return "faster_whisper" if cuda_available() else "whispercpp"
    if engine not in ("whispercpp", "faster_whisper"):
        raise ValueError(f"stt_engine không hợp lệ: {engine!r} (chọn auto, whispercpp hoặc faster_whisper)")
    return engine


def make_whispercpp(cfg: dict[str, Any]) -> WhisperCppSTT:
    threads = cfg.get("threads", "auto")
    threads = auto_threads() if threads == "auto" else int(threads)
    return WhisperCppSTT(model_path(cfg["stt_model"]), cfg.get("language", "vi"), threads)


def make_faster_whisper(cfg: dict[str, Any]) -> FasterWhisperSTT:
    f = cfg.get("faster_whisper") or {}
    return FasterWhisperSTT(PROJECT_DIR, cfg.get("language", "vi"), f.get("device", "cuda"),
                            f.get("compute_type", "float16"), int(f.get("beam_size", 5)),
                            vad_threshold=float(f.get("vad_threshold", 0.35)))


def make_stt(cfg: dict[str, Any]) -> SpeechToText:
    if stt_engine(cfg) == "whispercpp":
        return make_whispercpp(cfg)
    if cfg.get("stt_engine") == "auto":
        return FirstWorkingSTT(make_faster_whisper(cfg), make_whispercpp(cfg))
    return make_faster_whisper(cfg)


def make_tts(cfg: dict[str, Any]) -> TextToSpeech:
    engine = cfg.get("tts_engine", "piper")
    if engine == "vieneu":
        v = cfg.get("vieneu") or {}
        return VieNeuTTS(model_path(v.get("cache_dir", "mo_hinh/hf_cache")), v.get("voice", "Thục Đoan"),
                         float(v.get("temperature", 0.8)), v.get("precision", "fp32"),
                         threads=int(v.get("threads", 0)))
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


MEASURE_TEXT = "Hôm nay trời nhiều mây, chiều có thể mưa, bạn nhớ mang theo áo mưa khi ra ngoài nhé."


def measure(cfg: dict[str, Any], threads: tuple[int, ...] = (2, 4, 6, 8), make=VieNeuTTS) -> list[tuple]:
    """Đo tốc độ đọc của bản thường và bản nén với vài số luồng. Trả [(giây xử lý / giây âm thanh, bản, số luồng)]."""
    v = cfg.get("vieneu") or {}
    rows = []
    for precision in ("int8", "fp32"):
        if precision == "int8" and not have_files(VIENEU_INT8_FILES, PROJECT_DIR):
            print("Chưa có bản nén, bỏ qua. Tải: uv run python -m bo_nao.giong tai")
            continue
        for n in threads:
            tts = make(model_path(v.get("cache_dir", "mo_hinh/hf_cache")), v.get("voice", "Thục Đoan"),
                       float(v.get("temperature", 0.8)), precision, threads=n)
            tts.load()
            tts.synthesize("Xin chào bạn.")  # câu đầu chậm hơn, không tính
            spent = audio = 0.0
            for _ in range(3):
                t = time.monotonic()
                wav = tts.synthesize(MEASURE_TEXT)
                spent += time.monotonic() - t
                with wave.open(io.BytesIO(wav), "rb") as w:
                    audio += w.getnframes() / w.getframerate()
            rows.append((spent / audio, precision, n))
            print(f"KQ {precision:5} {n} luồng: {spent / 3:5.2f} giây mỗi câu, "
                  f"{spent / audio:.2f} giây cho mỗi giây âm thanh", flush=True)
    if rows:
        _, precision, n = min(rows)
        print(f"NHANH NHẤT: precision {precision}, threads {n}")
    return rows


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if argv[:1] == ["do"]:
        from bo_nao import config

        try:
            measure(config.settings().get("voice", {}))
        except VoiceError as e:
            print(e.text)
            return 1
        return 0
    if argv[:1] != ["tai"]:
        print("Cách dùng: uv run python -m bo_nao.giong tai   (tải mô hình nghe và giọng đọc vào mo_hinh/)")
        print("           uv run python -m bo_nao.giong do    (đo tốc độ giọng đọc trên máy này)")
        return 1
    from bo_nao import config

    cfg = config.settings().get("voice", {})
    try:
        download()
        if cfg.get("enabled", False) and stt_engine(cfg) == "faster_whisper":
            print("Có card NVIDIA: tải thêm mô hình nghe faster-whisper (khoảng 1,6 GB, lần đầu).", flush=True)
            make_faster_whisper(cfg).download()
            print("Xong: mô hình nghe faster-whisper")
        if cfg.get("tts_engine") == "vieneu":
            # VieNeu tự tải mô hình của nó (khoảng 580 MB) lần đầu được nạp.
            print("Đang tải giọng đọc VieNeu (khoảng 580 MB, lần đầu)…", flush=True)
            tts = make_tts(cfg)
            if tts.precision == "int8":
                download(VIENEU_INT8_FILES)
            tts.load(offline=False)
            print("Xong: giọng đọc VieNeu")
    except Exception as e:  # mất mạng, file hỏng…
        print(f"Tải không được: {e}")
        return 1
    print("Đã đủ mô hình. Khởi động lại server để dùng.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
