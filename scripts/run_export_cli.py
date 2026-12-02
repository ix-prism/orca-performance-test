# -*- coding: utf-8 -*-
"""无头 CLI 批量性能基线测试（基于 export_cases.yaml）→ 生成 CSV + JSON + Markdown + HTML 报告。

在隔离桌面（无 GUI 交互会话）下使用无插装发布的 Snapmaker Orca CLI
（--datadir <isolated> --allow-newer-file --slice 1）严格串行实测每条 3MF 用例的
「加载 + 第 1 盘切片 + G-code 导出」全流程耗时、Private Bytes / 工作集 / CPU 峰值
以及 G-code 产物刀路校验，并生成完整基线与 8% 回归门禁阈值。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.config import get_export_cases, get_settings
from orca_perf.env import fingerprint as envfp
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.parser import gcode_check

_FALLBACK_EXE = r"E:\snaporca\orca性能测试\portable_bd7057c\Snapmaker_Orca\snapmaker-orca.exe"


def _resolve_default_exe() -> str:
    env_exe = os.environ.get("ORCA_EXE_PATH")
    if env_exe:
        return env_exe
    try:
        cfg_exe = str(get_settings().exe_path)
        if cfg_exe:
            return cfg_exe
    except Exception:
        pass
    return _FALLBACK_EXE


DEFAULT_EXE = _resolve_default_exe()

_PROFILE_META_KEYS = {
    "type",
    "name",
    "from",
    "setting_id",
    "instantiation",
    "compatible_printers",
    "compatible_printers_condition",
    "compatible_prints",
    "compatible_prints_condition",
    "filament_id",
    "description",
    "renamed_from",
    "inherits",
}
_DEFAULT_FILAMENT_COLOURS = ["#FF8000", "#00AE42", "#0078D7", "#E53935"]

CSV_FIELDS = [
    "id",
    "file",
    "sha256",
    "printer",
    "plates",
    "model_mb",
    "ok",
    "config_mode",
    "exit_code",
    "native_exit_code",
    "native_error",
    "duration_ms",
    "duration_s",
    "cpu_peak_pct",
    "cpu_mean_pct",
    "private_peak_mb",
    "private_mean_mb",
    "ws_peak_mb",
    "commit_peak_mb",
    "threads_peak",
    "handles_peak",
    "gcode_mb",
    "motion_segments",
    "has_end_mark",
    "reason",
]


def _signed_exit(rc: int) -> int:
    return rc - 2**32 if rc > 2**31 else rc


def _percentile(vals: list[float], p: float) -> float:
    """最近秩分位（nearest-rank: ceil(p * n) - 1），与性能规范一致。"""
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(p * len(s)) - 1))
    return s[idx]


def _stat_block(vals: list[float], precision: int = 2) -> dict[str, Any]:
    if not vals:
        return {"n": 0, "min": 0.0, "median": 0.0, "mean": 0.0, "p90": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "n": len(vals),
        "min": round(min(vals), precision),
        "median": round(statistics.median(vals), precision),
        "mean": round(statistics.mean(vals), precision),
        "p90": round(_percentile(vals, 0.90), precision),
        "p95": round(_percentile(vals, 0.95), precision),
        "max": round(max(vals), precision),
    }


def _flatten_profile(kind_dir: Path, filename: str, seen: set[str] | None = None) -> dict[str, Any]:
    seen = seen or set()
    if filename in seen:
        return {}
    seen.add(filename)
    path = kind_dir / filename
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    inh = data.get("inherits")
    if inh:
        parent_file = inh if inh.endswith(".json") else f"{inh}.json"
        if (kind_dir / parent_file).exists():
            base = _flatten_profile(kind_dir, parent_file, seen)
            base.update(data)
            data = base
    return data


def build_u1_project_settings(exe_path: Path) -> dict[str, Any]:
    """从便携版内置 Snapmaker profiles 递归展平构造完整的 U1 4 槽 project_settings.config。"""
    res_root = exe_path.parent / "resources" / "profiles" / "Snapmaker"
    machine = _flatten_profile(res_root / "machine", "Snapmaker U1 (0.4 nozzle).json")
    process = _flatten_profile(res_root / "process", "0.20mm Standard @Snapmaker U1 (0.4 nozzle).json")
    filament = _flatten_profile(res_root / "filament", "Generic PLA @U1 0.4 nozzle.json")

    merged: dict[str, Any] = {}
    merged.update(machine)
    merged.update(process)
    for fk, val in filament.items():
        if fk in _PROFILE_META_KEYS:
            continue
        slot_val = val[0] if isinstance(val, list) and val else val
        if slot_val is not None:
            merged[fk] = [slot_val] * 4

    merged["version"] = "2.4.2"
    merged["from"] = "project"
    merged["printer_settings_id"] = machine.get("name", "Snapmaker U1 (0.4 nozzle)")
    merged["print_settings_id"] = process.get("name", "0.20mm Standard @Snapmaker U1 (0.4 nozzle)")
    merged["filament_settings_id"] = [filament.get("name", "Generic PLA @U1 0.4 nozzle")] * 4
    merged["filament_colour"] = list(_DEFAULT_FILAMENT_COLOURS)
    for meta_k in _PROFILE_META_KEYS:
        if meta_k != "from":
            merged.pop(meta_k, None)
    return merged


def _bed_center(area: Any) -> tuple[float, float] | None:
    if not isinstance(area, list) or len(area) < 3:
        return None
    xs: list[float] = []
    ys: list[float] = []
    for pt in area:
        if isinstance(pt, str) and "x" in pt.lower():
            a, b = pt.lower().split("x", 1)
            try:
                xs.append(float(a))
                ys.append(float(b))
            except ValueError:
                continue
    if not xs or not ys:
        return None
    return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0


def _clamp_model_settings_extruders(ms_text: str, max_extruders: int = 4) -> str:
    def _repl(m: re.Match[str]) -> str:
        val = int(m.group(2))
        if 1 <= val <= max_extruders:
            return m.group(0)
        mapped = ((max(1, val) - 1) % max_extruders) + 1
        return f"{m.group(1)}{mapped}{m.group(3)}"

    return re.sub(r'(<metadata\s+key="extruder"\s+value=")(\d+)("\s*/?>)', _repl, ms_text)


def _shift_plate1_model_items(model_xml: str, plate1_obj_ids: set[str], dx: float, dy: float) -> str:
    if not plate1_obj_ids or (abs(dx) <= 1.0 and abs(dy) <= 1.0):
        return model_xml

    def _shift_item(m: re.Match[str]) -> str:
        tag = m.group(0)
        oid_m = re.search(r'\bobjectid="([^"]+)"', tag)
        if not oid_m or oid_m.group(1) not in plate1_obj_ids:
            return tag
        tr_m = re.search(r'(\btransform=")([^"]+)(")', tag)
        if not tr_m:
            return tag
        parts = tr_m.group(2).split()
        if len(parts) < 12:
            return tag
        try:
            parts[9] = f"{float(parts[9]) + dx:.6f}".rstrip("0").rstrip(".")
            parts[10] = f"{float(parts[10]) + dy:.6f}".rstrip("0").rstrip(".")
        except ValueError:
            return tag
        new_tr = tr_m.group(1) + " ".join(parts) + tr_m.group(3)
        return tag[: tr_m.start()] + new_tr + tag[tr_m.end():]

    return re.sub(r"<item\b[^>]*>", _shift_item, model_xml)


def make_u1_normalized_3mf(src_3mf: Path, dst_3mf: Path, base_u1_cfg: dict[str, Any]) -> Path:
    """生成替换过 Metadata/project_settings.config 的临时 U1 标准化 3MF（严禁直接删掉该文件）。

    同时处理大热床（如 H2D 350x320 / H2C 330x320）切到 U1（270x270）时的第 1 盘坐标重居中，
    以及超 4 挤出机槽位的 extruder 编号映射（正则原地替换，不重写 XML 命名空间）。
    """
    proj_cfg = dict(base_u1_cfg)
    u1_center = _bed_center(base_u1_cfg.get("printable_area")) or (135.5, 136.0)
    dx = dy = 0.0
    plate1_ids: set[str] = set()

    with zipfile.ZipFile(src_3mf, "r") as zin:
        names = set(zin.namelist())
        if "Metadata/project_settings.config" in names:
            try:
                old_cfg = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8-sig", errors="replace"))
                src_cols = old_cfg.get("filament_colour")
                if isinstance(src_cols, list) and src_cols:
                    cols = [c for c in src_cols if isinstance(c, str)][:4]
                    if cols:
                        proj_cfg["filament_colour"] = cols + _DEFAULT_FILAMENT_COLOURS[len(cols):]
                src_center = _bed_center(old_cfg.get("printable_area"))
                if src_center is not None:
                    dx = u1_center[0] - src_center[0]
                    dy = u1_center[1] - src_center[1]
            except Exception:
                pass

        if "Metadata/model_settings.config" in names and (abs(dx) > 1.0 or abs(dy) > 1.0):
            try:
                ms_root = ET.fromstring(zin.read("Metadata/model_settings.config"))
                plates = ms_root.findall(".//plate")
                if plates:
                    plate1_ids = {
                        m.attrib["value"]
                        for inst in plates[0].findall("model_instance")
                        for m in inst.findall("metadata")
                        if m.attrib.get("key") == "object_id" and "value" in m.attrib
                    }
            except Exception:
                plate1_ids = set()

        with zipfile.ZipFile(dst_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "Metadata/project_settings.config":
                    continue
                raw = zin.read(item.filename)
                if item.filename == "Metadata/model_settings.config":
                    txt = _clamp_model_settings_extruders(raw.decode("utf-8", errors="replace"), 4)
                    raw = txt.encode("utf-8")
                elif item.filename == "3D/3dmodel.model" and plate1_ids and (abs(dx) > 1.0 or abs(dy) > 1.0):
                    txt = _shift_plate1_model_items(raw.decode("utf-8", errors="replace"), plate1_ids, dx, dy)
                    raw = txt.encode("utf-8")
                zout.writestr(item, raw)
            zout.writestr(
                "Metadata/project_settings.config",
                json.dumps(proj_cfg, ensure_ascii=False, indent=2).encode("utf-8"),
            )
    return dst_3mf


def _extract_error_line(stdout_tail: str, stderr_tail: str, signed_rc: int) -> str:
    lines_all = [ln.strip() for ln in (stderr_tail + "\n" + stdout_tail).splitlines() if ln.strip()]
    err_line = next(
        (
            ln
            for ln in reversed(lines_all)
            if ("error" in ln.lower() or "fail" in ln.lower() or "invalid" in ln.lower() or "couldn't" in ln.lower())
            and "Slic3r::CLI::run found error" not in ln
        ),
        lines_all[-1] if lines_all else f"exit={signed_rc}",
    )
    return err_line[:180]


def _run_cli_once(exe: str, model_path: Path, run_dir: Path, timeout_s: int, keep_gcode: bool) -> dict[str, Any]:
    datadir = run_dir / "datadir"
    out_dir = run_dir / "out"
    datadir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        exe,
        "--datadir",
        str(datadir),
        "--allow-newer-file",
        "--slice",
        "1",
        "--outputdir",
        str(out_dir),
        str(model_path),
    ]
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    sampler = ProcessSampler([proc.pid], interval_s=0.25)
    sampler.start()
    timed_out = False
    stdout_tail = stderr_tail = ""
    try:
        out, err = proc.communicate(timeout=timeout_s)
        stdout_tail = (out or "").strip()[-1200:]
        stderr_tail = (err or "").strip()[-1200:]
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        out, err = proc.communicate()
        stdout_tail = (out or "").strip()[-1200:]
        stderr_tail = (err or "").strip()[-1200:]
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    samples = sampler.stop()
    sm = summarize_samples(samples)

    gcodes = sorted(out_dir.glob("*.gcode"))
    chk = gcode_check.check(gcodes[0]) if gcodes else None

    signed_rc = -999 if timed_out else _signed_exit(proc.returncode)
    ok = (not timed_out) and (signed_rc == 0) and (chk is not None and chk.ok)
    reason = ""
    if timed_out:
        reason = f"超时 >{timeout_s}s"
    elif signed_rc != 0:
        reason = f"exit={signed_rc}: {_extract_error_line(stdout_tail, stderr_tail, signed_rc)}"
    elif chk is None:
        reason = "未生成 .gcode 文件"
    elif not chk.ok:
        reason = f"G-code校验失败: {chk.reason}"

    if not keep_gcode:
        shutil.rmtree(run_dir, ignore_errors=True)
    else:
        shutil.rmtree(datadir, ignore_errors=True)

    return {
        "ok": ok,
        "exit_code": signed_rc,
        "duration_ms": elapsed_ms,
        "duration_s": round(elapsed_ms / 1000.0, 2),
        "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
        "cpu_mean_pct": sm.get("cpu_mean_pct", 0.0),
        "private_peak_mb": sm.get("private_peak_mb", 0.0),
        "private_mean_mb": sm.get("private_mean_mb", 0.0),
        "ws_peak_mb": sm.get("ws_peak_mb", 0.0),
        "commit_peak_mb": sm.get("commit_peak_mb", 0.0),
        "threads_peak": sm.get("threads_peak", 0),
        "handles_peak": sm.get("handles_peak", 0),
        "gcode_mb": chk.size_mb if chk else 0.0,
        "motion_segments": chk.motion_segments if chk else 0,
        "has_end_mark": chk.has_end_mark if chk else False,
        "reason": reason,
        "_raw_text": (stderr_tail + "\n" + stdout_tail).lower(),
    }


def _should_fallback_u1(case: dict[str, Any], attempt: dict[str, Any]) -> bool:
    rc = attempt["exit_code"]
    if rc == -18:
        return True
    printer = str(case.get("printer", "")).lower()
    is_snapmaker = "snapmaker" in printer
    if not is_snapmaker and rc != 0:
        if rc == -24:
            return True
        raw = attempt.get("_raw_text", "")
        if any(kw in raw for kw in ("out of range", "config", "validation")):
            return True
    return False


def run_one(
    exe: str,
    case: dict[str, Any],
    model_path: Path,
    work_dir: Path,
    timeout_s: int,
    keep_gcode: bool,
    fallback_u1: bool,
    base_u1_cfg: dict[str, Any] | None,
) -> dict[str, Any]:
    case_work = work_dir / case["id"]
    if case_work.exists():
        shutil.rmtree(case_work, ignore_errors=True)
    case_work.mkdir(parents=True, exist_ok=True)

    native_res = _run_cli_once(exe, model_path, case_work / "native", timeout_s, keep_gcode)
    config_mode = "native"
    native_exit_code = 0 if native_res["ok"] else native_res["exit_code"]
    native_error = "" if native_res["ok"] else native_res["reason"]
    final_res = native_res

    if (not native_res["ok"]) and fallback_u1 and (base_u1_cfg is not None) and _should_fallback_u1(case, native_res):
        norm_3mf = make_u1_normalized_3mf(model_path, case_work / f"{case['id']}_u1.3mf", base_u1_cfg)
        final_res = _run_cli_once(exe, norm_3mf, case_work / "u1_norm", timeout_s, keep_gcode)
        config_mode = "u1_normalized"

    if not keep_gcode:
        shutil.rmtree(case_work, ignore_errors=True)
    else:
        for tmp_3mf in case_work.glob("*_u1.3mf"):
            tmp_3mf.unlink(missing_ok=True)

    row: dict[str, Any] = {
        "id": case["id"],
        "file": case["file"],
        "sha256": case.get("sha256", ""),
        "printer": case.get("printer", "?"),
        "plates": case.get("plates", 0),
        "model_mb": case.get("size_mb", 0.0),
        "ok": final_res["ok"],
        "config_mode": config_mode,
        "exit_code": final_res["exit_code"],
        "native_exit_code": native_exit_code,
        "native_error": native_error,
        "duration_ms": final_res["duration_ms"],
        "duration_s": final_res["duration_s"],
        "cpu_peak_pct": final_res["cpu_peak_pct"],
        "cpu_mean_pct": final_res["cpu_mean_pct"],
        "private_peak_mb": final_res["private_peak_mb"],
        "private_mean_mb": final_res["private_mean_mb"],
        "ws_peak_mb": final_res["ws_peak_mb"],
        "commit_peak_mb": final_res["commit_peak_mb"],
        "threads_peak": final_res["threads_peak"],
        "handles_peak": final_res["handles_peak"],
        "gcode_mb": final_res["gcode_mb"],
        "motion_segments": final_res["motion_segments"],
        "has_end_mark": final_res["has_end_mark"],
        "reason": final_res["reason"],
    }
    if final_res["ok"]:
        row["regression_gate"] = {
            "duration_s_max_8pct": round(row["duration_s"] * 1.08, 2),
            "private_peak_mb_max_8pct": round(row["private_peak_mb"] * 1.08, 1),
        }
    return row


def _printer_group(printer: str) -> str:
    p = (printer or "").lower()
    if "snapmaker u1" in p:
        return "Snapmaker U1"
    if "bambu" in p:
        return "Bambu Lab"
    return "其他"


def _size_bucket(size_mb: float) -> str:
    if size_mb < 10.0:
        return "<10MB"
    if size_mb < 50.0:
        return "10-50MB"
    if size_mb < 150.0:
        return "50-150MB"
    return ">=150MB"


def _classify_failure(row: dict[str, Any]) -> str:
    rc = row.get("exit_code", 0)
    reason = str(row.get("reason", ""))
    if rc == -999 or "超时" in reason:
        return f"超时 ({rc})"
    if rc == -6 or "couldn't be read" in reason.lower() or "empty" in reason.lower():
        return "exit=-6 文件读取/路径编码失败"
    if rc == -1073741819:
        return "exit=-1073741819 (0xC0000005 崩溃)"
    if rc == -18:
        return "exit=-18 配置参数校验失败"
    return f"exit={rc} 其他失败"


def _group_metrics(group_rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = [r for r in group_rows if r["ok"]]
    durs = [float(r["duration_s"]) for r in passed]
    privs = [float(r["private_peak_mb"]) for r in passed]
    return {
        "total": len(group_rows),
        "passed": len(passed),
        "failed": len(group_rows) - len(passed),
        "pass_rate_pct": round(len(passed) / len(group_rows) * 100.0, 1) if group_rows else 0.0,
        "duration_s": _stat_block(durs, 2),
        "private_peak_mb": _stat_block(privs, 1),
    }


def compute_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    passed = [r for r in rows if r["ok"]]
    failed = [r for r in rows if not r["ok"]]
    native_passed = [r for r in passed if r.get("config_mode") == "native"]
    norm_passed = [r for r in passed if r.get("config_mode") == "u1_normalized"]

    durs = [float(r["duration_s"]) for r in passed]
    privs = [float(r["private_peak_mb"]) for r in passed]
    ws_list = [float(r["ws_peak_mb"]) for r in passed]

    by_mode = {
        mode: _group_metrics([r for r in rows if r.get("config_mode") == mode])
        for mode in ("native", "u1_normalized")
        if any(r.get("config_mode") == mode for r in rows)
    }
    by_printer = {
        grp: _group_metrics([r for r in rows if _printer_group(r.get("printer", "")) == grp])
        for grp in ("Snapmaker U1", "Bambu Lab", "其他")
        if any(_printer_group(r.get("printer", "")) == grp for r in rows)
    }
    by_size = {
        bkt: _group_metrics([r for r in rows if _size_bucket(float(r.get("model_mb", 0.0))) == bkt])
        for bkt in ("<10MB", "10-50MB", "50-150MB", ">=150MB")
        if any(_size_bucket(float(r.get("model_mb", 0.0))) == bkt for r in rows)
    }

    top10_slowest = [
        {
            "id": r["id"],
            "file": r["file"],
            "printer": r["printer"],
            "model_mb": r["model_mb"],
            "config_mode": r["config_mode"],
            "duration_s": r["duration_s"],
            "private_peak_mb": r["private_peak_mb"],
            "gcode_mb": r["gcode_mb"],
        }
        for r in sorted(passed, key=lambda x: x["duration_s"], reverse=True)[:10]
    ]
    top10_memory = [
        {
            "id": r["id"],
            "file": r["file"],
            "printer": r["printer"],
            "model_mb": r["model_mb"],
            "config_mode": r["config_mode"],
            "private_peak_mb": r["private_peak_mb"],
            "ws_peak_mb": r["ws_peak_mb"],
            "duration_s": r["duration_s"],
        }
        for r in sorted(passed, key=lambda x: x["private_peak_mb"], reverse=True)[:10]
    ]

    fail_groups: dict[str, dict[str, Any]] = {}
    for r in failed:
        cat = _classify_failure(r)
        bucket = fail_groups.setdefault(cat, {"category": cat, "count": 0, "cases": []})
        bucket["count"] += 1
        bucket["cases"].append({"id": r["id"], "file": r["file"], "printer": r["printer"], "reason": r["reason"]})

    multi_plate_count = sum(1 for r in rows if int(r.get("plates") or 0) > 1)

    return {
        "total": len(rows),
        "passed": len(passed),
        "failed": len(failed),
        "pass_rate_pct": round(len(passed) / len(rows) * 100.0, 1) if rows else 0.0,
        "native_passed": len(native_passed),
        "u1_normalized_passed": len(norm_passed),
        "single_plate_cases": len(rows) - multi_plate_count,
        "multi_plate_cases": multi_plate_count,
        "total_wall_s": round(sum(float(r["duration_s"]) for r in rows), 1),
        "duration_s": _stat_block(durs, 2),
        "private_peak_mb": _stat_block(privs, 1),
        "ws_peak_mb": _stat_block(ws_list, 1),
        "by_config_mode": by_mode,
        "by_printer_group": by_printer,
        "by_size_bucket": by_size,
        "top10_slowest": top10_slowest,
        "top10_highest_private_mb": top10_memory,
        "failure_breakdown": sorted(fail_groups.values(), key=lambda x: x["count"], reverse=True),
    }


def _collect_meta(exe: Path, src: Path, rows: list[dict[str, Any]], timeout_s: int, fallback_u1: bool) -> dict[str, Any]:
    fp = envfp.collect()
    exe_stat = exe.stat() if exe.exists() else None
    exe_sha = ""
    if exe.exists():
        h = hashlib.sha256()
        with open(exe, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        exe_sha = h.hexdigest()[:16]

    return {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hostname": fp.hostname,
        "os": fp.os,
        "cpu": fp.cpu,
        "ram_gb": fp.ram_total_gb,
        "memory_speed_mt_s": fp.memory_speed_mt_s,
        "disk_model": fp.disk_model,
        "gpu": fp.gpu,
        "fingerprint_id": fp.fingerprint_id(),
        "exe": str(exe),
        "exe_size_mb": round(exe_stat.st_size / 1024 / 1024, 2) if exe_stat else 0.0,
        "exe_mtime": dt.datetime.fromtimestamp(exe_stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S") if exe_stat else "",
        "exe_sha256_16": exe_sha,
        "source_dir": str(src),
        "total_cases": len(rows),
        "cli_method": (
            "--datadir <isolated> --allow-newer-file --slice 1 --outputdir <out> "
            f"(timeout={timeout_s}s, fallback_u1={fallback_u1}, sampler=0.25s PrivateBytes)"
        ),
        "memory_metric": "Private Bytes (psutil memory_info().private, process + recursive children peak)",
        "regression_rule": "单一对照指标退化 > 8%（切片场景需同时高于 2*spread）判定 FAIL",
    }


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_markdown(rows: list[dict[str, Any]], meta: dict[str, Any], summary: dict[str, Any], path: Path) -> None:
    d_st = summary["duration_s"]
    p_st = summary["private_peak_mb"]
    w_st = summary["ws_peak_mb"]
    gpus = ", ".join(g.get("Name", "?") for g in (meta.get("gpu") or [])) or "unknown"

    lines = [
        f"# Snapmaker Orca 100 模型 CLI 性能基线报告（{meta['generated']}）",
        "",
        "## 1. 测试环境与口径",
        "",
        f"- **主机指纹 ID**：`{meta['fingerprint_id']}`",
        f"- **设备**：`{meta['hostname']}`｜OS `{meta['os']}`｜CPU `{meta['cpu']}`",
        f"- **内存 / 磁盘 / GPU**：`{meta['ram_gb']} GB @ {meta['memory_speed_mt_s']} MT/s`｜`{meta['disk_model']}`｜`{gpus}`",
        f"- **被测程序**：`{meta['exe']}`（`{meta['exe_size_mb']} MB`, mtime `{meta['exe_mtime']}`, sha256 `{meta['exe_sha256_16']}`）",
        f"- **执行口径**：`{meta['cli_method']}`（严格单进程串行，单盘测第 1 盘；全集含单盘 {summary['single_plate_cases']} 例 + 多盘 {summary['multi_plate_cases']} 例）",
        f"- **内存主口径**：`{meta['memory_metric']}`",
        f"- **退化门禁**：`{meta['regression_rule']}`",
        f"- **样本目录**：`{meta['source_dir']}`",
        "",
        "## 2. 总览 KPI",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 总用例数 / 通过 / 失败 | **{summary['total']}** / **{summary['passed']}** ({summary['pass_rate_pct']}%) / **{summary['failed']}** |",
        f"| 配置模式分布（通过） | 原生 `native`: **{summary['native_passed']}** ｜ U1 标准化 `u1_normalized`: **{summary['u1_normalized_passed']}** |",
        f"| 总串行运行耗时 | **{summary['total_wall_s']} s**（{round(summary['total_wall_s'] / 60.0, 1)} min） |",
        f"| 切片耗时（PASS） | min **{d_st['min']}s** ｜ median **{d_st['median']}s** ｜ mean **{d_st['mean']}s** ｜ P90 **{d_st['p90']}s** ｜ P95 **{d_st['p95']}s** ｜ max **{d_st['max']}s** |",
        f"| Private Bytes 峰值（PASS） | min **{p_st['min']} MB** ｜ median **{p_st['median']} MB** ｜ mean **{p_st['mean']} MB** ｜ P90 **{p_st['p90']} MB** ｜ P95 **{p_st['p95']} MB** ｜ max **{p_st['max']} MB** |",
        f"| Working Set 峰值（参考） | median **{w_st['median']} MB** ｜ P95 **{w_st['p95']} MB** ｜ max **{w_st['max']} MB** |",
        "",
        "## 3. 分维度性能统计",
        "",
        "### 3.1 按配置模式（native vs u1_normalized）",
        "",
        "| 模式 | 用例数 | 通过 | 失败 | 通过率 | 耗时 Median (s) | 耗时 P95 (s) | 耗时 Max (s) | Private Median (MB) | Private P95 (MB) | Private Max (MB) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode, grp in summary["by_config_mode"].items():
        ds, ps = grp["duration_s"], grp["private_peak_mb"]
        lines.append(
            f"| `{mode}` | {grp['total']} | {grp['passed']} | {grp['failed']} | {grp['pass_rate_pct']}% | "
            f"{ds['median']} | {ds['p95']} | {ds['max']} | {ps['median']} | {ps['p95']} | {ps['max']} |"
        )

    lines.extend([
        "",
        "### 3.2 按来源机型分组",
        "",
        "| 来源机型分组 | 用例数 | 通过 | 失败 | 通过率 | 耗时 Median (s) | 耗时 P95 (s) | Private Median (MB) | Private P95 (MB) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for name, grp in summary["by_printer_group"].items():
        ds, ps = grp["duration_s"], grp["private_peak_mb"]
        lines.append(
            f"| {name} | {grp['total']} | {grp['passed']} | {grp['failed']} | {grp['pass_rate_pct']}% | "
            f"{ds['median']} | {ds['p95']} | {ps['median']} | {ps['p95']} |"
        )

    lines.extend([
        "",
        "### 3.3 按模型体积分档",
        "",
        "| 体积分档 | 用例数 | 通过 | 失败 | 通过率 | 耗时 Median (s) | 耗时 P95 (s) | Private Median (MB) | Private Max (MB) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for bkt, grp in summary["by_size_bucket"].items():
        ds, ps = grp["duration_s"], grp["private_peak_mb"]
        lines.append(
            f"| {bkt} | {grp['total']} | {grp['passed']} | {grp['failed']} | {grp['pass_rate_pct']}% | "
            f"{ds['median']} | {ds['p95']} | {ps['median']} | {ps['max']} |"
        )

    lines.extend([
        "",
        "## 4. Top 10 最慢模型（PASS）",
        "",
        "| 排名 | ID | 文件名 | 来源机型 | 模型(MB) | 配置模式 | 耗时(s) | Private峰值(MB) | G-code(MB) |",
        "|---:|---|---|---|---:|---|---:|---:|---:|",
    ])
    for idx, item in enumerate(summary["top10_slowest"], start=1):
        lines.append(
            f"| {idx} | {item['id']} | {item['file']} | {item['printer']} | {item['model_mb']} | "
            f"`{item['config_mode']}` | **{item['duration_s']}** | {item['private_peak_mb']} | {item['gcode_mb']} |"
        )

    lines.extend([
        "",
        "## 5. Top 10 最高内存模型（Private Bytes 峰值，PASS）",
        "",
        "| 排名 | ID | 文件名 | 来源机型 | 模型(MB) | 配置模式 | Private峰值(MB) | WS峰值(MB) | 耗时(s) |",
        "|---:|---|---|---|---:|---|---:|---:|---:|",
    ])
    for idx, item in enumerate(summary["top10_highest_private_mb"], start=1):
        lines.append(
            f"| {idx} | {item['id']} | {item['file']} | {item['printer']} | {item['model_mb']} | "
            f"`{item['config_mode']}` | **{item['private_peak_mb']}** | {item['ws_peak_mb']} | {item['duration_s']} |"
        )

    lines.extend(["", "## 6. 失败用例归因", ""])
    if not summary["failure_breakdown"]:
        lines.append("- 无失败用例（100% 通过）。")
    else:
        for fg in summary["failure_breakdown"]:
            lines.append(f"- **{fg['category']}**：**{fg['count']}** 例")
            for c in fg["cases"]:
                lines.append(f"  - `{c['id']}` ({c['printer']}) `{c['file']}` — `{c['reason']}`")

    lines.extend([
        "",
        "## 7. 全量 100 条用例明细",
        "",
        "| ID | 文件名 | 来源机型 | 盘数 | 模型(MB) | 模式 | 状态 | 耗时(s) | CPU峰值(%) | Private峰值(MB) | WS峰值(MB) | G-code(MB) | 运动段 | 备注 |",
        "|---|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ])
    for r in rows:
        st = "PASS" if r["ok"] else "FAIL"
        lines.append(
            f"| {r['id']} | {r['file']} | {r['printer']} | {r['plates']} | {r['model_mb']} | "
            f"`{r['config_mode']}` | **{st}** | {r['duration_s']} | {r['cpu_peak_pct']} | "
            f"{r['private_peak_mb']} | {r['ws_peak_mb']} | {r['gcode_mb']} | {r['motion_segments']} | {r['reason']} |"
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _render_group_rows_html(groups: dict[str, Any]) -> str:
    out = []
    for k, grp in groups.items():
        ds, ps = grp["duration_s"], grp["private_peak_mb"]
        out.append(
            f"<tr><td><code>{html.escape(k)}</code></td>"
            f"<td class='num'>{grp['total']}</td>"
            f"<td class='num'>{grp['passed']}</td>"
            f"<td class='num'>{grp['failed']}</td>"
            f"<td class='num'>{grp['pass_rate_pct']}%</td>"
            f"<td class='num'>{ds['median']}s</td>"
            f"<td class='num'>{ds['p95']}s</td>"
            f"<td class='num'>{ps['median']} MB</td>"
            f"<td class='num'>{ps['p95']} MB</td></tr>"
        )
    return "".join(out)


def write_html(rows: list[dict[str, Any]], meta: dict[str, Any], summary: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    d_st = summary["duration_s"]
    p_st = summary["private_peak_mb"]
    max_dur = max((float(r["duration_s"]) for r in rows if r["ok"]), default=1.0) or 1.0
    max_priv = max((float(r["private_peak_mb"]) for r in rows if r["ok"]), default=1.0) or 1.0

    trs = []
    for r in rows:
        st_str = "pass" if r["ok"] else "fail"
        badge = '<span class="badge pass">PASS</span>' if r["ok"] else '<span class="badge fail">FAIL</span>'
        mode = r.get("config_mode", "native")
        mode_badge = (
            '<span class="badge mode-native">native</span>'
            if mode == "native"
            else '<span class="badge mode-norm">u1_normalized</span>'
        )
        pct_d = min(100, int(float(r["duration_s"]) / max_dur * 100)) if r["ok"] else 0
        pct_p = min(100, int(float(r["private_peak_mb"]) / max_priv * 100)) if r["ok"] else 0
        bar_d = f'<div class="bar-wrap"><div class="bar" style="width:{pct_d}%"></div><span>{r["duration_s"]:.2f}s</span></div>'
        bar_p = f'<div class="bar-wrap"><div class="bar mem" style="width:{pct_p}%"></div><span>{r["private_peak_mb"]:.1f}</span></div>'
        note = r["reason"] or (f"native={r['native_exit_code']}" if mode == "u1_normalized" else "")
        trs.append(
            f"<tr data-status='{st_str}' data-mode='{html.escape(mode)}'>"
            f"<td><code>{html.escape(r['id'])}</code></td>"
            f"<td class='fname' title='{html.escape(r['file'])}'>{html.escape(r['file'])}</td>"
            f"<td>{html.escape(str(r['printer']))}</td>"
            f"<td class='num' data-v='{r['plates']}'>{r['plates']}</td>"
            f"<td class='num' data-v='{r['model_mb']}'>{r['model_mb']:.1f}</td>"
            f"<td>{mode_badge}</td>"
            f"<td>{badge}</td>"
            f"<td class='num' data-v='{r['duration_s']}'>{bar_d}</td>"
            f"<td class='num' data-v='{r['cpu_peak_pct']}'>{r['cpu_peak_pct']:.1f}%</td>"
            f"<td class='num' data-v='{r['private_peak_mb']}'>{bar_p}</td>"
            f"<td class='num' data-v='{r['ws_peak_mb']}'>{r['ws_peak_mb']:.1f}</td>"
            f"<td class='num' data-v='{r['gcode_mb']}'>{r['gcode_mb']:.2f}</td>"
            f"<td class='num' data-v='{r['motion_segments']}'>{r['motion_segments']:,}</td>"
            f"<td class='err' title='{html.escape(note)}'>{html.escape(note)}</td>"
            f"</tr>"
        )

    fail_items_html = ""
    if summary["failure_breakdown"]:
        chunks = []
        for fg in summary["failure_breakdown"]:
            lis = "".join(
                f"<li><code>{html.escape(c['id'])}</code> ({html.escape(c['printer'])}) "
                f"{html.escape(c['file'])} — <code>{html.escape(c['reason'])}</code></li>"
                for c in fg["cases"]
            )
            chunks.append(f"<div class='fail-cat'><strong>{html.escape(fg['category'])} ({fg['count']})</strong><ul>{lis}</ul></div>")
        fail_items_html = f"<div class='panel'><h2>失败归因汇总</h2>{''.join(chunks)}</div>"

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Snapmaker Orca 100 模型性能基线报告</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --border:#334155; --accent:#38bdf8; --pass:#22c55e; --fail:#ef4444; --warn:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",sans-serif; font-size:14px; }}
  h1 {{ margin:0 0 8px; font-size:22px; }}
  h2 {{ margin:0 0 12px; font-size:16px; color:#f1f5f9; }}
  .meta {{ color:var(--muted); margin-bottom:20px; line-height:1.7; }}
  .meta code {{ background:#0b1220; padding:2px 6px; border-radius:4px; color:#cbd5e1; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin-bottom:20px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }}
  .card .k {{ color:var(--muted); font-size:12px; }}
  .card .v {{ font-size:22px; font-weight:700; margin-top:4px; }}
  .card .sub {{ color:var(--muted); font-size:12px; margin-top:4px; }}
  .card .v.pass {{ color:var(--pass); }}
  .card .v.fail {{ color:var(--fail); }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:16px; margin-bottom:20px; }}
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
  td.fname {{ max-width:260px; overflow:hidden; text-overflow:ellipsis; }}
  td.err {{ max-width:260px; overflow:hidden; text-overflow:ellipsis; color:#fca5a5; font-size:12px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  .badge.pass {{ background:rgba(34,197,94,.16); color:var(--pass); }}
  .badge.fail {{ background:rgba(239,68,68,.16); color:var(--fail); }}
  .badge.mode-native {{ background:rgba(56,189,248,.14); color:var(--accent); }}
  .badge.mode-norm {{ background:rgba(245,158,11,.16); color:var(--warn); }}
  .bar-wrap {{ display:flex; align-items:center; justify-content:flex-end; gap:8px; }}
  .bar {{ height:8px; background:linear-gradient(90deg,#0ea5e9,#38bdf8); border-radius:4px; min-width:2px; max-width:80px; }}
  .bar.mem {{ background:linear-gradient(90deg,#8b5cf6,#c084fc); }}
  .fail-cat {{ margin-bottom:10px; }}
  .fail-cat ul {{ margin:6px 0 0 18px; color:#cbd5e1; font-size:13px; }}
</style>
</head>
<body>
  <h1>Snapmaker Orca 100 模型 CLI 性能基线报告</h1>
  <div class="meta">
    生成时间：{html.escape(meta['generated'])} ｜ 设备：<code>{html.escape(meta['hostname'])}</code>（{html.escape(meta['cpu'])} / {meta['ram_gb']}GB @ {meta['memory_speed_mt_s']} MT/s）｜ 指纹：<code>{html.escape(meta['fingerprint_id'])}</code><br>
    被测程序：<code>{html.escape(meta['exe'])}</code>（{meta['exe_size_mb']} MB, sha256 <code>{meta['exe_sha256_16']}</code>）<br>
    口径：<code>{html.escape(meta['cli_method'])}</code> ｜ 内存主口径：Private Bytes（process + recursive children 峰值）
  </div>

  <div class="cards">
    <div class="card"><div class="k">执行总数 / 通过率</div><div class="v pass">{summary['passed']} / {summary['total']}</div><div class="sub">通过率 {summary['pass_rate_pct']}% · 失败 {summary['failed']}</div></div>
    <div class="card"><div class="k">配置模式（通过）</div><div class="v">{summary['native_passed']} / {summary['u1_normalized_passed']}</div><div class="sub">native / u1_normalized</div></div>
    <div class="card"><div class="k">切片耗时中位数</div><div class="v">{d_st['median']}s</div><div class="sub">P90 {d_st['p90']}s · P95 {d_st['p95']}s · Max {d_st['max']}s</div></div>
    <div class="card"><div class="k">Private Bytes 中位数</div><div class="v">{p_st['median']} MB</div><div class="sub">P90 {p_st['p90']} MB · P95 {p_st['p95']} MB</div></div>
    <div class="card"><div class="k">Private Bytes 峰值</div><div class="v">{p_st['max']} MB</div><div class="sub">WS Max {summary['ws_peak_mb']['max']} MB</div></div>
    <div class="card"><div class="k">总串行耗时</div><div class="v">{round(summary['total_wall_s']/60,1)}m</div><div class="sub">{summary['total_wall_s']} s（单盘 {summary['single_plate_cases']} · 多盘 {summary['multi_plate_cases']}）</div></div>
  </div>

  <div class="grid2">
    <div class="panel">
      <h2>按配置模式与机型分组</h2>
      <table>
        <thead><tr><th>分组</th><th>总数</th><th>通过</th><th>失败</th><th>通过率</th><th>耗时Med</th><th>耗时P95</th><th>Priv Med</th><th>Priv P95</th></tr></thead>
        <tbody>{_render_group_rows_html(summary['by_config_mode'])}{_render_group_rows_html(summary['by_printer_group'])}</tbody>
      </table>
    </div>
    <div class="panel">
      <h2>按模型体积分档</h2>
      <table>
        <thead><tr><th>体积档位</th><th>总数</th><th>通过</th><th>失败</th><th>通过率</th><th>耗时Med</th><th>耗时P95</th><th>Priv Med</th><th>Priv P95</th></tr></thead>
        <tbody>{_render_group_rows_html(summary['by_size_bucket'])}</tbody>
      </table>
    </div>
  </div>

  {fail_items_html}

  <div class="toolbar">
    <input id="q" placeholder="搜索文件名 / ID / 机型..." oninput="filterRows()">
    <button class="active" onclick="setFilter('all', this)">全部 ({summary['total']})</button>
    <button onclick="setFilter('pass', this)">仅通过 ({summary['passed']})</button>
    <button onclick="setFilter('fail', this)">仅失败 ({summary['failed']})</button>
    <button onclick="setFilter('native', this)">原生配置</button>
    <button onclick="setFilter('u1_normalized', this)">U1 标准化</button>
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
          <th onclick="sortCol(5,false)">配置模式</th>
          <th onclick="sortCol(6,false)">状态</th>
          <th onclick="sortCol(7,true)">切片+导出耗时</th>
          <th onclick="sortCol(8,true)">CPU峰值</th>
          <th onclick="sortCol(9,true)">Private Bytes(MB)</th>
          <th onclick="sortCol(10,true)">WS峰值(MB)</th>
          <th onclick="sortCol(11,true)">G-code(MB)</th>
          <th onclick="sortCol(12,true)">运动段数</th>
          <th onclick="sortCol(13,false)">失败/备注</th>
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
    if (isNum) {{
      return (parseFloat(ta.dataset.v || '0') - parseFloat(tb.dataset.v || '0')) * sortDir;
    }}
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
    for line in ckpt_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            if isinstance(row, dict) and row.get("id"):
                done[row["id"]] = row
        except json.JSONDecodeError:
            continue
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description="Snapmaker Orca 100-model headless CLI performance baseline")
    ap.add_argument("--exe", default=DEFAULT_EXE)
    ap.add_argument("--models-dir", default=None, help="覆盖 export_cases.yaml 中的模型目录")
    ap.add_argument("--limit", type=int, default=0, help="最多跑前 N 条（0=全部）")
    ap.add_argument("--ids", default=None, help="指定用例 ID，逗号分隔")
    ap.add_argument("--max-mb", type=float, default=0, help="跳过大于该体积(MB)的模型（0=不限）")
    ap.add_argument("--timeout", type=int, default=240, help="单用例超时秒数")
    ap.add_argument("--keep-gcode", action="store_true")
    ap.add_argument("--resume", action="store_true", help="从 checkpoint.jsonl 断点续跑")
    ap.add_argument("--no-fallback-u1", dest="fallback_u1", action="store_false", default=True,
                    help="禁用第三方/异常配置失败时自动用 U1 展平配置重跑")
    ap.add_argument("--out-prefix", default=None)
    args = ap.parse_args()

    exe_path = Path(args.exe)
    if not exe_path.is_file():
        print(f"ERROR: 被测程序不存在: {exe_path}", file=sys.stderr)
        return 2

    src, cases = get_export_cases()
    if args.models_dir:
        src = Path(args.models_dir)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]
    if args.max_mb > 0:
        cases = [c for c in cases if (c.get("size_mb") or 0) <= args.max_mb]
    if args.limit > 0:
        cases = cases[:args.limit]

    ts = time.strftime("%Y%m%d_%H%M%S")
    prefix = Path(args.out_prefix) if args.out_prefix else (
        PROJECT_ROOT / "data" / "reports" / f"models_cli_report_{ts}"
    )
    prefix.parent.mkdir(parents=True, exist_ok=True)
    ckpt_path = prefix.with_suffix(".checkpoint.jsonl")

    done_map: dict[str, dict[str, Any]] = {}
    if args.resume:
        done_map = _load_checkpoint(ckpt_path)
        if done_map:
            print(f"[RESUME] 已从 {ckpt_path} 恢复 {len(done_map)} 条已完成记录", flush=True)
    else:
        if ckpt_path.exists():
            ckpt_path.unlink()

    base_u1_cfg = build_u1_project_settings(exe_path) if args.fallback_u1 else None

    work_dir = PROJECT_ROOT / "data" / "cache" / f"cli_batch_{ts}"
    work_dir.mkdir(parents=True, exist_ok=True)

    with open(ckpt_path, "a", encoding="utf-8") as ckpt_fp:
        for idx, c in enumerate(cases, start=1):
            cid = c["id"]
            if cid in done_map:
                r = done_map[cid]
                st = "PASS" if r["ok"] else "FAIL"
                print(
                    f"[{idx}/{len(cases)}] {cid} [CACHED] -> {st} {r['duration_s']}s | "
                    f"Priv={r.get('private_peak_mb', 0)}MB | mode={r.get('config_mode', '?')}",
                    flush=True,
                )
                continue

            p = src / c["file"]
            print(
                f"[{idx}/{len(cases)}] {cid} ({c['printer']}, {c['size_mb']}MB, {c['plates']}盘) {c['file']} ...",
                flush=True,
            )
            r = run_one(
                str(exe_path),
                c,
                p,
                work_dir,
                args.timeout,
                args.keep_gcode,
                args.fallback_u1,
                base_u1_cfg,
            )
            done_map[cid] = r
            ckpt_fp.write(json.dumps(r, ensure_ascii=False) + "\n")
            ckpt_fp.flush()

            st = "PASS" if r["ok"] else "FAIL"
            print(
                f"    -> {st} [{r['config_mode']}] {r['duration_s']}s | CPU={r['cpu_peak_pct']}% | "
                f"Priv={r['private_peak_mb']}MB | WS={r['ws_peak_mb']}MB | "
                f"gcode={r['gcode_mb']}MB ({r['motion_segments']}段) {r['reason']}",
                flush=True,
            )

    if not args.keep_gcode:
        shutil.rmtree(work_dir, ignore_errors=True)

    ordered_rows = [done_map[c["id"]] for c in cases if c["id"] in done_map]
    summary = compute_summary(ordered_rows)
    meta = _collect_meta(exe_path, src, ordered_rows, args.timeout, args.fallback_u1)

    html_p = prefix.with_suffix(".html")
    csv_p = prefix.with_suffix(".csv")
    md_p = prefix.with_suffix(".md")
    json_p = prefix.with_suffix(".json")

    write_csv(ordered_rows, csv_p)
    write_markdown(ordered_rows, meta, summary, md_p)
    write_html(ordered_rows, meta, summary, html_p)
    json_p.write_text(
        json.dumps({"meta": meta, "summary": summary, "rows": ordered_rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        f"\n完成 {summary['passed']}/{summary['total']} ({summary['pass_rate_pct']}%) | "
        f"耗时 median={summary['duration_s']['median']}s, P95={summary['duration_s']['p95']}s | "
        f"Private Bytes median={summary['private_peak_mb']['median']}MB, max={summary['private_peak_mb']['max']}MB\n"
        f"报告已生成:\n  HTML: {html_p}\n  MD  : {md_p}\n  CSV : {csv_p}\n  JSON: {json_p}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
