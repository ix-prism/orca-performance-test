"""S5 运行时资源占用 —— 六个子场景（方案 5.6）。

S5_IDLE      空载静置采样（默认 10 分钟）
S5_RENDER    渲染负载（加载后驱动视角旋转 N 秒，采样 CPU/GPU）
S5_COMPUTE   计算负载（满盘/指定样本切片全程采样，报峰值区间）
S5_MULTI     多开（2/4 实例并行，聚合 + 单实例资源）
S5_GRADIENT  内存预占用梯度（0/25/50/75%，每档启动+切片；GradientRecord 落盘）
S5_CORES     CPU 可用核限制（4 核 vs 全核，与内存梯度解耦）

采样口径遵循 5.1：CPU 100%=单逻辑核；曲线最大值为"采样峰值"；核显共享显存另记。
"""
from __future__ import annotations

import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import signals
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.monitor import stress
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_M2 = PROJECT_ROOT / "cases/models/M2/M2_medium.stl"
DEFAULT_M7 = PROJECT_ROOT / "cases/projects/M7_fullplate.3mf"
DEFAULT_CUBE = PROJECT_ROOT / "cases/models/M1/M1_cube_wirecheck.stl"


def _sample_path(ctx: ScenarioContext, default: Path) -> Path:
    p = ctx.params.get("model") or ctx.params.get("sample")
    return Path(p).resolve() if p else default


class S5Idle(Scenario):
    scenario_id = "S5_IDLE"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        duration = float(ctx.params.get("duration_s", 600))   # 方案：静置 10 分钟
        lr = dapp.launch(s.exe_path, s.process_names)
        try:
            time.sleep(20)                                    # 启动后沉降
            t0 = time.perf_counter()
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"idle {duration}s"))
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            time.sleep(duration)
            samples = sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            summary = summarize_samples(samples)
            # 稳态取后半段（剔除启动残留）
            half = samples[len(samples) // 2:] if samples else []
            steady = summarize_samples(half)
            return ScenarioResult(ok=True, duration_ms=duration * 1000,
                                  metrics={"duration_s": duration,
                                           "sampling": summary,
                                           "steady_state": steady})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            try:
                dapp.quit_orca(lr.pid, graceful_s=30)
            except Exception:
                pass


class S5Render(Scenario):
    scenario_id = "S5_RENDER"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        duration = float(ctx.params.get("duration_s", 300))   # 方案：旋转 5 分钟
        sample = _sample_path(ctx, DEFAULT_M2)
        lr = dapp.launch(s.exe_path, s.process_names)
        sampler = None
        try:
            dapp.load_model(lr.pid, sample, via="import")
            time.sleep(1.5)
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            t0 = time.perf_counter()
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"render {duration}s"))
            dapp.rotate_viewport(lr.pid, seconds=duration)
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            samples = sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            return ScenarioResult(ok=True, duration_ms=duration * 1000,
                                  metrics={"duration_s": duration,
                                           "sampling": summarize_samples(samples),
                                           "note": "渲染负载；GPU 利用率口径见 6.3"})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            if sampler:
                sampler.stop()
            try:
                dapp.quit_orca(lr.pid, graceful_s=30)
            except Exception:
                pass


class S5Compute(Scenario):
    scenario_id = "S5_COMPUTE"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        sample = _sample_path(ctx, DEFAULT_M7)
        lr = dapp.launch(s.exe_path, s.process_names)
        sampler = None
        try:
            dapp.load_model(lr.pid, sample, via="import")
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            t0 = dapp.trigger_slice(lr.pid)
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"compute {sample.name}"))
            dapp.wait_slice_done(timeout_s=int(ctx.params.get("slice_timeout_s", 900)), pid=lr.pid)
            t_end = time.perf_counter()
            ctx.store.append_event(TimingEvent("end", t_end, time.time()))
            samples = sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            return ScenarioResult(ok=True, duration_ms=round((t_end - t0) * 1000, 1),
                                  metrics={"sampling": summarize_samples(samples),
                                           "sample": sample.name})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            if sampler:
                sampler.stop()
            try:
                dapp.quit_orca(lr.pid, graceful_s=30)
            except Exception:
                pass


class S5Multi(Scenario):
    scenario_id = "S5_MULTI"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        n = int(ctx.params.get("instances", 2))               # 2 或 4
        sample = _sample_path(ctx, DEFAULT_CUBE)              # 多开用轻样本，避免排队干扰
        launches = []
        per_pid: dict[str, dict] = {}
        aggregate = None
        try:
            for i in range(n):
                lr = dapp.launch(s.exe_path, s.process_names)
                launches.append(lr.pid)
                dapp.load_model(lr.pid, sample, via="import")
            # 在并发切片全程启停聚合采样（覆盖峰值区间，而非切完才采静置）
            aggregate = ProcessSampler(launches, s.sampling["interval_s"])
            single_samplers = {pid: ProcessSampler([pid], s.sampling["interval_s"])
                               for pid in launches}
            aggregate.start()
            for sp in single_samplers.values():
                sp.start()
            # 并行触发切片（逐个聚焦发送快捷键）
            t0 = time.perf_counter()
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"multi n={n}"))
            for pid in launches:
                dapp.trigger_slice(pid)
            # 完成判定：各实例 CPU 回落（OCR 面板为屏幕全局，多窗口不可分——降级为 CPU 静默证据）
            for pid in launches:
                te = signals.wait_cpu_quiet(pid, timeout_s=900, quiet_pct=8, quiet_s=4)
                per_pid[str(pid)] = {"cpu_quiet_at_ms": round((te - t0) * 1000, 1)}
            t_end = time.perf_counter()
            ctx.store.append_event(TimingEvent("end", t_end, time.time(),
                                               detail="all_instances_cpu_quiet"))
            agg_samples = aggregate.stop()
            aggregate.save(ctx.store.dir / "samples.csv")
            for pid, sp in single_samplers.items():
                ss = sp.stop()
                per_pid.setdefault(str(pid), {}).update(
                    {"single_instance": summarize_samples(ss)})
            return ScenarioResult(
                ok=True, duration_ms=round((t_end - t0) * 1000, 1),
                metrics={"instances": n, "evidence": "cpu_quiet(多窗口 OCR 不可分，降级证据)",
                         "per_instance": per_pid,
                         "aggregate": summarize_samples(agg_samples)})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), metrics={"per_instance": per_pid})
        finally:
            for pid in launches:
                try:
                    dapp.quit_orca(pid, graceful_s=20)
                except Exception:
                    pass


class S5Gradient(Scenario):
    scenario_id = "S5_GRADIENT"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        tiers = ctx.params.get("tiers") or s.stress.get("memory_gradient_pct", [0, 25, 50, 75])
        sample = _sample_path(ctx, DEFAULT_CUBE)              # 快验可用轻样本；正式用 M7
        results = []
        ctx.store.append_event(TimingEvent("start", time.perf_counter(), time.time(),
                                           detail=f"gradient tiers={tiers}"))
        try:
            for pct in tiers:
                hog = stress.MemoryHog(lock_pages=s.stress.get("lock_pages", True))
                rec = None
                try:
                    if pct > 0:
                        rec = hog.occupy_percent(pct)
                        time.sleep(2)                     # 预占用稳定
                    lr = dapp.launch(s.exe_path, s.process_names)
                    try:
                        t_launch = (lr.t_interactive - lr.t_start) * 1000 \
                            if lr.t_interactive else None
                        dapp.load_model(lr.pid, sample, via="import")
                        sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
                        sampler.start()
                        t0 = dapp.trigger_slice(lr.pid)
                        dapp.wait_slice_done(timeout_s=int(ctx.params.get("slice_timeout_s", 900)), pid=lr.pid)
                        dur = (time.perf_counter() - t0) * 1000
                        samples = sampler.stop()
                        results.append({
                            "tier_pct": pct,
                            "gradient_record": rec.__dict__ if rec else None,
                            "launch_ms": round(t_launch, 1) if t_launch else None,
                            "slice_ms": round(dur, 1),
                            "sampling": summarize_samples(samples),
                        })
                    finally:
                        dapp.quit_orca(lr.pid, graceful_s=20)
                finally:
                    hog.release()
                    time.sleep(3)                         # 释放后回收
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            return ScenarioResult(ok=True, metrics={"tiers": results})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), metrics={"tiers": results})


class S5Cores(Scenario):
    scenario_id = "S5_CORES"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        configs = ctx.params.get("core_configs") or [4, None]  # 4 核 vs 全核
        sample = _sample_path(ctx, DEFAULT_CUBE)
        results = []
        ctx.store.append_event(TimingEvent("start", time.perf_counter(), time.time(),
                                           detail=f"cores configs={configs}"))
        try:
            for cores in configs:
                lr = dapp.launch(s.exe_path, s.process_names)
                try:
                    applied = None
                    if cores is not None:
                        applied = stress.limit_cpu_cores(lr.pid, cores)
                    dapp.load_model(lr.pid, sample, via="import")
                    t0 = dapp.trigger_slice(lr.pid)
                    dapp.wait_slice_done(timeout_s=int(ctx.params.get("slice_timeout_s", 900)), pid=lr.pid)
                    dur = (time.perf_counter() - t0) * 1000
                    results.append({"cores": cores, "affinity": applied,
                                    "slice_ms": round(dur, 1)})
                finally:
                    dapp.quit_orca(lr.pid, graceful_s=20)
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            return ScenarioResult(ok=True, metrics={"configs": results})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), metrics={"configs": results})
