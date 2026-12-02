"""1Hz 资源采样 —— 监控层（方案 6.2 / 口径见 5.1）。

口径（与方案一致，报告中必须注明）：
- CPU%：100% = 单逻辑核，多核可超 100%（另记整机归一占比）；
- 内存：主口径 Private Bytes（psutil memory_info().private = PrivateUsage，规范要求），
  工作集（rss）另列备查，不能互相替代；
- 曲线上的最大值为「采样峰值」（非真峰值）；
- 线程/句柄用于泄漏检测（持续上升不回落即泄漏证据）；
- 多开场景按 PID 归属采样（S5 attribution: per_instance_pid）；
- GPU：typeperf 采集 GPU Engine 计数器（核显口径，含共享显存另录）。
"""
from __future__ import annotations

import csv
import json
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil


@dataclass
class Sample:
    t: float              # epoch 秒
    cpu_pct: float        # 进程合计（100%=单核）
    cpu_norm_pct: float   # 整机归一（除以逻辑核数）
    ws_mb: float          # 工作集
    private_mb: float     # Private Bytes（规范内存口径）
    threads: int
    handles: int
    read_mb_s: float      # 磁盘读速率（进程级差分）
    write_mb_s: float


class ProcessSampler:
    """对一组 PID（主进程+子进程，或多开实例）按固定频率采样，落 jsonl/csv。"""

    def __init__(self, pids: list[int], interval_s: float = 1.0):
        self.pids = list(pids)
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.samples: list[Sample] = []
        self._last_io: dict[int, tuple[float, int, int]] = {}
        self._proc_cache: dict[int, "psutil.Process"] = {}   # 复用对象使 cpu_percent 增量有效

    # -- 采样核心 ----------------------------------------------------------
    def _effective_pids(self) -> list[int]:
        """主 PID + 递归子进程（WebView2 等子进程的 CPU/内存必须计入口径）。"""
        out: list[int] = []
        for pid in self.pids:
            try:
                p = psutil.Process(pid)
                out.append(pid)
                out.extend(c.pid for c in p.children(recursive=True))
            except psutil.NoSuchProcess:
                continue
        return sorted(set(out))

    def _sample_once(self) -> Sample | None:
        cpu = 0.0
        ws = private = 0.0
        threads = handles = 0
        read_b = write_b = 0
        now = time.time()
        procs: list[psutil.Process] = []
        for pid in self._effective_pids():
            try:
                p = self._proc_cache.get(pid)
                if p is None:
                    p = psutil.Process(pid)
                    p.cpu_percent(interval=None)          # 预热：本 tick 贡献 0，下次起有效
                    self._proc_cache[pid] = p
                procs.append(p)
            except psutil.NoSuchProcess:
                self._proc_cache.pop(pid, None)
                continue
        for p in procs:
            try:
                with p.oneshot():
                    cpu += p.cpu_percent(interval=None)
                    mi = p.memory_info()
                    ws += mi.rss
                    private += getattr(mi, "private", mi.vms)
                    threads += p.num_threads()
                    handles += p.num_handles() if psutil.WINDOWS else 0
                    io = p.io_counters()
                    read_b += io.read_bytes
                    write_b += io.write_bytes
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        alive = {p.pid for p in procs}
        for pid in [k for k in self._proc_cache if k not in alive]:
            self._proc_cache.pop(pid, None)
        if not procs:
            return None
        # 磁盘速率差分（相对上次）
        prev = self._last_io.get("total")
        self._last_io["total"] = (now, read_b, write_b)
        dt = now - prev[0] if prev else self.interval_s
        read_mb_s = max(0.0, (read_b - prev[1]) / 1024 / 1024 / dt) if prev else 0.0
        write_mb_s = max(0.0, (write_b - prev[2]) / 1024 / 1024 / dt) if prev else 0.0
        ncpu = psutil.cpu_count() or 1
        return Sample(
            t=now, cpu_pct=round(cpu, 2), cpu_norm_pct=round(cpu / ncpu, 2),
            ws_mb=round(ws / 1024 / 1024, 1), private_mb=round(private / 1024 / 1024, 1),
            threads=threads, handles=handles,
            read_mb_s=round(read_mb_s, 2), write_mb_s=round(write_mb_s, 2),
        )

    def _loop(self) -> None:
        # 预热 cpu_percent 并写入 _proc_cache（避免首拍全 0%）
        for pid in self._effective_pids():
            try:
                p = psutil.Process(pid)
                p.cpu_percent(interval=None)
                self._proc_cache[pid] = p
            except psutil.NoSuchProcess:
                pass
        while not self._stop.is_set():
            s = self._sample_once()
            if s:
                self.samples.append(s)
            self._stop.wait(self.interval_s)

    # -- 对外接口 ----------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> list[Sample]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.interval_s * 3)
        return self.samples

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(asdict(self.samples[0]).keys()) if self.samples
                               else ["t"])
            w.writeheader()
            for s in self.samples:
                w.writerow(asdict(s))


class GpuEngineSampler:
    """GPU 利用率（typeperf，核显口径）。独立进程采集，写 csv，结束即停。

    注意：GPU Engine 计数器为各引擎分项，汇总口径（取和/过滤 3D 引擎）
    在报告中注明；核显共享显存另行由系统计数器记录。
    """

    def __init__(self, counter: str, interval_s: int = 1):
        self.counter = counter
        self.interval_s = interval_s
        self._proc: subprocess.Popen | None = None

    def start(self, out_csv: Path) -> None:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        self._proc = subprocess.Popen(
            ["typeperf", self.counter, "-si", str(self.interval_s),
             "-o", str(out_csv), "-f", "csv"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()


def summarize_samples(samples: list[Sample]) -> dict:
    """曲线汇总：报「采样峰值」与均值（口径注明），供 S5/报告层使用。"""
    if not samples:
        return {}
    def peak(key): return max(getattr(s, key) for s in samples)
    def mean(key): return sum(getattr(s, key) for s in samples) / len(samples)
    return {
        "n": len(samples),
        "cpu_peak_pct": peak("cpu_pct"), "cpu_mean_pct": round(mean("cpu_pct"), 2),
        "private_peak_mb": peak("private_mb"), "private_mean_mb": round(mean("private_mb"), 1),
        "ws_peak_mb": peak("ws_mb"), "ws_mean_mb": round(mean("ws_mb"), 1),
        # 兼容键：分支脚本（run_export_cli / run_gui_baseline_100）读 commit_peak_mb；
        # Windows 上 psutil vms == private，二者同值
        "commit_peak_mb": peak("private_mb"),
        "threads_peak": peak("threads"), "handles_peak": peak("handles"),
        "read_mb_s_peak": peak("read_mb_s"), "write_mb_s_peak": peak("write_mb_s"),
    }


def private_mb(pid: int) -> float | None:
    """主进程 + 子进程 Private Bytes（MB）。"""
    try:
        procs = [psutil.Process(pid)]
        procs += procs[0].children(recursive=True)
    except psutil.NoSuchProcess:
        return None
    total = 0
    for p in procs:
        try:
            mi = p.memory_info()
            total += getattr(mi, "private", mi.vms)
        except psutil.Error:
            pass
    return round(total / 1024 / 1024, 1)


class sampling_window:
    """场景内资源采样（方案 5.3：加载/切片/导出期间 CPU / 内存峰值 + 完成后常驻内存增量）。

    with sampling_window(ctx, pid, settle_s=2): ...  —— 进入时记录 Private Bytes 并启动 1Hz 采样；
    退出（场景已返回、计时已结束）时停止采样、静置 settle_s 后再记一次 Private Bytes，
    汇总写入 metrics.sampling（private_peak_mb / private_before_mb / private_after_mb / resident_delta_mb）。
    """

    def __init__(self, ctx, pid: int, settle_s: float = 0.0):
        self.ctx, self.pid, self.settle_s = ctx, pid, settle_s
        self.sampler: ProcessSampler | None = None
        self.before: float | None = None

    def __enter__(self):
        self.before = private_mb(self.pid)
        self.sampler = ProcessSampler(pids=[self.pid], interval_s=self.ctx.settings.sampling["interval_s"])
        self.sampler.start()
        return self

    def __exit__(self, *exc):
        samples = self.sampler.stop() if self.sampler else []
        if self.settle_s:
            time.sleep(self.settle_s)
        after = private_mb(self.pid)
        summary = summarize_samples(samples) if samples else {}
        if samples:
            self.sampler.save(self.ctx.store.dir / "samples.csv")
        summary.update({"private_before_mb": self.before, "private_after_mb": after,
                        "resident_delta_mb": round(after - self.before, 1)
                        if after is not None and self.before is not None else None,
                        "settle_s": self.settle_s})
        self.ctx.params.setdefault("_late_metrics", {})["sampling"] = summary
        return False
