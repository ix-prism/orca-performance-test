# -*- coding: utf-8 -*-
"""流程稳定性与兼容修复单元测试（纯离线，不启动 Orca）。"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from orca_perf import cli
from orca_perf.core import datadir as dd
from orca_perf.core import samples as samp
from orca_perf.driver import signals, win32gui
from orca_perf.env import precheck as pc
from orca_perf.sysplat import windows as win_plat


def test_wait_file_write_complete_survives_transient_missing(tmp_path, monkeypatch):
    target = tmp_path / "out.gcode"
    calls = {"n": 0}
    orig_stat = type(target).stat

    def flaky_stat(self, *args, **kwargs):
        if self == target:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise FileNotFoundError(2, "transient replace")
        return orig_stat(self, *args, **kwargs)

    target.write_text("G1 X10 Y10\n", encoding="utf-8")
    monkeypatch.setattr(type(target), "stat", flaky_stat)
    monkeypatch.setattr(signals, "_file_locked", lambda _p: False)

    t_done = signals.wait_file_write_complete(target, timeout_s=5, min_stable_s=0.15, poll_s=0.03)
    assert t_done > 0
    assert calls["n"] >= 3


def test_file_locked_windows_exclusive(tmp_path):
    p = tmp_path / "lock_probe.gcode"
    p.write_text("G1 X0 Y0\n", encoding="utf-8")
    assert signals._file_locked(p) is False

    # 持有写句柄期间，CreateFileW(dwShareMode=0) 应识别为已锁定；释放后解除
    with open(p, "ab") as f:
        f.write(b"G1 X1 Y1\n")
        assert signals._file_locked(p) is True
    assert signals._file_locked(p) is False


def test_golden_conf_suppresses_memory_warning():
    conf = dd.golden_conf()
    assert conf["app"]["show_memory_usage_warning"] is False
    assert dd.NOISE_APP_KEYS["show_memory_usage_warning"] is False


def test_scan_dialogs_memory_warning_never_calls_close(monkeypatch):
    class _FakeDlg:
        def __init__(self):
            self.handle = 12345
            self.closed = False

        def is_visible(self):
            return True

        def window_text(self):
            return "内存占用预警"

        def class_name(self):
            return "#32770"

        def descendants(self):
            return []

        def close(self):
            self.closed = True
            raise AssertionError("内存占用预警弹窗绝不允许调用 w.close()（会取消切片）")

    fake_dlg = _FakeDlg()
    conn = SimpleNamespace(windows=lambda: [fake_dlg])
    posted = []
    monkeypatch.setattr(win32gui, "grab_hwnd", lambda _h: None)
    monkeypatch.setattr(win32gui.u32, "PostMessageW", lambda h, m, w, l: posted.append((h, m, w, l)) or True)

    log = []
    err = win32gui.scan_dialogs(conn, log)
    assert err is None
    assert fake_dlg.closed is False
    assert log == ["内存占用预警->idyes"]
    # 绝不按回车（wxNO_DEFAULT：回车 = 「否，停止」）；发 IDYES（TDM_CLICK_BUTTON + WM_COMMAND）
    assert all(m != win32gui.WM_KEYDOWN for _h, m, _w, _l in posted)
    assert {(m, w) for _h, m, w, _l in posted} == {(0x0400 + 102, 6), (0x0111, 6)}


def test_ensure_maximized_calls_show_window(monkeypatch):
    main_w = SimpleNamespace(handle=9999)
    shown = []
    win32gui._FILE_MENU_XY.append((10, 20))
    monkeypatch.setattr(win32gui.u32, "IsZoomed", lambda _h: False)
    monkeypatch.setattr(win32gui.u32, "ShowWindow", lambda h, cmd: shown.append((h, cmd)) or True)
    monkeypatch.setattr(win32gui.time, "sleep", lambda _s: None)

    assert win32gui.ensure_maximized(main_w) is True
    assert shown == [(9999, win32gui.SW_MAXIMIZE)]
    assert win32gui._FILE_MENU_XY == []

    monkeypatch.setattr(win32gui.u32, "IsZoomed", lambda _h: True)
    assert win32gui.ensure_maximized(main_w) is False


def test_samples_verify_optional_m9_and_preset(tmp_path, monkeypatch):
    fake_samples = {
        "models_root": str(tmp_path),
        "samples": {
            "M1": {"name": "ok", "repo_path": "m1.3mf", "sha256": None, "faces": 10},
            "M9": {"name": "derived", "path": "cases/models/M9/M9_large.gcode", "sha256": None, "faces": None},
        },
        "preset": {"path": "cases/presets/missing.json", "sha256": "deadbeef"},
    }
    (tmp_path / "m1.3mf").write_bytes(b"abc")
    fake_proj = tmp_path / "proj"
    fake_proj.mkdir()

    monkeypatch.setattr(samp, "get_samples", lambda: fake_samples)
    monkeypatch.setattr(samp, "PROJECT_ROOT", fake_proj)
    monkeypatch.setattr(samp, "verify_library", samp.verify_library)

    # 1) M9 与未入库 preset 缺失时为 optional=True，samples --verify 返回 0
    rows = samp.verify_library()
    by_id = {r["sample"]: r for r in rows}
    assert by_id["M1"]["exists"] is True
    assert by_id["M9"]["optional"] is True and by_id["M9"]["exists"] is False
    assert by_id["preset"]["optional"] is True and by_id["preset"]["exists"] is False
    assert cli.main(["samples", "--verify"]) == 0

    # 2) preset 一旦存在但 sha256 漂移，必须严格失败返回 1
    p_file = fake_proj / "cases/presets/missing.json"
    p_file.parent.mkdir(parents=True)
    p_file.write_text("{}", encoding="utf-8")
    assert cli.main(["samples", "--verify"]) == 1


def test_cli_golden_and_run_s1_accept_exe_arg(tmp_path, monkeypatch):
    fake_exe = tmp_path / "snapmaker-orca.exe"
    fake_exe.write_bytes(b"MZ")
    called = []
    monkeypatch.setattr(cli, "_validate_config_or_exit", lambda: None)
    monkeypatch.setattr(cli, "cmd_golden", lambda args: called.append(("golden", args.no_warm)) or 0)
    monkeypatch.setattr(cli, "cmd_run_s1", lambda args: called.append(("run-s1", args.repeat)) or 0)

    assert cli.main(["golden", "--no-warm", "--exe", str(fake_exe)]) == 0
    assert cli.main(["run-s1", "--cache", "hot", "-n", "2", "--exe", str(fake_exe)]) == 0
    assert called == [("golden", True), ("run-s1", 2)]


def test_precheck_fg0_nonblocking_vs_require_foreground(monkeypatch):
    import ctypes
    from orca_perf.driver import input_drive

    monkeypatch.setattr(input_drive, "input_desktop_name", lambda: "Default")
    monkeypatch.setattr(ctypes.windll.user32, "GetForegroundWindow", lambda: 0)

    item_default = pc._check_interactive_session(require_foreground=False)
    assert item_default.passed is False and item_default.blocking is False

    item_s7 = pc._check_interactive_session(require_foreground=True)
    assert item_s7.passed is False and item_s7.blocking is True


def test_powercfg_utf8_decoding(monkeypatch):
    raw_utf8 = "电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)".encode("utf-8")
    monkeypatch.setattr(
        win_plat.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=raw_utf8),
    )
    # 避免真枚举显示器耗时/依赖
    env = win_plat.collect_environment()
    assert "(平衡)" in env["power_plan"]
