# -*- coding: utf-8 -*-
"""冷态准备闸门 —— RAMMap 发现/权限/失败路径单测（不真实清 standby）。

血泪约束：RAMMap 清单 requireAdministrator，非提升进程启动会弹 UAC 挂住；
自动化必须先拒绝，绝不能把"挂起等待 UAC"当冷态成功。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from orca_perf.sysplat import windows as w

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 平台专用")


def test_no_rammap_requires_reboot(monkeypatch):
    monkeypatch.setattr(w, "find_rammap", lambda configured="": "")
    res = w.WindowsAdapter().cold_cache_prep(settle_s=0)
    assert res.method == "reboot_required"
    assert res.ok is False
    assert "RAMMap" in res.hint


def test_non_admin_refused_before_launch(monkeypatch, tmp_path: Path):
    """非管理员必须在启动 RAMMap 之前拒绝（否则 UAC 挂起 = 无人值守假死）。"""
    exe = tmp_path / "RAMMap64.exe"
    exe.write_bytes(b"MZ")
    launched: list = []
    monkeypatch.setattr(w, "find_rammap", lambda configured="": str(exe))
    monkeypatch.setattr(w, "is_admin", lambda: False)
    monkeypatch.setattr(w.subprocess, "run",
                        lambda *a, **k: launched.append(a) or None)
    res = w.WindowsAdapter().cold_cache_prep(settle_s=0)
    assert res.method == "admin_required"
    assert res.ok is False
    assert not launched, "非管理员绝不能启动 RAMMap"


def test_admin_success(monkeypatch, tmp_path: Path):
    exe = tmp_path / "RAMMap64.exe"
    exe.write_bytes(b"MZ")

    class _R:
        returncode = 0
        stderr = b""

    monkeypatch.setattr(w, "find_rammap", lambda configured="": str(exe))
    monkeypatch.setattr(w, "is_admin", lambda: True)
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **k: _R())
    res = w.WindowsAdapter().cold_cache_prep(settle_s=0)
    assert res.ok is True
    assert res.method == "rammap_empty_standby"


def test_admin_nonzero_exit_reports_failure(monkeypatch, tmp_path: Path):
    exe = tmp_path / "RAMMap64.exe"
    exe.write_bytes(b"MZ")

    class _R:
        returncode = 5
        stderr = b"insufficient privileges"

    monkeypatch.setattr(w, "find_rammap", lambda configured="": str(exe))
    monkeypatch.setattr(w, "is_admin", lambda: True)
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **k: _R())
    res = w.WindowsAdapter().cold_cache_prep(settle_s=0)
    assert res.ok is False
    assert res.method == "rammap_failed"
    assert "5" in res.hint and "privileges" in res.hint


def test_find_rammap_expands_env(monkeypatch, tmp_path: Path):
    exe = tmp_path / "RAMMap64.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("ORCA_TEST_RAMMAP", str(exe))
    assert w.find_rammap("%ORCA_TEST_RAMMAP%") == str(exe)
