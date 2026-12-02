"""S7 渲染帧率场景 —— 方案 5.8（PresentMon 采样，应用提交帧率口径）。

流程：启动 → 导入 M3 → 驱动视口匀速旋转 N 秒（rotate_viewport），同期用
PresentMon CLI 抓取 Present 事件 → 解析 MsBetweenPresents → 中位数 FPS。
工具缺失/解析失败时给出明确指引并将 CSV/stderr 留档（数据可信：不伪造替代指标）。

CLI 兼容：PresentMon 2.x（`--timed N --v1_metrics --no_console_stats`）优先，
启动即退出时回退 1.x 语法（`-timed N -terminate_after_timed`）。
权限：2.x 需要管理员或 Performance Log Users 组；access denied 原样入 failure。

四要素（yaml S7_FPS）：start=旋转开始；end=旋转结束+采样完成；超时=600s。
"""
from __future__ import annotations

import csv
import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


def _find_presentmon(cfg: dict) -> str | None:
    exe = os.path.expandvars((cfg or {}).get("presentmon_exe", "") or "")
    if exe and Path(exe).exists():
        return exe
    found = shutil.which("presentmon")
    if found:
        return found
    # winget 已装但当前 shell 环境块未刷新：扫包目录兜底
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    hit = next(iter(base.glob("Intel.PresentMon.Console_*/presentmon.exe")), None) \
        if base.exists() else None
    return str(hit) if hit else None


def _read_err(err_path: Path) -> str:
    """读取 PresentMon stderr。2.x 控制台输出为 UTF-16LE（无 BOM），需按特征识别。"""
    try:
        raw = err_path.read_bytes()
    except OSError:
        return ""
    sample = raw[:200]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    elif sample[1::2].count(0) >= max(1, len(sample[1::2]) // 2):
        text = raw.decode("utf-16-le", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    return text.strip()[-800:]


def _run_presentmon(exe: str, out_csv: Path, seconds: float,
                    pid: int | None = None,
                    process_name: str = "snapmaker-orca.exe") -> tuple[subprocess.Popen, Path]:
    """启动 PresentMon 采样。返回 (进程, stderr 文件路径)。

    PresentMon 2.x 优先；若 1s 内即退出且 stderr 显示参数不识别（老 1.x 工具），
    改用 1.x 语法重试。优先按 PID 锁定被测实例（免多实例/进程名大小写问题）。
    """
    err_path = out_csv.with_suffix(".stderr.txt")
    target = ["--process_id", str(pid)] if pid else ["--process_name", process_name]
    v2 = [exe, *target, "--output_file", str(out_csv), "--v1_metrics",
          "--timed", str(int(seconds)), "--no_console_stats"]
    with open(err_path, "wb") as f:
        p = subprocess.Popen(v2, stdout=subprocess.DEVNULL, stderr=f)
    time.sleep(1.0)
    if p.poll() is None:
        return p, err_path
    if "unrecognized" not in _read_err(err_path).lower():
        return p, err_path           # 权限/其他错误：保留首轮 stderr，交给上层报明
    target = ["-process_id", str(pid)] if pid else ["-process_name", process_name]
    v1 = [exe, *target, "-output_file", str(out_csv),
          "-timed", str(int(seconds)), "-terminate_after_timed"]
    with open(err_path, "wb") as f:
        p = subprocess.Popen(v1, stdout=subprocess.DEVNULL, stderr=f)
    time.sleep(1.0)
    return p, err_path


def _parse_fps(csv_path: Path, refresh_hz: float = 60.0) -> dict:
    """解析 PresentMon CSV：MsBetweenPresents → 中位/P90/P95/P99/超预算帧占比。

    列名大小写不敏感，兼容 1.x `MsBetweenPresents` 与 2.x `msBetweenPresents`。
    """
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RuntimeError("PresentMon CSV 为空")
    col = next((k for k in rows[0] if "msbetweenpresents" in k.lower()), None)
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
    vals_sorted = sorted(vals)
    n = len(vals_sorted)
    median_ms = statistics.median(vals_sorted)
    p90_ms = vals_sorted[min(n - 1, int(n * 0.9))]
    p95_ms = vals_sorted[min(n - 1, max(0, int(__import__("math").ceil(0.95 * n)) - 1))]
    p99_ms = vals_sorted[min(n - 1, int(n * 0.99))]
    budget_ms = 1000.0 / (refresh_hz or 60.0)
    over_budget_pct = sum(1 for v in vals_sorted if v > budget_ms) / n * 100.0
    return {
        "frames": n,
        "median_ms": round(median_ms, 2),
        "p90_ms": round(p90_ms, 2),
        "p95_ms": round(p95_ms, 2),
        "p99_ms": round(p99_ms, 2),
        "refresh_hz": round(refresh_hz, 1),
        "frame_budget_ms": round(budget_ms, 2),
        "over_budget_pct": round(over_budget_pct, 2),
        "median_fps": round(1000.0 / median_ms, 1),
        "fps_1pct_low": round(1000.0 / p99_ms, 1),
    }


def _presentmon_error(code: int | None, err_path: Path) -> str:
    msg = _read_err(err_path)
    hint = ""
    low = msg.lower()
    if "access denied" in low or "administrative" in low:
        hint = ("\n⇒ PresentMon 需要管理员权限或 Performance Log Users 组成员身份："
                "请以管理员身份运行 run.bat，或用管理员把当前用户加入该组后重新登录。")
    return f"PresentMon 退出码 {code}：{msg or '无 stderr'}{hint}"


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
                         "安装：winget install --id Intel.PresentMon.Console 或官方发布页下载；"
                         "安装后重跑本场景（帧率为外部工具口径，不以其他指标替代）。"))
        lr = dapp.launch(s.exe_path, s.process_names)
        pid = lr.pid
        csv_path = store.dir / "presentmon.csv"
        err_path = csv_path.with_suffix(".stderr.txt")
        try:
            dapp.load_model(pid, sample, via="import")
            time.sleep(1.5)                          # 场景稳定后再旋转
            p, err_path = _run_presentmon(presentmon, csv_path, seconds, pid=pid)
            if p.poll() is not None:                 # 采样器起不来：不旋转，直接报明
                raise RuntimeError(_presentmon_error(p.returncode, err_path))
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
            if p.returncode not in (0, None):
                raise RuntimeError(_presentmon_error(p.returncode, err_path))
            fps = _parse_fps(csv_path)
            return ScenarioResult(
                ok=True, duration_ms=round((t_end - t_start) * 1000, 1),
                metrics={"presentmon": "application-present (MsBetweenPresents)",
                         **fps, "csv": str(csv_path)})
        except Exception as e:
            return ScenarioResult(
                ok=False, failure=str(e),
                metrics={"csv": str(csv_path) if csv_path.exists() else "",
                         "stderr": str(err_path) if err_path.exists() else ""})
        finally:
            try:
                dapp.quit_orca(pid, graceful_s=30)
            except Exception:
                pass
