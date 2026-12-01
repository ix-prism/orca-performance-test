"""S1 启动速度场景 —— 冷/热/带文件三变体，双里程碑计时（方案 5.2）。

主口径与 orca-misc《启动项测试》一致：ORCA_STARTUP_PROFILE=1，T_show / T_ready =
日志锚点（main frame firstly shown / finished post_init）微秒时间戳 − 进程 StartTime。
UIA 窗口可见/可交互里程碑保留为对照（含轮询粒度与 UIA 开销，不作门槛）。

采样在场景内启停（计时窗口与测量分离原则）：启动成功即开始 1Hz 采样，
退出前停止并把汇总放入 metrics（引擎负责落盘）。
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

import psutil

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


def _log_milestones(pid: int, datadir: str | None, timeout_s: float = 60) -> dict:
    """等到日志出现 finished post_init（或超时），再按规范口径解析 T_show / T_ready。"""
    from orca_perf.parser import logparse

    try:
        create = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return {"error": "进程已退出，取不到 StartTime"}
    log_dir = Path(datadir) / "log" if datadir else Path(os.environ.get("APPDATA", "")) / "Snapmaker_Orca" / "log"
    deadline = time.time() + timeout_s
    log = None
    while time.time() < deadline:
        log = log or logparse.find_log_for_launch(log_dir, datetime.fromtimestamp(create))
        if log and logparse.ANCHOR_READY in log.read_text(encoding="utf-8", errors="replace"):
            break
        time.sleep(0.5)
    if log is None:
        return {"error": f"{log_dir} 下没有本次启动的日志"}
    return logparse.startup_milestones(log, create)


class S1Launch(Scenario):
    scenario_id = "S1"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        s, store, fe = ctx.settings, ctx.store, ctx.four_elements
        with_file: Path | None = ctx.params.get("with_file")
        pid = None
        sampler: ProcessSampler | None = None
        try:
            store.append_event(TimingEvent(
                "start", time.perf_counter(), time.time(),
                detail=f"with_file={with_file}"))
            t0 = time.perf_counter()
            def _start_sampler(new_pid: int) -> None:
                nonlocal pid, sampler
                pid = new_pid
                sampler = ProcessSampler(pids=[new_pid],
                                         interval_s=s.sampling["interval_s"])
                sampler.start()

            saved = os.environ.get("ORCA_STARTUP_PROFILE")
            os.environ["ORCA_STARTUP_PROFILE"] = "1"      # 只作用于本次拉起的实例
            try:
                lr = dapp.launch(
                    s.exe_path, s.process_names,
                    args=[str(with_file)] if with_file else None,
                    title_re=s.ui["selectors"]["main_window_title_re"],
                    visible_timeout_s=fe.timeout_s,
                    on_pid=_start_sampler,
                )
            finally:
                if saved is None:
                    os.environ.pop("ORCA_STARTUP_PROFILE", None)
                else:
                    os.environ["ORCA_STARTUP_PROFILE"] = saved
            pid = lr.pid
            if sampler is None:
                sampler = ProcessSampler(pids=[pid],
                                         interval_s=s.sampling["interval_s"])
                sampler.start()
            if lr.t_visible:
                store.append_event(TimingEvent(
                    "window_visible", lr.t_visible, time.time(), detail=f"pid={pid}"))
            if lr.t_interactive:
                store.append_event(TimingEvent(
                    "window_interactive", lr.t_interactive, time.time()))
            # 注意：显式取差值，绝不用 (a or b or c - t0) 链——or 链会返回绝对时间戳
            t_end = (lr.t_interactive if lr.t_interactive is not None
                     else lr.t_visible if lr.t_visible is not None
                     else time.perf_counter())
            duration_ms = (t_end - t0) * 1000
            # 成功证据（日志启动横幅）在计时窗口外校验——由引擎/解析层处理
            store.append_event(TimingEvent("end", time.perf_counter(), time.time()))
            metrics: dict = {
                "pid": pid,
                # 启动时处理的恢复/登录类弹窗：非空说明上次非优雅退出，S1 数据需审视
                "startup_dialogs": lr.startup_dialogs or [],
                "uia_visible_ms": round((lr.t_visible - t0) * 1000, 1) if lr.t_visible else None,
                "uia_interactive_ms": round(duration_ms, 1),
            }
            ms = _log_milestones(pid, lr.datadir, timeout_s=fe.timeout_s)   # 计时窗口外
            metrics["log_milestones"] = ms
            if "t_ready_ms" not in ms or "t_show_ms" not in ms:
                return ScenarioResult(
                    ok=False, pid=pid, metrics=metrics,
                    failure=("日志里没有启动锚点（main frame firstly shown / finished post_init）："
                             "黄金配置须 log_severity_level=info，执行 run.bat golden 重建后重跑"
                             + (f"；{ms['error']}" if ms.get("error") else "")))
            metrics["timing_source"] = "log_anchor_minus_process_start"
            metrics["t_show_ms"], metrics["t_ready_ms"] = ms["t_show_ms"], ms["t_ready_ms"]
            return ScenarioResult(ok=True, duration_ms=ms["t_ready_ms"], pid=pid, metrics=metrics)
        except Exception as e:  # 四要素超时/启动失败：记失败，不静默重试
            return ScenarioResult(ok=False, failure=str(e), pid=pid)
        finally:
            if sampler is not None:
                samples = sampler.stop()
                if samples:
                    sampler.save(store.dir / "samples.csv")
                    ctx.params.setdefault("_late_metrics", {})["sampling"] = \
                        summarize_samples(samples)
