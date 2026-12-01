"""S3 切片速度场景 —— Ctrl+R（切片单盘）+ OCR 完成判据（方案 5.4）。

四要素：start = Ctrl+R 触发时刻；end = 右侧"走线类型"统计面板出现
（完成后自动切预览页，面板出现即完成，OCR 精度 +84ms 级）；
成功证据 = 面板可见（"走线类型"文本）；超时 = 1800s（yaml）。

状态型双终点（结果可导出/预览可交互）需 UIA 状态读取，接入后替换——
当前实现以实测可判定信号为准并在 metrics 中记录所用证据。
"""
from __future__ import annotations

import time

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import bridge
from orca_perf.monitor.sampler import sampling_window
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


class S3Slice(Scenario):
    scenario_id = "S3"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, fe = ctx.store, ctx.four_elements
        pid = int(ctx.params["pid"])
        with sampling_window(ctx, pid, settle_s=0.0):  # 1Hz 采样；退出时（计时已结束）汇总
            try:
                t_start = dapp.trigger_slice(pid)          # 四要素 start（纯 Win32 点击「切片单盘」，回退 Ctrl+R）
                store.append_event(TimingEvent("start", t_start, time.time(), detail="win32_slice_btn"))
                t_end = dapp.wait_slice_done(timeout_s=fe.timeout_s, pid=pid)
                store.append_event(TimingEvent("end", t_end, time.time(),
                                               detail="win32_print_btn_enabled"))
                duration_ms = (t_end - t_start) * 1000
                metrics = {
                    "process_preset": (ctx.params.get("prep") or {}).get("process") or "",
                    "end_evidence": "win32_print_btn_enabled",
                    "precision_note": "优先纯 Win32 句柄 IsWindowEnabled 50ms 轮询，找不到控件时回退 OCR",
                }
                if ctx.params.get("effective_prep"):
                    metrics["effective_prep"] = ctx.params["effective_prep"]
                if bridge.enabled():
                    after = bridge.snapshot()     # 计时已结束，桥查询不影响耗时
                    ok, why = bridge.confirm_slice(after)
                    metrics["bridge_check"] = {"ok": ok, "detail": why, "after": after}
                    if not ok:
                        return ScenarioResult(ok=False, metrics=metrics,
                                              failure=f"桥旁证不成立，切片终点不可信：{why}")
                return ScenarioResult(
                    ok=True, duration_ms=round(duration_ms, 2),
                    metrics=metrics)
            except Exception as e:
                return ScenarioResult(ok=False, failure=str(e))
