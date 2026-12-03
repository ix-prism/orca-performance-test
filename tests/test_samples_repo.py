"""模型仓库样本：xz 压缩的派生样本（M9）解压缓存与 sha 校验；统一 preset 从模型仓库读取。"""
from __future__ import annotations

import hashlib
import lzma

import pytest

from orca_perf.core import samples as S


def _setup(monkeypatch, tmp_path, reg):
    repo = tmp_path / "models"
    monkeypatch.setattr(S, "models_root", lambda: repo)
    monkeypatch.setattr(S, "get_samples", lambda: reg)
    monkeypatch.setattr(S, "SAMPLE_CACHE", tmp_path / "cache")
    return repo


def test_xz_sample_is_materialized_and_verified(monkeypatch, tmp_path):
    raw = b"G1 X1 Y1 E0.1\n" * 1000
    sha = hashlib.sha256(raw).hexdigest()
    repo = _setup(monkeypatch, tmp_path, {"samples": {"M9": {"name": "大 G-code", "repo_path": "derived/m9.gcode.xz",
                                                             "sha256": sha}}})
    (repo / "derived").mkdir(parents=True)
    (repo / "derived" / "m9.gcode.xz").write_bytes(lzma.compress(raw))

    e = S.resolve_sample("M9")
    assert e.path == tmp_path / "cache" / "m9.gcode" and e.path.read_bytes() == raw
    mtime = e.path.stat().st_mtime_ns
    assert S.resolve_sample("M9").path.stat().st_mtime_ns == mtime          # 缓存一致：直接复用

    e.path.write_bytes(b"tampered")                                        # 缓存被改：重新解压
    assert S.resolve_sample("M9").path.read_bytes() == raw
    rows = {r["sample"]: r for r in S.verify_library()}
    assert rows["M9"]["sha256_ok"] is True


def test_xz_sample_with_wrong_registered_sha_fails(monkeypatch, tmp_path):
    repo = _setup(monkeypatch, tmp_path, {"samples": {"M9": {"repo_path": "derived/m9.gcode.xz", "sha256": "0" * 64}}})
    (repo / "derived").mkdir(parents=True)
    (repo / "derived" / "m9.gcode.xz").write_bytes(lzma.compress(b"G1 X1\n"))
    with pytest.raises(ValueError):
        S.resolve_sample("M9")
    assert not (tmp_path / "cache" / "m9.gcode").exists()


def test_preset_is_read_from_models_repo(monkeypatch, tmp_path):
    body = b'{"name": "0.20mm Standard"}\n'
    repo = _setup(monkeypatch, tmp_path, {"samples": {}, "preset": {
        "repo_path": "presets/p.json", "sha256": hashlib.sha256(body).hexdigest()}})
    (repo / "presets").mkdir(parents=True)
    (repo / "presets" / "p.json").write_bytes(body)
    row = S._verify_preset()
    assert row["exists"] and row["sha256_ok"] is True and row["optional"] is False
    (repo / "presets" / "p.json").unlink()
    row = S._verify_preset()
    assert row["exists"] is False and row["optional"] is False                # 入库的 preset 缺失不是「可选」


def test_case_path_prefers_case_id_then_original_name(tmp_path):
    from orca_perf.config import case_path
    case = {"id": "GC001", "file": "04.NOZZLE_WinterHaven_4Colors.3mf"}
    (tmp_path / case["file"]).write_bytes(b"orig")
    assert case_path(tmp_path, case) == tmp_path / case["file"]        # 旧目录：原文件名
    (tmp_path / "GC001.3mf").write_bytes(b"repo")
    assert case_path(tmp_path, case) == tmp_path / "GC001.3mf"         # 模型仓库：用例 ID
