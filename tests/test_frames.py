"""stats/frames.py 离线单测（不启动 Orca、不需要 PresentMon）。"""
from __future__ import annotations

from orca_perf.stats import frames


def test_frame_stats_over_budget_uses_refresh_rate():
    vals = [8.0] * 90 + [20.0] * 10          # 120Hz 预算 8.333ms
    s = frames.frame_stats(vals, 120)
    assert s["frames"] == 100
    assert s["budget_ms"] == 8.333
    assert s["over_budget_pct"] == 10.0
    assert s["p95_ms"] == 20.0
    assert s["p50_ms"] == 8.0


def _write_trace(path, freq=10_000_000):
    # 4 帧（间隔 10ms = 100000 ticks），1 个 gizmo_commit span，1 帧落在窗口外
    rows = ["# orca_perf_trace v1", "# pid=1", "# clock=qpc", f"# freq={freq}",
            "kind,name,begin,swap_begin,end"]
    t = 1_000_000
    for i in range(4):
        b = t + i * 100_000
        rows.append(f"F,view3d,{b},{b + 30_000},{b + 40_000}")   # cpu 3ms, swap 1ms
    rows.append(f"F,preview,{t},{t + 10_000},{t + 20_000}")
    rows.append(f"S,gizmo_commit,{t + 50_000},,{t + 470_000}")  # 42ms
    rows.append(f"F,view3d,{t + 9_000_000},{t + 9_030_000},{t + 9_040_000}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_trace_window_stats(tmp_path):
    p = tmp_path / "perf_trace.csv"
    _write_trace(p)
    tr = frames.read_perf_trace(p)
    assert tr["freq"] == 10_000_000 and tr["clock"] == "qpc"
    w = frames.trace_window_stats(tr, 1_000_000, 2_000_000, 120, canvas="view3d")
    assert w["interval"]["frames"] == 3 and w["interval"]["p50_ms"] == 10.0
    assert w["render_cpu"]["p50_ms"] == 3.0
    assert w["swap_wait"]["p50_ms"] == 1.0
    spans = frames.spans_in_window(tr, 1_000_000, 2_000_000, "gizmo_commit")
    assert spans == [{"name": "gizmo_commit", "ms": 42.0}]


def test_presentmon_qpc_window(tmp_path):
    p = tmp_path / "pm.csv"
    p.write_text("Application,CPUStartQPC,MsBetweenPresents\n"
                 "a,100,9.0\na,200,8.0\na,300,30.0\na,900,7.0\n", encoding="utf-8")
    vals, how = frames.presentmon_window_intervals(p, 150, 350)
    assert vals == [8.0, 30.0] and how.startswith("qpc_window")
    vals_all, how_all = frames.presentmon_window_intervals(p)
    assert len(vals_all) == 4 and how_all == "whole_capture"


def test_aggregate_runs_uses_per_run_values():
    agg = frames.aggregate_runs([5.0, 5.2, 4.8, 5.1, 4.9])
    assert agg["n"] == 5 and agg["median"] == 5.0
    assert agg["min"] == 4.8 and agg["max"] == 5.2
    assert 0 < agg["cv_pct"] < 5


def test_ab_compare_within_noise_and_regression():
    same = frames.ab_compare([5.0, 5.1, 4.9, 5.0], [5.05, 5.0, 5.1, 4.95])
    assert same["verdict"] == "within_noise" and same["ranges_overlap"]
    worse = frames.ab_compare([5.0, 5.01, 4.99, 5.0], [6.0, 6.02, 5.98, 6.0])
    assert worse["verdict"] == "slower_with_trace" and worse["delta_median_pct"] == 20.0


def test_over_budget_tolerates_on_time_frames():
    # 60Hz：准点帧在 16.667ms 两侧抖动，不应判为超预算；真正掉帧（33ms）才算
    vals = [16.66, 16.68, 16.67, 16.69, 16.65] * 19 + [33.3] * 5
    s = frames.frame_stats(vals, 60)
    assert s["over_budget_pct"] == 5.0
    assert s["over_budget_pct_strict"] > 40
