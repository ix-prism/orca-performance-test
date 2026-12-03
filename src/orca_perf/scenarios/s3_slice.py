"""S3 切片速度场景 —— Ctrl+R（切片单盘）+ OCR 完成判据（方案 5.4）。

四要素：start = 点「切片单盘」时刻（窗口消息，不依赖前台）；end = 工具栏主按钮
（「打印 / 导出G-code文件」）变为可用且「切片单盘」变为禁用（HWND 50ms 轮询，零 OCR）；
切片未启动自动重点一次（记 slice_retried）；错误弹窗早停；超时 = 1800s（yaml）。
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
        if ctx.params.get("subdivision_check"):
            try:
                r = dapp.trigger_subdivision_check(
                    pid, accept_warning=bool(ctx.params.get("accept_warning", False)),
                )
                return ScenarioResult(
                    ok=True,
                    duration_ms=r.get("duration_ms"),
                    metrics={
                        "subdivision_check": True,
                        "dialog_triggered": bool(r.get("dialog_triggered")),
                        "dialog_title": r.get("dialog_title", ""),
                        "dialog_body": r.get("dialog_body", ""),
                        "action": r.get("action", ""),
                        "menu_item": r.get("menu_item", ""),
                    },
                )
            except Exception as e:
                return ScenarioResult(ok=False, failure=str(e))

        slice_all = bool(ctx.params.get("slice_all", False))
        with sampling_window(ctx, pid, settle_s=0.0):  # 1Hz 采样；退出时（计时已结束）汇总
            try:
                r = (dapp.slice_plate(pid, timeout_s=fe.timeout_s, slice_all=True)
                     if slice_all else dapp.slice_plate(pid, timeout_s=fe.timeout_s))
                t_start, t_end = r["t_start"], r["t_end"]
                slice_mode = r.get("slice_mode") or ("all" if slice_all else "plate")
                store.append_event(TimingEvent("start", t_start, time.time(), detail=f"win32_slice_{slice_mode}"))
                store.append_event(TimingEvent("end", t_end, time.time(), detail=r["evidence"]))
                duration_ms = (t_end - t_start) * 1000
                metrics = {
                    "process_preset": (ctx.params.get("prep") or {}).get("process") or "",
                    "slice_mode": slice_mode,
                    "end_evidence": r["evidence"],
                    "slice_retried": r["retried"],
                    "slice_dialogs": r["dialogs"],
                    "precision_note": "纯 Win32 句柄 IsWindowEnabled 50ms 轮询（零 OCR）",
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
