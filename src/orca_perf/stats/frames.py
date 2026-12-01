"""帧时间统计：PresentMon（规范指标）与 ORCA_PERF_TRACE（诊断分解）分开计算。

口径约定（不混用、不合成一个 p95）：
- presentmon：持续输入时间窗内的 Present 间隔（MsBetweenPresents）→ p95 + 超预算帧占比。
  含 GPU/驱动排队与 DWM 合成，是用户感知的帧时间，规范的"帧时间 p95"取这一项。
- canvas_trace：GLCanvas3D::render() 的 CPU 时间（render 入口→SwapBuffers 前）与 swap 等待
  （SwapBuffers 本身，开 vsync 时会阻塞到垂直同步）分开列出，用于解释 p95 慢在哪里。
- 超预算阈值 = 1000 / 刷新率 ms（按窗口所在显示器实际刷新率计算），带 5% 容差（准点帧不算超预算，
  严格口径另列 over_budget_pct_strict）。
- 多轮聚合：每轮先算各自 p95，再取各轮 p95 的中位数；不要把所有帧混成一个池。
"""
from __future__ import annotations

import csv
import statistics
from pathlib import Path


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return float("nan")
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * q))]


# 超预算判定容差：恰按刷新周期出的帧在测量上会落在 budget 两侧（X99 60Hz 实测帧间隔
# p50 16.682ms vs 预算 16.667ms，严格比较判出 50% "超预算"，实为准点帧）。默认 5%。
BUDGET_TOLERANCE = 0.05


def frame_stats(values_ms: list[float], refresh_hz: float | None,
                tolerance: float = BUDGET_TOLERANCE) -> dict:
    vals = sorted(v for v in values_ms if v > 0)
    out = {"frames": len(vals)}
    if not vals:
        return out
    out.update({
        "p50_ms": round(statistics.median(vals), 3),
        "p95_ms": round(_pct(vals, 0.95), 3),
        "p99_ms": round(_pct(vals, 0.99), 3),
        "max_ms": round(vals[-1], 3),
    })
    if refresh_hz:
        budget = 1000.0 / refresh_hz
        limit = budget * (1.0 + tolerance)
        out["budget_ms"] = round(budget, 3)
        out["budget_tolerance"] = tolerance
        # 主口径：超过 预算×(1+容差) 的帧占比（准点帧不计）；严格口径另列备查
        out["over_budget_pct"] = round(100.0 * sum(1 for v in vals if v > limit) / len(vals), 2)
        out["over_budget_pct_strict"] = round(100.0 * sum(1 for v in vals if v > budget) / len(vals), 2)
    return out


# ------------------------------------------------------------------ ORCA_PERF_TRACE

def read_perf_trace(path: str | Path) -> dict:
    """解析 orca_perf_trace v1 CSV → {'freq', 'clock', 'frames': [...], 'spans': [...]}。"""
    freq, clock = None, None
    frames, spans = [], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                if line.startswith("# freq="):
                    freq = int(line.split("=", 1)[1])
                elif line.startswith("# clock="):
                    clock = line.split("=", 1)[1]
                continue
            parts = line.split(",")
            if parts[0] == "F" and len(parts) == 5:
                frames.append({"canvas": parts[1], "begin": int(parts[2]), "swap": int(parts[3]), "end": int(parts[4])})
            elif parts[0] == "S" and len(parts) == 5:
                spans.append({"name": parts[1], "begin": int(parts[2]), "end": int(parts[4])})
    if not freq:
        raise ValueError(f"{path}: 缺少 '# freq=' 头，不是 orca_perf_trace v1 文件")
    return {"freq": freq, "clock": clock, "frames": frames, "spans": spans}


def trace_window_stats(trace: dict, qpc_start: int, qpc_end: int, refresh_hz: float | None,
                       canvas: str | None = "view3d") -> dict:
    """时间窗内的画布帧：间隔（相邻帧 end→end）、CPU 渲染、swap 等待分别统计。"""
    f = trace["freq"]
    fr = [x for x in trace["frames"]
          if qpc_start <= x["begin"] and x["end"] <= qpc_end and (canvas is None or x["canvas"] == canvas)]
    fr.sort(key=lambda x: x["end"])
    to_ms = lambda ticks: ticks * 1000.0 / f
    intervals = [to_ms(b["end"] - a["end"]) for a, b in zip(fr, fr[1:])]
    cpu = [to_ms(x["swap"] - x["begin"]) for x in fr]
    swap = [to_ms(x["end"] - x["swap"]) for x in fr]
    return {
        "canvas": canvas,
        "interval": frame_stats(intervals, refresh_hz),
        "render_cpu": frame_stats(cpu, refresh_hz),
        "swap_wait": frame_stats(swap, None),
    }


def spans_in_window(trace: dict, qpc_start: int, qpc_end: int, name: str | None = None) -> list[dict]:
    f = trace["freq"]
    return [{"name": s["name"], "ms": round((s["end"] - s["begin"]) * 1000.0 / f, 3)}
            for s in trace["spans"]
            if qpc_start <= s["begin"] <= qpc_end and (name is None or s["name"] == name)]


# ------------------------------------------------------------------ PresentMon

def presentmon_window_intervals(csv_path: str | Path, qpc_start: int | None = None,
                                qpc_end: int | None = None, qpc_freq: int | None = None) -> tuple[list[float], str]:
    """读 PresentMon CSV 的 MsBetweenPresents。

    以 --qpc_time 采集时 CSV 带 QPC 时间列，按注入窗口精确截取；否则返回全部帧，
    第二个返回值注明所用截取方式（如实入档）。
    """
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return [], "empty"
    keys = list(rows[0].keys())
    col = next((k for k in keys if "msbetweenpresents" in k.lower()), None)
    if col is None:
        raise RuntimeError(f"CSV 中未找到 MsBetweenPresents 列（列: {keys[:6]}…）")
    qcol = next((k for k in keys if "qpc" in k.lower() and "present" in k.lower()), None) \
        or next((k for k in keys if "qpc" in k.lower()), None)
    use_window = qcol is not None and qpc_start is not None and qpc_end is not None
    vals = []
    for r in rows:
        try:
            if use_window:
                q = int(float(r[qcol]))
                if not (qpc_start <= q <= qpc_end):
                    continue
            vals.append(float(r[col]))
        except (ValueError, TypeError, KeyError):
            continue
    return vals, (f"qpc_window({qcol})" if use_window else "whole_capture")


# ------------------------------------------------------------------ 多轮聚合 / A/B

def aggregate_runs(values: list[float]) -> dict:
    """多轮聚合：输入为每轮各自的统计值（如每轮 p95），不是把各轮帧混成一个池。"""
    from orca_perf.stats.metrics import summarize

    s = summarize(list(values))
    return {
        "n": s.n,
        "median": round(s.median, 3),
        "min": round(s.minimum, 3),
        "max": round(s.maximum, 3),
        "p90": round(s.p90, 3),
        "cv_pct": round(s.cv * 100.0, 2),
        "raw": [round(v, 3) for v in values],
    }


def ab_compare(off: list[float], on: list[float]) -> dict:
    """trace 关/开对照：中位数差值与两组噪声（CV）比较，判断打点开销是否在噪声内。"""
    a, b = aggregate_runs(off), aggregate_runs(on)
    delta_pct = (b["median"] - a["median"]) / a["median"] * 100.0 if a["median"] else float("nan")
    noise_pct = max(a["cv_pct"], b["cv_pct"])
    overlap = not (b["min"] > a["max"] or a["min"] > b["max"])
    if abs(delta_pct) <= noise_pct or overlap:
        verdict = "within_noise"
    else:
        verdict = "slower_with_trace" if delta_pct > 0 else "faster_with_trace"
    return {"off": a, "on": b, "delta_median_pct": round(delta_pct, 2), "noise_pct": noise_pct,
            "ranges_overlap": overlap, "verdict": verdict}
