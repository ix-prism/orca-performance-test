"""S7 渲染帧率场景 —— 方案 5.8（PresentMon 采样，应用提交帧率口径）。

流程：启动 → 导入 M3 → 驱动视口匀速旋转 N 秒（rotate_viewport），同期用
PresentMon CLI 抓取 Present 事件 → 解析 MsBetweenPresents → 中位数 FPS。
工具缺失/解析失败时给出明确指引并将 CSV 留档（数据可信：不伪造替代指标）。

四要素（yaml S7_FPS）：start=旋转开始；end=旋转结束+采样完成；超时=600s。
"""
from __future__ import annotations

import csv
import statistics
import subprocess
import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


def _find_presentmon(cfg: dict) -> str | None:
    exe = (cfg or {}).get("presentmon_exe", "")
    if exe and Path(exe).exists():
        return exe
    import shutil
    return shutil.which("presentmon")


def _run_presentmon(exe: str, out_csv: Path, seconds: float) -> subprocess.Popen:
    """尝试 PresentMon v2 参数，失败回退 v1 参数。"""
    base = [exe, "--process_name", "snapmaker-orca.exe",
            "--output_file", str(out_csv),
            "--terminate_after_timed"]
    try:
        p = subprocess.Popen([*base, str(int(seconds))],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.8)
        if p.poll() is None:
            return p
    except Exception:
        pass
    return subprocess.Popen([exe, "-process_name", "snapmaker-orca.exe",
                             "-output_file", str(out_csv),
                             "-terminate_after_timed", str(int(seconds))],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _parse_fps(csv_path: Path) -> dict:
    """解析 PresentMon CSV：MsBetweenPresents → 中位/均值 FPS。"""
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RuntimeError("PresentMon CSV 为空")
    col = next((k for k in rows[0] if "MsBetweenPresents" in k), None)
    if col is None:
        raise RuntimeError(f"CSV 中未找到 MsBetweenPresents 列（列: {list(rows[0])[:6]}…）")
    vals = []
    for r in rows:
        try:
            ms = float(r[col])
            if ms > 0:
                vals.append(ms)
        except (ValueError, TypeError):
            continue
    if len(vals) < 10:
        raise RuntimeError(f"有效帧数过少（{len(vals)}）")
    median_ms = statistics.median(vals)
    p90_ms = sorted(vals)[int(len(vals) * 0.9)]
    return {
        "frames": len(vals),
        "median_ms": round(median_ms, 2),
        "p90_ms": round(p90_ms, 2),
        "median_fps": round(1000.0 / median_ms, 1),
        "fps_1pct_low": round(1000.0 / p90_ms, 1),
    }


class S7Fps(Scenario):
    scenario_id = "S7_FPS"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, s = ctx.store, ctx.settings
        seconds = float(ctx.params.get("seconds", 15))
        m3 = ctx.params.get("sample")
        sample = Path(m3).resolve() if m3 else (Path(__file__).resolve().parents[3] /
                                                "cases/models/M3/M3_big.3mf").resolve()
        presentmon = _find_presentmon(s.ui.get("selectors", {}))
        if presentmon is None:
            return ScenarioResult(
                ok=False,
                failure=("未找到 PresentMon（settings.ui.selectors.presentmon_exe 或 PATH）。"
                         "安装：winget install --id Intel.PresentMon 或官方发布页下载；"
                         "安装后重跑本场景（帧率为外部工具口径，不以其他指标替代）。"))
        lr = dapp.launch(s.exe_path, s.process_names)
        pid = lr.pid
        csv_path = store.dir / "presentmon.csv"
        try:
            dapp.load_model(pid, sample, via="import")
            time.sleep(1.5)                          # 场景稳定后再旋转
            p = _run_presentmon(presentmon, csv_path, seconds)
            t_start = time.perf_counter()
            store.append_event(TimingEvent("start", t_start, time.time(),
                                           detail=f"rotate {seconds}s"))
            dapp.rotate_viewport(pid, seconds=seconds)
            try:
                p.wait(timeout=seconds + 30)
            finally:
                if p.poll() is None:
                    p.terminate()
            t_end = time.perf_counter()
            store.append_event(TimingEvent("end", t_end, time.time()))
            fps = _parse_fps(csv_path)
            return ScenarioResult(
                ok=True, duration_ms=round((t_end - t_start) * 1000, 1),
                metrics={"presentmon": "application-present (MsBetweenPresents)",
                         **fps, "csv": str(csv_path)})
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e),
                                  metrics={"csv": str(csv_path) if csv_path.exists() else ""})
        finally:
            try:
                dapp.quit_orca(pid, graceful_s=30)
            except Exception:
                pass
