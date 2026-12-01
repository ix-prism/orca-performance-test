"""S7 帧源选择与 ETW Present 时间换算（离线）。"""
from __future__ import annotations

from pathlib import Path

from orca_perf.env.etw_present import EtwPresentCapture
from orca_perf.scenarios.s7_fps import _choose_frames


def test_auto_prefers_presentmon_when_attributed():
    m = {"presentmon": {"frames": 500}, "etw_present": {"frames": 500}}
    assert _choose_frames(m, "auto") == ("presentmon", "")


def test_auto_falls_back_to_etw_when_presentmon_unattributed():
    # X99：PresentMon 退出码 0、无 CSV（0 帧），ETW 有每帧 Present_Info
    src, note = _choose_frames({"presentmon": {"frames": 0}, "etw_present": {"frames": 242}}, "auto")
    assert src == "etw_present" and "未归因" in note


def test_auto_uses_etw_when_presentmon_missing():
    src, note = _choose_frames({"etw_present": {"frames": 242}}, "auto")
    assert src == "etw_present" and "未安装" in note


def test_forced_presentmon_fails_instead_of_switching():
    src, note = _choose_frames({"presentmon": {"frames": 0}, "etw_present": {"frames": 242}}, "presentmon")
    assert src is None and "etw" in note


def test_no_source_reports_both_counts():
    src, note = _choose_frames({"presentmon": {"frames": 3}, "etw_present": {"frames": 0, "error": "logman x"}}, "auto")
    assert src is None and "PresentMon 3" in note and "logman x" in note


def test_etw_window_intervals_use_clock_mapping(tmp_path, monkeypatch):
    cap = EtwPresentCapture(tmp_path / "x.etl", freq=10_000_000)
    cap.mapping = (1_000_000, 500_000_000)            # qpc=1e6 ↔ filetime=5e8（同为 100ns 单位）
    (tmp_path / "x.etl").write_bytes(b"")
    fts = [500_000_000 + k * 166_667 for k in range(6)]   # 16.6667ms 一帧
    monkeypatch.setattr(cap, "present_qpcs", lambda pid, timeout_s=120: sorted(
        1_000_000 + (ft - 500_000_000) for ft in fts))
    iv = cap.window_intervals(1, 1_000_000, 1_000_000 + 4 * 166_667)   # 窗口含前 5 帧
    assert len(iv) == 4 and all(abs(v - 16.6667) < 1e-3 for v in iv)
