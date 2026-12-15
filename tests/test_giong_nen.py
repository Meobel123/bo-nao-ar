"""Giọng VieNeu bản nén (int8) cho Windows: chọn bản, thiếu file thì dùng bản thường, tải (thư viện giả)."""

import sys
import types

import pytest

from bo_nao import config, giong
from bo_nao.giong import MODEL_FILES, VIENEU_INT8_DIR, VIENEU_INT8_FILES, ModelFile, VieNeuTTS, make_tts

SMALL = [ModelFile(f"{VIENEU_INT8_DIR}/config.json", "https://x/c", 2)]


@pytest.fixture
def made(monkeypatch, tmp_path):
    """Thư viện vieneu giả; trả danh sách tham số mỗi lần tạo bộ đọc."""
    calls = []

    class FakeVieneu:
        def __init__(self, **kw):
            calls.append(kw)

        def list_preset_voices(self):
            return [("Thục Đoan", "Thục Đoan")]

    m = types.ModuleType("vieneu")
    m.Vieneu = FakeVieneu
    monkeypatch.setitem(sys.modules, "vieneu", m)
    monkeypatch.setattr(giong, "VIENEU_INT8_FILES", SMALL)
    monkeypatch.setattr(VieNeuTTS, "use_cache", staticmethod(lambda cache_dir, offline: None))
    (tmp_path / "cache" / "models--pnnbao-ump--VieNeu-TTS-v3-Turbo").mkdir(parents=True)
    return calls


def tts(tmp_path, precision):
    return VieNeuTTS(tmp_path / "cache", precision=precision, root=tmp_path)


def test_auto_is_int8_only_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(giong.sys, "platform", "win32")
    assert tts(tmp_path, "auto").precision == "int8"
    monkeypatch.setattr(giong.sys, "platform", "darwin")
    assert tts(tmp_path, "auto").precision == "fp32"
    with pytest.raises(ValueError):
        tts(tmp_path, "int4")


def test_project_settings():
    cfg = config.settings()["voice"]
    assert cfg["vieneu"]["precision"] == "auto"
    assert make_tts({**cfg, "vieneu": {**cfg["vieneu"], "precision": "int8"}}).precision == "int8"


def test_int8_loads_from_folder(made, tmp_path):
    f = tmp_path / SMALL[0].path
    f.parent.mkdir(parents=True)
    f.write_bytes(b"{}")
    tts(tmp_path, "int8").load()
    assert made == [{"backend": "onnx", "device": "cpu", "onnx_dir": str(tmp_path / VIENEU_INT8_DIR)}]


def test_int8_missing_uses_normal_voice(made, tmp_path, caplog):
    tts(tmp_path, "int8").load()
    assert made == [{}] and "giong tai" in caplog.text


def test_fp32_unchanged(made, tmp_path):
    tts(tmp_path, "fp32").load()
    assert made == [{}]


@pytest.mark.parametrize("precision, want", [("int8", [MODEL_FILES, SMALL]), ("fp32", [MODEL_FILES])])
def test_tai_downloads_int8_when_chosen(made, monkeypatch, precision, want):
    calls = []
    monkeypatch.setattr(giong, "download", lambda files=MODEL_FILES, root=None: calls.append(files) or [])
    monkeypatch.setattr(config, "settings", lambda: {
        "voice": {"tts_engine": "vieneu", "vieneu": {"precision": precision}}})
    assert giong.main(["tai"]) == 0
    assert calls == want


def test_int8_files_pinned():
    assert len(VIENEU_INT8_FILES) == 7
    for f in VIENEU_INT8_FILES:
        assert "/resolve/b5daee790bf7f94da74232259b4d8388dd2b80a7/onnx_int8/" in f.url and len(f.sha256) == 64


def test_threads_passed_only_when_set(made, tmp_path):
    VieNeuTTS(tmp_path / "cache", root=tmp_path, threads=4).load()
    assert made == [{"threads": 4}]


def test_measure_reports_fastest(monkeypatch, capsys):
    monkeypatch.setattr(giong, "have_files", lambda files, root: True)
    clock = [0.0]
    monkeypatch.setattr(giong.time, "monotonic", lambda: clock[0])

    class FakeTTS:
        def __init__(self, cache, voice, temperature, precision, threads):
            self.cost = {"int8": 1.0, "fp32": 2.0}[precision] + abs(threads - 4)

        def load(self):
            pass

        def synthesize(self, text):
            clock[0] += self.cost
            return giong.to_wav(giong.np.zeros(16000, dtype="float32"))

    rows = giong.measure({}, make=FakeTTS)
    assert len(rows) == 8 and min(rows) == (1.0, "int8", 4)
    assert "NHANH NHẤT: precision int8, threads 4" in capsys.readouterr().out
