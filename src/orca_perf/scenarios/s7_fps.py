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
from orca_perf.env.etw_present import EtwPresentCapture
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult


def _find_presentmon(cfg: dict) -> str | None:
    from orca_perf.env import tools
    return tools.find_presentmon(cfg)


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
    from orca_perf.env import tools

    err_path = out_csv.with_suffix(".stderr.txt")
    # 2.x：--terminate_after_timed 才会按时退出；独立 session 名 + stop_existing 防残留会话冲突
    v2 = tools.presentmon_capture_args(exe, out_csv, seconds, pid=pid,
                                       process_name=None if pid else process_name)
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
    denied = "access denied" in low or "administrative" in low
    if denied or code not in (0, None):
        from orca_perf.env import tools
        spec = tools.rights_hint(tools.token_capture_rights())
        if denied:
            hint = ("\n⇒ PresentMon 需要管理员权限或 Performance Log Users 组成员身份"
                    + (f"：{spec}" if spec else "") + "。")
        elif spec:
            hint = "\n⇒ " + spec
    return f"PresentMon 退出码 {code}：{msg or '无 stderr'}{hint}"


MIN_FRAMES = 10


def _choose_frames(metrics: dict, source: str) -> tuple[str | None, str]:
    """选规范帧源。auto：PresentMon 有帧用 PresentMon；PresentMon 缺失或未归因到本进程时用 ETW Present。

    两者同义（应用提交间隔），但基线只能同源比较——所选来源写进 metrics.frames.frame_source。"""
    pm = (metrics.get("presentmon") or {}).get("frames") or 0
    ew = (metrics.get("etw_present") or {}).get("frames") or 0
    if source in ("auto", "presentmon") and pm >= MIN_FRAMES:
        return "presentmon", ""
    if source == "presentmon":
        return None, (f"PresentMon 窗口内仅 {pm} 帧：未归因到被测进程（X99 类显示路径：present 追不到上屏被丢弃）。"
                      "改用 --frame-source etw 或 auto")
    if ew >= MIN_FRAMES:
        why = ("未安装 PresentMon" if "presentmon" not in metrics
               else f"PresentMon 窗口内仅 {pm} 帧（present 未归因到本进程）")
        return "etw_present", ("" if source == "etw" else f"{why}，改用 ETW Present 间隔")
    err = (metrics.get("etw_present") or {}).get("error", "")
    return None, (f"无可用帧源：PresentMon {pm} 帧、ETW Present {ew} 帧{('；' + err) if err else ''}。"
                  "检查采样权限（管理员 / Performance Log Users）与画布是否真的在出帧")


class S7Fps(Scenario):
    """视图操作帧时间：定速真实输入（SendInput）+ PresentMon（规范指标）+ 可选画布 trace（诊断）。

    params：op=rotate|pan|zoom（默认 rotate）；seconds（默认 15）；hz（注入频率，默认 240，
    必须 ≥ 刷新率，否则本轮作废）；sample（模型，默认 M3，缺失时回退 M2）；
    perf_trace=True（需 orca-test-bridge 插装包：设置 ORCA_PERF_TRACE 并把 trace 写进本轮目录）。
    注入达成率 < 90% 目标频率时本轮作废（帧间隔会被输入稀疏支配）。
    """
    scenario_id = "S7_FPS"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        import os
        from orca_perf.driver import input_drive as drive
        from orca_perf.stats import frames as fstats

        store, s = ctx.store, ctx.settings
        seconds = float(ctx.params.get("seconds") or 15)
        op = str(ctx.params.get("op") or "rotate")
        if op not in ("rotate", "pan", "zoom"):
            return ScenarioResult(ok=False, failure=f"未知 op={op}（rotate/pan/zoom）")
        hz = float(ctx.params.get("hz") or 240)   # 所有操作都须 ≥ 刷新率，否则帧间隔 = 输入间隔
        root = Path(__file__).resolve().parents[3]
        # --model 给的是路径（params["model"]）；params["sample"] 可能只是名字（stem）
        from orca_perf.core.samples import sample_or_path
        m3 = ctx.params.get("model") or ctx.params.get("sample")
        if m3 and Path(m3).exists():
            sample = Path(m3).resolve()
        else:
            try:
                sample = sample_or_path(m3 or "M3")        # 方案 5.8：M3 加载后旋转
            except (FileNotFoundError, KeyError):
                sample = sample_or_path("M2")
        presentmon = _find_presentmon(s.ui.get("selectors", {}))

        trace_path = store.dir / "perf_trace.csv"
        want_trace = bool(ctx.params.get("perf_trace"))
        saved_env = {k: os.environ.get(k) for k in ("ORCA_PERF_TRACE", "ORCA_PERF_TRACE_FILE")}
        if want_trace:
            os.environ["ORCA_PERF_TRACE"] = "1"
            os.environ["ORCA_PERF_TRACE_FILE"] = str(trace_path)
        try:
            lr = dapp.launch(s.exe_path, s.process_names)
        finally:
            for k, v in saved_env.items():       # 只影响被测实例，不泄漏到后续场景
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        pid = lr.pid
        csv_path = store.dir / "presentmon.csv"
        err_path = csv_path.with_suffix(".stderr.txt")
        source = str(ctx.params.get("frame_source") or "auto")
        if source not in ("auto", "presentmon", "etw"):
            return ScenarioResult(ok=False, failure=f"未知 frame_source={source}（auto/presentmon/etw）")
        if source == "presentmon" and presentmon is None:
            return ScenarioResult(ok=False, failure="frame_source=presentmon 但未找到 PresentMon（run.bat setup-tools）")
        metrics: dict = {"op": op, "sample": sample.name, "presentmon_exe": presentmon or ""}
        failure = ""
        drv = None
        p = None
        etw: EtwPresentCapture | None = None
        try:
            dapp.load_model(pid, sample, via="import")
            time.sleep(1.5)                          # 场景稳定后再操作
            conn = dapp._connect(pid)
            main = dapp._focus_main(conn)
            r = main.rectangle()
            cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
            refresh = drive.refresh_rate_for_window(int(main.handle))
            metrics["refresh_hz"] = refresh
            points = (drive.rotate_points(cx, cy) if op == "rotate"
                      else [(cx - 220, cy), (cx, cy), (cx + 220, cy)] if op == "pan" else [(cx, cy)])
            blocked = drive.check_input_target(pid, points)
            if blocked:
                raise RuntimeError(blocked)
            if source in ("auto", "etw"):
                etw = EtwPresentCapture(store.dir / "present.etl")
                if not etw.start():
                    metrics["etw_present"] = {"error": etw.error}
                    etw = None
            if presentmon is not None and source in ("auto", "presentmon"):
                p, err_path = _run_presentmon(presentmon, csv_path, seconds + 2, pid=pid)
                if p.poll() is not None:
                    raise RuntimeError(_presentmon_error(p.returncode, err_path))
            t_start = time.perf_counter()
            store.append_event(TimingEvent("start", t_start, time.time(), detail=f"{op} {seconds}s @{hz:g}Hz"))
            if op == "rotate":
                drv = drive.drag_rotate(cx, cy, seconds, hz)
            elif op == "pan":
                drv = drive.drag_pan(cx, cy, seconds, hz)
            else:
                drv = drive.wheel_zoom(cx, cy, seconds, hz)
            t_end = time.perf_counter()
            store.append_event(TimingEvent("end", t_end, time.time()))
            metrics["input"] = drv.to_dict()
            if drv.achieved_hz < 0.9 * hz:
                failure = f"注入达成率不足：{drv.achieved_hz}Hz < 90% × {hz:g}Hz，帧间隔会被输入稀疏支配，本轮作废"
            if refresh and hz < refresh and not failure:
                failure = (f"注入频率 {hz:g}Hz 低于刷新率 {refresh}Hz：按需渲染下帧间隔就是输入间隔，"
                           "超预算占比无意义，本轮作废（提高 --param hz）")
            if etw is not None:
                etw.stop()
                ivs = etw.window_intervals(pid, drv.qpc_start, drv.qpc_end)
                metrics["etw_present"] = {"source": "DxgKrnl Present_Info 间隔（≡MsBetweenPresents）",
                                          **fstats.frame_stats(ivs, refresh), "etl": str(etw.etl)}
            if p is not None:
                try:
                    p.wait(timeout=seconds + 30)
                finally:
                    if p.poll() is None:
                        p.terminate()
                if p.returncode not in (0, None):
                    raise RuntimeError(_presentmon_error(p.returncode, err_path))
                if csv_path.exists():
                    vals, how = fstats.presentmon_window_intervals(csv_path, drv.qpc_start, drv.qpc_end, drv.qpc_freq)
                else:   # 退出码 0 但无 CSV：会话正常、却没有任何归因到本进程的 present
                    vals, how = [], "no_csv"
                metrics["presentmon"] = {"source": "MsBetweenPresents", "window": how,
                                         **fstats.frame_stats(vals, refresh), "csv": str(csv_path)}
            chosen, note = _choose_frames(metrics, source)
            if chosen is None:
                failure = failure or note
            else:
                metrics["frames"] = {"frame_source": chosen, **{k: v for k, v in metrics[chosen].items()
                                                                if k not in ("csv", "etl")}}
                if note:
                    metrics["frames"]["note"] = note
        except Exception as e:
            failure = str(e)
        finally:
            if etw is not None:
                etw.stop()
            try:
                dapp.quit_orca(pid, graceful_s=30)      # 优雅退出会把 trace 尾部刷盘
            except Exception:
                pass

        if want_trace:
            if trace_path.exists() and drv is not None:
                try:
                    tr = fstats.read_perf_trace(trace_path)
                    canvas = None if op == "zoom" else "view3d"
                    metrics["canvas_trace"] = {
                        "note": "诊断分解（插装包），不替代 PresentMon 指标",
                        **fstats.trace_window_stats(tr, drv.qpc_start, drv.qpc_end, metrics.get("refresh_hz"), canvas),
                        "file": str(trace_path),
                    }
                except Exception as e:
                    metrics["canvas_trace"] = {"error": str(e)}
            else:
                metrics["canvas_trace"] = {"error": "未生成 trace 文件（被测包不是带 PerfTrace 的插装包？）"}

        if failure:
            return ScenarioResult(ok=False, failure=failure, metrics=metrics)
        dur = round((drv.qpc_end - drv.qpc_start) * 1000.0 / drv.qpc_freq, 1)
        return ScenarioResult(ok=True, duration_ms=dur, metrics=metrics)
