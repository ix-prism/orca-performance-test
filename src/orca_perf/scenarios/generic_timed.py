"""通用计时场景 —— S2–S4 的过渡载体（消除引擎双路径）。

把"回调式计时动作"包装成标准 Scenario，走 engine.run_scenario 的
统一纪律路径（自检留痕、冷态闸门、指纹漂移、run_id 落盘只有一份实现）。
blackbox/本地探测的选择器就绪后，S2/S3/S4 各自变成独立 Scenario 类，
本类即完成历史使命。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from orca_perf.core import workload
from orca_perf.core.storage import TimingEvent
from orca_perf.driver import signals
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


class GenericTimedScenario(Scenario):
    scenario_id = ""    # 由构造时指定

    def __init__(self, scenario_id: str, action: Callable[[int], float],
                 end_names: list[str], artifact: Path | None = None,
                 prev_artifact_mtime: float | None = None):
        self.scenario_id = scenario_id
        self.action = action
        self.end_names = end_names
        self.artifact = artifact
        self.prev_artifact_mtime = prev_artifact_mtime
        self._waiter = signals.resolve_waiter(end_names[-1])  # 未实现即抛错（含指引）

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s, store = ctx.settings, ctx.store
        pid = int(ctx.params["pid"])
        sampler: ProcessSampler | None = None
        try:
            t_start = self.action(pid)               # 四要素 start（驱动层记录）
            store.append_event(TimingEvent("start", t_start, time.time()))
            sampler = ProcessSampler(pids=[pid],
                                     interval_s=s.sampling["interval_s"])
            sampler.start()
            t_end = self._waiter(pid)                # 声明的终点信号（注册表解析）
            store.append_event(TimingEvent("end", t_end, time.time()))
            duration_ms = (t_end - t_start) * 1000

            proof = workload.WorkloadProof(
                effective=workload.read_effective_config(pid))
            if self.artifact is not None:
                ok, ev = workload.verify_reslice(self.prev_artifact_mtime, self.artifact)
                proof.reslice_verified, proof.reslice_evidence = ok, ev
                if not ok:
                    return ScenarioResult(ok=False, failure=f"重算验证未过: {ev}",
                                          pid=pid)
            return ScenarioResult(ok=True, duration_ms=round(duration_ms, 2),
                                  pid=pid, metrics={"workload_proof": proof.__dict__})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), pid=pid)
        finally:
            if sampler is not None:
                samples = sampler.stop()
                if samples:
                    sampler.save(store.dir / "samples.csv")
                    ctx.params.setdefault("_late_metrics", {})["sampling"] = \
                        summarize_samples(samples)
