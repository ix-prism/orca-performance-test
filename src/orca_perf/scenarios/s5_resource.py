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

import csv
import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import signals
from orca_perf.monitor.sampler import GpuEngineSampler, ProcessSampler, summarize_samples
from orca_perf.monitor import stress
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult

PROJECT_ROOT = Path(__file__).resolve().parents[3]
# 默认样本按登记表 ID 解析（模型仓库 ix-prism/3mf-test-models）
DEFAULT_M2 = "M2"
DEFAULT_M7 = "M7"
DEFAULT_CUBE = "M1"          # 多开 / 梯度快验用轻样本


def _start_gpu_sampler(settings, out_csv: Path) -> GpuEngineSampler | None:
    sampling_cfg = getattr(settings, "sampling", {}) or {}
    if not sampling_cfg.get("gpu_enabled"):
        return None
    counter = sampling_cfg.get("gpu_counter")
    if not counter:
        return None
    gpu = GpuEngineSampler(str(counter), interval_s=max(1, int(round(float(sampling_cfg.get("interval_s", 1))))))
    try:
        gpu.start(out_csv)
        return gpu
    except OSError:
        return None


def _parse_gpu_csv(csv_path: Path) -> dict | None:
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return None
    totals: list[float] = []
    engine_cols = 0
    try:
        with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header or len(header) < 2:
                return None
            engine_cols = len(header) - 1
            for row in reader:
                if len(row) < 2:
                    continue
                vals: list[float] = []
                for cell in row[1:]:
                    txt = (cell or "").strip()
                    if not txt:
                        continue
                    try:
                        v = float(txt)
                    except ValueError:
                        continue
                    if v >= 0.0:
                        vals.append(v)
                if vals:
                    totals.append(sum(vals))
    except OSError:
        return None
    if not totals:
        return None
    return {
        "n": len(totals),
        "engine_columns": engine_cols,
        "gpu_util_mean_pct": round(sum(totals) / len(totals), 2),
        "gpu_util_peak_pct": round(max(totals), 2),
    }


def _sample_path(ctx: ScenarioContext, default: str) -> Path:
    from orca_perf.core.samples import sample_or_path
    p = ctx.params.get("model") or ctx.params.get("sample")
    return sample_or_path(p or default)


class S5Idle(Scenario):
    scenario_id = "S5_IDLE"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s = ctx.settings
        duration = float(ctx.params.get("duration_s", 600))   # 方案：静置 10 分钟
        lr = dapp.launch(s.exe_path, s.process_names)
        sampler = None
        gpu_sampler = None
        gpu_csv = ctx.store.dir / "gpu_samples.csv"
        try:
            time.sleep(20)                                    # 启动后沉降
            t0 = time.perf_counter()
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"idle {duration}s"))
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            gpu_sampler = _start_gpu_sampler(s, gpu_csv)
            time.sleep(duration)
            samples = sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            summary = summarize_samples(samples)
            # 稳态取后半段（剔除启动残留）
            half = samples[len(samples) // 2:] if samples else []
            steady = summarize_samples(half)
            metrics = {
                "duration_s": duration,
                "sampling": summary,
                "steady_state": steady,
            }
            gpu_summary = _parse_gpu_csv(gpu_csv)
            if gpu_summary:
                metrics["gpu_sampling"] = gpu_summary
            return ScenarioResult(ok=True, duration_ms=duration * 1000, metrics=metrics)
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            if sampler:
                sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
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
        gpu_sampler = None
        gpu_csv = ctx.store.dir / "gpu_samples.csv"
        try:
            dapp.load_model(lr.pid, sample, via="import")
            time.sleep(1.5)
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            gpu_sampler = _start_gpu_sampler(s, gpu_csv)
            t0 = time.perf_counter()
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"render {duration}s"))
            dapp.rotate_viewport(lr.pid, seconds=duration)
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            samples = sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            metrics = {
                "duration_s": duration,
                "sampling": summarize_samples(samples),
                "note": "渲染负载；GPU 利用率口径见 6.3",
            }
            gpu_summary = _parse_gpu_csv(gpu_csv)
            if gpu_summary:
                metrics["gpu_sampling"] = gpu_summary
            return ScenarioResult(ok=True, duration_ms=duration * 1000, metrics=metrics)
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            if sampler:
                sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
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
        gpu_sampler = None
        gpu_csv = ctx.store.dir / "gpu_samples.csv"
        try:
            dapp.load_model(lr.pid, sample, via="import")
            sampler = ProcessSampler([lr.pid], s.sampling["interval_s"])
            sampler.start()
            gpu_sampler = _start_gpu_sampler(s, gpu_csv)
            r = dapp.slice_plate(lr.pid, timeout_s=int(ctx.params.get("slice_timeout_s", 900)))
            t0, t_end = r["t_start"], r["t_end"]
            ctx.store.append_event(TimingEvent("start", t0, time.time(),
                                               detail=f"compute {sample.name}"))
            ctx.store.append_event(TimingEvent("end", t_end, time.time(),
                                               detail=r.get("evidence", "win32_action_btn_enabled")))
            samples = sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
            sampler.save(ctx.store.dir / "samples.csv")
            metrics = {
                "sampling": summarize_samples(samples),
                "sample": sample.name,
                "end_evidence": r.get("evidence", "win32_action_btn_enabled"),
            }
            gpu_summary = _parse_gpu_csv(gpu_csv)
            if gpu_summary:
                metrics["gpu_sampling"] = gpu_summary
            return ScenarioResult(ok=True, duration_ms=round((t_end - t0) * 1000, 1), metrics=metrics)
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e))
        finally:
            if sampler:
                sampler.stop()
            if gpu_sampler:
                gpu_sampler.stop()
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
                        r = dapp.slice_plate(lr.pid, timeout_s=int(ctx.params.get("slice_timeout_s", 900)))
                        dur = (r["t_end"] - r["t_start"]) * 1000
                        samples = sampler.stop()
                        results.append({
                            "tier_pct": pct,
                            "gradient_record": rec.__dict__ if rec else None,
                            "launch_ms": round(t_launch, 1) if t_launch else None,
                            "slice_ms": round(dur, 1),
                            "end_evidence": r.get("evidence", "win32_action_btn_enabled"),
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
                    r = dapp.slice_plate(lr.pid, timeout_s=int(ctx.params.get("slice_timeout_s", 900)))
                    dur = (r["t_end"] - r["t_start"]) * 1000
                    results.append({"cores": cores, "affinity": applied,
                                    "slice_ms": round(dur, 1),
                                    "end_evidence": r.get("evidence", "win32_action_btn_enabled")})
                finally:
                    dapp.quit_orca(lr.pid, graceful_s=20)
            ctx.store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            return ScenarioResult(ok=True, metrics={"configs": results})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), metrics={"configs": results})
