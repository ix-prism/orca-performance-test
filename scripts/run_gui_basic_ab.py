# -*- coding: utf-8 -*-
"""13-model Basic Matrix real GUI paired A/B benchmark: 250-196-e0de1f5 vs 250-197-afbd2c2.

Uses the 3mf-test-models repository (via --models-root or ORCA_PERF_MODELS_ROOT, read-only) for the canonical basic matrix (NOT the 100+ full set):
  - 4 primitives: P_cube, P_cylinder, P_torus, P_sphere (STL via File -> 导入)
  - 1 STEP assembly: M8 (STEP via File -> 导入 + StepMeshDialog auto-confirm & timing)
  - 8 representative real 3MF projects: M1, M2, M5, M6, M7, MB_P1S, M3, M4 (via File -> 打开项目)
    (If LFS file real/GC002.3mf is absent in the primary repo, falls back to local mirror and verifies sha256.)

Also measures in ABAB order:
  - S1.hot (1 warmup + n=3 formal rounds with ORCA_STARTUP_PROFILE=1)
  - S4 multi-format exports on M1 (3mf_normal, 3mf_compact, stl)
  - S6 high-frequency dialogs (preferences, about, calib_temp, calib_pa; repeat=2)

Outputs raw JSON/CSV into data/reports/gui_basic_ab_250_196_vs_197/ and populates an isolated
schema v2.0 ledger in data/perf_store_basic/ without touching the existing 100-model ledger.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import yaml
from pywinauto import Application

FORK_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = FORK_ROOT / "src"
SCRIPTS_ROOT = FORK_ROOT / "scripts"
sys.path.insert(0, str(SRC_ROOT))
sys.path.insert(0, str(SCRIPTS_ROOT))

from orca_perf.config import get_settings  # noqa: E402
from orca_perf.core import datadir as core_dd  # noqa: E402
from orca_perf.core import project_norm as pn  # noqa: E402
from orca_perf.driver import app as dapp  # noqa: E402
from orca_perf.driver import signals  # noqa: E402
from orca_perf.driver import win32gui as g  # noqa: E402
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples  # noqa: E402
from orca_perf.parser import gcode_check, logparse  # noqa: E402
import run_gui_baseline_100 as gui100  # noqa: E402
from run_export_cli import _stat_block  # noqa: E402

g.u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
g.u32.ShowWindow.restype = wt.BOOL
SW_MAXIMIZE = 3

PRIMARY_MODELS_ROOT = Path(os.environ.get("ORCA_PERF_MODELS_ROOT") or (FORK_ROOT.parent / "3mf-test-models"))
FALLBACK_MODELS_ROOT = FORK_ROOT.parent.parent / "3mf-test-models"

EXE_A = Path(os.environ.get("ORCA_EXE_A") or "builds/250-196-e0de1f5/Snapmaker_Orca/snapmaker-orca.exe")
EXE_B = Path(os.environ.get("ORCA_EXE_B") or "builds/250-197-afbd2c2/Snapmaker_Orca/snapmaker-orca.exe")
DLL_A = EXE_A.parent / "Snapmaker_Orca.dll"
DLL_B = EXE_B.parent / "Snapmaker_Orca.dll"

BUILDS: list[dict[str, Any]] = [
    {
        "build_id": "250-196-e0de1f5",
        "display_name": "250-196-e0de1f5",
        "exe": EXE_A,
        "dll": DLL_A,
        "order_ts": "2026-12-01T19:12:22",
        "tags": ["approved", "anchor"],
        "version": "2.5.0-250-196",
        "channel": "ci-artifact",
        "install_method": "portable",
        "notes": "v2.5.0 G-code 优化前基线（13 个基本模型矩阵 ABAB 实测 + S1/S2/S3/S4多格式/S5/S6）",
    },
    {
        "build_id": "250-197-afbd2c2",
        "display_name": "250-197-afbd2c2",
        "exe": EXE_B,
        "dll": DLL_B,
        "order_ts": "2026-12-01T20:39:00",
        "tags": ["candidate"],
        "version": "2.5.0-250-197",
        "channel": "ci-artifact",
        "install_method": "portable",
        "notes": "v2.5.0 G-code 优化候选（13 个基本模型矩阵 ABAB 实测 + S1/S2/S3/S4多格式/S5/S6）",
    },
]

# Ordered from lightest to heaviest for clear progress visibility
BASIC_SAMPLE_ORDER: list[str] = [
    "P_cube",
    "P_cylinder",
    "P_torus",
    "P_sphere",
    "M8",
    "M1",
    "M2",
    "M5",
    "M6",
    "M7",
    "MB_P1S",
    "M3",
    "M4",
]

S6_DIALOG_KEYS: list[str] = ["preferences", "about", "calib_temp", "calib_pa"]

OUT_ROOT = FORK_ROOT / "data" / "reports" / "gui_basic_ab_250_196_vs_197"
CACHE_ROOT = FORK_ROOT / "data" / "cache" / "gui_basic_ab_250_196_vs_197"
STORE_BASIC_DIR = FORK_ROOT / "data" / "perf_store_basic"
DASHBOARD_BASIC_OUT = FORK_ROOT / "data" / "reports" / "Snapmaker_Orca_基本模型性能看板.html"

_SLICE_TIME_RE = re.compile(
    r"(Total time used.*|Total slicing time.*|Slicing.*time.*|Exporting G-code.*|G-code exported.*)",
    re.IGNORECASE,
)
_GCODE_EXPORT_LOG_RE = re.compile(r"Exporting G-code(\.\.\.| finished)", re.IGNORECASE)
_GCODE_PARSE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)"
    r"(?:\[[^\]]*\])?:\s*Exporting G-code(\.\.\.| finished)\s+"
    r"WorkingSet:\s*([\d,]+)MB;\s*PrivateBytes:\s*([\d,]+)MB;\s*Pagefile\(peak\):\s*([\d,]+)MB\(([\d,]+)MB\)",
    re.IGNORECASE,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _kill_all_orca() -> None:
    names = {n.lower() for n in get_settings().process_names}
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info.get("name") or "").lower() in names:
                p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def _write_golden_conf(dd: Path) -> None:
    conf = core_dd.golden_conf()
    conf["app"]["privacy_policy_isagree"] = True
    conf["app"]["show_splash_screen"] = False
    conf["app"]["show_hints"] = False
    conf["app"]["show_daily_tips"] = False
    conf["app"]["backup_switch"] = False
    conf["app"]["single_instance"] = False
    conf["app"]["show_memory_usage_warning"] = False
    conf["app"]["log_severity_level"] = "info"
    # Keep enable_step_mesh_setting at default (true) so M8 STEP dialog is genuinely measured
    core_dd.write_conf(dd, conf)


def _ensure_golden_for_build(label: str, exe: Path) -> Path:
    golden_dir = (CACHE_ROOT / f"golden_{label}").resolve()
    if (golden_dir / "Snapmaker_Orca.conf").is_file() and (golden_dir / "web").is_dir() and (golden_dir / "system").is_dir():
        return golden_dir
    shutil.rmtree(golden_dir, ignore_errors=True)
    _write_golden_conf(golden_dir)
    _kill_all_orca()
    time.sleep(0.5)
    print(f"[WARM-GOLDEN] {label} initializing {golden_dir} ...", flush=True)
    proc = subprocess.Popen([str(exe), "--datadir", str(golden_dir)], cwd=str(exe.parent))
    try:
        dl = time.perf_counter() + 90.0
        while time.perf_counter() < dl and proc.poll() is None:
            try:
                conn = Application(backend="win32").connect(process=proc.pid, timeout=2)
                main_w = g.find_main_window(conn)
                if main_w is not None and main_w.is_visible():
                    prep = g.find_ctrl(main_w, "准备")
                    if prep is not None and prep.is_visible() and bool(g.u32.IsWindowEnabled(prep.handle)):
                        g.u32.ShowWindow(main_w.handle, SW_MAXIMIZE)
                        time.sleep(2.0)
                        break
            except Exception:
                pass
            time.sleep(0.4)
    finally:
        try:
            dapp.quit_orca(proc.pid, graceful_s=20)
        except Exception:
            _kill_all_orca()
    for sub in ("log", "snapshots"):
        shutil.rmtree(golden_dir / sub, ignore_errors=True)
    print(f"[WARM-GOLDEN] {label} ready.", flush=True)
    return golden_dir


def load_basic_cases(models_root: Path, fallback_root: Path) -> list[dict[str, Any]]:
    samples_yaml = FORK_ROOT / "config" / "samples.yaml"
    samples_cfg = yaml.safe_load(samples_yaml.read_text(encoding="utf-8"))["samples"]

    cat_by_id: dict[str, dict[str, Any]] = {}
    for root in (models_root, fallback_root):
        cat_p = root / "catalog" / "real_cases.json"
        if cat_p.is_file():
            for item in json.loads(cat_p.read_text(encoding="utf-8")).get("cases", []):
                cat_by_id.setdefault(item["id"], item)

    cases: list[dict[str, Any]] = []
    for sid in BASIC_SAMPLE_ORDER:
        meta = samples_cfg[sid]
        rel = meta["repo_path"]
        p = models_root / rel
        source_repo = str(models_root)
        if not p.is_file():
            alt = fallback_root / rel
            if alt.is_file():
                p = alt
                source_repo = str(fallback_root)
            else:
                raise FileNotFoundError(f"Sample {sid} ({rel}) missing in both {models_root} and {fallback_root}")

        expected_sha = str(meta.get("sha256") or "")
        actual_sha = _sha256_file(p)
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(f"SHA256 mismatch for {sid} ({p}): got {actual_sha}, expected {expected_sha}")

        cid = meta.get("case_id")
        cat = cat_by_id.get(cid, {}) if cid else {}
        fmt = (meta.get("formats") or ["3MF"])[0]
        size_mb = round(p.stat().st_size / 1024 / 1024, 3)
        printer = cat.get("printer") or ("Snapmaker U1 (0.4 nozzle)" if fmt != "3MF" else "Snapmaker U1")
        plates = int(cat.get("plates") or 1)
        objects = int(cat.get("objects") or (11 if sid == "M8" else 1))
        triangles = int(meta.get("faces") or cat.get("triangles") or 0)
        display_file = f"{meta['name']} ({p.name})"

        cases.append({
            "id": sid,
            "name": meta["name"],
            "spec": meta.get("spec") or "",
            "format": fmt,
            "case_id": cid or "",
            "file": display_file,
            "repo_path": rel,
            "path": p.resolve(),
            "source_repo": source_repo,
            "sha256": actual_sha,
            "printer": printer,
            "plates": plates,
            "objects": objects,
            "triangles": triangles,
            "size_mb": size_mb,
        })
    return cases


def _extract_logs(log_dir: Path) -> tuple[list[str], dict[str, Any]]:
    if not log_dir.is_dir():
        return [], {}
    gcode_lines: list[tuple[int, str]] = []
    other_lines: list[tuple[int, str]] = []
    start_info = end_info = None
    seq = 0
    for lp in sorted(log_dir.glob("*.log*")):
        try:
            txt = lp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for ln in txt.splitlines():
            s = ln.strip()
            if not s:
                continue
            if _GCODE_EXPORT_LOG_RE.search(s):
                gcode_lines.append((seq, s[:240]))
                seq += 1
                m = _GCODE_PARSE_RE.search(s)
                if m:
                    ts_str, kind, ws_s, priv_s, _pf_s, _pfp_s = m.groups()
                    rec = {
                        "ts_str": ts_str,
                        "ts": datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S.%f"),
                        "ws_mb": int(ws_s.replace(",", "")),
                        "priv_mb": int(priv_s.replace(",", "")),
                    }
                    if kind == "...":
                        start_info = rec
                    else:
                        end_info = rec
            elif _SLICE_TIME_RE.search(s):
                other_lines.append((seq, s[:200]))
                seq += 1

    kept = sorted(gcode_lines + other_lines[-8:], key=lambda x: x[0])
    parsed: dict[str, Any] = {}
    if start_info is not None and end_info is not None:
        gen_s = (end_info["ts"] - start_info["ts"]).total_seconds()
        parsed = {
            "gcode_gen_s": round(max(0.0, gen_s), 3),
            "gcode_gen_t_start": start_info["ts_str"].split()[1][:12],
            "gcode_gen_t_end": end_info["ts_str"].split()[1][:12],
            "gcode_gen_priv_start_mb": start_info["priv_mb"],
            "gcode_gen_priv_end_mb": end_info["priv_mb"],
            "gcode_gen_priv_delta_mb": end_info["priv_mb"] - start_info["priv_mb"],
            "gcode_gen_ws_end_mb": end_info["ws_mb"],
        }
    return [item[1] for item in kept], parsed


def _wait_gui_ready(pid: int, dialogs_log: list[str], timeout_s: float = 90.0):
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            conn = Application(backend="win32").connect(process=pid, timeout=2)
            for w in g.safe_windows(conn):
                try:
                    t = (w.window_text() or "").strip()
                    if "恢复" in t and w.is_visible():
                        clicked = g.click_dialog_btn(w, ("否", "No", "不恢复"))
                        if clicked:
                            dialogs_log.append(f"恢复->{clicked}")
                except Exception:
                    continue
            main_w = g.find_main_window(conn)
            if main_w is not None and main_w.is_visible():
                prep = g.find_ctrl(main_w, "准备")
                if prep is not None and prep.is_visible() and bool(g.u32.IsWindowEnabled(prep.handle)):
                    if not any("恢复" in (w.window_text() or "") and w.is_visible() for w in g.safe_windows(conn)):
                        g.u32.ShowWindow(main_w.handle, SW_MAXIMIZE)
                        time.sleep(1.5)
                        g.scan_dialogs(conn, dialogs_log)
                        return conn, main_w
        except Exception:
            pass
        time.sleep(0.25)
    raise g.GuiStepError("S1_launch", f"等待主窗口及「准备」控件超时 >{timeout_s:.0f}s", dialogs_log)


def _slice_peak_mb(samples: list[Any], t0: float, t1: float) -> float:
    sub = [s.private_mb for s in samples if t0 <= s.t <= t1]
    if not sub:
        sub = [s.private_mb for s in samples if (t0 - 0.6) <= s.t <= (t1 + 0.6)]
    return round(max(sub), 1) if sub else 0.0


def _cv(vals: list[float]) -> float:
    if len(vals) < 2 or statistics.mean(vals) <= 0:
        return 0.0
    return round(statistics.stdev(vals) / statistics.mean(vals) * 100.0, 2)


# ---------------------------------------------------------------------------
# Stage A: S1 Hot Startup (ABAB paired)

def _run_s1_once(label: str, exe: Path, golden_dir: Path, tag: str, round_idx: int) -> dict[str, Any]:
    _kill_all_orca()
    time.sleep(0.8)
    run_dd = (CACHE_ROOT / "s1_run" / f"{tag}_{label}").resolve()
    shutil.rmtree(run_dd, ignore_errors=True)
    shutil.copytree(golden_dir, run_dd, ignore=shutil.ignore_patterns("golden.json"))

    env = os.environ.copy()
    env["ORCA_STARTUP_PROFILE"] = "1"
    startup_dialogs: list[str] = []
    t0 = time.perf_counter()
    proc = subprocess.Popen([str(exe), "--datadir", str(run_dd)], cwd=str(exe.parent), env=env)
    try:
        create_epoch = psutil.Process(proc.pid).create_time()
    except psutil.NoSuchProcess:
        create_epoch = time.time()
    sampler = ProcessSampler([proc.pid], interval_s=0.25)
    sampler.start()

    t_vis = t_int = None
    reason = ""
    exit_method = "unknown"
    ms_info: dict[str, Any] = {}
    ok = False
    try:
        deadline = time.perf_counter() + 90.0
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"进程提前退出 rc={proc.returncode}")
            try:
                conn = Application(backend="win32").connect(process=proc.pid, timeout=2)
                for w in g.safe_windows(conn):
                    try:
                        t = (w.window_text() or "").strip()
                        if "恢复" in t and w.is_visible():
                            clicked = g.click_dialog_btn(w, ("否", "No", "不恢复"))
                            if clicked:
                                startup_dialogs.append(f"恢复->{clicked}")
                    except Exception:
                        continue
                main_w = g.find_main_window(conn)
                if main_w is not None and main_w.is_visible():
                    if t_vis is None:
                        t_vis = time.perf_counter()
                    prep = g.find_ctrl(main_w, "准备")
                    if prep is not None and prep.is_visible() and bool(g.u32.IsWindowEnabled(prep.handle)):
                        if not any("恢复" in (w.window_text() or "") and w.is_visible() for w in g.safe_windows(conn)):
                            t_int = time.perf_counter()
                            g.u32.ShowWindow(main_w.handle, SW_MAXIMIZE)
                            break
            except Exception:
                pass
            time.sleep(0.08)
        if t_int is None:
            raise RuntimeError("90s 内主窗口未就绪")

        log_dir = run_dd / "log"
        log_p = None
        dl = time.perf_counter() + 20.0
        while time.perf_counter() < dl:
            log_p = logparse.find_log_for_launch(log_dir, datetime.fromtimestamp(create_epoch))
            if log_p is not None and logparse.ANCHOR_READY in log_p.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.3)
        if log_p is None:
            raise RuntimeError(f"未找到日志 {log_dir}")
        ms_info = logparse.startup_milestones(log_p, create_epoch)
        if "t_show_ms" not in ms_info or "t_ready_ms" not in ms_info:
            raise RuntimeError(f"日志缺少启动锚点: {ms_info}")
        ok = len(startup_dialogs) == 0
        if not ok:
            reason = f"存在恢复弹窗: {startup_dialogs}"
    except Exception as exc:
        ok = False
        reason = str(exc)
    finally:
        samples = sampler.stop()
        try:
            exit_method = dapp.quit_orca(proc.pid, graceful_s=20.0)
        except Exception:
            _kill_all_orca()
            exit_method = "killed"
        _kill_all_orca()
        shutil.rmtree(run_dd, ignore_errors=True)

    sm = summarize_samples(samples)
    return {
        "tag": tag,
        "round_idx": round_idx,
        "build": label,
        "ok": ok,
        "t_show_s": round(ms_info["t_show_ms"] / 1000.0, 3) if "t_show_ms" in ms_info else 0.0,
        "t_ready_s": round(ms_info["t_ready_ms"] / 1000.0, 3) if "t_ready_ms" in ms_info else 0.0,
        "visible_s": round(t_vis - t0, 2) if t_vis else 0.0,
        "interactive_s": round(t_int - t0, 2) if t_int else 0.0,
        "private_peak_mb": sm.get("private_peak_mb", 0.0),
        "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
        "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
        "startup_dialogs": startup_dialogs,
        "exit_method": exit_method,
        "profile": ms_info.get("profile", {}),
        "reason": reason,
    }


def _summarize_s1(warmup: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [r for r in runs if r["ok"]]
    vis = [r["visible_s"] for r in valid]
    inter = [r["interactive_s"] for r in valid]
    tshow = [r["t_show_s"] for r in valid]
    tready = [r["t_ready_s"] for r in valid]
    priv = [r["private_peak_mb"] for r in valid]
    ws = [r["ws_peak_mb"] for r in valid]
    return {
        "n": len(runs),
        "valid_n": len(valid),
        "warmup": warmup,
        "t_show_s": {**_stat_block(tshow, 3), "cv_pct": _cv(tshow)},
        "t_ready_s": {**_stat_block(tready, 3), "cv_pct": _cv(tready)},
        "visible_s": {**_stat_block(vis, 2), "cv_pct": _cv(vis)},
        "interactive_s": {**_stat_block(inter, 2), "cv_pct": _cv(inter)},
        "private_peak_mb": {**_stat_block(priv, 1), "cv_pct": _cv(priv)},
        "ws_peak_mb": {**_stat_block(ws, 1), "cv_pct": _cv(ws)},
        "runs": runs,
    }


def run_s1_ab(goldens: dict[str, Path], rounds: int, s1_cache_path: Path, resume: bool) -> dict[str, Any]:
    if resume and s1_cache_path.is_file():
        cached = json.loads(s1_cache_path.read_text(encoding="utf-8"))
        if all(b["build_id"] in cached for b in BUILDS):
            print(f"[S1] Using cached S1 AB results from {s1_cache_path}", flush=True)
            return cached

    warmups: dict[str, dict[str, Any]] = {}
    for b in BUILDS:
        lbl = b["build_id"]
        print(f"[S1] Warmup {lbl} ...", flush=True)
        w = _run_s1_once(lbl, b["exe"], goldens[lbl], "warmup", 0)
        warmups[lbl] = w
        print(
            f"    -> warmup {lbl} ok={w['ok']} t_ready={w['t_ready_s']}s interactive={w['interactive_s']}s "
            f"Priv={w['private_peak_mb']}MB {w['reason']}",
            flush=True,
        )

    runs_by_b: dict[str, list[dict[str, Any]]] = {b["build_id"]: [] for b in BUILDS}
    for r_idx in range(1, rounds + 1):
        order = BUILDS if (r_idx % 2 == 1) else list(reversed(BUILDS))
        for b in order:
            lbl = b["build_id"]
            rec = _run_s1_once(lbl, b["exe"], goldens[lbl], f"hot_{r_idx}", r_idx)
            runs_by_b[lbl].append(rec)
            print(
                f"[S1 {r_idx}/{rounds}] {lbl} ok={rec['ok']} t_show={rec['t_show_s']}s t_ready={rec['t_ready_s']}s "
                f"interactive={rec['interactive_s']}s Priv={rec['private_peak_mb']}MB {rec['reason']}",
                flush=True,
            )

    out = {b["build_id"]: _summarize_s1(warmups[b["build_id"]], runs_by_b[b["build_id"]]) for b in BUILDS}
    s1_cache_path.parent.mkdir(parents=True, exist_ok=True)
    s1_cache_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Stage B: 13 Basic Models Full GUI Chain (S2 -> S3 -> S4 gcode -> S5)

def _run_model_attempt(
    label: str,
    exe: Path,
    golden_dir: Path,
    case: dict[str, Any],
    input_path: Path,
    config_mode: str,
    source_printer: str,
    blanked: list[str],
    expect: dict[str, Any],
    load_timeout_s: int = 300,
    slice_timeout_s: int = 600,
    export_timeout_s: int = 120,
) -> tuple[dict[str, Any], bool]:
    _kill_all_orca()
    time.sleep(0.8)

    cid = case["id"]
    is_project = input_path.suffix.lower() == ".3mf" and bool(pn.project_printer(input_path))
    run_work = (CACHE_ROOT / "run" / f"{cid}_{label}_{config_mode}").resolve()
    shutil.rmtree(run_work, ignore_errors=True)
    run_dd = (run_work / "dd").resolve()
    out_dir = (run_work / "out").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(golden_dir, run_dd, ignore=shutil.ignore_patterns("golden.json"))
    g._FILE_MENU_XY.clear()

    dialogs_log: list[str] = []
    t0_launch = time.perf_counter()
    proc = subprocess.Popen([str(exe), "--datadir", str(run_dd)], cwd=str(exe.parent))
    sampler = ProcessSampler([proc.pid], interval_s=0.5)
    sampler.start()

    fail_stage = ""
    reason = ""
    exit_method = "unknown"
    s2_s = s3_s = s4_s = 0.0
    s2_evidence = s3_evidence = ""
    eff_printer = eff_process = ""
    idle_priv = post_load_priv = 0.0
    t_s2_e0 = t_s2_e1 = t_s3_e0 = t_s3_e1 = t_s4_e0 = t_s4_e1 = 0.0
    step_param_dialog = False
    step_dialog_ms: float | None = None
    chk = None
    preset_check = ""
    native_slice_disabled = False

    def _alive() -> bool:
        return proc.poll() is None

    def _epoch(t_perf: float) -> float:
        return time.time() - (time.perf_counter() - t_perf)

    try:
        conn, main_w = _wait_gui_ready(proc.pid, dialogs_log, timeout_s=90.0)
        time.sleep(0.6)
        idle_priv = sampler.samples[-1].private_mb if sampler.samples else 0.0

        # ---- S2: Open Project (.3mf) OR Import (.stl / .step) ----
        if is_project:
            r2 = g.open_project(conn, main_w, proc.pid, input_path, load_timeout_s, _alive)
            dialogs_log.extend(r2["project_dialogs"])
            s2_s = round(r2["t_end"] - r2["t_start"], 2)
            s2_evidence = r2["evidence"]
            t_s2_e0, t_s2_e1 = _epoch(r2["t_start"]), _epoch(r2["t_end"])
            eff_printer, eff_process = r2["printer"], r2["process"]
        else:
            title_before = main_w.window_text() or ""
            dlg = g.open_import_dialog(conn, main_w, proc.pid, timeout_s=10.0)
            t_start = g.fill_and_open(dlg, input_path)
            if input_path.suffix.lower() in (".step", ".stp"):
                t_sd0 = time.perf_counter()
                state = dapp.confirm_step_import_dialog(conn, timeout_s=6.0, settle_s=30.0)
                step_dialog_ms = round((time.perf_counter() - t_sd0) * 1000.0, 1)
                if state == "stuck":
                    raise g.GuiStepError("S2_step_dialog", "StepMeshDialog 出现但未能关闭", dialogs_log)
                step_param_dialog = state == "confirmed"
                if step_param_dialog:
                    dialogs_log.append(f"StepMeshDialog->{step_dialog_ms}ms")
            w = g.wait_load_done(conn, main_w, _alive, t_start, title_before, load_timeout_s, dialogs_log, require_title=False)
            s2_s = round(w["t_end"] - t_start, 2)
            s2_evidence = w["evidence"]
            t_s2_e0, t_s2_e1 = _epoch(t_start), _epoch(w["t_end"])
            time.sleep(0.6)
            eff_printer, eff_process = g.read_effective_presets(main_w)
        post_load_priv = sampler.samples[-1].private_mb if sampler.samples else 0.0

        # ---- S3: Slice single plate ----
        try:
            r3 = g.slice_plate(conn, main_w, slice_timeout_s, _alive)
        except g.GuiStepError as e3:
            if e3.stage == "S3_precheck" and "切片单盘" in str(e3):
                native_slice_disabled = True
            raise
        dialogs_log.extend(r3["dialogs"])
        s3_s = round(r3["t_end"] - r3["t_start"], 2)
        s3_evidence = r3["evidence"]
        t_s3_e0, t_s3_e1 = _epoch(r3["t_start"]), _epoch(r3["t_end"])

        # ---- S4: Export pure *.gcode ----
        out_gcode = (out_dir / f"{cid}_{label}_plate1.gcode").resolve()
        r4 = g.export_gcode(conn, main_w, out_gcode, dialog_timeout_s=20.0)
        t_s4_e0 = _epoch(r4["t_start"])
        t_end_s4 = signals.wait_file_write_complete(out_gcode, timeout_s=export_timeout_s, min_stable_s=1.0, poll_s=0.1)
        t_s4_e1 = time.time() - 1.0
        s4_s = round(max(0.01, t_end_s4 - r4["t_start"]), 2)

        chk = gcode_check.check(out_gcode)
        if not chk.ok:
            fail_stage = "S4_gcode_check"
            raise RuntimeError(f"G-code 校验失败: {chk.reason}")

        pc = gcode_check.verify_presets(out_gcode, expect, printer_prefix="" if expect else "Snapmaker U1")
        preset_check = f"ok({pc.checked})" if pc.ok else pc.reason
        if str(pc.actual.get("post_process", "")).strip(' ;"'):
            fail_stage = "S4_post_process"
            raise RuntimeError(f"post_process 非空: {pc.actual.get('post_process')!r}")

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
        try:
            exit_method = dapp.quit_orca(proc.pid, graceful_s=25.0)
        except Exception:
            _kill_all_orca()
            exit_method = "killed"
        _kill_all_orca()
        time.sleep(0.8)

    log_hints, log_parsed = _extract_logs(run_dd / "log")
    shutil.rmtree(run_work, ignore_errors=True)

    sm = summarize_samples(samples)
    total_s = round(s2_s + s3_s + s4_s, 2) if ok else round(time.perf_counter() - t0_launch, 2)
    export_mb_s = round(chk.size_mb / s4_s, 2) if (chk and chk.ok and s4_s > 0) else 0.0

    row: dict[str, Any] = {
        "id": cid,
        "build": label,
        "file": case["file"],
        "repo_path": case["repo_path"],
        "format": case["format"],
        "sha256": case["sha256"],
        "printer": case["printer"],
        "source_printer": source_printer or case["printer"],
        "plates": case["plates"],
        "objects": case["objects"],
        "triangles": case["triangles"],
        "model_mb": case["size_mb"],
        "ok": ok,
        "fail_stage": "" if ok else fail_stage,
        "config_mode": config_mode,
        "preset_check": preset_check,
        "post_process_blanked": "; ".join(blanked),
        "effective_printer": eff_printer,
        "effective_process": eff_process,
        "exit_method": exit_method,
        "s2_load_s": s2_s,
        "s2_evidence": s2_evidence,
        "step_param_dialog": step_param_dialog,
        "step_dialog_ms": step_dialog_ms,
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
        "s2_private_peak_mb": _slice_peak_mb(samples, t_s2_e0, t_s2_e1) if t_s2_e1 > t_s2_e0 else 0.0,
        "s3_private_peak_mb": _slice_peak_mb(samples, t_s3_e0, t_s3_e1) if t_s3_e1 > t_s3_e0 else 0.0,
        "s4_private_peak_mb": _slice_peak_mb(samples, t_s4_e0, t_s4_e1) if t_s4_e1 > t_s4_e0 else 0.0,
        "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
        "commit_peak_mb": sm.get("commit_peak_mb", 0.0),
        "threads_peak": sm.get("threads_peak", 0),
        "handles_peak": sm.get("handles_peak", 0),
        "read_mb_s_peak": sm.get("read_mb_s_peak", 0.0),
        "write_mb_s_peak": sm.get("write_mb_s_peak", 0.0),
        "gcode_mb": chk.size_mb if chk else 0.0,
        "motion_segments": chk.motion_segments if chk else 0,
        "has_end_mark": chk.has_end_mark if chk else False,
        "gcode_gen_s": log_parsed.get("gcode_gen_s", 0.0),
        "gcode_gen_t_start": log_parsed.get("gcode_gen_t_start", ""),
        "gcode_gen_t_end": log_parsed.get("gcode_gen_t_end", ""),
        "gcode_gen_priv_start_mb": log_parsed.get("gcode_gen_priv_start_mb", 0),
        "gcode_gen_priv_end_mb": log_parsed.get("gcode_gen_priv_end_mb", 0),
        "gcode_gen_priv_delta_mb": log_parsed.get("gcode_gen_priv_delta_mb", 0),
        "gcode_gen_ws_end_mb": log_parsed.get("gcode_gen_ws_end_mb", 0),
        "dialogs": "; ".join(dialogs_log),
        "log_hints": log_hints,
        "reason": reason[:220],
        "_wall_total_s": total_s,
    }
    return row, native_slice_disabled


def run_one_case_build(label: str, exe: Path, golden_dir: Path, case: dict[str, Any]) -> dict[str, Any]:
    cid = case["id"]
    src_path: Path = case["path"]
    prep_dir = (CACHE_ROOT / "prep" / f"{cid}_{label}").resolve()
    shutil.rmtree(prep_dir, ignore_errors=True)
    prep_dir.mkdir(parents=True, exist_ok=True)
    try:
        prep = pn.prepare_input(src_path, prep_dir, exe)
        row, native_slice_disabled = _run_model_attempt(
            label,
            exe,
            golden_dir,
            case,
            prep["path"],
            prep["config_mode"],
            prep["source_printer"],
            prep["post_process_blanked"],
            prep["expect"],
        )
        if (not row["ok"]) and native_slice_disabled and prep["config_mode"] == "native" and src_path.suffix.lower() == ".3mf":
            norm_path = pn.make_u1_normalized_3mf(src_path, prep_dir / f"{src_path.stem}_u1.3mf", pn.build_u1_project_settings(exe))
            expect2 = pn.expectation(norm_path, exe)
            blanked2 = pn.post_process_scripts(pn.read_project_settings(src_path))
            row2, _ = _run_model_attempt(
                label,
                exe,
                golden_dir,
                case,
                norm_path,
                "u1_normalized",
                prep["source_printer"],
                blanked2,
                expect2,
            )
            row2["dialogs"] = (row2.get("dialogs", "") + "; native_slice_disabled").strip("; ")
            return row2
        return row
    finally:
        shutil.rmtree(prep_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Stage C: S4 Multi-format Exports (3MF normal/compact + STL on M1) & S6 Dialogs

def _validate_3mf(path: Path) -> tuple[bool, float]:
    if not path.is_file() or path.stat().st_size <= 100:
        return False, 0.0
    try:
        with zipfile.ZipFile(path, "r") as z:
            names = z.namelist()
            ok = any(n.lower().endswith(".model") for n in names)
    except zipfile.BadZipFile:
        return False, 0.0
    return ok, round(path.stat().st_size / 1024 / 1024, 3)


def _validate_stl(path: Path) -> tuple[bool, float]:
    if not path.is_file() or path.stat().st_size <= 84:
        return False, 0.0
    return True, round(path.stat().st_size / 1024 / 1024, 3)


def _run_extras_for_build(label: str, exe: Path, golden_dir: Path, m1_case: dict[str, Any], s6_repeat: int = 2) -> dict[str, Any]:
    _kill_all_orca()
    time.sleep(0.8)
    run_work = (CACHE_ROOT / "extras" / label).resolve()
    shutil.rmtree(run_work, ignore_errors=True)
    run_dd = (run_work / "dd").resolve()
    out_dir = (run_work / "out").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(golden_dir, run_dd, ignore=shutil.ignore_patterns("golden.json"))
    g._FILE_MENU_XY.clear()

    proc = subprocess.Popen([str(exe), "--datadir", str(run_dd)], cwd=str(exe.parent))
    dialogs_log: list[str] = []
    s6_items: dict[str, dict[str, Any]] = {}
    s4_extra: dict[str, dict[str, Any]] = {}

    def _alive() -> bool:
        return proc.poll() is None

    try:
        conn, main_w = _wait_gui_ready(proc.pid, dialogs_log, timeout_s=90.0)
        time.sleep(0.8)

        # ---- S6 Dialogs ----
        for dk in S6_DIALOG_KEYS:
            vals_ms: list[float] = []
            errs: list[str] = []
            for rep in range(1, s6_repeat + 1):
                try:
                    res = g.measure_dialog_open(conn, main_w, proc.pid, dk, timeout_s=15.0, via="menu")
                    dt_ms = round((res["t_end"] - res["t_start"]) * 1000.0, 1)
                    vals_ms.append(dt_ms)
                    time.sleep(0.4)
                except Exception as exc:
                    errs.append(f"r{rep}:{exc}")
            s6_items[dk] = {
                "ok": len(vals_ms) == s6_repeat,
                "n": len(vals_ms),
                "median_ms": round(statistics.median(vals_ms), 1) if vals_ms else None,
                "runs_ms": vals_ms,
                "errors": errs,
            }
            print(f"[S6] {label} {dk} -> med={s6_items[dk]['median_ms']}ms runs={vals_ms} {errs}", flush=True)

        # ---- S4 Multi-format Exports on M1 ----
        r2 = g.open_project(conn, main_w, proc.pid, m1_case["path"], 180, _alive)
        print(f"[S4-MULTI] {label} loaded M1 in {r2['t_end'] - r2['t_start']:.2f}s", flush=True)
        time.sleep(0.8)

        specs = [
            ("export_3mf_normal", "3mf_normal", out_dir / f"M1_{label}_normal.3mf"),
            ("export_3mf_compact", "3mf_compact", out_dir / f"M1_{label}_compact.3mf"),
            ("export_stl", "stl", out_dir / f"M1_{label}.stl"),
        ]
        for slot_name, fmt, out_p in specs:
            try:
                if fmt == "3mf_normal":
                    r = g.export_project_3mf(conn, main_w, proc.pid, out_p, compact=False, dialog_timeout_s=20.0)
                elif fmt == "3mf_compact":
                    r = g.export_project_3mf(conn, main_w, proc.pid, out_p, compact=True, dialog_timeout_s=20.0)
                else:
                    r = g.export_stl(conn, main_w, proc.pid, out_p, dialog_timeout_s=20.0)
                t_end = signals.wait_file_write_complete(out_p, timeout_s=90, min_stable_s=1.0, poll_s=0.1)
                dur_s = round(max(0.01, t_end - r["t_start"]), 3)
                valid, sz_mb = _validate_stl(out_p) if fmt == "stl" else _validate_3mf(out_p)
                s4_extra[slot_name] = {
                    "ok": valid,
                    "sample": "M1",
                    "median_s": dur_s,
                    "size_mb": sz_mb,
                    "throughput_mb_s": round(sz_mb / dur_s, 2) if dur_s > 0 else 0.0,
                }
                print(f"[S4-MULTI] {label} {slot_name} -> ok={valid} {dur_s}s ({sz_mb} MB)", flush=True)
                time.sleep(0.5)
            except Exception as exc:
                s4_extra[slot_name] = {"ok": False, "sample": "M1", "error": str(exc)}
                print(f"[S4-MULTI] {label} {slot_name} FAILED: {exc}", flush=True)
    finally:
        try:
            dapp.quit_orca(proc.pid, graceful_s=20.0)
        except Exception:
            _kill_all_orca()
        _kill_all_orca()
        shutil.rmtree(run_work, ignore_errors=True)

    return {
        "s6_dialogs": {"repeat": s6_repeat, "items": s6_items},
        "s4_extra": s4_extra,
    }


def run_extras_ab(goldens: dict[str, Path], m1_case: dict[str, Any], extras_cache: Path, resume: bool) -> dict[str, Any]:
    if resume and extras_cache.is_file():
        cached = json.loads(extras_cache.read_text(encoding="utf-8"))
        if all(b["build_id"] in cached for b in BUILDS):
            print(f"[EXTRAS] Using cached S4-multi & S6 results from {extras_cache}", flush=True)
            return cached
    out: dict[str, Any] = {}
    for b in BUILDS:
        lbl = b["build_id"]
        out[lbl] = _run_extras_for_build(lbl, b["exe"], goldens[lbl], m1_case, s6_repeat=2)
    extras_cache.parent.mkdir(parents=True, exist_ok=True)
    extras_cache.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Checkpoint, Export & Store Population

def _load_ckpt(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    done: dict[tuple[str, str], dict[str, Any]] = {}
    if not path.exists():
        return done
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict) and obj.get("id") and obj.get("build"):
                done[(obj["id"], obj["build"])] = obj
        except Exception:
            continue
    return done


def _export_build_artifacts(
    bmeta: dict[str, Any],
    models_root: Path,
    ordered_ids: list[str],
    rows_map: dict[tuple[str, str], dict[str, Any]],
    s1_data: dict[str, Any],
    extras_data: dict[str, Any],
) -> Path:
    label = bmeta["build_id"]
    exe = bmeta["exe"]
    rows = [rows_map[(cid, label)] for cid in ordered_ids if (cid, label) in rows_map]
    summary = gui100.compute_gui_summary(rows)
    meta = gui100._collect_meta(exe, models_root, rows, 600, True)
    meta["dataset"] = "basic_13_matrix"
    meta["cli_method"] = (
        "Pure Win32 HWND state-machine GUI driver + ABAB paired comparison on 13 basic models "
        "(isolated golden datadir, log_severity_level=info, STEP dialog + S4 multi-format + S6 dialogs)"
    )
    csv_p = OUT_ROOT / f"gui_basic_{label}.csv"
    json_p = OUT_ROOT / f"gui_basic_{label}.json"
    gui100.write_gui_csv(rows, csv_p)
    payload = {
        "meta": meta,
        "s1_hot_startup": s1_data,
        "extras": extras_data,
        "summary": summary,
        "rows": rows,
    }
    json_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return json_p


def populate_basic_store(
    build_jsons: dict[str, Path],
    rows_map: dict[tuple[str, str], dict[str, Any]],
    extras_by_build: dict[str, Any],
    store_dir: Path,
) -> None:
    import perf_store as ps

    if store_dir.exists():
        shutil.rmtree(store_dir)
    store_dir.mkdir(parents=True, exist_ok=True)
    ps._write_json(store_dir / "schema.json", ps.build_schema_doc())

    for bmeta in BUILDS:
        bid = bmeta["build_id"]
        inc = ps.parse_source_to_build(
            src_path=build_jsons[bid],
            build_id=bid,
            display_name=bmeta["display_name"],
            dll_path=bmeta["dll"],
            order_ts=bmeta["order_ts"],
            tags=bmeta["tags"],
            notes=bmeta["notes"],
            version=bmeta["version"],
            channel=bmeta["channel"],
            install_method=bmeta["install_method"],
            dataset="basic_13_matrix",
        )
        ps.add_or_merge_build(store_dir, inc, source_label=str(build_jsons[bid]), overwrite=True)

    ps.rebuild_history(store_dir, anchor_override=BUILDS[0]["build_id"])
    errs = ps.validate_store(store_dir)
    if errs:
        raise RuntimeError(f"perf_store_basic validation failed: {errs}")
    print(f"[STORE] Validated basic store OK -> {store_dir}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="13-model Basic Matrix GUI A/B Benchmark")
    ap.add_argument("--models-root", type=Path, default=PRIMARY_MODELS_ROOT)
    ap.add_argument("--fallback-root", type=Path, default=FALLBACK_MODELS_ROOT)
    ap.add_argument("--s1-rounds", type=int, default=3)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--skip-s1", action="store_true")
    ap.add_argument("--skip-extras", action="store_true")
    ap.add_argument("--ids", default="", help="Comma-separated subset of BASIC_SAMPLE_ORDER")
    ap.add_argument("--store-only", action="store_true", help="Only rebuild JSON store from existing checkpoint/s1/extras")
    args = ap.parse_args()

    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    ckpt_path = OUT_ROOT / "gui_basic_runs.jsonl"
    s1_cache = OUT_ROOT / "s1_hot_basic_ab.json"
    extras_cache = OUT_ROOT / "extras_basic_ab.json"

    cases = load_basic_cases(args.models_root, args.fallback_root)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]

    print(f"=== 13-Model Basic Matrix GUI A/B ({len(cases)} models) ===", flush=True)
    for c in cases:
        src_note = "" if Path(c["source_repo"]) == args.models_root else f" [fallback: {c['source_repo']}]"
        print(f"  - {c['id']:10s} | {c['format']:4s} | {c['size_mb']:7.3f} MB | {c['triangles']:>9,d} tris | {c['repo_path']}{src_note}", flush=True)

    done = _load_ckpt(ckpt_path) if (args.resume or args.store_only) else {}
    if (not args.resume) and (not args.store_only) and ckpt_path.exists():
        ckpt_path.unlink()

    if args.store_only:
        s1_by_b = json.loads(s1_cache.read_text(encoding="utf-8")) if s1_cache.is_file() else {b["build_id"]: {} for b in BUILDS}
        extras_by_b = json.loads(extras_cache.read_text(encoding="utf-8")) if extras_cache.is_file() else {b["build_id"]: {} for b in BUILDS}
    else:
        goldens = {b["build_id"]: _ensure_golden_for_build(b["build_id"], b["exe"]) for b in BUILDS}

        # Stage A: S1
        if args.skip_s1:
            s1_by_b = json.loads(s1_cache.read_text(encoding="utf-8")) if s1_cache.is_file() else {b["build_id"]: {} for b in BUILDS}
        else:
            s1_by_b = run_s1_ab(goldens, args.s1_rounds, s1_cache, resume=args.resume)

        # Stage B: 13 basic models
        with open(ckpt_path, "a", encoding="utf-8") as fp:
            for idx, case in enumerate(cases, start=1):
                cid = case["id"]
                pair = BUILDS if (idx % 2 == 1) else list(reversed(BUILDS))
                for b in pair:
                    lbl = b["build_id"]
                    key = (cid, lbl)
                    if key in done and done[key].get("ok"):
                        rec = done[key]
                        print(
                            f"[{idx}/{len(cases)}] {cid:10s} {lbl} [CACHED] -> PASS "
                            f"S2={rec['s2_load_s']}s S3={rec['s3_slice_s']}s gen={rec.get('gcode_gen_s', 0)}s "
                            f"S4={rec['s4_export_s']}s Priv={rec['private_peak_mb']}MB",
                            flush=True,
                        )
                        continue
                    rec = run_one_case_build(lbl, b["exe"], goldens[lbl], case)
                    done[key] = rec
                    fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fp.flush()
                    st = "PASS" if rec["ok"] else f"FAIL({rec.get('fail_stage', '')})"
                    extra_s = f" stepDlg={rec['step_dialog_ms']}ms" if rec.get("step_dialog_ms") is not None else ""
                    print(
                        f"[{idx}/{len(cases)}] {cid:10s} {lbl} -> {st} [{rec['config_mode']}] "
                        f"S2={rec['s2_load_s']}s S3={rec['s3_slice_s']}s gen={rec.get('gcode_gen_s', 0)}s "
                        f"S4={rec['s4_export_s']}s Priv={rec['private_peak_mb']}MB{extra_s} {rec['reason']}",
                        flush=True,
                    )

        # Stage C: S4 multi-format + S6 dialogs
        m1_case = next((c for c in cases if c["id"] == "M1"), cases[0])
        if args.skip_extras:
            extras_by_b = json.loads(extras_cache.read_text(encoding="utf-8")) if extras_cache.is_file() else {b["build_id"]: {} for b in BUILDS}
        else:
            extras_by_b = run_extras_ab(goldens, m1_case, extras_cache, resume=args.resume)

        _kill_all_orca()
        for sub in ("run", "prep", "s1_run", "extras"):
            shutil.rmtree(CACHE_ROOT / sub, ignore_errors=True)

    ordered_ids = [c["id"] for c in cases]
    build_jsons = {
        b["build_id"]: _export_build_artifacts(
            b,
            args.models_root,
            ordered_ids,
            done,
            s1_by_b.get(b["build_id"], {}),
            extras_by_b.get(b["build_id"], {}),
        )
        for b in BUILDS
    }

    populate_basic_store(build_jsons, done, extras_by_b, STORE_BASIC_DIR)
    print(f"DONE: out={OUT_ROOT} store={STORE_BASIC_DIR}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
