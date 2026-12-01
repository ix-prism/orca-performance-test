"""S2 模型加载速度场景 —— Ctrl+I 导入 / Ctrl+O 打开工程（方案 5.3）。

四要素（yaml 声明）：start = 触发加载（点"打开(O)"）；end = 进度弹窗
"载入中/加载文件"消失（OCR，精度 ±0.25s 轮询）；成功证据 = 进度弹窗观测
+（打开工程时）窗口标题变化；超时 = 600s（yaml）。

真实边界：小文件可能闪一下就过，OCR 可能捕不到进度窗——此时终点以
grace/标题变化兜底，evidence 字段如实记录所用信号（数据可信旁证）。
"""
from __future__ import annotations

import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import bridge
from orca_perf.monitor.sampler import sampling_window
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


class S2Load(Scenario):
    scenario_id = "S2"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, fe = ctx.store, ctx.four_elements
        pid = int(ctx.params["pid"])
        model = Path(ctx.params["model"]).resolve()
        via = ctx.params.get("via", "import")
        with sampling_window(ctx, pid, settle_s=2.0):  # 1Hz 采样；退出时（计时已结束）汇总
            try:
                # --bridge-check：计时窗口外取加载前快照（load_model 内点「打开」才是 start）
                before = bridge.snapshot() if bridge.enabled() else None
                r = dapp.load_model(pid, model, via=via, timeout_s=fe.timeout_s)
                store.append_event(TimingEvent(
                    "start", r["t_start"], time.time(), detail=f"via={via} model={model.name}"))
                store.append_event(TimingEvent(
                    "end", r["t_end"], time.time(), detail=r["evidence"]))
                duration_ms = (r["t_end"] - r["t_start"]) * 1000
                metrics = {
                    "end_evidence": r["evidence"],
                    "progress_seen": r["progress_seen"],
                    "step_param_dialog": r.get("step_param_dialog", False),
                    "step_dialog_ms": r.get("step_dialog_ms"),
                    "project_dialogs": r.get("project_dialogs", []),
                    "title_before": r["title_before"],
                    "title_after": r["title_after"],
                    "ocr_precision_s": 0.25,   # 终点判定精度（±半周期）
                }
                if (r["evidence"].startswith("grace_timeout")
                        and not ctx.params.get("allow_grace_fallback")):
                    return ScenarioResult(
                        ok=False,
                        failure=(f"未观测到加载进度窗或标题变化（{r['evidence']}，"
                                 f"已等待 {duration_ms:.0f}ms），拒绝将兜底超时计为有效加载耗时"),
                        pid=None, metrics=metrics)
                if before is not None:
                    after = bridge.snapshot()     # 计时已结束，桥查询不影响耗时
                    ok, why = bridge.confirm_load(before, after)
                    metrics["bridge_check"] = {"ok": ok, "detail": why, "before": before, "after": after}
                    if not ok:
                        return ScenarioResult(ok=False, pid=None, metrics=metrics,
                                              failure=f"桥旁证不成立，OCR 终点不可信：{why}")
                return ScenarioResult(
                    ok=True, duration_ms=round(duration_ms, 2), pid=None,
                    metrics=metrics)
            except Exception as e:
                return ScenarioResult(ok=False, failure=str(e), pid=None)
