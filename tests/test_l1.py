# -*- coding: utf-8 -*-
"""L1 规范对齐单元测试（p95 / Private Bytes / StartupProfile 解析 / 8%+2×极差判退 / FPS 帧预算）。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from orca_perf.constants import VerdictLevel
from orca_perf.monitor.sampler import Sample, summarize_samples
from orca_perf.parser import logparse
from orca_perf.scenarios import s7_fps
from orca_perf.stats.metrics import p95_nearest_rank, summarize
from orca_perf.stats.verdict import check_l1_regression


def test_p95_and_spread():
    """n=10 时 p95 等于 max；n=20 时 p95 为第 19 名。"""
    xs10 = [float(i) for i in range(1, 11)]
    s10 = summarize(xs10)
    assert s10.p95 == 10.0
    assert s10.spread == 9.0

    xs20 = [float(i) for i in range(1, 21)]
    assert p95_nearest_rank(xs20) == 19.0


def test_parse_startup_profile(tmp_path):
    """ORCA_STARTUP_PROFILE=1 日志解析 T_show / T_ready / 阶段拆解 / 版本号。"""
    log = tmp_path / "2026-11-30-16-36-09.log.0"
    log.write_text(
        "[warning]\t2026-11-30 16:36:09.416160[Thread 0x1]:[Version] Snapmaker Orca: 2.4.2, Build: 01.10.01.50\n"
        "[warning]\t2026-11-30 16:36:14.852921[Thread 0x1]:[StartupProfile] phase=GUI_App::on_init_inner step=preset_bundle->load_presets step_ms=4673 total_ms=5500\n"
        "[warning]\t2026-11-30 16:36:23.481588[Thread 0x1]:[StartupProfile] phase=GUI_App::on_init_inner step=mainframe construction step_ms=8629 total_ms=14129\n"
        "[info]\t2026-11-30 16:36:24.064520[Thread 0x1]:main frame firstly shown\n"
        "[info]\t2026-11-30 16:36:28.326634[Thread 0x1]:finished post_init\n",
        encoding="utf-8",
    )
    start_dt = datetime.fromisoformat("2026-11-30T16:36:08.537509")
    res = logparse.parse_startup_profile(log, start_dt)
    assert res["version"]["version"] == "2.4.2"
    assert abs(res["t_show_ms"] - 15527.0) < 1.0
    assert abs(res["t_ready_ms"] - 19789.1) < 1.0
    assert len(res["stages"]) == 2
    assert res["stages"][0]["step"] == "preset_bundle->load_presets"
    assert res["stages"][0]["step_ms"] == 4673


def test_parse_slice_log_tree_support():
    txt = "[info] Total time used creating Tree support 1428 ms\n"
    assert logparse.parse_slice_log(txt)["tree_support_ms"] == 1428.0
    assert logparse.parse_slice_log("no tree")["tree_support_ms"] is None


def test_check_l1_regression_8pct_and_2x_spread():
    base = summarize([1000.0] * 9 + [1060.0])  # median=1000, spread=60 (2*spread=120)
    cand_within_spread = summarize([1090.0] * 10)  # +9% (>8%) 但增量 90 <= 120
    assert check_l1_regression(base, cand_within_spread, 8.0, require_2x_spread=False).level == VerdictLevel.REGRESSION
    assert check_l1_regression(base, cand_within_spread, 8.0, require_2x_spread=True).level == VerdictLevel.PASS

    cand_over_both = summarize([1150.0] * 10)  # +15% (>8%) 且增量 150 > 120
    assert check_l1_regression(base, cand_over_both, 8.0, require_2x_spread=True).level == VerdictLevel.REGRESSION


def test_summarize_samples_includes_private_bytes():
    s1 = Sample(t=1.0, cpu_pct=50.0, cpu_norm_pct=3.1, ws_mb=800.0, private_mb=720.5,
                threads=10, handles=100, read_mb_s=0.0, write_mb_s=0.0)
    s2 = Sample(t=2.0, cpu_pct=80.0, cpu_norm_pct=5.0, ws_mb=1000.0, private_mb=950.0,
                threads=12, handles=110, read_mb_s=0.0, write_mb_s=0.0)
    sm = summarize_samples([s1, s2])
    assert sm["private_peak_mb"] == 950.0
    assert sm["private_mean_mb"] == 835.2
    assert sm["commit_peak_mb"] == 950.0     # 兼容键（Windows 上 vms == private）


def test_fps_includes_p95_and_over_budget_pct(tmp_path):
    p = tmp_path / "pm.csv"
    # 18 帧 10ms (<=16.67ms)，2 帧 25ms (>16.67ms) → 10% 超预算
    vals = [10.0] * 18 + [25.0] * 2
    rows = "\n".join(f"app.exe,1,{v}" for v in vals)
    p.write_text(f"Application,ProcessID,MsBetweenPresents\n{rows}\n", encoding="utf-8")
    d = s7_fps._parse_fps(p, refresh_hz=60.0)
    assert d["p95_ms"] == 25.0
    assert d["refresh_hz"] == 60.0
    assert d["over_budget_pct"] == 10.0
