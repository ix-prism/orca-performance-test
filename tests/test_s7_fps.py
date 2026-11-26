# -*- coding: utf-8 -*-
"""S7 帧率 —— PresentMon CLI 兼容与 CSV 解析单测（不启动 Orca 与采样器）。

PresentMon 2.x 的列名与参数都有变化：2.x 用 `--timed`（1.x 是 `-timed`），
且 v2 指标列名首字母小写。解析必须大小写不敏感，否则真机数据会被判"无列"。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from orca_perf.scenarios import s7_fps


def _csv(tmp_path: Path, header: str, n: int = 12) -> Path:
    p = tmp_path / "pm.csv"
    rows = "\n".join(f"app.exe,{100 + i % 3},{16.0 + i * 0.1}" for i in range(n))
    p.write_text(f"{header}\n{rows}\n", encoding="utf-8")
    return p


def test_parse_v1_metrics_column(tmp_path):
    d = s7_fps._parse_fps(_csv(
        tmp_path, "Application,ProcessID,MsBetweenPresents"))
    assert d["frames"] == 12
    assert 50 < d["median_fps"] < 70


def test_parse_v2_metrics_column_case_insensitive(tmp_path):
    d = s7_fps._parse_fps(_csv(
        tmp_path, "Application,ProcessID,msBetweenPresents"))
    assert d["frames"] == 12


def test_parse_rejects_empty_csv(tmp_path):
    p = tmp_path / "empty.csv"
    p.write_text("Application,ProcessID,MsBetweenPresents\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="为空"):
        s7_fps._parse_fps(p)


def test_parse_rejects_short_csv(tmp_path):
    with pytest.raises(RuntimeError, match="帧数过少"):
        s7_fps._parse_fps(_csv(
            tmp_path, "Application,ProcessID,MsBetweenPresents", n=3))


def test_parse_rejects_missing_column(tmp_path):
    with pytest.raises(RuntimeError, match="未找到"):
        s7_fps._parse_fps(_csv(tmp_path, "Application,ProcessID,Foo"))


def test_access_denied_hint(tmp_path):
    err = tmp_path / "pm.stderr.txt"
    err.write_text(
        "error: failed to start trace session: access denied.\n"
        "PresentMon requires either administrative privileges or to be run "
        "by a user in the 'Performance Log Users' user group.",
        encoding="utf-8")
    msg = s7_fps._presentmon_error(1, err)
    assert "管理员" in msg
    assert "Performance Log Users" in msg
    assert "access denied" in msg


def test_read_err_utf16le(tmp_path):
    """PresentMon 2.x 控制台输出为 UTF-16LE：不解码会出现字符间 \\x00。"""
    err = tmp_path / "pm.stderr.txt"
    err.write_bytes("error: access denied".encode("utf-16-le"))
    got = s7_fps._read_err(err)
    assert got == "error: access denied"
    assert "\x00" not in got


def test_read_err_utf8_passthrough(tmp_path):
    err = tmp_path / "pm.stderr.txt"
    err.write_text("错误：无法启动会话", encoding="utf-8")
    assert s7_fps._read_err(err) == "错误：无法启动会话"


def test_find_presentmon_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(s7_fps.shutil, "which", lambda name: None)
    monkeypatch.setattr(s7_fps.os, "environ",
                        {"LOCALAPPDATA": str(tmp_path / "no-such-dir")})
    assert s7_fps._find_presentmon({}) is None


def test_find_presentmon_windows_install(monkeypatch, tmp_path):
    exe = tmp_path / "presentmon.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(s7_fps.shutil, "which", lambda name: None)
    monkeypatch.setattr(s7_fps.os, "environ", {"LOCALAPPDATA": str(tmp_path)})
    pkg = tmp_path / "Microsoft" / "WinGet" / "Packages"
    pkg.mkdir(parents=True)
    (pkg / "Intel.PresentMon.Console_x" / "presentmon.exe").parent.mkdir()
    (pkg / "Intel.PresentMon.Console_x" / "presentmon.exe").write_bytes(b"MZ")
    got = s7_fps._find_presentmon({})
    assert got and got.endswith("presentmon.exe")
