# -*- coding: utf-8 -*-
"""Snapmaker Orca 全量 100 模型真实 GUI 性能基线测试（纯 Win32 HWND + PrintWindow 驱动）。

严格遵循《Snapmaker Orca 性能测试方案（Windows 基线建设）》：
1. S1 热启动基线：1 次预热 + n=5 正式热启动（双里程碑可见/可交互 + 启动期资源峰值）。
2. 100 模型全量 GUI 全链（每模型全新实例、严格单实例串行）：
   - S2：GUI「文件 -> 打开项目」加载（独立计时 + 弹窗识别/早停）
   - 预设核验：63 个原生 U1 原样直测；36 个 Bambu 在隔离桌面不可切下拉时仅替换临时副本的
     Metadata/project_settings.config 为展平 U1 0.20mm Standard 后送入真实 GUI 测量并标注 u1_normalized
   - S3：GUI Win32 点击「切片单盘」+ 50ms IsWindowEnabled 状态机判定
   - S4：GUI 打印左侧下拉 ->「导出G-code文件」->「G-code文件另存为」-> 纯 *.gcode 写入完成 + 刀路校验
   - 优雅退出（WM_CLOSE -> 放弃保存确认 -> 自然退出），防下次弹「恢复」污染基线
3. 资源监控（ProcessSampler 含递归子进程）：全程及 S2/S3/S4 分阶段 Private Bytes（主内存口径）、
   Working Set、Commit、CPU%、线程/句柄数、磁盘 IO 峰值。
4. 支持 --resume 断点续跑（.s1.json + .checkpoint.jsonl）并产出 CSV / JSON / MD / 自包含 HTML。
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import ctypes.wintypes as wt
import html
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil
import winocr
from PIL import Image
from pywinauto import Application

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(SCRIPTS_DIR))

from orca_perf.config import case_path, get_export_cases, get_settings  # noqa: E402
from orca_perf.driver.signals import wait_file_write_complete  # noqa: E402
from orca_perf.monitor.sampler import ProcessSampler, Sample, summarize_samples  # noqa: E402
from orca_perf.core import project_norm as pn  # noqa: E402
from orca_perf.parser import gcode_check  # noqa: E402
from run_export_cli import (  # noqa: E402
    DEFAULT_EXE,
    _collect_meta,
    _percentile,
    _printer_group,
    _size_bucket,
    _stat_block,
    build_u1_project_settings,
    make_u1_normalized_3mf,
)

# 纯 Win32 GUI 驱动与引擎共用一份实现（orca_perf.driver.win32gui）
from orca_perf.driver import win32gui as g  # noqa: E402

u32 = g.u32

GUI_CSV_FIELDS = [
    "id",
    "file",
    "sha256",
    "printer",
    "plates",
    "model_mb",
    "ok",
    "fail_stage",
    "config_mode",
    "preset_check",
    "post_process_blanked",
    "effective_printer",
    "effective_process",
    "exit_method",
    "s2_load_s",
    "s2_evidence",
    "s3_slice_s",
    "s3_evidence",
    "s4_export_s",
    "export_mb_s",
    "total_s2_s4_s",
    "cpu_peak_pct",
    "cpu_mean_pct",
    "private_peak_mb",
    "private_mean_mb",
    "idle_private_mb",
    "post_load_private_mb",
    "s2_private_peak_mb",
    "s3_private_peak_mb",
    "s4_private_peak_mb",
    "ws_peak_mb",
    "commit_peak_mb",
    "threads_peak",
    "handles_peak",
    "read_mb_s_peak",
    "write_mb_s_peak",
    "gcode_mb",
    "motion_segments",
    "has_end_mark",
    "dialogs",
    "reason",
]

def is_isolated_desktop() -> bool:
    return int(u32.GetForegroundWindow()) == 0


def kill_all_orca(process_names: list[str] | None = None) -> None:
    names = {n.lower() for n in (process_names or ["snapmaker-orca.exe", "Snapmaker_Orca.exe"])}
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info.get("name") or "").lower() in names:
                p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


safe_windows = g.safe_windows
safe_descendants = g.safe_descendants
send_click = g.send_click
send_click_center = g.send_click_center
post_click = g.post_click
post_click_center = g.post_click_center
grab_hwnd = g.grab_hwnd
ocr_image = g.ocr_image
_read_dialog_body = g.read_dialog_body
_find_main_window = g.find_main_window
_find_win32_ctrl = g.find_ctrl
_find_action_and_opt = g.find_action_and_opt
_click_dialog_btn = g.click_dialog_btn
_scan_and_handle_dialogs = g.scan_dialogs
_read_effective_presets = g.read_effective_presets


def quit_orca_graceful(pid: int, conn, graceful_s: float = 25.0) -> str:
    try:
        p = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return "graceful"

    main_w = _find_main_window(conn) if conn else None
    if main_w is not None:
        try:
            main_w.close()
        except Exception:
            pass

    deadline = time.perf_counter() + graceful_s
    while time.perf_counter() < deadline:
        try:
            if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                return "graceful"
        except psutil.NoSuchProcess:
            return "graceful"
        if conn:
            for w in safe_windows(conn):
                try:
                    t = (w.window_text() or "").strip()
                    if w.is_visible() and (any(k in t for k in ("保存", "Save", "放弃", "恢复", "提示")) or w.class_name() == "#32770"):
                        if not _click_dialog_btn(w, ("不保存", "放弃", "Don't Save", "否", "No", "确定", "确认", "OK")):
                            w.close()
                except Exception:
                    continue
        time.sleep(0.35)

    try:
        p.terminate()
        p.wait(timeout=5)
        return "terminated"
    except psutil.NoSuchProcess:
        return "graceful"
    except (psutil.TimeoutExpired, Exception):
        pass

    for child in p.children(recursive=True):
        try:
            child.kill()
        except Exception:
            pass
    try:
        p.kill()
        p.wait(timeout=5)
    except Exception:
        pass
    return "killed"


def _connect_and_wait_main(pid: int, startup_dialogs: list[str], timeout_s: float = 90.0) -> tuple[Any, Any, float | None, float | None]:
    t_vis = t_int = None
    conn = None
    main_w = None
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            conn = Application(backend="win32").connect(process=pid, timeout=2)
            for w in safe_windows(conn):
                try:
                    t = (w.window_text() or "").strip()
                    if "恢复" in t and w.is_visible():
                        clicked = _click_dialog_btn(w, ("否", "No", "不恢复"))
                        if clicked:
                            startup_dialogs.append(f"恢复->{clicked}")
                except Exception:
                    continue
            main_w = _find_main_window(conn)
            if main_w is not None and main_w.is_visible():
                if t_vis is None:
                    t_vis = time.perf_counter()
                prep = _find_win32_ctrl(main_w, "准备")
                if prep is not None and prep.is_visible() and bool(u32.IsWindowEnabled(prep.handle)):
                    # 确保没有未关闭的恢复弹窗阻塞
                    if not any("恢复" in (w.window_text() or "") and w.is_visible() for w in safe_windows(conn)):
                        t_int = time.perf_counter()
                        return conn, main_w, t_vis, t_int
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"{timeout_s}s 内主窗口未进入可交互状态 (startup_dialogs={startup_dialogs})")


def run_s1_suite(exe: str, process_names: list[str], runs: int) -> dict[str, Any]:
    """执行 1 次预热 + n 次热启动基线（记录可见与可交互双里程碑 + 资源峰值）。"""
    if runs <= 0:
        return {"n": 0, "runs": [], "warmup": None}

    def _one(tag: str) -> dict[str, Any]:
        kill_all_orca(process_names)
        time.sleep(1.0)
        startup_dialogs: list[str] = []
        t0 = time.perf_counter()
        proc = subprocess.Popen([exe])
        sampler = ProcessSampler([proc.pid], interval_s=0.25)
        sampler.start()
        conn = None
        exit_method = "unknown"
        ok = False
        reason = ""
        vis_s = int_s = 0.0
        try:
            conn, _mw, t_vis, t_int = _connect_and_wait_main(proc.pid, startup_dialogs, timeout_s=120.0)
            vis_s = round((t_vis - t0), 2) if t_vis else 0.0
            int_s = round((t_int - t0), 2) if t_int else 0.0
            ok = (len(startup_dialogs) == 0)
            if startup_dialogs:
                reason = f"启动被弹窗阻塞: {startup_dialogs}"
        except Exception as exc:
            reason = str(exc)
        finally:
            samples = sampler.stop()
            exit_method = quit_orca_graceful(proc.pid, conn)
            time.sleep(1.5)

        sm = summarize_samples(samples)
        return {
            "label": tag,
            "ok": ok,
            "visible_s": vis_s,
            "interactive_s": int_s,
            "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
            "private_peak_mb": sm.get("private_peak_mb", 0.0),
            "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
            "startup_dialogs": startup_dialogs,
            "exit_method": exit_method,
            "reason": reason,
        }

    print("[S1] 执行 1 次预热启动（不计入基线统计）...", flush=True)
    warmup = _one("warmup")
    print(f"    -> warmup ok={warmup['ok']} interactive={warmup['interactive_s']}s exit={warmup['exit_method']}", flush=True)

    run_rows: list[dict[str, Any]] = []
    for i in range(1, runs + 1):
        print(f"[S1] 热启动正式采样 {i}/{runs} ...", flush=True)
        r = _one(f"hot_{i}")
        run_rows.append(r)
        print(
            f"    -> visible={r['visible_s']}s | interactive={r['interactive_s']}s | "
            f"Priv={r['private_peak_mb']}MB | exit={r['exit_method']} {r['reason']}",
            flush=True,
        )

    valid = [r for r in run_rows if r["ok"]]
    vis_vals = [r["visible_s"] for r in valid]
    int_vals = [r["interactive_s"] for r in valid]
    priv_vals = [r["private_peak_mb"] for r in valid]
    cv_int = round((statistics.stdev(int_vals) / statistics.mean(int_vals) * 100.0), 2) if len(int_vals) >= 2 and statistics.mean(int_vals) > 0 else 0.0
    return {
        "n": len(run_rows),
        "valid_n": len(valid),
        "warmup": warmup,
        "visible_s": _stat_block(vis_vals, 2),
        "interactive_s": {**_stat_block(int_vals, 2), "cv_pct": cv_int},
        "private_peak_mb": _stat_block(priv_vals, 1),
        "runs": run_rows,
    }


def _slice_samples_peak(samples: list[Sample], t_start: float, t_end: float) -> float:
    sub = [s.private_mb for s in samples if t_start <= s.t <= t_end]
    if not sub:
        sub = [s.private_mb for s in samples if (t_start - 0.6) <= s.t <= (t_end + 0.6)]
    return round(max(sub), 1) if sub else 0.0


def _run_single_gui_attempt(
    exe: str,
    process_names: list[str],
    case: dict[str, Any],
    input_model: Path,
    case_out: Path,
    config_mode: str,
    load_timeout_s: int,
    slice_timeout_s: int,
    export_timeout_s: int,
    cached_file_xy: list[tuple[int, int]],   # 保留签名兼容；「文件」坐标缓存已移入 win32gui
    keep_gcode: bool,
) -> dict[str, Any]:
    kill_all_orca(process_names)
    time.sleep(0.6)

    dialogs_log: list[str] = []
    t0_launch = time.perf_counter()
    proc = subprocess.Popen([exe])
    sampler = ProcessSampler([proc.pid], interval_s=0.5)
    sampler.start()

    conn = None
    fail_stage = ""
    reason = ""
    exit_method = "unknown"
    s2_s = s3_s = s4_s = 0.0
    s2_evidence = s3_evidence = ""
    effective_printer = effective_process = ""
    idle_priv = post_load_priv = 0.0
    t_s2_e0 = t_s2_e1 = t_s3_e0 = t_s3_e1 = t_s4_e0 = t_s4_e1 = 0.0
    chk = None
    preset_check = ""
    native_slice_disabled = False

    def _alive() -> bool:
        return proc.poll() is None

    def _epoch(t_perf: float) -> float:          # perf_counter → epoch（采样序列按 epoch 切片）
        return time.time() - (time.perf_counter() - t_perf)

    try:
        conn, main_w, _tv, _ti = _connect_and_wait_main(proc.pid, dialogs_log, timeout_s=90.0)
        idle_priv = sampler.samples[-1].private_mb if sampler.samples else 0.0

        # ---- S2：GUI 打开项目（win32gui.open_project：文件菜单 → 点「打开」计时 → 控件状态机终点）----
        r2 = g.open_project(conn, main_w, proc.pid, input_model, load_timeout_s, _alive)
        dialogs_log.extend(r2["project_dialogs"])
        s2_s = round(r2["t_end"] - r2["t_start"], 2)
        s2_evidence = r2["evidence"]
        t_s2_e0, t_s2_e1 = _epoch(r2["t_start"]), _epoch(r2["t_end"])
        effective_printer, effective_process = r2["printer"], r2["process"]
        post_load_priv = sampler.samples[-1].private_mb if sampler.samples else 0.0

        # ---- S3：切片单盘（win32gui.slice_plate：主按钮可用 + 切片按钮禁用）----
        try:
            r3 = g.slice_plate(conn, main_w, slice_timeout_s, _alive)
        except g.GuiStepError as e3:
            if e3.stage == "S3_precheck" and "切片单盘" in str(e3):
                native_slice_disabled = True   # 多为未切换的第三方机型 → 上层用 U1 标准化副本重试
            raise
        dialogs_log.extend(r3["dialogs"])
        s3_s = round(r3["t_end"] - r3["t_start"], 2)
        s3_evidence = r3["evidence"]
        t_s3_e0, t_s3_e1 = _epoch(r3["t_start"]), _epoch(r3["t_end"])

        # ---- S4：导出纯 *.gcode（win32gui.export_gcode）+ 写入完成 + 刀路校验 ----
        case_out.mkdir(parents=True, exist_ok=True)
        out_gcode = (case_out / f"{case['id']}_plate1.gcode").resolve()
        r4 = g.export_gcode(conn, main_w, out_gcode)
        t_s4_e0 = _epoch(r4["t_start"])
        t_end_s4 = wait_file_write_complete(out_gcode, timeout_s=export_timeout_s, min_stable_s=1.0, poll_s=0.1)
        t_s4_e1 = time.time() - 1.0  # 扣除 min_stable_s 确认等待
        s4_s = round(max(0.01, t_end_s4 - r4["t_start"]), 2)

        chk = gcode_check.check(out_gcode)
        if not chk.ok:
            fail_stage = "S4_gcode_check"
            raise RuntimeError(f"G-code 校验失败: {chk.reason}")
        # 实际预设核对：工程声明的系统预设 id + 改过的参数 + 关键参数 + post_process 为空
        expect = pn.expectation(input_model, exe)
        pc = gcode_check.verify_presets(out_gcode, expect, printer_prefix="" if expect else "Snapmaker U1")
        preset_check = f"ok({pc.checked})" if pc.ok else pc.reason
        if not pc.ok:
            fail_stage = "S4_preset_check"
            raise RuntimeError(f"实际预设与预期不符: {pc.reason}")

        ok = True
    except Exception as exc:
        ok = False
        reason = str(exc)
        if isinstance(exc, g.GuiStepError):
            fail_stage = fail_stage or exc.stage
            dialogs_log.extend(d for d in exc.dialogs if d not in dialogs_log)
        if not fail_stage:
            fail_stage = "GUI_error"
    finally:
        samples = sampler.stop()
        exit_method = quit_orca_graceful(proc.pid, conn)
        if not keep_gcode:
            shutil.rmtree(case_out, ignore_errors=True)
        else:
            for tmp3mf in case_out.glob("*.3mf"):
                tmp3mf.unlink(missing_ok=True)

    sm = summarize_samples(samples)
    total_s = round(s2_s + s3_s + s4_s, 2) if ok else round(time.perf_counter() - t0_launch, 2)
    export_mb_s = round(chk.size_mb / s4_s, 2) if (chk and chk.ok and s4_s > 0) else 0.0

    row: dict[str, Any] = {
        "id": case["id"],
        "file": case["file"],
        "sha256": case.get("sha256", ""),
        "printer": case.get("printer", "?"),
        "plates": case.get("plates", 0),
        "model_mb": case.get("size_mb", 0.0),
        "ok": ok,
        "fail_stage": "" if ok else fail_stage,
        "config_mode": config_mode,
        "preset_check": preset_check,
        "effective_printer": effective_printer,
        "effective_process": effective_process,
        "exit_method": exit_method,
        "s2_load_s": s2_s,
        "s2_evidence": s2_evidence,
        "s3_slice_s": s3_s,
        "s3_evidence": s3_evidence,
        "s4_export_s": s4_s,
        "export_mb_s": export_mb_s,
        "total_s2_s4_s": round(s2_s + s3_s + s4_s, 2) if ok else 0.0,
        "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
        "cpu_mean_pct": sm.get("cpu_mean_pct", 0.0),
        "private_peak_mb": sm.get("private_peak_mb", 0.0),
        "private_mean_mb": sm.get("private_mean_mb", 0.0),
        "idle_private_mb": idle_priv,
        "post_load_private_mb": post_load_priv,
        "s2_private_peak_mb": _slice_samples_peak(samples, t_s2_e0, t_s2_e1) if t_s2_e1 > t_s2_e0 else 0.0,
        "s3_private_peak_mb": _slice_samples_peak(samples, t_s3_e0, t_s3_e1) if t_s3_e1 > t_s3_e0 else 0.0,
        "s4_private_peak_mb": _slice_samples_peak(samples, t_s4_e0, t_s4_e1) if t_s4_e1 > t_s4_e0 else 0.0,
        "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
        "commit_peak_mb": sm.get("commit_peak_mb", 0.0),
        "threads_peak": sm.get("threads_peak", 0),
        "handles_peak": sm.get("handles_peak", 0),
        "read_mb_s_peak": sm.get("read_mb_s_peak", 0.0),
        "write_mb_s_peak": sm.get("write_mb_s_peak", 0.0),
        "gcode_mb": chk.size_mb if chk else 0.0,
        "motion_segments": chk.motion_segments if chk else 0,
        "has_end_mark": chk.has_end_mark if chk else False,
        "dialogs": "; ".join(dialogs_log),
        "reason": reason[:220],
        "_native_slice_disabled": native_slice_disabled,
        "_wall_total_s": total_s,
    }
    if ok:
        row["regression_gate"] = {
            "s2_load_s_max_10pct": round(s2_s * 1.10, 2),
            "s3_slice_s_max_10pct": round(s3_s * 1.10, 2),
            "s4_export_s_max_10pct": round(s4_s * 1.10, 2),
            "private_peak_mb_max_5pct": round(row["private_peak_mb"] * 1.05, 1),
        }
    return row


def run_one_gui_case(
    exe: str,
    process_names: list[str],
    case: dict[str, Any],
    src_path: Path,
    work_dir: Path,
    load_timeout_s: int,
    slice_timeout_s: int,
    export_timeout_s: int,
    cached_file_xy: list[tuple[int, int]],
    keep_gcode: bool,
    base_u1_cfg: dict[str, Any] | None,
) -> dict[str, Any]:
    case_out = work_dir / case["id"]
    case_out.mkdir(parents=True, exist_ok=True)
    printer = str(case.get("printer", "")).lower()
    is_snapmaker = "snapmaker" in printer
    isolated = is_isolated_desktop()

    # 仅非 Snapmaker 且在隔离桌面下拉弹窗无法展开时，预先规范化副本送入真实 GUI 测全链
    if (not is_snapmaker) and isolated and (base_u1_cfg is not None):
        norm_path = make_u1_normalized_3mf(src_path, case_out / src_path.name, base_u1_cfg)
        res = _run_single_gui_attempt(
            exe,
            process_names,
            case,
            norm_path,
            case_out,
            "u1_normalized",
            load_timeout_s,
            slice_timeout_s,
            export_timeout_s,
            cached_file_xy,
            keep_gcode,
        )
        res.pop("_native_slice_disabled", None)
        return res

    safe_path, blanked = pn.safe_input(src_path, case_out / "safe")
    res = _run_single_gui_attempt(
        exe,
        process_names,
        case,
        safe_path,
        case_out,
        "native",
        load_timeout_s,
        slice_timeout_s,
        export_timeout_s,
        cached_file_xy,
        keep_gcode,
    )
    if (not res["ok"]) and res.pop("_native_slice_disabled", False) and (base_u1_cfg is not None):
        case_out.mkdir(parents=True, exist_ok=True)
        norm_path = make_u1_normalized_3mf(src_path, case_out / src_path.name, base_u1_cfg)
        res2 = _run_single_gui_attempt(
            exe,
            process_names,
            case,
            norm_path,
            case_out,
            "u1_normalized",
            load_timeout_s,
            slice_timeout_s,
            export_timeout_s,
            cached_file_xy,
            keep_gcode,
        )
        res2.pop("_native_slice_disabled", None)
        res2["dialogs"] = (res2.get("dialogs", "") + "; native_slice_disabled").strip("; ")
        return res2
    res.pop("_native_slice_disabled", None)
    res["post_process_blanked"] = "; ".join(blanked)
    return res


def _group_gui_metrics(group_rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = [r for r in group_rows if r["ok"]]
    return {
        "total": len(group_rows),
        "passed": len(passed),
        "failed": len(group_rows) - len(passed),
        "pass_rate_pct": round(len(passed) / len(group_rows) * 100.0, 1) if group_rows else 0.0,
        "s2_load_s": _stat_block([float(r["s2_load_s"]) for r in passed], 2),
        "s3_slice_s": _stat_block([float(r["s3_slice_s"]) for r in passed], 2),
        "s4_export_s": _stat_block([float(r["s4_export_s"]) for r in passed], 2),
        "total_s2_s4_s": _stat_block([float(r["total_s2_s4_s"]) for r in passed], 2),
        "private_peak_mb": _stat_block([float(r["private_peak_mb"]) for r in passed], 1),
    }


def _classify_gui_failure(row: dict[str, Any]) -> str:
    st = row.get("fail_stage", "")
    rs = str(row.get("reason", "")).lower()
    if "超时" in rs:
        return f"{st} 超时"
    if "couldn't be read" in rs or "empty" in rs or "无法读取" in rs or "为空" in rs:
        return f"{st} 文件读取/路径编码失败"
    if "禁用" in rs or "不可用" in rs:
        return f"{st} 切片按钮禁用（机型兼容问题）"
    if "异常退出" in rs:
        return f"{st} 进程异常退出"
    return f"{st or 'GUI'} 其他失败"


def compute_gui_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = [r for r in rows if r["ok"]]
    failed = [r for r in rows if not r["ok"]]
    native_passed = [r for r in passed if r.get("config_mode") == "native"]
    norm_passed = [r for r in passed if r.get("config_mode") == "u1_normalized"]
    multi_plate_count = sum(1 for r in rows if int(r.get("plates") or 0) > 1)
    n_pass = len(passed)

    s3_bucket_defs = [
        ("<10s", lambda v: v < 10.0),
        ("10-30s", lambda v: 10.0 <= v < 30.0),
        ("30-60s", lambda v: 30.0 <= v < 60.0),
        ("60-120s", lambda v: 60.0 <= v < 120.0),
        (">=120s", lambda v: v >= 120.0),
    ]
    s3_buckets = []
    for label, pred in s3_bucket_defs:
        cnt = sum(1 for r in passed if pred(float(r["s3_slice_s"])))
        s3_buckets.append({
            "bucket": label,
            "count": cnt,
            "pct": round(cnt / n_pass * 100.0, 1) if n_pass else 0.0,
        })

    gcode_rates = [
        float(r["gcode_mb"]) / float(r["s3_slice_s"])
        for r in passed
        if float(r.get("s3_slice_s", 0)) > 0 and float(r.get("gcode_mb", 0)) > 0
    ]
    seg_rates_10k = [
        float(r["motion_segments"]) / float(r["s3_slice_s"]) / 10000.0
        for r in passed
        if float(r.get("s3_slice_s", 0)) > 0 and int(r.get("motion_segments", 0)) > 0
    ]

    fail_groups: dict[str, dict[str, Any]] = {}
    for r in failed:
        cat = _classify_gui_failure(r)
        b = fail_groups.setdefault(cat, {"category": cat, "count": 0, "cases": []})
        b["count"] += 1
        b["cases"].append(
            {"id": r["id"], "file": r["file"], "printer": r["printer"], "fail_stage": r["fail_stage"], "reason": r["reason"]}
        )

    def _top10(key: str):
        return [
            {
                "id": r["id"],
                "file": r["file"],
                "printer": r["printer"],
                "model_mb": r["model_mb"],
                "config_mode": r["config_mode"],
                "s2_load_s": r["s2_load_s"],
                "s3_slice_s": r["s3_slice_s"],
                "s4_export_s": r["s4_export_s"],
                "total_s2_s4_s": r["total_s2_s4_s"],
                "private_peak_mb": r["private_peak_mb"],
                "ws_peak_mb": r["ws_peak_mb"],
                "gcode_mb": r["gcode_mb"],
            }
            for r in sorted(passed, key=lambda x: float(x[key]), reverse=True)[:10]
        ]

    return {
        "total": len(rows),
        "passed": len(passed),
        "failed": len(failed),
        "pass_rate_pct": round(len(passed) / len(rows) * 100.0, 1) if rows else 0.0,
        "native_passed": len(native_passed),
        "u1_normalized_passed": len(norm_passed),
        "single_plate_cases": len(rows) - multi_plate_count,
        "multi_plate_cases": multi_plate_count,
        "total_chain_wall_s": round(sum(float(r["total_s2_s4_s"]) for r in passed), 1),
        "s2_load_s": _stat_block([float(r["s2_load_s"]) for r in passed], 2),
        "s3_slice_s": _stat_block([float(r["s3_slice_s"]) for r in passed], 2),
        "s4_export_s": _stat_block([float(r["s4_export_s"]) for r in passed], 2),
        "total_s2_s4_s": _stat_block([float(r["total_s2_s4_s"]) for r in passed], 2),
        "private_peak_mb": _stat_block([float(r["private_peak_mb"]) for r in passed], 1),
        "ws_peak_mb": _stat_block([float(r["ws_peak_mb"]) for r in passed], 1),
        "s3_buckets": s3_buckets,
        "s3_throughput": {
            "gcode_mb_per_s": _stat_block(gcode_rates, 2),
            "segments_10k_per_s": _stat_block(seg_rates_10k, 2),
        },
        "by_plate_type": {
            "单盘 (plates=1)": _group_gui_metrics([r for r in rows if int(r.get("plates") or 0) <= 1]),
            "多盘第1盘 (plates>1)": _group_gui_metrics([r for r in rows if int(r.get("plates") or 0) > 1]),
        },
        "by_config_mode": {
            m: _group_gui_metrics([r for r in rows if r.get("config_mode") == m])
            for m in ("native", "u1_normalized")
            if any(r.get("config_mode") == m for r in rows)
        },
        "by_printer_group": {
            g: _group_gui_metrics([r for r in rows if _printer_group(r.get("printer", "")) == g])
            for g in ("Snapmaker U1", "Bambu Lab", "其他")
            if any(_printer_group(r.get("printer", "")) == g for r in rows)
        },
        "by_size_bucket": {
            b: _group_gui_metrics([r for r in rows if _size_bucket(float(r.get("model_mb", 0.0))) == b])
            for b in ("<10MB", "10-50MB", "50-150MB", ">=150MB")
            if any(_size_bucket(float(r.get("model_mb", 0.0))) == b for r in rows)
        },
        "top10_slowest_slice": _top10("s3_slice_s"),
        "top10_slowest_load": _top10("s2_load_s"),
        "top10_highest_private_mb": _top10("private_peak_mb"),
        "failure_breakdown": sorted(fail_groups.values(), key=lambda x: x["count"], reverse=True),
    }


def write_gui_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=GUI_CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_gui_markdown(
    rows: list[dict[str, Any]],
    meta: dict[str, Any],
    s1: dict[str, Any],
    summary: dict[str, Any],
    path: Path,
) -> None:
    s2s, s3s, s4s, tots = summary["s2_load_s"], summary["s3_slice_s"], summary["s4_export_s"], summary["total_s2_s4_s"]
    ps, ws = summary["private_peak_mb"], summary["ws_peak_mb"]
    tp_g = (summary.get("s3_throughput") or {}).get("gcode_mb_per_s") or {"median": 0.0, "p90": 0.0, "max": 0.0}
    tp_s = (summary.get("s3_throughput") or {}).get("segments_10k_per_s") or {"median": 0.0, "p90": 0.0, "max": 0.0}
    gpus = ", ".join(g.get("Name", "?") for g in (meta.get("gpu") or [])) or "unknown"

    lines = [
        f"# Snapmaker Orca 100 模型真实 GUI 性能基线报告（重点：S3 切片速度，{meta['generated']}）",
        "",
        "## 1. 核心结论：S3 切片速度性能基线",
        "",
        f"> 本次基于 100 个实测 `.3mf` 样本完成真实 GUI 全链基线（通过 **{summary['passed']}/{summary['total']} ({summary['pass_rate_pct']}%)**）。"
        f"其中 **S3 切片速度**中位数为 **{s3s['median']}s**（P90 **{s3s['p90']}s** / P95 **{s3s['p95']}s** / Max **{s3s['max']}s**），"
        f"刀路生成速率中位数 **{tp_s['median']} 万段/s**（G-code 产出速率中位数 **{tp_g['median']} MB/s**）。"
        "全部计时起止均采用 **纯 Win32 控件句柄状态机（零 OCR 参与计时）**。",
        "",
        "### 1.1 S3 切片耗时与吞吐核心指标（PASS）",
        "",
        "| 核心指标 | Min | Median | Mean | P90 | P95 | Max |",
        "|---|---:|---:|---:|---:|---:|---:|",
        f"| **S3 GUI 切片单盘耗时 (s)** | {s3s['min']}s | **{s3s['median']}s** | {s3s['mean']}s | **{s3s['p90']}s** | **{s3s['p95']}s** | **{s3s['max']}s** |",
        f"| **刀路生成速率 (万运动段/s)** | {tp_s.get('min', 0.0)} | **{tp_s['median']}** | {tp_s.get('mean', 0.0)} | {tp_s['p90']} | {tp_s.get('p95', 0.0)} | {tp_s['max']} |",
        f"| **G-code 产出速率 (MB/s)** | {tp_g.get('min', 0.0)} | **{tp_g['median']}** | {tp_g.get('mean', 0.0)} | {tp_g['p90']} | {tp_g.get('p95', 0.0)} | {tp_g['max']} |",
        "",
        "### 1.2 S3 切片耗时区间分布（PASS）",
        "",
        "| 切片耗时区间 | 用例数 | 占比 |",
        "|---|---:|---:|",
    ]
    for b in summary.get("s3_buckets", []):
        lines.append(f"| `{b['bucket']}` | {b['count']} | {b['pct']}% |")

    lines.extend([
        "",
        "### 1.3 S3 切片速度分维度对照（按体积 / 单多盘 / 机型 / 配置模式）",
        "",
        "| 维度分组 | 总数 | 通过 | 失败 | 通过率 | **S3 切片 Med** | **S3 切片 P90** | **S3 切片 P95** | **S3 切片 Max** | S2 加载 Med | S4 导出 Med | Private 峰值 Med |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for blk in (
        summary["by_size_bucket"],
        summary.get("by_plate_type", {}),
        summary["by_config_mode"],
        summary["by_printer_group"],
    ):
        for name, grp in blk.items():
            lines.append(
                f"| `{name}` | {grp['total']} | {grp['passed']} | {grp['failed']} | {grp['pass_rate_pct']}% | "
                f"**{grp['s3_slice_s']['median']}s** | {grp['s3_slice_s']['p90']}s | {grp['s3_slice_s']['p95']}s | {grp['s3_slice_s']['max']}s | "
                f"{grp['s2_load_s']['median']}s | {grp['s4_export_s']['median']}s | {grp['private_peak_mb']['median']} MB |"
            )

    lines.extend([
        "",
        "## 2. Top 10 最慢切片模型（S3 热点，PASS）",
        "",
        "| 排名 | ID | 文件名 | 来源机型 | 模型(MB) | 模式 | **S3切片(s)** | G-code(MB) | S2加载(s) | S4导出(s) | Private峰值(MB) |",
        "|---:|---|---|---|---:|---|---:|---:|---:|---:|---:|",
    ])
    for idx, it in enumerate(summary["top10_slowest_slice"], start=1):
        lines.append(
            f"| {idx} | {it['id']} | {it['file']} | {it['printer']} | {it['model_mb']} | `{it['config_mode']}` | "
            f"**{it['s3_slice_s']}** | {it['gcode_mb']} | {it['s2_load_s']} | {it['s4_export_s']} | {it['private_peak_mb']} |"
        )

    lines.extend([
        "",
        "## 3. 全链配套指标（S1 / S2 / S4 / Private Bytes 内存）",
        "",
        "| 阶段 / 指标 | Min | Median | Mean | P90 | P95 | Max |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    if s1 and s1.get("n", 0) > 0:
        s1v, s1i, s1p = s1["visible_s"], s1["interactive_s"], s1["private_peak_mb"]
        lines.extend([
            f"| S1 热启动可见 (`visible_s`, n={s1['valid_n']}/{s1['n']}) | {s1v['min']}s | **{s1v['median']}s** | {s1v['mean']}s | {s1v['p90']}s | {s1v['p95']}s | {s1v['max']}s |",
            f"| S1 热启动可交互 (`interactive_s`, CV={s1i['cv_pct']}%) | {s1i['min']}s | **{s1i['median']}s** | {s1i['mean']}s | {s1i['p90']}s | {s1i['p95']}s | {s1i['max']}s |",
            f"| S1 启动期 Private Bytes (MB) | {s1p['min']} | {s1p['median']} | {s1p['mean']} | {s1p['p90']} | {s1p['p95']} | {s1p['max']} |",
        ])
    lines.extend([
        f"| S2 打开项目加载耗时 (s) | {s2s['min']}s | **{s2s['median']}s** | {s2s['mean']}s | {s2s['p90']}s | {s2s['p95']}s | {s2s['max']}s |",
        f"| S4 GUI 导出纯 `*.gcode` 耗时 (s) | {s4s['min']}s | **{s4s['median']}s** | {s4s['mean']}s | {s4s['p90']}s | {s4s['p95']}s | {s4s['max']}s |",
        f"| S2+S3+S4 全链耗时合计 (s) | {tots['min']}s | **{tots['median']}s** | {tots['mean']}s | {tots['p90']}s | {tots['p95']}s | {tots['max']}s |",
        f"| Private Bytes 峰值（主内存口径，MB） | {ps['min']} | **{ps['median']}** | {ps['mean']} | {ps['p90']} | {ps['p95']} | **{ps['max']}** |",
        f"| Working Set 峰值（参考，MB） | {ws['min']} | {ws['median']} | {ws['mean']} | {ws['p90']} | {ws['p95']} | {ws['max']} |",
        "",
        "### 3.1 Top 10 最高内存模型（Private Bytes 峰值，PASS）",
        "",
        "| 排名 | ID | 文件名 | 来源机型 | 模型(MB) | 模式 | **Private峰值(MB)** | WS峰值(MB) | S3切片(s) | S2加载(s) |",
        "|---:|---|---|---|---:|---|---:|---:|---:|---:|",
    ])
    for idx, it in enumerate(summary["top10_highest_private_mb"], start=1):
        lines.append(
            f"| {idx} | {it['id']} | {it['file']} | {it['printer']} | {it['model_mb']} | `{it['config_mode']}` | "
            f"**{it['private_peak_mb']}** | {it['ws_peak_mb']} | {it['s3_slice_s']} | {it['s2_load_s']} |"
        )

    lines.extend([
        "",
        "## 4. 测试环境、驱动口径与兼容性发现",
        "",
        f"- **主机指纹 ID**：`{meta['fingerprint_id']}`｜**设备**：`{meta['hostname']}`（OS `{meta['os']}` / CPU `{meta['cpu']}`）",
        f"- **内存 / 磁盘 / GPU**：`{meta['ram_gb']} GB @ {meta['memory_speed_mt_s']} MT/s`｜`{meta['disk_model']}`｜`{gpus}`",
        f"- **被测程序**：`{meta['exe']}`（`{meta['exe_size_mb']} MB`, mtime `{meta['exe_mtime']}`, sha256 `{meta['exe_sha256_16']}`）",
        "- **驱动口径（纯 Win32 控件句柄状态机，非纯 OCR）**：",
        "  - **全部动作触发与计时起止零 OCR 参与**：S1 轮询主窗口可见与「准备」控件启用；S2 通过 Win32 `#32768` 菜单与 `#32770` 对话框打开工程，追踪进度窗消失及主窗标题/「切片单盘」控件就绪；S3 以 Win32 点击「切片单盘」并以 `50ms` 轮询 `IsWindowEnabled(打印/导出按钮)` 状态翻转；S4 通过 Win32 下拉子控件 `'导出G-code文件'` + `#32770` 另存为 + 文件句柄释放稳态探测完成并校验 G-code 刀路。",
        "  - **OCR 仅作非计时辅助**：`PrintWindow` + WinRT OCR 仅用于首次定位顶部自绘「文件」按钮位置与读取未知自绘报错弹窗正文，不参与任何计时窗口。",
        "- **执行口径与第三方预设处理**：严格单实例串行，每轮优雅退出（`WM_CLOSE`）。全集含单盘 "
        f"{summary['single_plate_cases']} 例 + 多盘第 1 盘 {summary['multi_plate_cases']} 例；原生 Snapmaker 项目直测 `native`；"
        "36 例 Bambu 3MF 因隔离桌面自绘下拉弹层无法展开，仅替换临时副本的 `Metadata/project_settings.config` 为展平 `Snapmaker U1 (0.4 nozzle) + 0.20mm Standard`（同时按热床中心重居中第 1 盘坐标、超 4 挤出机槽位映射到 `1..4`）后送入真实 GUI 测量（`u1_normalized`）。",
        "- **兼容性发现（Bambu H2D / H2C 等新版 3MF 参数校验告警）**：实测发现部分 Bambu 3MF 携带新版哨兵值参数（`prime_tower_brim_width=-1`、`tree_support_wall_count=-1`、`solid_infill_filament=0`、`sparse_infill_filament=0`、`wall_filament=0`）。在 Snapmaker Orca GUI 中原生打开切到 U1 时会弹出红色参数范围告警但不阻断切片；CLI 模式下则会直接以 `exit=-18` 校验失败退出。",
        f"- **内存与门禁口径**：`{meta['memory_metric']}`；{meta['regression_rule']}。",
        f"- **样本目录**：`{meta['source_dir']}`",
        "",
        "## 5. 失败用例归因",
        "",
    ])
    if not summary["failure_breakdown"]:
        lines.append("- 无失败用例（100% 通过）。")
    else:
        for fg in summary["failure_breakdown"]:
            lines.append(f"- **{fg['category']}**：**{fg['count']}** 例")
            for c in fg["cases"]:
                lines.append(f"  - `{c['id']}` ({c['printer']}) `{c['file']}` — `{c['reason']}`")

    lines.extend([
        "",
        "## 6. 全量 100 条用例明细（突出 S3 切片速度）",
        "",
        "| ID | 文件名 | 来源机型 | 盘数 | 模型(MB) | 模式 | 状态 | **S3切片(s)** | S2加载(s) | S4导出(s) | 总计(s) | Private峰值(MB) | WS峰值(MB) | CPU峰值(%) | G-code(MB) | 运动段数 | 备注 |",
        "|---|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ])
    for r in rows:
        st = "PASS" if r["ok"] else f"FAIL({r['fail_stage']})"
        lines.append(
            f"| {r['id']} | {r['file']} | {r['printer']} | {r['plates']} | {r['model_mb']} | `{r['config_mode']}` | "
            f"**{st}** | **{r['s3_slice_s']}** | {r['s2_load_s']} | {r['s4_export_s']} | {r['total_s2_s4_s']} | "
            f"{r['private_peak_mb']} | {r['ws_peak_mb']} | {r['cpu_peak_pct']} | {r['gcode_mb']} | {r['motion_segments']} | {r['reason']} |"
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _render_gui_group_html(groups: dict[str, Any]) -> str:
    out = []
    for k, g in groups.items():
        out.append(
            f"<tr><td><code>{html.escape(k)}</code></td>"
            f"<td class='num'>{g['total']}</td><td class='num'>{g['passed']}</td><td class='num'>{g['failed']}</td>"
            f"<td class='num'>{g['pass_rate_pct']}%</td>"
            f"<td class='num'>{g['s2_load_s']['median']}s</td>"
            f"<td class='num'>{g['s3_slice_s']['median']}s</td>"
            f"<td class='num'>{g['s3_slice_s']['p95']}s</td>"
            f"<td class='num'>{g['s4_export_s']['median']}s</td>"
            f"<td class='num'>{g['private_peak_mb']['median']} MB</td>"
            f"<td class='num'>{g['private_peak_mb']['p95']} MB</td></tr>"
        )
    return "".join(out)


def write_gui_html(
    rows: list[dict[str, Any]],
    meta: dict[str, Any],
    s1: dict[str, Any],
    summary: dict[str, Any],
    path: Path,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    s2s, s3s, s4s, ps = summary["s2_load_s"], summary["s3_slice_s"], summary["s4_export_s"], summary["private_peak_mb"]
    tp_g = (summary.get("s3_throughput") or {}).get("gcode_mb_per_s") or {"median": 0.0, "p90": 0.0, "max": 0.0}
    tp_s = (summary.get("s3_throughput") or {}).get("segments_10k_per_s") or {"median": 0.0, "p90": 0.0, "max": 0.0}
    max_s3 = max((float(r["s3_slice_s"]) for r in rows if r["ok"]), default=1.0) or 1.0
    max_tot = max((float(r["total_s2_s4_s"]) for r in rows if r["ok"]), default=1.0) or 1.0
    max_priv = max((float(r["private_peak_mb"]) for r in rows if r["ok"]), default=1.0) or 1.0

    trs = []
    for r in rows:
        st_str = "pass" if r["ok"] else "fail"
        mode = r.get("config_mode", "native")
        badge = '<span class="badge pass">PASS</span>' if r["ok"] else f'<span class="badge fail">{html.escape(r["fail_stage"] or "FAIL")}</span>'
        mode_badge = (
            '<span class="badge mode-native">native</span>'
            if mode == "native"
            else '<span class="badge mode-norm">u1_normalized</span>'
        )
        ws3 = min(100, int(float(r["s3_slice_s"]) / max_s3 * 100)) if r["ok"] else 0
        s3_bar = f"<div class='bar-wrap'><div class='bar s3bar' style='width:{ws3}%'></div><span><strong>{r['s3_slice_s']:.2f}s</strong></span></div>"
        w2 = min(100, int(float(r["s2_load_s"]) / max_tot * 100)) if r["ok"] else 0
        w3 = min(100 - w2, int(float(r["s3_slice_s"]) / max_tot * 100)) if r["ok"] else 0
        w4 = min(100 - w2 - w3, int(float(r["s4_export_s"]) / max_tot * 100)) if r["ok"] else 0
        wp = min(100, int(float(r["private_peak_mb"]) / max_priv * 100)) if r["ok"] else 0
        stack = (
            f"<div class='bar-wrap'><div class='stack'>"
            f"<div class='b2' style='width:{w2}%' title='S2加载'></div>"
            f"<div class='b3' style='width:{w3}%' title='S3切片'></div>"
            f"<div class='b4' style='width:{w4}%' title='S4导出'></div>"
            f"</div><span>{r['total_s2_s4_s']:.2f}s</span></div>"
        )
        bar_p = f"<div class='bar-wrap'><div class='bar mem' style='width:{wp}%'></div><span>{r['private_peak_mb']:.1f}</span></div>"
        note = r["reason"] or r.get("dialogs", "")
        trs.append(
            f"<tr data-status='{st_str}' data-mode='{html.escape(mode)}'>"
            f"<td><code>{html.escape(r['id'])}</code></td>"
            f"<td class='fname' title='{html.escape(r['file'])}'>{html.escape(r['file'])}</td>"
            f"<td>{html.escape(str(r['printer']))}</td>"
            f"<td class='num' data-v='{r['plates']}'>{r['plates']}</td>"
            f"<td class='num' data-v='{r['model_mb']}'>{r['model_mb']:.1f}</td>"
            f"<td>{mode_badge}</td><td>{badge}</td>"
            f"<td class='num s3-col' data-v='{r['s3_slice_s']}'>{s3_bar}</td>"
            f"<td class='num' data-v='{r['s2_load_s']}'>{r['s2_load_s']:.2f}s</td>"
            f"<td class='num' data-v='{r['s4_export_s']}'>{r['s4_export_s']:.2f}s</td>"
            f"<td class='num' data-v='{r['total_s2_s4_s']}'>{stack}</td>"
            f"<td class='num' data-v='{r['private_peak_mb']}'>{bar_p}</td>"
            f"<td class='num' data-v='{r['ws_peak_mb']}'>{r['ws_peak_mb']:.1f}</td>"
            f"<td class='num' data-v='{r['cpu_peak_pct']}'>{r['cpu_peak_pct']:.0f}%</td>"
            f"<td class='num' data-v='{r['gcode_mb']}'>{r['gcode_mb']:.2f}</td>"
            f"<td class='num' data-v='{r['motion_segments']}'>{r['motion_segments']:,}</td>"
            f"<td class='err' title='{html.escape(note)}'>{html.escape(note)}</td>"
            f"</tr>"
        )

    s1_card = ""
    if s1 and s1.get("n", 0) > 0:
        s1i = s1["interactive_s"]
        s1v = s1["visible_s"]
        s1_card = (
            f"<div class='card'><div class='k'>S1 热启动可交互中位数 (n={s1['n']})</div>"
            f"<div class='v'>{s1i['median']}s</div>"
            f"<div class='sub'>可见 {s1v['median']}s · P90 {s1i['p90']}s · CV {s1i['cv_pct']}%</div></div>"
        )

    bucket_rows = []
    for b in summary.get("s3_buckets", []):
        bucket_rows.append(
            f"<div class='dist-row'><span class='dist-k'><code>{html.escape(b['bucket'])}</code></span>"
            f"<div class='dist-track'><div class='dist-fill' style='width:{b['pct']}%'></div></div>"
            f"<span class='dist-v'>{b['count']} 例 ({b['pct']}%)</span></div>"
        )
    s3_dist_html = "".join(bucket_rows)

    fail_html = ""
    if summary["failure_breakdown"]:
        chunks = []
        for fg in summary["failure_breakdown"]:
            lis = "".join(
                f"<li><code>{html.escape(c['id'])}</code> ({html.escape(c['printer'])}) {html.escape(c['file'])} — <code>{html.escape(c['reason'])}</code></li>"
                for c in fg["cases"]
            )
            chunks.append(f"<div><strong>{html.escape(fg['category'])} ({fg['count']})</strong><ul>{lis}</ul></div>")
        fail_html = f"<div class='panel'><h2>失败归因汇总</h2>{''.join(chunks)}</div>"

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Snapmaker Orca 100 模型真实 GUI 性能基线报告（重点：S3 切片速度）</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --border:#334155; --accent:#38bdf8; --pass:#22c55e; --fail:#ef4444; --warn:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",sans-serif; font-size:14px; }}
  h1 {{ margin:0 0 8px; font-size:22px; }}
  h2 {{ margin:0 0 12px; font-size:16px; color:#f1f5f9; }}
  .meta {{ color:var(--muted); margin-bottom:20px; line-height:1.7; }}
  .meta code {{ background:#0b1220; padding:2px 6px; border-radius:4px; color:#cbd5e1; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(195px,1fr)); gap:12px; margin-bottom:20px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }}
  .card.hero {{ border-color:#0ea5e9; background:linear-gradient(135deg,#1e293b,#12263f); }}
  .card .k {{ color:var(--muted); font-size:12px; }}
  .card .v {{ font-size:22px; font-weight:700; margin-top:4px; }}
  .card.hero .v {{ color:var(--accent); font-size:24px; }}
  .card .sub {{ color:var(--muted); font-size:12px; margin-top:4px; }}
  .card .v.pass {{ color:var(--pass); }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(460px,1fr)); gap:16px; margin-bottom:20px; }}
  .panel {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:16px; overflow-x:auto; }}
  .toolbar {{ display:flex; gap:10px; margin-bottom:12px; align-items:center; flex-wrap:wrap; }}
  .toolbar input {{ background:var(--card); border:1px solid var(--border); color:var(--text); padding:6px 10px; border-radius:6px; min-width:260px; }}
  .toolbar button {{ background:var(--card); border:1px solid var(--border); color:var(--text); padding:6px 12px; border-radius:6px; cursor:pointer; }}
  .toolbar button.active {{ border-color:var(--accent); color:var(--accent); }}
  .table-wrap {{ overflow-x:auto; background:var(--card); border:1px solid var(--border); border-radius:10px; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--border); text-align:left; white-space:nowrap; }}
  th {{ background:#162032; color:var(--muted); font-weight:600; position:sticky; top:0; cursor:pointer; user-select:none; }}
  tr:hover td {{ background:rgba(56,189,248,.06); }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.s3-col {{ background:rgba(56,189,248,.04); }}
  td.fname {{ max-width:250px; overflow:hidden; text-overflow:ellipsis; }}
  td.err {{ max-width:260px; overflow:hidden; text-overflow:ellipsis; color:#fca5a5; font-size:12px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  .badge.pass {{ background:rgba(34,197,94,.16); color:var(--pass); }}
  .badge.fail {{ background:rgba(239,68,68,.16); color:var(--fail); }}
  .badge.mode-native {{ background:rgba(56,189,248,.14); color:var(--accent); }}
  .badge.mode-norm {{ background:rgba(245,158,11,.16); color:var(--warn); }}
  .bar-wrap {{ display:flex; align-items:center; justify-content:flex-end; gap:8px; }}
  .stack {{ display:flex; width:80px; height:8px; background:#0f172a; border-radius:4px; overflow:hidden; }}
  .b2 {{ background:#22c55e; height:100%; }}
  .b3 {{ background:#38bdf8; height:100%; }}
  .b4 {{ background:#f59e0b; height:100%; }}
  .bar.s3bar {{ height:8px; background:linear-gradient(90deg,#0284c7,#38bdf8); border-radius:4px; min-width:2px; max-width:90px; }}
  .bar.mem {{ height:8px; background:linear-gradient(90deg,#8b5cf6,#c084fc); border-radius:4px; min-width:2px; max-width:80px; }}
  .dist-row {{ display:flex; align-items:center; gap:10px; margin:8px 0; }}
  .dist-k {{ width:78px; }}
  .dist-track {{ flex:1; height:10px; background:#0f172a; border-radius:999px; overflow:hidden; }}
  .dist-fill {{ height:100%; background:linear-gradient(90deg,#0ea5e9,#38bdf8); border-radius:999px; }}
  .dist-v {{ width:110px; text-align:right; color:var(--muted); font-variant-numeric:tabular-nums; }}
  .legend {{ color:var(--muted); font-size:12px; margin-left:auto; }}
</style>
</head>
<body>
  <h1>Snapmaker Orca 100 模型真实 GUI 性能基线报告（重点：S3 切片速度）</h1>
  <div class="meta">
    生成时间：{html.escape(meta['generated'])} ｜ 设备：<code>{html.escape(meta['hostname'])}</code>（{html.escape(meta['cpu'])} / {meta['ram_gb']}GB @ {meta['memory_speed_mt_s']} MT/s）｜ 指纹：<code>{html.escape(meta['fingerprint_id'])}</code><br>
    被测程序：<code>{html.escape(meta['exe'])}</code>（{meta['exe_size_mb']} MB, sha256 <code>{meta['exe_sha256_16']}</code>）<br>
    驱动口径：<strong>纯 Win32 控件句柄状态机（零 OCR 参与计时）</strong>完成 S1–S4 触发与起止判定（PrintWindow + WinRT OCR 仅作顶部菜单首轮定位与未知报错弹窗读取）｜ 主内存口径：Private Bytes
  </div>

  <div class="cards">
    <div class="card hero"><div class="k">S3 GUI 切片速度中位数</div><div class="v">{s3s['median']}s</div><div class="sub">P90 {s3s['p90']}s · P95 {s3s['p95']}s · Max {s3s['max']}s</div></div>
    <div class="card hero"><div class="k">S3 刀路生成速率中位数</div><div class="v">{tp_s['median']} 万段/s</div><div class="sub">P90 {tp_s['p90']} 万段/s · G-code {tp_g['median']} MB/s</div></div>
    <div class="card"><div class="k">100模型通过率</div><div class="v pass">{summary['passed']} / {summary['total']}</div><div class="sub">通过率 {summary['pass_rate_pct']}% · 失败 {summary['failed']}</div></div>
    <div class="card"><div class="k">S2 GUI 加载中位数</div><div class="v">{s2s['median']}s</div><div class="sub">P90 {s2s['p90']}s · P95 {s2s['p95']}s · Max {s2s['max']}s</div></div>
    <div class="card"><div class="k">S4 GUI 导出中位数</div><div class="v">{s4s['median']}s</div><div class="sub">P90 {s4s['p90']}s · P95 {s4s['p95']}s · Max {s4s['max']}s</div></div>
    <div class="card"><div class="k">Private Bytes 峰值中位 / Max</div><div class="v">{ps['median']} MB</div><div class="sub">P95 {ps['p95']} MB · Max {ps['max']} MB</div></div>
    {s1_card}
  </div>

  <div class="grid2">
    <div class="panel">
      <h2>S3 切片耗时区间分布（PASS）</h2>
      {s3_dist_html}
    </div>
    <div class="panel">
      <h2>按单盘/多盘与配置/机型分组（突出 S3 切片速度）</h2>
      <table>
        <thead><tr><th>分组</th><th>总数</th><th>通过</th><th>失败</th><th>通过率</th><th>S2 Med</th><th>S3 Med</th><th>S3 P95</th><th>S4 Med</th><th>Priv Med</th><th>Priv P95</th></tr></thead>
        <tbody>{_render_gui_group_html(summary.get('by_plate_type', {}))}{_render_gui_group_html(summary['by_config_mode'])}{_render_gui_group_html(summary['by_printer_group'])}</tbody>
      </table>
    </div>
  </div>

  <div class="panel">
    <h2>按模型体积分档（S3 切片速度与内存对照）</h2>
    <table>
      <thead><tr><th>体积档位</th><th>总数</th><th>通过</th><th>失败</th><th>通过率</th><th>S2 Med</th><th>S3 Med</th><th>S3 P95</th><th>S4 Med</th><th>Priv Med</th><th>Priv P95</th></tr></thead>
      <tbody>{_render_gui_group_html(summary['by_size_bucket'])}</tbody>
    </table>
  </div>

  {fail_html}

  <div class="toolbar">
    <input id="q" placeholder="搜索文件名 / ID / 机型..." oninput="filterRows()">
    <button class="active" onclick="setFilter('all', this)">全部 ({summary['total']})</button>
    <button onclick="setFilter('pass', this)">仅通过 ({summary['passed']})</button>
    <button onclick="setFilter('fail', this)">仅失败 ({summary['failed']})</button>
    <button onclick="setFilter('native', this)">原生配置</button>
    <button onclick="setFilter('u1_normalized', this)">U1 标准化</button>
    <span class="legend">堆叠总计条：绿=S2加载 · 蓝=S3切片 · 橙=S4导出</span>
  </div>

  <div class="table-wrap">
    <table id="tbl">
      <thead>
        <tr>
          <th onclick="sortCol(0,false)">ID</th>
          <th onclick="sortCol(1,false)">文件名</th>
          <th onclick="sortCol(2,false)">来源机型</th>
          <th onclick="sortCol(3,true)">盘数</th>
          <th onclick="sortCol(4,true)">模型(MB)</th>
          <th onclick="sortCol(5,false)">模式</th>
          <th onclick="sortCol(6,false)">状态</th>
          <th onclick="sortCol(7,true)">S3切片(主指标)</th>
          <th onclick="sortCol(8,true)">S2加载</th>
          <th onclick="sortCol(9,true)">S4导出</th>
          <th onclick="sortCol(10,true)">全链总计</th>
          <th onclick="sortCol(11,true)">Private Bytes(MB)</th>
          <th onclick="sortCol(12,true)">WS峰值</th>
          <th onclick="sortCol(13,true)">CPU峰值</th>
          <th onclick="sortCol(14,true)">G-code(MB)</th>
          <th onclick="sortCol(15,true)">运动段数</th>
          <th onclick="sortCol(16,false)">备注/弹窗</th>
        </tr>
      </thead>
      <tbody>{"".join(trs)}</tbody>
    </table>
  </div>

<script>
let curFilter = 'all';
let sortDir = 1;
let lastCol = -1;
function setFilter(f, btn) {{
  curFilter = f;
  document.querySelectorAll('.toolbar button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  filterRows();
}}
function filterRows() {{
  const kw = document.getElementById('q').value.trim().toLowerCase();
  document.querySelectorAll('#tbl tbody tr').forEach(tr => {{
    let okF = true;
    if (curFilter === 'pass' || curFilter === 'fail') okF = tr.dataset.status === curFilter;
    else if (curFilter === 'native' || curFilter === 'u1_normalized') okF = tr.dataset.mode === curFilter;
    const okKw = !kw || tr.textContent.toLowerCase().includes(kw);
    tr.style.display = (okF && okKw) ? '' : 'none';
  }});
}}
function sortCol(col, isNum) {{
  const tbody = document.querySelector('#tbl tbody');
  const rows = Array.from(tbody.querySelectorAll('tr'));
  sortDir = (lastCol === col) ? -sortDir : (isNum ? -1 : 1);
  lastCol = col;
  rows.sort((a, b) => {{
    const ta = a.children[col], tb = b.children[col];
    if (isNum) return (parseFloat(ta.dataset.v || '0') - parseFloat(tb.dataset.v || '0')) * sortDir;
    return ta.textContent.localeCompare(tb.textContent) * sortDir;
  }});
  rows.forEach(r => tbody.appendChild(r));
}}
</script>
</body>
</html>
"""
    path.write_text(doc, encoding="utf-8")


def _load_checkpoint(ckpt_path: Path) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    if not ckpt_path.exists():
        return done
    for ln in ckpt_path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict) and obj.get("id"):
                done[obj["id"]] = obj
        except json.JSONDecodeError:
            continue
    return done


@contextmanager
def _suppress_memory_warning():
    """测试期间临时关闭 Snapmaker_Orca.conf 的 show_memory_usage_warning（防阻断大图切片），结束还原。"""
    conf = Path(os.environ.get("APPDATA", "")) / "Snapmaker_Orca" / "Snapmaker_Orca.conf"
    orig_bytes: bytes | None = None
    changed = False
    try:
        if conf.is_file():
            orig_bytes = conf.read_bytes()
            txt = orig_bytes.decode("utf-8", errors="replace")
            new_txt, n_sub = re.subn(
                r'("show_memory_usage_warning"\s*:\s*)true\b',
                r"\1false",
                txt,
                count=1,
            )
            if n_sub > 0:
                conf.write_bytes(new_txt.encode("utf-8"))
                changed = True
                print("[CONFIG] 已临时关闭 Snapmaker_Orca.conf 的 show_memory_usage_warning=false", flush=True)
        yield changed
    finally:
        if orig_bytes is not None and changed:
            try:
                conf.write_bytes(orig_bytes)
                print("[CONFIG] 已还原 Snapmaker_Orca.conf 原始配置", flush=True)
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Snapmaker Orca 100-model real GUI performance baseline (Win32 + PrintWindow)")
    ap.add_argument("--exe", default=DEFAULT_EXE)
    ap.add_argument("--models-dir", default=None, help="覆盖模型目录（默认模型仓库 real/，按用例 ID 命名；也接受原文件名的旧目录）")
    ap.add_argument("--s1-runs", type=int, default=5, help="S1 热启动采样次数（另加 1 次预热；0=跳过）")
    ap.add_argument("--ids", default=None, help="指定用例 ID，逗号分隔")
    ap.add_argument("--limit", type=int, default=0, help="最多跑前 N 条")
    ap.add_argument("--load-timeout", type=int, default=300)
    ap.add_argument("--slice-timeout", type=int, default=360)
    ap.add_argument("--export-timeout", type=int, default=120)
    ap.add_argument("--keep-gcode", action="store_true")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--report-only", action="store_true", help="仅基于已有 checkpoint/s1.json 重新生成报告，不启动 Orca")
    ap.add_argument("--out-prefix", default=None)
    args = ap.parse_args()

    exe_path = Path(args.exe)
    if (not args.report_only) and (not exe_path.is_file()):
        print(f"ERROR: exe 不存在: {exe_path}", file=sys.stderr)
        return 2

    settings = get_settings()
    process_names = settings.process_names

    src, cases = get_export_cases()
    if args.models_dir:
        src = Path(args.models_dir)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]
    if args.limit > 0:
        cases = cases[: args.limit]

    ts = time.strftime("%Y%m%d_%H%M%S")
    prefix = Path(args.out_prefix) if args.out_prefix else (PROJECT_ROOT / "data" / "reports" / f"gui_baseline_{ts}")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    ckpt_path = prefix.with_suffix(".checkpoint.jsonl")
    s1_path = prefix.with_suffix(".s1.json")

    if args.report_only:
        if not ckpt_path.exists():
            print(f"ERROR: --report-only 需要已存在的 checkpoint: {ckpt_path}", file=sys.stderr)
            return 2
        s1_data: dict[str, Any] = {}
        if s1_path.exists():
            try:
                s1_data = json.loads(s1_path.read_text(encoding="utf-8"))
            except Exception:
                s1_data = {}
        done_map = _load_checkpoint(ckpt_path)
        print(f"[REPORT-ONLY] 已加载 {len(done_map)} 条 checkpoint 记录 ({ckpt_path})", flush=True)
    else:
        s1_data = {}
        if args.s1_runs > 0:
            if args.resume and s1_path.exists():
                try:
                    loaded_s1 = json.loads(s1_path.read_text(encoding="utf-8"))
                    if int(loaded_s1.get("n", 0)) == args.s1_runs:
                        s1_data = loaded_s1
                        print(f"[RESUME] 已复用 S1 热启动基线 ({s1_path})", flush=True)
                except Exception:
                    s1_data = {}
            if not s1_data:
                s1_data = run_s1_suite(str(exe_path), process_names, args.s1_runs)
                s1_path.write_text(json.dumps(s1_data, ensure_ascii=False, indent=2), encoding="utf-8")

        done_map = {}
        if args.resume:
            done_map = _load_checkpoint(ckpt_path)
            if done_map:
                print(f"[RESUME] 已恢复 {len(done_map)} 条 GUI 用例记录", flush=True)
        else:
            if ckpt_path.exists():
                ckpt_path.unlink()

        base_u1_cfg = build_u1_project_settings(exe_path)
        work_dir = PROJECT_ROOT / "data" / "cache" / f"gui_batch_{ts}"
        work_dir.mkdir(parents=True, exist_ok=True)
        cached_file_xy: list[tuple[int, int]] = []

        with _suppress_memory_warning(), open(ckpt_path, "a", encoding="utf-8") as ckpt_fp:
            for idx, c in enumerate(cases, start=1):
                cid = c["id"]
                if cid in done_map:
                    r = done_map[cid]
                    st = "PASS" if r["ok"] else f"FAIL({r.get('fail_stage', '')})"
                    print(
                        f"[{idx}/{len(cases)}] {cid} [CACHED] -> {st} S2={r['s2_load_s']}s S3={r['s3_slice_s']}s S4={r['s4_export_s']}s "
                        f"Priv={r['private_peak_mb']}MB",
                        flush=True,
                    )
                    continue

                p = case_path(src, c)
                print(f"[{idx}/{len(cases)}] {cid} ({c['printer']}, {c['size_mb']}MB, {c['plates']}盘) {c['file']} ...", flush=True)
                r = run_one_gui_case(
                    str(exe_path),
                    process_names,
                    c,
                    p,
                    work_dir,
                    args.load_timeout,
                    args.slice_timeout,
                    args.export_timeout,
                    cached_file_xy,
                    args.keep_gcode,
                    base_u1_cfg,
                )
                done_map[cid] = r
                ckpt_fp.write(json.dumps(r, ensure_ascii=False) + "\n")
                ckpt_fp.flush()

                st = "PASS" if r["ok"] else f"FAIL({r['fail_stage']})"
                print(
                    f"    -> {st} [{r['config_mode']}] S2={r['s2_load_s']}s S3={r['s3_slice_s']}s S4={r['s4_export_s']}s | "
                    f"CPU={r['cpu_peak_pct']}% | Priv={r['private_peak_mb']}MB | WS={r['ws_peak_mb']}MB | "
                    f"gcode={r['gcode_mb']}MB exit={r['exit_method']} {r['reason']}",
                    flush=True,
                )

        if not args.keep_gcode:
            shutil.rmtree(work_dir, ignore_errors=True)
        kill_all_orca(process_names)

    ordered_rows = [done_map[c["id"]] for c in cases if c["id"] in done_map]
    summary = compute_gui_summary(ordered_rows)
    meta = _collect_meta(exe_path, src, ordered_rows, args.slice_timeout, True)
    meta["cli_method"] = (
        "Pure Win32 HWND state-machine GUI driver (zero OCR in timing windows; "
        "PrintWindow+WinRT OCR only for initial File-menu discovery and unknown dialog text) "
        f"(desktop_isolated={is_isolated_desktop()}, show_memory_usage_warning=false, s1_runs={args.s1_runs}, "
        f"load_timeout={args.load_timeout}s, slice_timeout={args.slice_timeout}s, export_timeout={args.export_timeout}s)"
    )
    th = settings.thresholds
    t_y = th["time"]["yellow_pct"]
    t_r = th["time"]["red_pct"]
    m_y = th["memory"]["yellow_pct"]
    m_r = th["memory"]["red_pct"]
    meta["regression_rule"] = (
        f"耗时黄线 +{t_y}%/红线 +{t_r}%（与 >2*spread）；内存(Private Bytes)黄线 +{m_y}%/红线 +{m_r}%"
    )

    html_p = prefix.with_suffix(".html")
    csv_p = prefix.with_suffix(".csv")
    md_p = prefix.with_suffix(".md")
    json_p = prefix.with_suffix(".json")

    write_gui_csv(ordered_rows, csv_p)
    write_gui_markdown(ordered_rows, meta, s1_data, summary, md_p)
    write_gui_html(ordered_rows, meta, s1_data, summary, html_p)
    json_p.write_text(
        json.dumps({"meta": meta, "s1_hot_startup": s1_data, "summary": summary, "rows": ordered_rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        f"\nGUI 基线完成 {summary['passed']}/{summary['total']} ({summary['pass_rate_pct']}%) | "
        f"S2 median={summary['s2_load_s']['median']}s | S3 median={summary['s3_slice_s']['median']}s (P95={summary['s3_slice_s']['p95']}s) | "
        f"S4 median={summary['s4_export_s']['median']}s | Private Bytes median={summary['private_peak_mb']['median']}MB (max={summary['private_peak_mb']['max']}MB)\n"
        f"报告已生成:\n  HTML: {html_p}\n  MD  : {md_p}\n  CSV : {csv_p}\n  JSON: {json_p}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
