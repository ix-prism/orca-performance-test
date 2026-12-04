# -*- coding: utf-8 -*-
"""Canonical incremental performance JSON ledger (schema v2.0) and CLI.

Freezes all 30 known test slots across S1-S7 (per the Windows baseline plan)
and normalized per-model rows into `data/perf_store/`, allowing subsequent runs
to perform strictly incremental additions (`add-build`, `merge-slot`) without
altering schema structure or clobbering previously measured slots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2.0"

FORK_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STORE_DIR = FORK_ROOT / "data" / "perf_store"
REPORTS_ROOT = FORK_ROOT / "data" / "reports"

DEFAULT_THRESHOLDS: dict[str, float] = {
    "time_yellow_pct": 5.0,
    "time_red_pct": 8.0,
    "mem_yellow_pct": 3.0,
    "mem_red_pct": 5.0,
    "min_abs_s": 0.5,
}

# Fixed 30 test slots across S1-S7 (Feishu performance test plan)
SLOT_CATALOG: list[dict[str, Any]] = [
    # S1 启动速度 (4)
    {
        "group": "S1", "slot": "hot", "key": "S1.hot",
        "label": "热启动", "phase": "P0", "unit": "s",
        "fields": ("n", "valid_n", "t_show_s", "t_ready_s", "visible_s", "interactive_s", "private_peak_mb", "ws_peak_mb", "profile"),
    },
    {
        "group": "S1", "slot": "cold", "key": "S1.cold",
        "label": "冷启动", "phase": "P0", "unit": "s",
        "fields": ("n", "defender_whitelist", "t_show_s", "t_ready_s", "private_peak_mb"),
    },
    {
        "group": "S1", "slot": "with_file", "key": "S1.with_file",
        "label": "带关联文件启动 M2", "phase": "P0", "unit": "s",
        "fields": ("sample", "n", "t_show_s", "t_ready_s"),
    },
    {
        "group": "S1", "slot": "first_wizard", "key": "S1.first_wizard",
        "label": "首次安装向导启动", "phase": "P0", "unit": "s",
        "fields": ("n", "t_show_s", "t_ready_s"),
    },
    # S2 模型加载 (4)
    {
        "group": "S2", "slot": "project_hot", "key": "S2.project_hot",
        "label": "工程/模型热加载", "phase": "P0", "unit": "s",
        "fields": ("cases_total", "cases_passed", "median_s", "p90_s", "sum_s", "by_bucket"),
    },
    {
        "group": "S2", "slot": "project_cold", "key": "S2.project_cold",
        "label": "冷缓存加载", "phase": "P0", "unit": "s",
        "fields": ("cases_total", "median_s", "p90_s"),
    },
    {
        "group": "S2", "slot": "drag", "key": "S2.drag",
        "label": "拖拽导入", "phase": "P0", "unit": "s",
        "fields": ("cases_total", "median_s"),
    },
    {
        "group": "S2", "slot": "step_m8", "key": "S2.step_m8",
        "label": "STEP 装配体 M8 细分加载", "phase": "P0", "unit": "s",
        "fields": ("n", "median_s", "step_dialog_ms", "deviation"),
    },
    # S3 切片速度 (6)
    {
        "group": "S3", "slot": "slice_single", "key": "S3.slice_single",
        "label": "单盘切片全链路", "phase": "P0", "unit": "s",
        "fields": ("cases_total", "cases_passed", "median_s", "p90_s", "sum_s", "by_bucket"),
    },
    {
        "group": "S3", "slot": "gcode_gen", "key": "S3.gcode_gen",
        "label": "切片内 G-code 生成阶段", "phase": "P0", "unit": "s",
        "fields": ("cases_measured", "median_s", "p90_s", "sum_s", "rate_mb_s", "priv_delta_sum_mb"),
    },
    {
        "group": "S3", "slot": "tree_support", "key": "S3.tree_support",
        "label": "树状支撑对比", "phase": "P0", "unit": "s",
        "fields": ("median_s", "tree_support_ms"),
    },
    {
        "group": "S3", "slot": "multi_plate_all", "key": "S3.multi_plate_all",
        "label": "M6 多盘全盘切片", "phase": "P0", "unit": "s",
        "fields": ("sample", "plates", "duration_s"),
    },
    {
        "group": "S3", "slot": "m4_subdivision", "key": "S3.m4_subdivision",
        "label": "M4 细分超 100 万面确认弹窗", "phase": "P1", "unit": "bool",
        "fields": ("dialog_triggered", "duration_s"),
    },
    {
        "group": "S3", "slot": "param_sweep", "key": "S3.param_sweep",
        "label": "切片参数正交变量扫描", "phase": "P1", "unit": "matrix",
        "fields": ("matrix",),
    },
    # S4 导出 (4)
    {
        "group": "S4", "slot": "gcode", "key": "S4.gcode",
        "label": "纯 *.gcode 落盘导出", "phase": "P0", "unit": "s",
        "fields": ("cases_passed", "median_s", "p90_s", "sum_s", "total_gcode_mb", "throughput_mb_s_med"),
    },
    {
        "group": "S4", "slot": "export_3mf_normal", "key": "S4.export_3mf_normal",
        "label": "3MF 常规另存", "phase": "P0", "unit": "s",
        "fields": ("sample", "median_s", "size_mb", "throughput_mb_s"),
    },
    {
        "group": "S4", "slot": "export_3mf_compact", "key": "S4.export_3mf_compact",
        "label": "3MF 精简另存", "phase": "P0", "unit": "s",
        "fields": ("sample", "median_s", "size_mb", "throughput_mb_s"),
    },
    {
        "group": "S4", "slot": "export_stl", "key": "S4.export_stl",
        "label": "STL 模型导出", "phase": "P0", "unit": "s",
        "fields": ("sample", "median_s", "size_mb", "throughput_mb_s"),
    },
    # S5 运行时资源占用 (7)
    {
        "group": "S5", "slot": "chain_mem", "key": "S5.chain_mem",
        "label": "全链路内存与 CPU 峰值", "phase": "P0", "unit": "MB",
        "fields": (
            "cases_passed", "private_peak_med_mb", "private_peak_p90_mb",
            "private_peak_max_mb", "ws_peak_med_mb", "cpu_peak_med_pct", "stages_med_mb",
        ),
    },
    {
        "group": "S5", "slot": "idle_10min", "key": "S5.idle_10min",
        "label": "空载静置 10 分钟", "phase": "P1", "unit": "MB",
        "fields": ("duration_s", "cpu_mean_pct", "private_steady_mb", "gpu_util_pct", "vram_shared_mb", "threads_peak", "handles_peak"),
    },
    {
        "group": "S5", "slot": "render_5min", "key": "S5.render_5min",
        "label": "M2 旋转渲染 5 分钟", "phase": "P1", "unit": "%",
        "fields": ("duration_s", "cpu_mean_pct", "private_peak_mb", "gpu_util_pct", "vram_shared_mb"),
    },
    {
        "group": "S5", "slot": "compute_m7", "key": "S5.compute_m7",
        "label": "M7 满盘切片计算峰值", "phase": "P1", "unit": "MB",
        "fields": ("cpu_peak_pct", "private_peak_mb", "gpu_util_pct", "vram_shared_mb", "threads_peak", "handles_peak"),
    },
    {
        "group": "S5", "slot": "multi_instance", "key": "S5.multi_instance",
        "label": "2/4 多开并发资源", "phase": "P1", "unit": "MB",
        "fields": ("x2", "x4"),
    },
    {
        "group": "S5", "slot": "mem_gradient", "key": "S5.mem_gradient",
        "label": "内存预占用梯度 0/25/50/75%", "phase": "P1", "unit": "s",
        "fields": ("tiers",),
    },
    {
        "group": "S5", "slot": "cpu_cores", "key": "S5.cpu_cores",
        "label": "CPU 4 核 vs 全核扩展性", "phase": "P1", "unit": "s",
        "fields": ("cores_4_s", "cores_all_s"),
    },
    # S6 UI 对话框响应 (1)
    {
        "group": "S6", "slot": "dialogs", "key": "S6.dialogs",
        "label": "高频对话框首帧可交互", "phase": "P2", "unit": "ms",
        "fields": ("repeat", "median_ms", "items"),
    },
    # S7 扩展场景 (4)
    {
        "group": "S7", "slot": "fps", "key": "S7.fps",
        "label": "M3 渲染帧率 rotate/pan/zoom", "phase": "P1", "unit": "fps",
        "fields": ("frame_source", "n", "rotate_fps", "pan_fps", "zoom_fps", "low_1pct_fps"),
    },
    {
        "group": "S7", "slot": "long_stability", "key": "S7.long_stability",
        "label": "30 次满盘长稳与内存泄漏", "phase": "P1", "unit": "MB/cyc",
        "fields": ("cycles", "mem_slope_mb_per_cycle", "dur_slope_ms_per_cycle", "leak_suspect"),
    },
    {
        "group": "S7", "slot": "big_gcode_m9", "key": "S7.big_gcode_m9",
        "label": "M9 >100MB G-code 查看与滚动", "phase": "P1", "unit": "s",
        "fields": ("load_s", "scroll_fps"),
    },
    {
        "group": "S7", "slot": "low_spec_ref", "key": "S7.low_spec_ref",
        "label": "16GB 低配真机参考", "phase": "P1", "unit": "MB",
        "fields": ("device", "oom_boundary_mb", "m7_slice_s"),
    },
]

SLOT_BY_KEY: dict[str, dict[str, Any]] = {s["key"]: s for s in SLOT_CATALOG}
GROUPS: tuple[str, ...] = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")

MODEL_KEYS: tuple[str, ...] = (
    "id", "file", "repo_path", "format", "sha256", "printer", "plates", "objects", "triangles", "model_mb",
    "ok", "fail_stage", "config_mode", "preset_check",
    "s2_load_s", "step_param_dialog", "step_dialog_ms",
    "s3_slice_s", "gcode_gen_s", "s4_export_s", "total_s2_s4_s",
    "idle_private_mb", "post_load_private_mb",
    "s2_private_peak_mb", "s3_private_peak_mb", "s4_private_peak_mb",
    "private_peak_mb", "ws_peak_mb", "cpu_peak_pct", "threads_peak", "handles_peak",
    "gcode_mb", "motion_segments", "export_mb_s", "gcode_gen_priv_delta_mb", "reason",
)

SEED_BUILDS: list[dict[str, Any]] = [
    {
        "build_id": "portable_bd7057c",
        "display_name": "portable_bd7057c",
        "from": REPORTS_ROOT / "gui_baseline_100_bd7057c" / "gui_baseline_100_bd7057c.json",
        "dll": None,
        "order_ts": "2026-11-30T11:08:00",
        "tags": ["baseline_ref"],
        "notes": "v2.4.2 portable 100 样本基线（含崩坏样本 GC039；无 G-code 生成日志拆解与预设核对）",
        "version": "2.4.2",
        "channel": "portable",
        "install_method": "portable",
    },
    {
        "build_id": "250-196-e0de1f5",
        "display_name": "250-196-e0de1f5",
        "from": REPORTS_ROOT / "gui_100_ab_250_196_vs_197" / "gui_100_250-196-e0de1f5.json",
        "dll": None,
        "order_ts": "2026-12-01T19:12:22",
        "tags": ["approved", "anchor"],
        "notes": "v2.5.0 G-code 优化前基线（99 样本成对 ABAB，排除崩溃样本 GC039）",
        "version": "2.5.0-250-196",
        "channel": "ci-artifact",
        "install_method": "portable",
    },
    {
        "build_id": "250-197-afbd2c2",
        "display_name": "250-197-afbd2c2",
        "from": REPORTS_ROOT / "gui_100_ab_250_196_vs_197" / "gui_100_250-197-afbd2c2.json",
        "dll": None,
        "order_ts": "2026-12-01T20:39:00",
        "tags": ["candidate"],
        "notes": "v2.5.0 G-code 优化候选（99 样本成对 ABAB，S3 -10.5%、G-code 生成 -28.1%、Priv -6.2%）",
        "version": "2.5.0-250-197",
        "channel": "ci-artifact",
        "install_method": "portable",
    },
]


def _sanitize_path_label(raw: str | Path | None, fallback_name: str = "") -> str:
    """Strip local Windows drive-letter absolute prefixes before writing into portable ledger JSON."""
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        return fallback_name
    try:
        rel = Path(raw).resolve().relative_to(FORK_ROOT.resolve())
        return str(rel).replace("\\", "/")
    except Exception:
        pass
    if len(s) >= 2 and s[1] == ":":
        parts = [p for p in s.split("/") if p]
        if len(parts) >= 3 and parts[-1].lower().endswith(".exe"):
            return "/".join(parts[-3:])
        return "/".join(parts[-2:]) if len(parts) >= 2 else parts[-1]
    return s


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _med(vals: list[float]) -> float:
    if not vals:
        return 0.0
    return float(statistics.median(vals))


def _pctl(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = (len(s) - 1) * p
    lo = math.floor(idx)
    hi = min(len(s) - 1, lo + 1)
    return float(s[lo] + (s[hi] - s[lo]) * (idx - lo))


def _size_bucket(mb: float) -> str:
    if mb < 5.0:
        return "<5MB"
    if mb < 20.0:
        return "5-20MB"
    if mb < 50.0:
        return "20-50MB"
    return ">=50MB"


def _empty_slot(spec: dict[str, Any]) -> dict[str, Any]:
    obj: dict[str, Any] = {"status": "pending", "updated_at": None}
    for f in spec["fields"]:
        obj[f] = None
    return obj


def _empty_scenarios() -> dict[str, dict[str, Any]]:
    sc: dict[str, dict[str, Any]] = {g: {} for g in GROUPS}
    for spec in SLOT_CATALOG:
        sc[spec["group"]][spec["slot"]] = _empty_slot(spec)
    return sc


def _compact_s1_stat(block: Any) -> dict[str, float] | None:
    if not isinstance(block, dict) or block.get("median") is None:
        return None
    out: dict[str, float] = {}
    for k in ("median", "mean", "p90", "cv_pct"):
        if block.get(k) is not None:
            out[k] = round(float(block[k]), 3)
    return out or None


def _aggregate_s1_profile(runs: Any) -> dict[str, dict[str, float]] | None:
    """Aggregate median ORCA_STARTUP_PROFILE step timings (ms) across valid S1 runs."""
    if not isinstance(runs, list):
        return None
    bucket: dict[str, dict[str, list[float]]] = {}
    for r in runs:
        if not isinstance(r, dict) or not r.get("ok"):
            continue
        prof = r.get("profile")
        if not isinstance(prof, dict):
            continue
        for phase, steps in prof.items():
            if not isinstance(steps, dict):
                continue
            ph_map = bucket.setdefault(str(phase), {})
            for step, val in steps.items():
                if val is not None:
                    try:
                        ph_map.setdefault(str(step), []).append(float(val))
                    except (TypeError, ValueError):
                        continue
    if not bucket:
        return None
    return {
        phase: {step: round(_med(vals), 1) for step, vals in steps.items() if vals}
        for phase, steps in bucket.items()
        if steps
    }


def _normalize_model_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in MODEL_KEYS:
        if k in row:
            out[k] = row[k]
        elif k == "ok":
            out[k] = False
        elif k == "plates":
            out[k] = 1
        else:
            out[k] = None
    return out


def _aggregate_models_into_scenarios(
    models: list[dict[str, Any]],
    scenarios: dict[str, dict[str, Any]],
    now: str,
) -> list[str]:
    """Compute S2.project_hot, S3.slice_single, S3.gcode_gen, S4.gcode, S5.chain_mem from models."""
    updated_keys: list[str] = []
    if not models:
        return updated_keys
    ok_rows = [r for r in models if r.get("ok")]
    total_n = len(models)
    ok_n = len(ok_rows)

    def _by_bucket(field: str, rows: list[dict[str, Any]]) -> dict[str, float]:
        out: dict[str, float] = {}
        for bkt in ("<5MB", "5-20MB", "20-50MB", ">=50MB"):
            vals = [float(r[field]) for r in rows if _size_bucket(float(r.get("model_mb") or 0)) == bkt and r.get(field) is not None]
            if vals:
                out[bkt] = round(_med(vals), 3)
        return out

    # S2.project_hot
    s2_vals = [float(r["s2_load_s"]) for r in ok_rows if r.get("s2_load_s") is not None]
    if s2_vals:
        s2_slot = scenarios["S2"]["project_hot"]
        s2_slot.update({
            "status": "measured",
            "updated_at": now,
            "cases_total": total_n,
            "cases_passed": ok_n,
            "median_s": round(_med(s2_vals), 3),
            "p90_s": round(_pctl(s2_vals, 0.9), 3),
            "sum_s": round(sum(s2_vals), 2),
            "by_bucket": _by_bucket("s2_load_s", ok_rows),
        })
        updated_keys.append("S2.project_hot")

    # S3.slice_single
    s3_vals = [float(r["s3_slice_s"]) for r in ok_rows if r.get("s3_slice_s") is not None]
    if s3_vals:
        s3_slot = scenarios["S3"]["slice_single"]
        s3_slot.update({
            "status": "measured",
            "updated_at": now,
            "cases_total": total_n,
            "cases_passed": ok_n,
            "median_s": round(_med(s3_vals), 3),
            "p90_s": round(_pctl(s3_vals, 0.9), 3),
            "sum_s": round(sum(s3_vals), 2),
            "by_bucket": _by_bucket("s3_slice_s", ok_rows),
        })
        updated_keys.append("S3.slice_single")

    # S3.gcode_gen — only mark measured when real positive gcode_gen_s entries exist
    gen_rows = [r for r in ok_rows if (r.get("gcode_gen_s") or 0) > 0]
    if gen_rows:
        gen_vals = [float(r["gcode_gen_s"]) for r in gen_rows]
        gen_sum = sum(gen_vals)
        gcode_mb_sum = sum(float(r.get("gcode_mb") or 0) for r in gen_rows)
        priv_deltas = [float(r["gcode_gen_priv_delta_mb"]) for r in gen_rows if r.get("gcode_gen_priv_delta_mb") is not None]
        gen_slot = scenarios["S3"]["gcode_gen"]
        gen_slot.update({
            "status": "measured",
            "updated_at": now,
            "cases_measured": len(gen_rows),
            "median_s": round(_med(gen_vals), 3),
            "p90_s": round(_pctl(gen_vals, 0.9), 3),
            "sum_s": round(gen_sum, 2),
            "rate_mb_s": round(gcode_mb_sum / gen_sum, 3) if gen_sum > 0 and gcode_mb_sum > 0 else None,
            "priv_delta_sum_mb": round(sum(priv_deltas), 1) if priv_deltas else None,
        })
        updated_keys.append("S3.gcode_gen")

    # S4.gcode
    s4_vals = [float(r["s4_export_s"]) for r in ok_rows if r.get("s4_export_s") is not None]
    if s4_vals:
        gmb_vals = [float(r.get("gcode_mb") or 0) for r in ok_rows]
        tp_vals = [float(r["export_mb_s"]) for r in ok_rows if (r.get("export_mb_s") or 0) > 0]
        s4_slot = scenarios["S4"]["gcode"]
        s4_slot.update({
            "status": "measured",
            "updated_at": now,
            "cases_passed": ok_n,
            "median_s": round(_med(s4_vals), 3),
            "p90_s": round(_pctl(s4_vals, 0.9), 3),
            "sum_s": round(sum(s4_vals), 2),
            "total_gcode_mb": round(sum(gmb_vals), 2),
            "throughput_mb_s_med": round(_med(tp_vals), 2) if tp_vals else None,
        })
        updated_keys.append("S4.gcode")

    # S5.chain_mem
    priv_vals = [float(r["private_peak_mb"]) for r in ok_rows if (r.get("private_peak_mb") or 0) > 0]
    if priv_vals:
        ws_vals = [float(r["ws_peak_mb"]) for r in ok_rows if (r.get("ws_peak_mb") or 0) > 0]
        cpu_vals = [float(r["cpu_peak_pct"]) for r in ok_rows if (r.get("cpu_peak_pct") or 0) > 0]

        def _stage_med(field: str) -> float | None:
            vs = [float(r[field]) for r in ok_rows if (r.get(field) or 0) > 0]
            return round(_med(vs), 1) if vs else None

        s5_slot = scenarios["S5"]["chain_mem"]
        s5_slot.update({
            "status": "measured",
            "updated_at": now,
            "cases_passed": ok_n,
            "private_peak_med_mb": round(_med(priv_vals), 1),
            "private_peak_p90_mb": round(_pctl(priv_vals, 0.9), 1),
            "private_peak_max_mb": round(max(priv_vals), 1),
            "ws_peak_med_mb": round(_med(ws_vals), 1) if ws_vals else None,
            "cpu_peak_med_pct": round(_med(cpu_vals), 1) if cpu_vals else None,
            "stages_med_mb": {
                "idle": _stage_med("idle_private_mb"),
                "post_load": _stage_med("post_load_private_mb"),
                "s2_peak": _stage_med("s2_private_peak_mb"),
                "s3_peak": _stage_med("s3_private_peak_mb"),
                "s4_peak": _stage_med("s4_private_peak_mb"),
                "overall_peak": round(_med(priv_vals), 1),
            },
        })
        updated_keys.append("S5.chain_mem")

    return updated_keys


def recompute_coverage(build: dict[str, Any]) -> None:
    measured: list[str] = []
    pending: list[str] = []
    sc = build.get("scenarios") or {}
    for spec in SLOT_CATALOG:
        g, sl, key = spec["group"], spec["slot"], spec["key"]
        status = (sc.get(g) or {}).get(sl, {}).get("status", "pending")
        if status == "measured":
            measured.append(key)
        else:
            pending.append(key)
    build["coverage"] = {
        "measured_slots": measured,
        "pending_slots": pending,
        "measured_count": len(measured),
        "total_slots": len(SLOT_CATALOG),
    }


def _derive_order_ts(meta: dict[str, Any], explicit_ts: str | None) -> str:
    if explicit_ts:
        return explicit_ts
    raw = str(meta.get("exe_mtime") or meta.get("generated") or _now_str()).strip()
    if " " in raw and "T" not in raw:
        raw = raw.replace(" ", "T", 1)
    return raw


def _sha256_16(path: Path | None) -> str:
    if path and path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return ""


def parse_source_to_build(
    src_path: Path,
    build_id: str | None = None,
    display_name: str | None = None,
    dll_path: Path | None = None,
    order_ts: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
    version: str = "",
    channel: str = "",
    install_method: str = "",
    device_id: str = "",
    dataset: str = "",
) -> dict[str, Any]:
    """Parse either a legacy gui_*.json or a canonical v2.0 build JSON into canonical v2.0."""
    raw = json.loads(src_path.read_text(encoding="utf-8"))
    now = _now_str()

    # Already canonical v2.0 build
    if isinstance(raw, dict) and raw.get("schema_version") == SCHEMA_VERSION and "scenarios" in raw:
        b = deepcopy(raw)
        if build_id:
            b["build_id"] = build_id
        if display_name:
            b["display_name"] = display_name
        if order_ts:
            b["order_ts"] = order_ts
        if dataset:
            b["dataset"] = dataset
        elif not b.get("dataset"):
            b["dataset"] = "full_100" if len(b.get("models") or []) >= 50 else "basic_13_matrix"
        if tags:
            for t in tags:
                if t not in b.setdefault("tags", []):
                    b["tags"].append(t)
        if notes is not None:
            b["notes"] = notes
        # Ensure all 30 fixed slots exist with latest template fields
        base_sc = _empty_scenarios()
        for g in GROUPS:
            for sl, default_obj in base_sc[g].items():
                cur = (b.get("scenarios") or {}).get(g, {}).get(sl)
                if isinstance(cur, dict):
                    merged = deepcopy(default_obj)
                    merged.update(cur)
                    base_sc[g][sl] = merged
        b["scenarios"] = base_sc
        b["models"] = [_normalize_model_row(r) for r in (b.get("models") or [])]
        recompute_coverage(b)
        return b

    # Legacy gui_*.json format
    if not isinstance(raw, dict) or not isinstance(raw.get("rows"), list):
        raise ValueError(f"Unsupported source JSON (expected rows[] or schema v2.0): {src_path}")

    meta = raw.get("meta") or {}
    if not build_id:
        exe_str = str(meta.get("exe") or src_path.stem).replace("\\", "/")
        parts = [p for p in exe_str.split("/") if p]
        if len(parts) >= 3 and parts[-1].lower().endswith(".exe"):
            build_id = parts[-3]
        else:
            build_id = src_path.stem
    gpu_val = meta.get("gpu", "")
    if isinstance(gpu_val, list):
        gpu_str = ", ".join(
            f"{g.get('Name', '')} ({g.get('DriverVersion', '')})".strip()
            for g in gpu_val if isinstance(g, dict)
        )
    else:
        gpu_str = str(gpu_val)

    scenarios = _empty_scenarios()
    collected_ts = str(meta.get("generated") or now)
    s1_raw = raw.get("s1_hot_startup") or {}
    if s1_raw.get("valid_n"):
        s1_slot = scenarios["S1"]["hot"]
        s1_slot.update({
            "status": "measured",
            "updated_at": collected_ts,
            "n": int(s1_raw.get("n") or 0),
            "valid_n": int(s1_raw.get("valid_n") or 0),
            "t_show_s": _compact_s1_stat(s1_raw.get("t_show_s")),
            "t_ready_s": _compact_s1_stat(s1_raw.get("t_ready_s")),
            "visible_s": _compact_s1_stat(s1_raw.get("visible_s")),
            "interactive_s": _compact_s1_stat(s1_raw.get("interactive_s")),
            "private_peak_mb": _compact_s1_stat(s1_raw.get("private_peak_mb")),
            "ws_peak_mb": _compact_s1_stat(s1_raw.get("ws_peak_mb")),
            "profile": _aggregate_s1_profile(s1_raw.get("runs")),
        })

    models = [_normalize_model_row(r) for r in raw.get("rows", [])]
    _aggregate_models_into_scenarios(models, scenarios, collected_ts)

    # Auto-populate S2.step_m8 if M8/STEP row succeeded
    m8 = next((r for r in models if r.get("ok") and (r.get("id") == "M8" or str(r.get("format") or "").upper() == "STEP")), None)
    if m8 is not None and m8.get("s2_load_s") is not None:
        scenarios["S2"]["step_m8"].update({
            "status": "measured",
            "updated_at": collected_ts,
            "n": 1,
            "median_s": round(float(m8["s2_load_s"]), 3),
            "step_dialog_ms": m8.get("step_dialog_ms"),
            "deviation": {"linear_mm": 0.003, "angle_rad": 0.5, "split_compound": False},
        })

    # Auto-populate extras (S4 multi-format + S6 dialogs) when present in source JSON
    extras = raw.get("extras") or {}
    if isinstance(extras, dict):
        s4_ex = extras.get("s4_extra") or {}
        for slot_name in ("export_3mf_normal", "export_3mf_compact", "export_stl"):
            info = s4_ex.get(slot_name) or {}
            if info.get("ok") and info.get("median_s") is not None:
                med_s = round(float(info["median_s"]), 3)
                sz_mb = round(float(info["size_mb"]), 3) if info.get("size_mb") is not None else None
                tp = info.get("throughput_mb_s")
                if tp is None and sz_mb is not None and med_s > 0:
                    tp = round(sz_mb / med_s, 2)
                scenarios["S4"][slot_name].update({
                    "status": "measured",
                    "updated_at": collected_ts,
                    "sample": info.get("sample") or "M1",
                    "median_s": med_s,
                    "size_mb": sz_mb,
                    "throughput_mb_s": round(float(tp), 2) if tp is not None else None,
                })
        s6_ex = extras.get("s6_dialogs") or {}
        s6_items_raw = s6_ex.get("items") or {}
        if isinstance(s6_items_raw, dict):
            flat_items: dict[str, float] = {}
            for k, v in s6_items_raw.items():
                if isinstance(v, dict) and v.get("median_ms") is not None:
                    flat_items[k] = round(float(v["median_ms"]), 1)
                elif isinstance(v, (int, float)):
                    flat_items[k] = round(float(v), 1)
            if flat_items:
                scenarios["S6"]["dialogs"].update({
                    "status": "measured",
                    "updated_at": collected_ts,
                    "repeat": int(s6_ex.get("repeat") or 1),
                    "median_ms": round(_med(list(flat_items.values())), 1),
                    "items": flat_items,
                })

    resolved_dataset = dataset or str(meta.get("dataset") or "") or ("full_100" if len(models) >= 50 else "basic_13_matrix")
    dll_sha = str(meta.get("dll_sha256_16") or "") or _sha256_16(dll_path)
    build: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "dataset": resolved_dataset,
        "build_id": build_id,
        "display_name": display_name or build_id,
        "order_ts": _derive_order_ts(meta, order_ts),
        "collected_at": collected_ts,
        "tags": list(tags or []),
        "notes": notes if notes is not None else "",
        "env": {
            "device_id": device_id or str(meta.get("device_id") or meta.get("hostname") or ""),
            "hostname": str(meta.get("hostname") or ""),
            "os": str(meta.get("os") or ""),
            "cpu": str(meta.get("cpu") or ""),
            "ram_gb": meta.get("ram_gb"),
            "memory_speed_mt_s": meta.get("memory_speed_mt_s"),
            "disk_model": str(meta.get("disk_model") or ""),
            "gpu": gpu_str,
            "fingerprint_id": str(meta.get("fingerprint_id") or ""),
        },
        "binary": {
            "version": version or str(meta.get("version") or ""),
            "channel": channel or str(meta.get("channel") or ""),
            "install_method": install_method or str(meta.get("install_method") or ""),
            "exe": _sanitize_path_label(meta.get("exe"), f"{build_id}/Snapmaker_Orca/snapmaker-orca.exe"),
            "exe_mtime": str(meta.get("exe_mtime") or ""),
            "exe_sha256_16": str(meta.get("exe_sha256_16") or ""),
            "dll_sha256_16": dll_sha,
        },
        "coverage": {},
        "scenarios": scenarios,
        "models": models,
        "revisions": [
            {
                "at": now,
                "action": "import",
                "source": _sanitize_path_label(src_path, src_path.name),
                "slots_updated": [],
                "models_added": len(models),
                "models_updated": 0,
            }
        ],
    }
    recompute_coverage(build)
    build["revisions"][0]["slots_updated"] = list(build["coverage"]["measured_slots"])
    return build


def _build_path(store_dir: Path, build_id: str) -> Path:
    return store_dir / "builds" / f"{build_id}.json"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_schema_doc() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "description": "Fixed incremental performance test ledger for Snapmaker Orca (S1-S7).",
        "incremental_rules": {
            "add_build": "Creates build or fills only pending slots and missing model IDs unless overwrite=True.",
            "merge_slot": "Validates slot key against slot_catalog; refuses overwriting measured slot unless overwrite=True.",
            "ingest_run": "Maps an orca_perf.cli run directory (meta.json + result.json) directly into its S1-S7 slot.",
            "history_order": "Builds in perf_history.json are sorted ascending by (order_ts, build_id).",
        },
        "top_level_fields": [
            "schema_version", "dataset", "build_id", "display_name", "order_ts", "collected_at",
            "tags", "notes", "env", "binary", "coverage", "scenarios", "models", "revisions",
        ],
        "slot_count": len(SLOT_CATALOG),
        "slot_catalog": [
            {
                "key": s["key"],
                "group": s["group"],
                "slot": s["slot"],
                "label": s["label"],
                "phase": s["phase"],
                "unit": s["unit"],
                "fields": list(s["fields"]),
            }
            for s in SLOT_CATALOG
        ],
        "model_keys": list(MODEL_KEYS),
    }


def rebuild_history(store_dir: Path, anchor_override: str | None = None) -> dict[str, Any]:
    """Assemble `perf_history.json` from all `builds/*.json` sorted chronologically."""
    builds_dir = store_dir / "builds"
    builds_dir.mkdir(parents=True, exist_ok=True)

    prev_anchor = None
    hist_path = store_dir / "perf_history.json"
    if hist_path.is_file():
        try:
            prev_anchor = json.loads(hist_path.read_text(encoding="utf-8")).get("anchor_build_id")
        except Exception:
            prev_anchor = None

    builds: list[dict[str, Any]] = []
    for p in sorted(builds_dir.glob("*.json")):
        b = json.loads(p.read_text(encoding="utf-8"))
        recompute_coverage(b)
        builds.append(b)

    builds.sort(key=lambda b: (str(b.get("order_ts") or ""), str(b.get("build_id") or "")))
    ids = [b["build_id"] for b in builds]

    anchor_id = anchor_override if (anchor_override and anchor_override in ids) else None
    if not anchor_id:
        for b in builds:
            tags = b.get("tags") or []
            if "anchor" in tags or "v1" in tags:
                anchor_id = b["build_id"]
                break
    if not anchor_id and prev_anchor in ids:
        anchor_id = prev_anchor
    if not anchor_id and ids:
        anchor_id = ids[0]

    # Default A/B compare: prefer latest pair sharing the same fingerprint_id; else last two
    default_compare: list[str] = []
    if len(builds) >= 2:
        chosen = None
        for j in range(len(builds) - 1, 0, -1):
            fp_b = (builds[j].get("env") or {}).get("fingerprint_id")
            for i in range(j - 1, -1, -1):
                fp_a = (builds[i].get("env") or {}).get("fingerprint_id")
                if fp_b and fp_a == fp_b:
                    chosen = [builds[i]["build_id"], builds[j]["build_id"]]
                    break
            if chosen:
                break
        default_compare = chosen or [builds[-2]["build_id"], builds[-1]["build_id"]]
    elif len(builds) == 1:
        default_compare = [ids[0], ids[0]]

    datasets = sorted({str(b.get("dataset") or "") for b in builds if b.get("dataset")})
    history_dataset = datasets[0] if len(datasets) == 1 else ("mixed" if len(datasets) > 1 else "")

    history = {
        "schema_version": SCHEMA_VERSION,
        "dataset": history_dataset,
        "updated_at": _now_str(),
        "anchor_build_id": anchor_id,
        "default_compare": default_compare,
        "thresholds": dict(DEFAULT_THRESHOLDS),
        "slot_catalog": [
            {
                "key": s["key"],
                "group": s["group"],
                "slot": s["slot"],
                "label": s["label"],
                "phase": s["phase"],
                "unit": s["unit"],
            }
            for s in SLOT_CATALOG
        ],
        "builds": builds,
    }
    _write_json(hist_path, history)
    return history


def add_or_merge_build(
    store_dir: Path,
    incoming: dict[str, Any],
    source_label: str,
    overwrite: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create or incrementally merge a build JSON into `builds/<build_id>.json`."""
    bid = incoming["build_id"]
    bpath = _build_path(store_dir, bid)
    now = _now_str()

    if not bpath.is_file():
        _write_json(bpath, incoming)
        rebuild_history(store_dir)
        return incoming, {
            "action": "created",
            "build_id": bid,
            "slots_updated": list(incoming["coverage"]["measured_slots"]),
            "models_added": len(incoming.get("models") or []),
            "models_updated": 0,
        }

    existing = json.loads(bpath.read_text(encoding="utf-8"))
    slots_updated: list[str] = []

    # Merge scenario slots strictly without overwriting measured unless overwrite=True
    for spec in SLOT_CATALOG:
        g, sl, key = spec["group"], spec["slot"], spec["key"]
        inc_slot = (incoming.get("scenarios") or {}).get(g, {}).get(sl)
        cur_slot = (existing.get("scenarios") or {}).setdefault(g, {}).setdefault(sl, _empty_slot(spec))
        if not inc_slot or inc_slot.get("status") != "measured":
            continue
        if cur_slot.get("status") == "measured" and not overwrite:
            continue
        merged = _empty_slot(spec)
        merged.update(cur_slot)
        merged.update(inc_slot)
        merged["status"] = "measured"
        merged["updated_at"] = inc_slot.get("updated_at") or now
        existing["scenarios"][g][sl] = merged
        slots_updated.append(key)

    # Merge model rows by ID
    ex_models = existing.setdefault("models", [])
    idx_by_id = {m["id"]: i for i, m in enumerate(ex_models) if m.get("id")}
    added = 0
    updated = 0
    for mr in incoming.get("models") or []:
        mid = mr.get("id")
        if not mid:
            continue
        if mid not in idx_by_id:
            idx_by_id[mid] = len(ex_models)
            ex_models.append(mr)
            added += 1
        elif overwrite:
            ex_models[idx_by_id[mid]] = mr
            updated += 1

    if added or updated:
        agg_keys = _aggregate_models_into_scenarios(ex_models, existing["scenarios"], now)
        for k in agg_keys:
            if k not in slots_updated:
                slots_updated.append(k)

    # Fill missing binary/env metadata fields without clobbering existing non-empty values
    for sec in ("env", "binary"):
        cur_sec = existing.setdefault(sec, {})
        for k, v in (incoming.get(sec) or {}).items():
            if (cur_sec.get(k) in (None, "")) and v not in (None, ""):
                cur_sec[k] = v

    for t in incoming.get("tags") or []:
        if t not in existing.setdefault("tags", []):
            existing["tags"].append(t)
    if not existing.get("notes") and incoming.get("notes"):
        existing["notes"] = incoming["notes"]

    existing.setdefault("revisions", []).append({
        "at": now,
        "action": "merge_overwrite" if overwrite else "merge_incremental",
        "source": source_label,
        "slots_updated": slots_updated,
        "models_added": added,
        "models_updated": updated,
    })
    recompute_coverage(existing)
    _write_json(bpath, existing)
    rebuild_history(store_dir)
    return existing, {
        "action": "merged",
        "build_id": bid,
        "slots_updated": slots_updated,
        "models_added": added,
        "models_updated": updated,
    }


def merge_slot(
    store_dir: Path,
    build_id: str,
    slot_key: str,
    patch: dict[str, Any],
    source_label: str = "cli",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Incrementally fill one fixed slot (`Sx.slot`) for an existing build."""
    if slot_key not in SLOT_BY_KEY:
        raise ValueError(f"Unknown slot '{slot_key}'. Allowed slots: {', '.join(SLOT_BY_KEY.keys())}")
    bpath = _build_path(store_dir, build_id)
    if not bpath.is_file():
        raise FileNotFoundError(f"Build '{build_id}' does not exist in {bpath.parent}")

    spec = SLOT_BY_KEY[slot_key]
    g, sl = spec["group"], spec["slot"]
    build = json.loads(bpath.read_text(encoding="utf-8"))
    cur_slot = build.setdefault("scenarios", {}).setdefault(g, {}).setdefault(sl, _empty_slot(spec))
    if cur_slot.get("status") == "measured" and not overwrite:
        raise ValueError(f"Slot {slot_key} on build '{build_id}' is already measured; pass --overwrite to replace.")

    now = _now_str()
    updated = _empty_slot(spec)
    updated.update(cur_slot)
    for k, v in patch.items():
        if k not in ("status", "updated_at"):
            updated[k] = v
    # Merge S6 median_ms automatically if caller only supplied items
    if slot_key == "S6.dialogs" and updated.get("median_ms") is None and isinstance(updated.get("items"), dict):
        vals = [float(v) for v in updated["items"].values() if isinstance(v, (int, float))]
        if vals:
            updated["median_ms"] = round(_med(vals), 1)
    updated["status"] = "measured"
    updated["updated_at"] = now
    build["scenarios"][g][sl] = updated
    build.setdefault("revisions", []).append({
        "at": now,
        "action": "merge_slot_overwrite" if overwrite else "merge_slot",
        "source": source_label,
        "slots_updated": [slot_key],
        "models_added": 0,
        "models_updated": 0,
    })
    recompute_coverage(build)
    _write_json(bpath, build)
    rebuild_history(store_dir)
    return build


def parse_cli_run_to_slot(run_dir: Path) -> tuple[str, dict[str, Any]]:
    """Map an `orca_perf.cli run` directory (`meta.json` + `result.json`) to `(slot_key, patch)`."""
    run_dir = Path(run_dir)
    meta_p = run_dir / "meta.json"
    res_p = run_dir / "result.json"
    if not meta_p.is_file() or not res_p.is_file():
        raise FileNotFoundError(f"Expected meta.json and result.json inside {run_dir}")
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    res = json.loads(res_p.read_text(encoding="utf-8"))
    scen = str(meta.get("scenario") or "").upper()
    sample = meta.get("sample") or ""
    cache_mode = str(meta.get("cache_mode") or "hot").lower()
    dur_ms = res.get("duration_ms")
    dur_s = round(float(dur_ms) / 1000.0, 3) if isinstance(dur_ms, (int, float)) else None
    metrics = res.get("metrics") if isinstance(res.get("metrics"), dict) else {}
    sampling = metrics.get("sampling") if isinstance(metrics.get("sampling"), dict) else {}
    gpu = metrics.get("gpu") if isinstance(metrics.get("gpu"), dict) else {}

    if scen == "S1":
        t_show = round(float(metrics["t_show_ms"]) / 1000.0, 3) if metrics.get("t_show_ms") is not None else None
        t_ready = round(float(metrics["t_ready_ms"]) / 1000.0, 3) if metrics.get("t_ready_ms") is not None else dur_s
        if cache_mode == "cold":
            return "S1.cold", {
                "n": 1,
                "defender_whitelist": metrics.get("defender_whitelist"),
                "t_show_s": t_show,
                "t_ready_s": t_ready,
                "private_peak_mb": sampling.get("private_peak_mb"),
            }
        if sample:
            return "S1.with_file", {"sample": sample, "n": 1, "t_show_s": t_show, "t_ready_s": t_ready}
        return "S1.hot", {
            "n": 1,
            "valid_n": 1,
            "t_show_s": {"median": t_show} if t_show is not None else None,
            "t_ready_s": {"median": t_ready} if t_ready is not None else None,
            "interactive_s": {"median": dur_s} if dur_s is not None else None,
            "private_peak_mb": {"median": sampling["private_peak_mb"]} if sampling.get("private_peak_mb") is not None else None,
            "ws_peak_mb": {"median": sampling["ws_peak_mb"]} if sampling.get("ws_peak_mb") is not None else None,
            "profile": metrics.get("profile"),
        }

    if scen == "S2":
        is_step = str(sample).upper() == "M8" or bool(metrics.get("step_param_dialog")) or str(metrics.get("model", "")).lower().endswith((".step", ".stp"))
        if is_step:
            return "S2.step_m8", {
                "n": 1,
                "median_s": dur_s,
                "step_dialog_ms": metrics.get("step_dialog_ms"),
                "deviation": metrics.get("deviation") or {"linear_mm": 0.003, "angle_rad": 0.5, "split_compound": False},
            }
        if cache_mode == "cold":
            return "S2.project_cold", {"cases_total": 1, "median_s": dur_s, "p90_s": dur_s}
        if str(metrics.get("via", "")).lower() == "drag":
            return "S2.drag", {"cases_total": 1, "median_s": dur_s}
        return "S2.project_hot", {"cases_total": 1, "cases_passed": 1, "median_s": dur_s, "p90_s": dur_s, "sum_s": dur_s}

    if scen == "S3":
        if metrics.get("subdivision_check") or "dialog_triggered" in metrics:
            return "S3.m4_subdivision", {"dialog_triggered": bool(metrics.get("dialog_triggered")), "duration_s": dur_s}
        if metrics.get("slice_all") or metrics.get("slice_mode") == "all":
            return "S3.multi_plate_all", {"sample": sample or "M6", "plates": metrics.get("plates"), "duration_s": dur_s}
        if metrics.get("tree_support_ms") is not None:
            return "S3.tree_support", {"median_s": dur_s, "tree_support_ms": metrics.get("tree_support_ms")}
        return "S3.slice_single", {"cases_total": 1, "cases_passed": 1, "median_s": dur_s, "p90_s": dur_s, "sum_s": dur_s}

    if scen == "S4":
        fmt = str(metrics.get("format") or "gcode").lower()
        fmt_map = {
            "3mf_normal": "S4.export_3mf_normal",
            "3mf_compact": "S4.export_3mf_compact",
            "stl": "S4.export_stl",
        }
        if fmt in fmt_map:
            sz_mb = metrics.get("size_mb")
            tp = metrics.get("export_mb_s")
            if (tp is None or tp == 0) and sz_mb is not None and dur_s and dur_s > 0:
                tp = round(float(sz_mb) / dur_s, 2)
            return fmt_map[fmt], {
                "sample": sample or Path(str((metrics.get("effective_prep") or {}).get("input") or "")).stem or None,
                "median_s": dur_s,
                "size_mb": sz_mb,
                "throughput_mb_s": tp,
            }
        return "S4.gcode", {
            "cases_passed": 1,
            "median_s": dur_s,
            "p90_s": dur_s,
            "sum_s": dur_s,
            "total_gcode_mb": metrics.get("size_mb"),
            "throughput_mb_s_med": metrics.get("export_mb_s"),
        }

    if scen == "S5_IDLE":
        return "S5.idle_10min", {
            "duration_s": metrics.get("duration_s") or dur_s,
            "cpu_mean_pct": sampling.get("cpu_mean_pct"),
            "private_steady_mb": sampling.get("private_mean_mb") or sampling.get("private_peak_mb"),
            "gpu_util_pct": gpu.get("gpu_util_mean_pct") if gpu else None,
            "vram_shared_mb": gpu.get("vram_shared_peak_mb") if gpu else None,
            "threads_peak": sampling.get("threads_peak"),
            "handles_peak": sampling.get("handles_peak"),
        }

    if scen == "S5_RENDER":
        return "S5.render_5min", {
            "duration_s": metrics.get("duration_s") or dur_s,
            "cpu_mean_pct": sampling.get("cpu_mean_pct"),
            "private_peak_mb": sampling.get("private_peak_mb"),
            "gpu_util_pct": gpu.get("gpu_util_mean_pct") if gpu else None,
            "vram_shared_mb": gpu.get("vram_shared_peak_mb") if gpu else None,
        }

    if scen == "S5_COMPUTE":
        return "S5.compute_m7", {
            "cpu_peak_pct": sampling.get("cpu_peak_pct"),
            "private_peak_mb": sampling.get("private_peak_mb"),
            "gpu_util_pct": gpu.get("gpu_util_peak_pct") if gpu else None,
            "vram_shared_mb": gpu.get("vram_shared_peak_mb") if gpu else None,
            "threads_peak": sampling.get("threads_peak"),
            "handles_peak": sampling.get("handles_peak"),
        }

    if scen == "S5_MULTI":
        return "S5.multi_instance", {"x2": metrics.get("x2"), "x4": metrics.get("x4")}

    if scen == "S5_GRADIENT":
        return "S5.mem_gradient", {"tiers": metrics.get("tiers")}

    if scen == "S5_CORES":
        return "S5.cpu_cores", {"cores_4_s": metrics.get("cores_4_s"), "cores_all_s": metrics.get("cores_all_s")}

    if scen == "S6":
        items_raw = metrics.get("items") or {}
        flat: dict[str, float] = {}
        for k, v in items_raw.items():
            if isinstance(v, dict) and v.get("median_ms") is not None:
                flat[k] = round(float(v["median_ms"]), 1)
            elif isinstance(v, (int, float)):
                flat[k] = round(float(v), 1)
        med_ms = round(float(dur_ms), 1) if isinstance(dur_ms, (int, float)) else (round(_med(list(flat.values())), 1) if flat else None)
        return "S6.dialogs", {"repeat": int(metrics.get("repeat") or 1), "median_ms": med_ms, "items": flat}

    if scen == "S7_FPS":
        return "S7.fps", {
            "frame_source": metrics.get("frame_source"),
            "n": metrics.get("n"),
            "rotate_fps": metrics.get("rotate_fps"),
            "pan_fps": metrics.get("pan_fps"),
            "zoom_fps": metrics.get("zoom_fps"),
            "low_1pct_fps": metrics.get("low_1pct_fps"),
        }

    if scen == "S7_LS":
        return "S7.long_stability", {
            "cycles": metrics.get("cycles"),
            "mem_slope_mb_per_cycle": metrics.get("mem_slope_mb_per_cycle"),
            "dur_slope_ms_per_cycle": metrics.get("dur_slope_ms_per_cycle"),
            "leak_suspect": metrics.get("leak_suspect"),
        }

    raise ValueError(f"Unsupported CLI scenario '{scen}' in {run_dir}")


def ingest_cli_run(
    store_dir: Path,
    build_id: str,
    run_dir: Path,
    overwrite: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Parse an `orca_perf.cli run` directory and merge it into the matching fixed slot."""
    slot_key, patch = parse_cli_run_to_slot(run_dir)
    build = merge_slot(
        store_dir=store_dir,
        build_id=build_id,
        slot_key=slot_key,
        patch=patch,
        source_label=f"cli-run:{run_dir.name}",
        overwrite=overwrite,
    )
    return slot_key, build


def set_build_tags(
    store_dir: Path,
    build_id: str,
    add_tags: list[str] | None = None,
    remove_tags: list[str] | None = None,
    set_anchor: bool = False,
) -> dict[str, Any]:
    bpath = _build_path(store_dir, build_id)
    if not bpath.is_file():
        raise FileNotFoundError(f"Build '{build_id}' does not exist in {bpath.parent}")
    build = json.loads(bpath.read_text(encoding="utf-8"))
    tags = list(build.get("tags") or [])
    for t in add_tags or []:
        if t and t not in tags:
            tags.append(t)
    for t in remove_tags or []:
        if t in tags:
            tags.remove(t)
    if set_anchor and "anchor" not in tags:
        tags.append("anchor")
    build["tags"] = tags
    _write_json(bpath, build)
    rebuild_history(store_dir, anchor_override=build_id if set_anchor else None)
    return build


def validate_store(store_dir: Path) -> list[str]:
    """Validate schema.json, builds/*.json, and perf_history.json. Returns error list."""
    errors: list[str] = []
    schema_p = store_dir / "schema.json"
    hist_p = store_dir / "perf_history.json"
    builds_dir = store_dir / "builds"

    if not schema_p.is_file():
        errors.append(f"Missing schema.json: {schema_p}")
    else:
        sc = json.loads(schema_p.read_text(encoding="utf-8"))
        if sc.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"schema.json schema_version={sc.get('schema_version')} != {SCHEMA_VERSION}")
        if sc.get("slot_count") != len(SLOT_CATALOG):
            errors.append(f"schema.json slot_count={sc.get('slot_count')} != {len(SLOT_CATALOG)}")

    if not builds_dir.is_dir():
        errors.append(f"Missing builds dir: {builds_dir}")
        return errors

    expected_keys = {s["key"] for s in SLOT_CATALOG}
    build_files = sorted(builds_dir.glob("*.json"))
    if not build_files:
        errors.append("builds/ directory contains no build JSON files")
        return errors

    seen_ids: set[str] = set()
    for bp in build_files:
        try:
            b = json.loads(bp.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{bp.name}: invalid JSON ({exc})")
            continue
        bid = b.get("build_id")
        if not bid or bid != bp.stem:
            errors.append(f"{bp.name}: build_id '{bid}' does not match filename '{bp.stem}'")
        if bid in seen_ids:
            errors.append(f"Duplicate build_id: {bid}")
        seen_ids.add(str(bid))
        if b.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"{bid}: schema_version={b.get('schema_version')} != {SCHEMA_VERSION}")

        # Verify exact 30 slots
        scen = b.get("scenarios") or {}
        found_keys: set[str] = set()
        actual_measured: list[str] = []
        for g, slots in scen.items():
            if not isinstance(slots, dict):
                errors.append(f"{bid}: scenarios.{g} is not dict")
                continue
            for sl, val in slots.items():
                key = f"{g}.{sl}"
                found_keys.add(key)
                st = (val or {}).get("status")
                if st not in ("measured", "pending"):
                    errors.append(f"{bid}: slot {key} has invalid status '{st}'")
                elif st == "measured":
                    actual_measured.append(key)
        if found_keys != expected_keys:
            missing = sorted(expected_keys - found_keys)
            extra = sorted(found_keys - expected_keys)
            errors.append(f"{bid}: slot mismatch missing={missing} extra={extra}")

        cov = b.get("coverage") or {}
        if sorted(cov.get("measured_slots") or []) != sorted(actual_measured):
            errors.append(f"{bid}: coverage.measured_slots out of sync")
        if cov.get("total_slots") != len(SLOT_CATALOG):
            errors.append(f"{bid}: coverage.total_slots={cov.get('total_slots')} != {len(SLOT_CATALOG)}")

        # Duplicate model ID check
        mids = [m.get("id") for m in (b.get("models") or [])]
        if len(mids) != len(set(mids)):
            errors.append(f"{bid}: duplicate model IDs in models[]")

    if not hist_p.is_file():
        errors.append(f"Missing perf_history.json: {hist_p}")
    else:
        h = json.loads(hist_p.read_text(encoding="utf-8"))
        if h.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"perf_history.json schema_version={h.get('schema_version')} != {SCHEMA_VERSION}")
        h_builds = h.get("builds") or []
        h_ids = [b.get("build_id") for b in h_builds]
        if set(h_ids) != seen_ids:
            errors.append(f"perf_history.json build IDs {h_ids} != disk {sorted(seen_ids)}")
        orders = [(str(b.get("order_ts") or ""), str(b.get("build_id") or "")) for b in h_builds]
        if orders != sorted(orders):
            errors.append(f"perf_history.json builds are not sorted chronologically: {orders}")

    return errors


def init_store(store_dir: Path, force: bool = False) -> dict[str, Any]:
    store_dir.mkdir(parents=True, exist_ok=True)
    _write_json(store_dir / "schema.json", build_schema_doc())

    results = []
    for seed in SEED_BUILDS:
        src = Path(seed["from"])
        if not src.is_file():
            raise FileNotFoundError(f"Required seed source file missing: {src}")
        bpath = _build_path(store_dir, seed["build_id"])
        if bpath.is_file() and not force:
            results.append({"action": "skipped_existing", "build_id": seed["build_id"]})
            continue
        build = parse_source_to_build(
            src_path=src,
            build_id=seed["build_id"],
            display_name=seed["display_name"],
            dll_path=seed.get("dll"),
            order_ts=seed["order_ts"],
            tags=seed["tags"],
            notes=seed["notes"],
            version=seed.get("version", ""),
            channel=seed.get("channel", ""),
            install_method=seed.get("install_method", ""),
        )
        _, info = add_or_merge_build(store_dir, build, source_label=str(src), overwrite=force)
        results.append(info)

    history = rebuild_history(store_dir, anchor_override="250-196-e0de1f5")
    return {"schema_version": SCHEMA_VERSION, "results": results, "history_builds": len(history["builds"])}


def _maybe_rebuild_dashboard(store_dir: Path) -> None:
    try:
        from build_perf_dashboard import build_dashboard
        out = build_dashboard(history_path=store_dir / "perf_history.json")
        print(f"Rebuilt dashboard -> {out}")
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from build_perf_dashboard import build_dashboard
        out = build_dashboard(history_path=store_dir / "perf_history.json")
        print(f"Rebuilt dashboard -> {out}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Snapmaker Orca incremental performance JSON store CLI")
    ap.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR, help="Ledger root directory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Write schema.json and import initial real builds")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing seed builds")
    p_init.add_argument("--rebuild-dashboard", action="store_true")

    p_add = sub.add_parser("add-build", help="Add or incrementally merge a build JSON")
    p_add.add_argument("--build-id", required=True)
    p_add.add_argument("--from", dest="src", type=Path, required=True)
    p_add.add_argument("--display-name", default=None)
    p_add.add_argument("--dll", type=Path, default=None)
    p_add.add_argument("--order-ts", default=None)
    p_add.add_argument("--tag", action="append", default=[])
    p_add.add_argument("--notes", default=None)
    p_add.add_argument("--version", default="")
    p_add.add_argument("--channel", default="")
    p_add.add_argument("--install-method", default="")
    p_add.add_argument("--dataset", default="")
    p_add.add_argument("--overwrite", action="store_true")
    p_add.add_argument("--rebuild-dashboard", action="store_true")

    p_slot = sub.add_parser("merge-slot", help="Fill a fixed Sx.slot on an existing build")
    p_slot.add_argument("--build-id", required=True)
    p_slot.add_argument("--slot", required=True, help="e.g. S5.idle_10min")
    p_slot.add_argument("--json-file", type=Path, default=None)
    p_slot.add_argument("--patch", default=None, help="Inline JSON object string")
    p_slot.add_argument("--overwrite", action="store_true")
    p_slot.add_argument("--rebuild-dashboard", action="store_true")

    p_ing = sub.add_parser("ingest-run", help="Auto-ingest an orca_perf.cli run directory (meta.json + result.json)")
    p_ing.add_argument("--build-id", required=True)
    p_ing.add_argument("--run-dir", type=Path, required=True)
    p_ing.add_argument("--overwrite", action="store_true")
    p_ing.add_argument("--rebuild-dashboard", action="store_true")

    p_tag = sub.add_parser("set-tag", help="Update build tags or anchor build")
    p_tag.add_argument("--build-id", required=True)
    p_tag.add_argument("--add", action="append", default=[])
    p_tag.add_argument("--remove", action="append", default=[])
    p_tag.add_argument("--set-anchor", action="store_true")
    p_tag.add_argument("--rebuild-dashboard", action="store_true")

    sub.add_parser("validate", help="Validate schema.json, builds/*.json, and perf_history.json")

    args = ap.parse_args(argv)
    store_dir: Path = args.store_dir

    if args.cmd == "init":
        res = init_store(store_dir, force=args.force)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if args.rebuild_dashboard:
            _maybe_rebuild_dashboard(store_dir)
        return 0

    if args.cmd == "add-build":
        inc = parse_source_to_build(
            src_path=args.src,
            build_id=args.build_id,
            display_name=args.display_name,
            dll_path=args.dll,
            order_ts=args.order_ts,
            tags=args.tag,
            notes=args.notes,
            version=args.version,
            channel=args.channel,
            install_method=args.install_method,
            dataset=args.dataset,
        )
        _, info = add_or_merge_build(store_dir, inc, source_label=str(args.src), overwrite=args.overwrite)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        if args.rebuild_dashboard:
            _maybe_rebuild_dashboard(store_dir)
        return 0

    if args.cmd == "ingest-run":
        slot_key, b = ingest_cli_run(store_dir, args.build_id, args.run_dir, overwrite=args.overwrite)
        print(json.dumps({"build_id": b["build_id"], "slot": slot_key, "coverage": b["coverage"]}, ensure_ascii=False, indent=2))
        if args.rebuild_dashboard:
            _maybe_rebuild_dashboard(store_dir)
        return 0

    if args.cmd == "merge-slot":
        if bool(args.json_file) == bool(args.patch):
            print("Provide exactly one of --json-file or --patch", file=sys.stderr)
            return 2
        patch = (
            json.loads(args.json_file.read_text(encoding="utf-8"))
            if args.json_file else json.loads(args.patch)
        )
        if not isinstance(patch, dict):
            print("Slot payload must be a JSON object", file=sys.stderr)
            return 2
        src = str(args.json_file) if args.json_file else "cli-patch"
        b = merge_slot(store_dir, args.build_id, args.slot, patch, source_label=src, overwrite=args.overwrite)
        print(json.dumps({"build_id": b["build_id"], "slot": args.slot, "coverage": b["coverage"]}, ensure_ascii=False, indent=2))
        if args.rebuild_dashboard:
            _maybe_rebuild_dashboard(store_dir)
        return 0

    if args.cmd == "set-tag":
        b = set_build_tags(store_dir, args.build_id, add_tags=args.add, remove_tags=args.remove, set_anchor=args.set_anchor)
        print(json.dumps({"build_id": b["build_id"], "tags": b["tags"]}, ensure_ascii=False, indent=2))
        if args.rebuild_dashboard:
            _maybe_rebuild_dashboard(store_dir)
        return 0

    if args.cmd == "validate":
        errs = validate_store(store_dir)
        if errs:
            for e in errs:
                print(f"[ERROR] {e}", file=sys.stderr)
            return 1
        hist = json.loads((store_dir / "perf_history.json").read_text(encoding="utf-8"))
        summary = [
            f"{b['build_id']} ({b['order_ts']}, {b['coverage']['measured_count']}/{b['coverage']['total_slots']} slots, {len(b['models'])} models)"
            for b in hist["builds"]
        ]
        print(f"OK: schema v{SCHEMA_VERSION}, {len(hist['builds'])} builds, anchor={hist['anchor_build_id']}")
        for line in summary:
            print(f"  - {line}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
