"""Bộ nghe faster-whisper trên card NVIDIA (máy Windows): chọn bộ nghe, dự phòng, tải mô hình.

Thư viện faster_whisper được thay bằng bản giả, nên test chạy được trên mọi máy, không cần card.
"""

import sys
import types

import numpy as np
import pytest

from bo_nao import giong
from bo_nao.giong import (
    FasterWhisperSTT,
    FirstWorkingSTT,
    SpeechToText,
    VoiceError,
    WhisperCppSTT,
    auto_threads,
    make_stt,
    stt_engine,
)

CFG = {"enabled": True, "stt_model": "mo_hinh/ggml.bin", "language": "vi"}
REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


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
    fw.downloads = []
    fw.download_model = lambda name, cache_dir=None: fw.downloads.append((name, cache_dir))
    utils = types.ModuleType("faster_whisper.utils")
    utils._MODELS = {"large-v3-turbo": REPO}
    monkeypatch.setitem(sys.modules, "faster_whisper", fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utils)
    return fw


def stt(tmp_path, **kw):
    return FasterWhisperSTT("large-v3-turbo", tmp_path, **kw)


def mark_downloaded(tmp_path):
    (tmp_path / ("models--" + REPO.replace("/", "--"))).mkdir()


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
    assert s.primary.model == "large-v3-turbo" and s.primary.device == "cuda"


def test_threads_auto(monkeypatch):
    for cpus, want in [(2, 4), (8, 6), (12, 8), (32, 8), (None, 4)]:
        monkeypatch.setattr(giong.os, "cpu_count", lambda c=cpus: c)
        assert auto_threads() == want
    assert make_stt({**CFG, "threads": "auto"}).threads == auto_threads()


def test_project_settings_use_auto():
    from bo_nao import config

    v = config.settings()["voice"]
    assert v["stt_engine"] == "auto" and v["threads"] == "auto"
    assert v["faster_whisper"]["model"] == "large-v3-turbo"


def test_transcribe_joins_segments(fake_fw, tmp_path):
    mark_downloaded(tmp_path)
    s = stt(tmp_path, beam_size=3)
    assert s.transcribe(np.zeros(16000, dtype=np.float32)) == "Xin chào bạn nhé"
    m = FakeWhisperModel.created[0]
    assert m.name == "large-v3-turbo"
    assert m.kw["device"] == "cuda" and m.kw["compute_type"] == "float16" and m.kw["local_files_only"] is True
    assert m.kw["download_root"] == str(tmp_path)
    warmup, real = m.calls  # một lần nghe thử lúc nạp, một lần thật
    assert real["language"] == "vi" and real["beam_size"] == 3 and real["condition_on_previous_text"] is False


def test_load_once(fake_fw, tmp_path):
    mark_downloaded(tmp_path)
    s = stt(tmp_path)
    s.load()
    s.load()
    assert len(FakeWhisperModel.created) == 1


def test_missing_model_says_how_to_download(fake_fw, tmp_path):
    with pytest.raises(VoiceError) as e:
        stt(tmp_path).load()
    assert e.value.code == "voice_off" and "giong tai" in e.value.text
    assert FakeWhisperModel.created == []


def test_missing_library_says_so(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import sẽ lỗi
    with pytest.raises(VoiceError) as e:
        stt(tmp_path).load()
    assert "faster-whisper" in e.value.text


def test_download_uses_project_cache(fake_fw, tmp_path):
    stt(tmp_path).download()
    assert fake_fw.downloads == [("large-v3-turbo", str(tmp_path))]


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


def test_tai_downloads_card_model_when_card(monkeypatch, fake_fw, capsys):
    from bo_nao import config

    monkeypatch.setattr(giong, "download", lambda: [])
    monkeypatch.setattr(giong, "cuda_available", lambda: True)
    monkeypatch.setattr(config, "settings", lambda: {"voice": {**CFG, "stt_engine": "auto", "tts_engine": "piper"}})
    assert giong.main(["tai"]) == 0
    assert [name for name, _ in fake_fw.downloads] == ["large-v3-turbo"]

    fake_fw.downloads.clear()
    monkeypatch.setattr(giong, "cuda_available", lambda: False)
    assert giong.main(["tai"]) == 0
    assert fake_fw.downloads == []  # máy không có card: không tải 1,6 GB vô ích
