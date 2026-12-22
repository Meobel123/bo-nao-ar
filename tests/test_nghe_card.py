"""Bộ nghe faster-whisper trên card NVIDIA (máy Windows): chọn bộ nghe, dự phòng, tải mô hình.

Thư viện faster_whisper được thay bằng bản giả, nên test chạy được trên mọi máy, không cần card.
"""

import sys
import types

import numpy as np
import pytest

from bo_nao import giong
from bo_nao.giong import (
    FW_DIR,
    FW_FILES,
    FasterWhisperSTT,
    ModelFile,
    FirstWorkingSTT,
    SpeechToText,
    VoiceError,
    WhisperCppSTT,
    auto_threads,
    make_stt,
    stt_engine,
)

CFG = {"enabled": True, "stt_model": "mo_hinh/ggml.bin", "language": "vi"}


class FakeSegment:
    def __init__(self, text):
        self.text = text


class FakeWhisperModel:
    created: list = []

    def __init__(self, name, **kw):
        self.name, self.kw, self.calls = name, kw, []
        FakeWhisperModel.created.append(self)

    def transcribe(self, samples, **kw):
        self.calls.append(kw)
        return iter([FakeSegment(" Xin chào "), FakeSegment("bạn nhé ")]), None


@pytest.fixture
def fake_fw(monkeypatch):
    """Thay thư viện faster_whisper bằng bản giả."""
    FakeWhisperModel.created = []
    fw = types.ModuleType("faster_whisper")
    fw.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fw)
    return fw


SMALL = [ModelFile(f"{FW_DIR}/model.bin", "https://x/model.bin", 3), ModelFile(f"{FW_DIR}/config.json", "https://x/c", 2)]


def stt(tmp_path, **kw):
    return FasterWhisperSTT(tmp_path, files=SMALL, **kw)


def mark_downloaded(tmp_path, sizes=(3, 2)):
    for f, n in zip(SMALL, sizes):
        (tmp_path / f.path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f.path).write_bytes(b"x" * n)


def test_engine_choice(monkeypatch):
    monkeypatch.setattr(giong, "cuda_available", lambda: True)
    assert stt_engine({**CFG, "stt_engine": "auto"}) == "faster_whisper"
    monkeypatch.setattr(giong, "cuda_available", lambda: False)
    assert stt_engine({**CFG, "stt_engine": "auto"}) == "whispercpp"
    assert stt_engine(CFG) == "whispercpp"  # không ghi gì: như cũ
    assert stt_engine({**CFG, "stt_engine": "faster_whisper"}) == "faster_whisper"
    with pytest.raises(ValueError):
        stt_engine({**CFG, "stt_engine": "gpu"})


def test_make_stt_auto_without_card_is_whispercpp(monkeypatch):
    monkeypatch.setattr(giong, "cuda_available", lambda: False)
    s = make_stt({**CFG, "stt_engine": "auto", "threads": 6})
    assert isinstance(s, WhisperCppSTT) and s.threads == 6


def test_make_stt_auto_with_card_has_backup(monkeypatch):
    monkeypatch.setattr(giong, "cuda_available", lambda: True)
    s = make_stt({**CFG, "stt_engine": "auto", "faster_whisper": {"compute_type": "int8_float16", "beam_size": 2}})
    assert isinstance(s, FirstWorkingSTT)
    assert isinstance(s.primary, FasterWhisperSTT) and isinstance(s.backup, WhisperCppSTT)
    assert s.primary.compute_type == "int8_float16" and s.primary.beam_size == 2
    assert s.primary.device == "cuda" and s.primary.files is FW_FILES


def test_threads_auto(monkeypatch):
    for cpus, want in [(2, 4), (8, 6), (12, 8), (32, 8), (None, 4)]:
        monkeypatch.setattr(giong.os, "cpu_count", lambda c=cpus: c)
        assert auto_threads() == want
    assert make_stt({**CFG, "threads": "auto"}).threads == auto_threads()


def test_project_settings_use_auto():
    from bo_nao import config

    v = config.settings()["voice"]
    assert v["stt_engine"] == "auto" and v["threads"] == "auto"
    assert v["faster_whisper"]["device"] == "cuda"


def test_card_model_files_pinned():
    """5 file của mô hình, khóa đúng một phiên bản, có mã kiểm tra, nằm trong mo_hinh/."""
    names = sorted(f.path.rsplit("/", 1)[1] for f in FW_FILES)
    assert names == ["config.json", "model.bin", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"]
    for f in FW_FILES:
        assert f.path.startswith("mo_hinh/faster-whisper-large-v3-turbo/")
        assert "/resolve/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf/" in f.url and len(f.sha256) == 64
    assert sum(f.size for f in FW_FILES) > 1_600_000_000


def test_transcribe_joins_segments(fake_fw, tmp_path):
    mark_downloaded(tmp_path)
    s = stt(tmp_path, beam_size=3)
    assert s.transcribe(np.zeros(16000, dtype=np.float32)) == "Xin chào bạn nhé"
    m = FakeWhisperModel.created[0]
    assert m.name == str(tmp_path / FW_DIR)  # nạp từ thư mục, không gọi mạng
    assert m.kw == {"device": "cuda", "compute_type": "float16"}
    warmup, real = m.calls  # một lần nghe thử lúc nạp, một lần thật
    assert real["language"] == "vi" and real["beam_size"] == 3 and real["condition_on_previous_text"] is False


def test_load_once(fake_fw, tmp_path):
    mark_downloaded(tmp_path)
    s = stt(tmp_path)
    s.load()
    s.load()
    assert len(FakeWhisperModel.created) == 1


@pytest.mark.parametrize("sizes", [None, (1, 2)])  # chưa tải, hoặc tải dở (sai kích thước)
def test_missing_model_says_how_to_download(fake_fw, tmp_path, sizes):
    if sizes:
        mark_downloaded(tmp_path, sizes)
    with pytest.raises(VoiceError) as e:
        stt(tmp_path).load()
    assert e.value.code == "voice_off" and "giong tai" in e.value.text
    assert FakeWhisperModel.created == []


def test_missing_library_says_so(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import sẽ lỗi
    with pytest.raises(VoiceError) as e:
        stt(tmp_path).load()
    assert "faster-whisper" in e.value.text


def test_download_uses_project_downloader(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(giong, "download", lambda files, root: calls.append((files, root)) or ["x"])
    assert stt(tmp_path).download() == ["x"]
    assert calls == [(SMALL, tmp_path)]


class Fake(SpeechToText):
    def __init__(self, text, fail=None):
        self.text, self.fail, self.loads = text, fail, 0

    def load(self):
        self.loads += 1
        if self.fail:
            raise self.fail

    def transcribe(self, samples):
        self.load()
        return self.text


@pytest.mark.parametrize("err", [VoiceError("voice_off", "Chưa có mô hình"), RuntimeError("CUDA driver version is insufficient")])
def test_falls_back_to_whispercpp(err, caplog):
    s = FirstWorkingSTT(Fake("card", err), Fake("cpu"))
    assert s.transcribe(np.zeros(10)) == "cpu"
    assert s.active is s.backup
    assert "whisper.cpp" in caplog.text
    s.transcribe(np.zeros(10))
    assert s.primary.loads == 1  # không thử lại card mỗi câu


def test_uses_card_when_it_works():
    s = FirstWorkingSTT(Fake("card"), Fake("cpu"))
    assert s.transcribe(np.zeros(10)) == "card" and s.backup.loads == 0


def test_nvidia_dirs_only_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(giong, "_nvidia_dirs", None)
    monkeypatch.setattr(giong.sys, "platform", "darwin")
    assert giong.add_nvidia_dll_dirs() == []

    import importlib.util

    for sub in ("cublas", "cudnn"):
        (tmp_path / "nvidia" / sub / "bin").mkdir(parents=True)
    added = []
    monkeypatch.setattr(giong, "_nvidia_dirs", None)
    monkeypatch.setattr(giong.sys, "platform", "win32")
    monkeypatch.setattr(giong.os, "add_dll_directory", added.append, raising=False)
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name: types.SimpleNamespace(submodule_search_locations=[str(tmp_path / "nvidia")]))
    monkeypatch.setenv("PATH", "cu")
    dirs = giong.add_nvidia_dll_dirs()
    assert dirs == added == [str(tmp_path / "nvidia" / "cublas" / "bin"), str(tmp_path / "nvidia" / "cudnn" / "bin")]
    assert giong.os.environ["PATH"].split(giong.os.pathsep)[:2] == dirs
    assert giong.add_nvidia_dll_dirs() is dirs and len(added) == 2  # chỉ làm một lần


def test_cuda_available_false_without_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "ctranslate2", None)
    assert giong.cuda_available() is False


def test_tai_downloads_card_model_when_card(monkeypatch):
    from bo_nao import config

    calls = []
    monkeypatch.setattr(giong, "download", lambda files=giong.MODEL_FILES, root=None: calls.append(files) or [])
    monkeypatch.setattr(giong, "cuda_available", lambda: True)
    monkeypatch.setattr(config, "settings", lambda: {"voice": {**CFG, "stt_engine": "auto", "tts_engine": "piper"}})
    assert giong.main(["tai"]) == 0
    assert calls == [giong.MODEL_FILES, FW_FILES]

    calls.clear()
    monkeypatch.setattr(giong, "cuda_available", lambda: False)
    assert giong.main(["tai"]) == 0
    assert calls == [giong.MODEL_FILES]  # máy không có card: không tải 1,6 GB vô ích


def test_only_speech_is_transcribed(fake_fw, tmp_path):
    """Lọc tiếng người: tiếng ồn không có ai nói thì whisper không được nghe, khỏi bịa."""
    mark_downloaded(tmp_path)
    stt(tmp_path).transcribe(np.zeros(16000, dtype=np.float32))
    call = FakeWhisperModel.created[0].calls[-1]
    assert call["vad_filter"] is True and call["vad_parameters"]["threshold"] == 0.35
    stt(tmp_path, vad_threshold=0).transcribe(np.zeros(16000, dtype=np.float32))
    assert "vad_filter" not in FakeWhisperModel.created[1].calls[-1]
    assert giong.make_faster_whisper({"faster_whisper": {"vad_threshold": 0.5}}).vad_threshold == 0.5


def test_hint_goes_to_whisper_only_when_given(tmp_path, fake_fw):
    mark_downloaded(tmp_path)
    s = stt(tmp_path)
    s.transcribe(np.zeros(16000, dtype=np.float32), "tắt nhạc đi")
    s.transcribe(np.zeros(16000, dtype=np.float32))
    calls = FakeWhisperModel.created[-1].calls
    assert calls[-2]["initial_prompt"] == "tắt nhạc đi" and "initial_prompt" not in calls[-1]
