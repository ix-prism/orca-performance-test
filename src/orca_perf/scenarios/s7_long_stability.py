"""S7 长稳与内存泄漏场景 —— 方案 5.8/7.x。

流程：启动并导入一次样本（默认 M7 满盘），随后循环 N 次：
  参数微调（层高 0.2↔0.205，强制 dirty）→ Ctrl+R 切片 → 走线统计面板出现（终点）
  → 静置固定时长 → 同点采样 Private Bytes（工作集另列）→ 记录耗时/内存。
每轮校验"确实重算"：耗时必须显著大于跳过阈值（跳盘路径为秒内完成）。
结束输出：逐轮耗时/内存序列、线性趋势斜率、"泄漏疑似"判定。

四要素（yaml S7_LS）：start=触发切片（每轮）；end=统计面板出现；超时=7200s。
"""
from __future__ import annotations

import time
from pathlib import Path

import psutil

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


def _mem_mb(pid: int) -> tuple[float, float]:
    """主进程+子进程 (Private Bytes, 工作集)，MB。泄漏判定用 Private Bytes。"""
    try:
        procs = [psutil.Process(pid)]
        procs += procs[0].children(recursive=True)
    except psutil.NoSuchProcess:
        return 0.0, 0.0
    priv = ws = 0
    for p in procs:
        try:
            mi = p.memory_info()
            priv += getattr(mi, "private", mi.vms)
            ws += mi.rss
        except psutil.NoSuchProcess:
            pass
    return round(priv / 1024 / 1024, 1), round(ws / 1024 / 1024, 1)


class S7LongStability(Scenario):
    scenario_id = "S7_LS"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store = ctx.store
        s = ctx.settings
        cycles = int(ctx.params.get("cycles", 30))
        from orca_perf.core.samples import sample_or_path
        sample = sample_or_path(ctx.params.get("sample") or "M7")
        settle_s = float(ctx.params.get("settle_s", 3))
        min_slice_ms = float(ctx.params.get("min_slice_ms", 3000))   # 跳过阈值（真实重算需远超）
        timeout_s = int(ctx.params.get("slice_timeout_s", 600))

        lr = dapp.launch(s.exe_path, s.process_names)
        pid = lr.pid
        store.append_event(TimingEvent("start", time.perf_counter(), time.time(),
                                       detail=f"long_stability cycles={cycles}"))
        durations: list[float] = []
        ws_series: list[float] = []        # 工作集（备查）
        priv_series: list[float] = []      # Private Bytes（判定口径）
        nudge_log: list[str] = []
        evidences: list[str] = []
        try:
            # 预置：导入一次 + 首轮切片（首轮无需微调，fresh state 即 dirty）
            dapp.load_model(pid, sample, via="import")
            for i in range(cycles):
                # 每轮先回准备页（预览页残留的"走线类型"面板会伪造终点）
                dapp.goto_prepare_tab(pid)
                if i > 0:
                    # 交替两个"永不回归"的值：任何值都不得等于上一轮切片时的快照，
                    # 否则工程不脏 → 切片被跳过（实测教训：0.205→0.2 回到快照导致 skip）
                    v = "0.205" if (i % 2 == 1) else "0.21"
                    dapp.nudge_layer_height(pid, v)
                    nudge_log.append(v)
                r = dapp.slice_plate(pid, timeout_s=timeout_s)
                dur = (r["t_end"] - r["t_start"]) * 1000
                if r.get("evidence"):
                    evidences.append(str(r["evidence"]))
                time.sleep(settle_s)                    # 固定时点静置
                priv, ws = _mem_mb(pid)
                durations.append(round(dur, 1))
                priv_series.append(priv)
                ws_series.append(ws)
                if dur < min_slice_ms:
                    # 跳盘嫌疑：该轮数据作废并终止（继续跑将持续污染趋势）
                    store.append_event(TimingEvent("cycle_fail", time.perf_counter(),
                                                   time.time(), detail=f"cycle={i+1} dur={dur:.0f}ms"))
                    return ScenarioResult(
                        ok=False,
                        failure=(f"第 {i+1} 轮切片仅 {dur:.0f}ms（<{min_slice_ms}ms），疑似跳过已切盘——"
                                 f"参数微调未生效或工程未变脏，数据作废"),
                        metrics={"durations_ms": durations, "private_mb": priv_series,
                                 "ws_mb": ws_series, "nudges": nudge_log})
            # 趋势：最小二乘斜率（内存 MB/cycle、耗时 ms/cycle）
            n = len(priv_series)
            xs = list(range(n))
            def slope(ys):
                mx = sum(xs) / n
                my = sum(ys) / n
                num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
                den = sum((x - mx) ** 2 for x in xs) or 1
                return num / den
            mem_slope = slope(priv_series)
            dur_slope = slope(durations)
            first3 = priv_series[:3] and sum(priv_series[:3]) / min(3, n)
            last3 = sum(priv_series[-3:]) / min(3, n)
            mem_delta = round(last3 - first3, 1)
            # 泄漏结论需最小样本量（方案 30 轮）；快验模式（n<10）只出序列不做判定
            if n >= 10:
                leak_suspect = mem_delta > max(80.0, first3 * 0.03) or mem_slope > 5.0
                leak_note = "判定有效（n≥10）"
            else:
                leak_suspect = None
                leak_note = f"样本不足（n={n}<10，快验模式），不做泄漏结论"
            store.append_event(TimingEvent("end", time.perf_counter(), time.time(),
                                           detail=f"leak_suspect={leak_suspect}"))
            return ScenarioResult(
                ok=True,
                duration_ms=round(sum(durations), 1),
                metrics={
                    "cycles": n,
                    "durations_ms": durations,
                    "private_mb": priv_series,
                    "ws_mb": ws_series,
                    "mem_metric": "private_bytes",
                    "nudges": nudge_log,
                    "mem_delta_mb(first3→last3)": mem_delta,
                    "mem_slope_mb_per_cycle": round(mem_slope, 3),
                    "duration_slope_ms_per_cycle": round(dur_slope, 2),
                    "leak_suspect": leak_suspect,
                    "leak_note": leak_note,
                    "recompute_verified": all(d >= min_slice_ms for d in durations),
                    "end_evidences": evidences,
                    "settle_s": settle_s,
                })
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e),
                                  metrics={"durations_ms": durations, "private_mb": priv_series,
                                           "ws_mb": ws_series})
        finally:
            try:
                dapp.quit_orca(pid, graceful_s=30)
            except Exception:
                pass
