"""S4 G-code 导出场景 —— 标准导出通道（打印按钮左侧下拉 → 导出 G-code 文件）。

四要素：start = 点"保存(&S)"时刻；end = 本轮唯一新路径文件写入完成
（文件出现且句柄释放、大小稳态；「连续 2 秒不变」仅作辅助探测）；
成功证据 = 产物可解析且含运动刀路段（gcode_check，在计时窗口外执行）；
超时 = 600s（yaml）。确认弹窗等待移出计时窗口。
产物必须是纯 *.gcode；Ctrl+G 的 .gcode.3mf 封装不计入标准导出。
"""
from __future__ import annotations

import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import signals
from orca_perf.parser import gcode_check
from orca_perf.monitor.sampler import sampling_window
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


class S4Export(Scenario):
    scenario_id = "S4"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, fe = ctx.store, ctx.four_elements
        pid = int(ctx.params["pid"])
        sample = ctx.params.get("sample", "sample")
        out_dir = (Path(ctx.params["out_dir"]) if ctx.params.get("out_dir")
                   else store.dir / "product")
        out_dir.mkdir(parents=True, exist_ok=True)
        # 标准导出通道为纯 G-code 文件（*.gcode）；Ctrl+G 通道的 .gcode.3mf 封装不使用
        unique_path = out_dir / f"{sample}_{time.strftime('%H%M%S')}_{store.run_id[-6:]}.gcode"
        with sampling_window(ctx, pid, settle_s=0.0):  # 1Hz 采样；退出时（计时已结束）汇总
            try:
                r = dapp.export_gcode(pid, unique_path, timeout_s=fe.timeout_s)
                store.append_event(TimingEvent("start", r["t_start"], time.time(),
                                               detail=f"{r['channel']} out={unique_path.name}"))
                t_end = signals.wait_file_write_complete(unique_path, timeout_s=fe.timeout_s)
                store.append_event(TimingEvent("end", t_end, time.time(),
                                               detail="unique_path_write_complete"))
                duration_ms = (t_end - r["t_start"]) * 1000

                # 成功证据（计时窗口外）：产物可解析且含目标盘有效刀路
                chk = gcode_check.check(unique_path)
                prep = ctx.params.get("prep") or ctx.params.get("effective_prep") or {}
                metrics = {
                    "process_preset": prep.get("process") or "",
                    "out_path": str(unique_path),
                    "size_mb": chk.size_mb,
                    "motion_segments": chk.motion_segments,
                    "has_end_mark": chk.has_end_mark,
                }
                if prep:
                    metrics["effective_prep"] = prep
                if not chk.ok:
                    return ScenarioResult(ok=False,
                                          failure=f"产物校验未过: {chk.reason}",
                                          metrics=metrics)
                # 实际预设核对（计时窗口外）：工程声明的系统预设 id + 改过的参数 + 关键参数 + post_process 为空
                expect = prep.get("expect") or {}
                pc = gcode_check.verify_presets(unique_path, expect,
                                                printer_prefix="" if expect else "Snapmaker U1")
                metrics["preset_check"] = {"ok": pc.ok, "checked": pc.checked, "actual": pc.actual,
                                           "mismatches": pc.mismatches}
                if not pc.ok:
                    return ScenarioResult(ok=False, failure=f"实际预设与预期不符: {pc.reason}",
                                          metrics=metrics)
                return ScenarioResult(ok=True, duration_ms=round(duration_ms, 2),
                                      metrics=metrics)
            except Exception as e:
                return ScenarioResult(ok=False, failure=str(e))
