# -*- coding: utf-8 -*-
"""L1 性能测试全自动套件 —— 严格对齐《Snapmaker Orca 性能测试文档归档》规范。

覆盖 L1 层（零插装，直接运行便携包/发版包）：
1. 启动（P0）：黄金配置复制 datadir_golden → datadir_run + ORCA_STARTUP_PROFILE=1，
   微秒日志解析 T_show (main frame firstly shown) / T_ready (finished post_init) 与阶段拆解，
   同步采样空启动进程树 Private Bytes。丢弃第 1 次热身，统计 N 次中位数 / min / max / p95。
2. 切片（P0）：三档夹具（小模型 STL / 多物体满盘 3MF / 树状支撑重模型 STL），
   从 exe 所属目录递归展开 inherits 链后通过 --load-settings / --load-filaments 注入，
   记录 CLI 墙钟 wall_ms、进程树 Private Bytes 峰值、Tree support 日志耗时、G-code 校验。
3. 产物：results/ 下每项原始 CSV + 符合《测试项文档规范》的 MD / HTML / JSON 报告。
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import html
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import psutil

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp
from orca_perf.monitor.sampler import ProcessSampler, summarize_samples
from orca_perf.parser import gcode_check, logparse
from orca_perf.stats.metrics import summarize

_FALLBACK_EXE = Path(r"e:\snaporca\orca性能测试\portable_bd7057c\Snapmaker_Orca\snapmaker-orca.exe")


def _resolve_default_exe() -> Path:
    env_exe = os.environ.get("ORCA_EXE_PATH")
    if env_exe:
        return Path(env_exe)
    try:
        cfg_exe = get_settings().exe_path
        if cfg_exe:
            return Path(cfg_exe)
    except Exception:
        pass
    return _FALLBACK_EXE


DEFAULT_EXE = _resolve_default_exe()


def get_display_refresh_hz() -> int:
    """获取主显示器刷新率（Hz），用于《测试项文档规范》环境字段。"""
    try:
        class DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_uint16),
                ("dmDriverVersion", ctypes.c_uint16),
                ("dmSize", ctypes.c_uint16),
                ("dmDriverExtra", ctypes.c_uint16),
                ("dmFields", ctypes.c_uint32),
                ("dmPositionX", ctypes.c_int32),
                ("dmPositionY", ctypes.c_int32),
                ("dmDisplayOrientation", ctypes.c_uint32),
                ("dmDisplayFixedOutput", ctypes.c_uint32),
                ("dmColor", ctypes.c_int16),
                ("dmDuplex", ctypes.c_int16),
                ("dmYResolution", ctypes.c_int16),
                ("dmTTOption", ctypes.c_int16),
                ("dmCollate", ctypes.c_int16),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_uint16),
                ("dmBitsPerPel", ctypes.c_uint32),
                ("dmPelsWidth", ctypes.c_uint32),
                ("dmPelsHeight", ctypes.c_uint32),
                ("dmDisplayFlags", ctypes.c_uint32),
                ("dmDisplayFrequency", ctypes.c_uint32),
            ]

        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            if dm.dmDisplayFrequency > 0:
                return int(dm.dmDisplayFrequency)
    except Exception:
        pass
    return 60


def tree_private_mb(pid: int) -> float:
    """主进程 + 递归子进程 Private Bytes（MB）。"""
    total = 0
    try:
        p = psutil.Process(pid)
        for proc in [p, *p.children(recursive=True)]:
            try:
                mi = proc.memory_info()
                total += getattr(mi, "private", 0) or mi.vms
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    except psutil.NoSuchProcess:
        pass
    return round(total / 1024 / 1024, 1)


def _write_golden_conf(dd: Path) -> None:
    dd.mkdir(parents=True, exist_ok=True)
    conf = {
        "app": {
            "show_splash_screen": False,
            "auto_check_update": False,
            "backup_switch": False,
            "single_instance": False,
            "show_hints": False,
            "show_daily_tips": False,
            "enable_step_mesh_setting": False,
            "log_severity_level": "info",
            "privacy_policy_isagree": True,
            "privacy_version": "00.00.00.00",
            "sync_system_preset": False,
            "sync_user_preset": False,
            "region": "China",
        },
        "firstguide": {"finish": True},
        "header": "Snapmaker Orca 2.4.2",
        "models": [{"model": "Snapmaker U1", "nozzle_diameter": "0.4", "vendor": "Snapmaker"}],
        "filaments": ["Generic PLA @U1 0.4 nozzle"],
        "orca_presets": [{
            "curr_bed_type": "4",
            "filament": "Generic PLA @U1 0.4 nozzle",
            "machine": "Snapmaker U1 (0.4 nozzle)",
            "process": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
        }],
        "presets": {"filaments": None, "machine": "Snapmaker U1 (0.4 nozzle)"},
    }
    body = json.dumps(conf, indent=4)
    md5 = hashlib.md5(body.encode("utf-8")).hexdigest().upper()
    (dd / "Snapmaker_Orca.conf").write_text(f"{body}\n# MD5 checksum {md5}\n", encoding="utf-8")


def _wait_post_init_log(log_dir: Path, timeout_s: float = 90.0) -> Path | None:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if log_dir.exists():
            logs = sorted(log_dir.glob("*.log*"))
            if logs:
                txt = logs[-1].read_text(encoding="utf-8", errors="replace")
                if "finished post_init" in txt:
                    return logs[-1]
        time.sleep(0.25)
    return None


def ensure_golden_datadir(exe: Path, golden_dir: Path) -> None:
    """准备 datadir_golden（仅当未初始化或缺失 web 目录时预初始化一次，之后绝不改写）。"""
    conf_p = golden_dir / "Snapmaker_Orca.conf"
    web_p = golden_dir / "web"
    if conf_p.is_file() and web_p.is_dir():
        return
    _write_golden_conf(golden_dir)
    env = os.environ.copy()
    env["ORCA_STARTUP_PROFILE"] = "1"
    proc = subprocess.Popen(
        [str(exe), "--datadir", str(golden_dir)],
        env=env, cwd=str(exe.parent),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        _wait_post_init_log(golden_dir / "log", timeout_s=90.0)
        time.sleep(1.0)
    finally:
        try:
            dapp.quit_orca(proc.pid, graceful_s=15)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    # 清理预初始化日志（保留 web/flutter_web 与配置）
    shutil.rmtree(golden_dir / "log", ignore_errors=True)
    _write_golden_conf(golden_dir)


def run_startup_suite(exe: Path, runs: int, golden_dir: Path, run_dir: Path,
                      results_dir: Path, tag: str) -> dict:
    """启动项（P0）：1 次预热丢弃 + N 次正式热启动，微秒日志算 T_show / T_ready。"""
    ensure_golden_datadir(exe, golden_dir)
    rows: list[dict] = []
    last_stages: list[dict] = []
    version_info: dict | None = None

    for idx in range(runs + 1):
        is_warmup = (idx == 0)
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)
        shutil.copytree(golden_dir, run_dir)

        env = os.environ.copy()
        env["ORCA_STARTUP_PROFILE"] = "1"
        proc = subprocess.Popen(
            [str(exe), "--datadir", str(run_dir)],
            env=env, cwd=str(exe.parent),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        ps = psutil.Process(proc.pid)
        start_dt = datetime.fromtimestamp(ps.create_time())
        log_path = _wait_post_init_log(run_dir / "log", timeout_s=90.0)
        priv_mb = tree_private_mb(proc.pid)
        try:
            quit_mode = dapp.quit_orca(proc.pid, graceful_s=15)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            quit_mode = "killed"

        parsed = logparse.parse_startup_profile(log_path, start_dt) if log_path else {
            "t_show_ms": None, "t_ready_ms": None, "stages": [], "version": None,
        }
        t_show = parsed["t_show_ms"]
        t_ready = parsed["t_ready_ms"]
        alive = bool(t_show is not None and t_show > 0 and t_ready is not None and t_ready > 0)
        if parsed.get("stages"):
            last_stages = parsed["stages"]
        if parsed.get("version"):
            version_info = parsed["version"]

        label = "warmup(dropped)" if is_warmup else f"run_{idx}"
        print(f"  [startup] {label}: alive={alive} T_show={t_show}ms T_ready={t_ready}ms "
              f"private={priv_mb}MB quit={quit_mode}", flush=True)
        if not is_warmup:
            rows.append({
                "run_index": idx,
                "alive": alive,
                "t_show_ms": t_show if t_show is not None else "",
                "t_ready_ms": t_ready if t_ready is not None else "",
                "empty_private_mb": priv_mb,
                "quit_mode": quit_mode,
            })
        time.sleep(1.5)

    shutil.rmtree(run_dir, ignore_errors=True)
    csv_path = results_dir / f"startup_{tag}_{time.strftime('%Y%m%d-%H%M%S')}.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["run_index", "alive", "t_show_ms", "t_ready_ms", "empty_private_mb", "quit_mode"])
        w.writeheader()
        w.writerows(rows)

    ok_rows = [r for r in rows if r["alive"]]
    show_sum = summarize([float(r["t_show_ms"]) for r in ok_rows]) if ok_rows else None
    ready_sum = summarize([float(r["t_ready_ms"]) for r in ok_rows]) if ok_rows else None
    priv_sum = summarize([float(r["empty_private_mb"]) for r in ok_rows]) if ok_rows else None
    return {
        "kind": "startup",
        "planned": runs,
        "succeeded": len(ok_rows),
        "baseline_eligible": len(ok_rows) == runs,
        "csv_path": csv_path,
        "t_show": show_sum,
        "t_ready": ready_sum,
        "private_mb": priv_sum,
        "stages": last_stages,
        "version": version_info,
        "rows": rows,
    }


def _expand_profile(folder: Path, target_name: str) -> dict:
    """递归展开 inherits 链（--load-settings 不会自动展开继承链）。"""
    idx: dict[str, dict] = {}
    for p in folder.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8-sig"))
            if d.get("name"):
                idx[d["name"]] = d
        except (OSError, json.JSONDecodeError):
            continue

    def _rec(nm: str, seen: tuple[str, ...] = ()) -> dict:
        if nm not in idx:
            raise KeyError(f"未在 {folder} 找到 preset: {nm}")
        if nm in seen:
            raise RuntimeError(f"inherits 成环: {seen + (nm,)}")
        d = idx[nm]
        par = d.get("inherits")
        if par and par in idx:
            base = _rec(par, seen + (nm,))
            base.update({k: v for k, v in d.items() if k != "inherits"})
            return base
        return dict(d)

    return _rec(target_name)


def run_slice_tier(
    exe: Path, tier: str, fixture: Path, faces: int, runs: int,
    machine_json: Path, process_json: Path, filament_json: Path,
    results_dir: Path, tag: str, extra_args: list[str] | None = None,
) -> dict:
    """切片项（P0）：1 次预热丢弃 + N 次 CLI 墙钟 + Private Bytes 峰值。"""
    rows: list[dict] = []
    tmp_root = Path(tempfile.mkdtemp(prefix=f"orca_l1_{tier}_"))
    try:
        for idx in range(runs + 1):
            is_warmup = (idx == 0)
            dd = tmp_root / f"dd_{idx}"
            out = tmp_root / f"out_{idx}"
            dd.mkdir(parents=True, exist_ok=True)
            out.mkdir(parents=True, exist_ok=True)
            cmd = [
                str(exe), "--datadir", str(dd),
                *(extra_args or []),
                "--slice", "0", "--debug", "2",
                "--load-settings", f"{machine_json};{process_json}",
                "--load-filaments", str(filament_json),
                "--outputdir", str(out),
                str(fixture),
            ]
            t0 = time.perf_counter()
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", cwd=str(exe.parent),
            )
            sampler = ProcessSampler([proc.pid], interval_s=0.25)
            sampler.start()
            timed_out = False
            out_txt = err_txt = ""
            try:
                out_txt, err_txt = proc.communicate(timeout=300)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                out_txt, err_txt = proc.communicate()
            wall_ms = round((time.perf_counter() - t0) * 1000, 1)
            sm = summarize_samples(sampler.stop())

            gcodes = sorted(out.glob("*.gcode"))
            chk = gcode_check.check(gcodes[0]) if gcodes else None
            ok = (not timed_out) and proc.returncode == 0 and (chk is not None and chk.ok)
            s_log = logparse.parse_slice_log(out_txt + "\n" + err_txt)
            priv_peak = sm.get("private_peak_mb", 0.0)
            ws_peak = sm.get("ws_peak_mb", 0.0)

            shutil.rmtree(dd, ignore_errors=True)
            shutil.rmtree(out, ignore_errors=True)

            label = "warmup(dropped)" if is_warmup else f"run_{idx}"
            print(f"  [slice:{tier}] {label}: ok={ok} wall={wall_ms}ms "
                  f"private_peak={priv_peak}MB gcode={chk.size_mb if chk else 0}MB "
                  f"tree_ms={s_log['tree_support_ms']}", flush=True)
            if not is_warmup:
                rows.append({
                    "run_index": idx,
                    "ok": ok,
                    "exit_code": -999 if timed_out else proc.returncode,
                    "wall_ms": wall_ms,
                    "private_peak_mb": priv_peak,
                    "ws_peak_mb": ws_peak,
                    "cpu_peak_pct": sm.get("cpu_peak_pct", 0.0),
                    "gcode_kb": round(chk.size_mb * 1024, 1) if chk else 0.0,
                    "motion_segments": chk.motion_segments if chk else 0,
                    "tree_support_ms": s_log["tree_support_ms"] if s_log["tree_support_ms"] is not None else "",
                })
            time.sleep(2.0)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    csv_path = results_dir / f"slice_{tier}_{tag}_{time.strftime('%Y%m%d-%H%M%S')}.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["run_index", "ok", "exit_code", "wall_ms", "private_peak_mb", "ws_peak_mb",
              "cpu_peak_pct", "gcode_kb", "motion_segments", "tree_support_ms"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    ok_rows = [r for r in rows if r["ok"]]
    return {
        "kind": f"slice_{tier}",
        "tier": tier,
        "fixture": fixture.name,
        "faces": faces,
        "planned": runs,
        "succeeded": len(ok_rows),
        "baseline_eligible": len(ok_rows) == runs,
        "csv_path": csv_path,
        "wall_ms": summarize([float(r["wall_ms"]) for r in ok_rows]) if ok_rows else None,
        "private_mb": summarize([float(r["private_peak_mb"]) for r in ok_rows]) if ok_rows else None,
        "rows": rows,
    }


def _stat_row(label: str, s) -> str:
    if s is None:
        return f"| {label} | — | — | — | — | — |"
    return f"| {label} | {s.median:.1f} | {s.minimum:.1f} | {s.maximum:.1f} | {s.p95:.1f} | {s.spread:.1f} |"


def write_reports(meta: dict, startup: dict | None, slices: list[dict], out_dir: Path, tag: str) -> tuple[Path, Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"L1_report_{tag}.md"
    html_path = out_dir / f"L1_report_{tag}.html"
    json_path = out_dir / f"L1_report_{tag}.json"

    lines = [
        f"# Snapmaker Orca L1 性能测试报告（{meta['date']} · {tag}）",
        "",
        "## 测试环境与版本",
        "",
        f"- **日期**：{meta['date']}",
        f"- **版本**：`{meta['exe']}`（DLL 修改时间：{meta['dll_mtime']}，内部版本：{meta['version_str']}）",
        f"- **环境**：{meta['os']} ｜ 显示器刷新率 **{meta['refresh_hz']} Hz** ｜ {meta['cpu']} / {meta['ram_gb']}GB",
        f"- **判退口径**：相对基线中位数变慢超过 **8%** 为回退（切片另须增量 > 2×基线极差）；统计丢弃第 1 次热身",
        "",
    ]

    if startup:
        csv_rel = os.path.relpath(startup["csv_path"], out_dir)
        lines += [
            "## 启动项测试（P0 · 热启动 `ORCA_STARTUP_PROFILE=1`）",
            "",
            f"- **方法**：`datadir_golden/` → `datadir_run/` 复制，1 次热身丢弃 + {startup['planned']} 次测量",
            f"- **结果**：**{startup['succeeded']} / {startup['planned']}**（{'可作基线' if startup['baseline_eligible'] else '存在失败，不可作基线'}）",
            f"- **原始数据**：`{csv_rel}`",
            "",
            "| 指标 | 中位数 | min | max | p95 | 极差 |",
            "|---|---:|---:|---:|---:|---:|",
            _stat_row("T_show (ms)", startup["t_show"]),
            _stat_row("T_ready (ms)", startup["t_ready"]),
            _stat_row("空启动 Private Bytes (MB)", startup["private_mb"]),
            "",
        ]
        if startup["t_ready"]:
            lines.append(
                f"- **8% 门槛**：`T_show` 变慢 > {startup['t_show'].median * 0.08:.1f}ms / "
                f"`T_ready` 变慢 > {startup['t_ready'].median * 0.08:.1f}ms 视为回退。"
            )
            lines.append("")
        if startup["stages"]:
            lines += ["### 启动阶段分解（末次实测 `[StartupProfile]`）", "", "| 阶段 | step | step_ms | total_ms |", "|---|---|---:|---:|"]
            for st in startup["stages"]:
                lines.append(f"| {st['phase']} | {st['step']} | {st['step_ms']} | {st['total_ms']} |")
            lines.append("")

    if slices:
        lines += [
            "## 切片项测试（P0 · 三档 CLI 墙钟）",
            "",
            "| 档位 | 夹具 (面数) | 成功/计划 | 中位数 (ms) | min (ms) | max (ms) | p95 (ms) | 极差 (ms) | Private Bytes 中位 (MB) | 原始 CSV |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for sl in slices:
            w = sl["wall_ms"]
            pm = sl["private_mb"]
            csv_rel = os.path.relpath(sl["csv_path"], out_dir)
            if w:
                lines.append(
                    f"| {sl['tier']} | {sl['fixture']} ({sl['faces']:,}) | {sl['succeeded']}/{sl['planned']} | "
                    f"**{w.median:.1f}** | {w.minimum:.1f} | {w.maximum:.1f} | {w.p95:.1f} | {w.spread:.1f} | "
                    f"{pm.median:.1f} | `{csv_rel}` |"
                )
            else:
                lines.append(f"| {sl['tier']} | {sl['fixture']} ({sl['faces']:,}) | 0/{sl['planned']} | — | — | — | — | — | — | `{csv_rel}` |")
        lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")

    # Self-contained HTML
    def _card(title: str, val: str, sub: str) -> str:
        return f"<div class='card'><div class='k'>{html.escape(title)}</div><div class='v'>{html.escape(val)}</div><div class='s'>{html.escape(sub)}</div></div>"

    cards = []
    if startup and startup["t_show"] and startup["t_ready"]:
        cards.append(_card("T_show 中位数", f"{startup['t_show'].median:.0f} ms", f"8% 阈值 +{startup['t_show'].median*0.08:.0f}ms"))
        cards.append(_card("T_ready 中位数", f"{startup['t_ready'].median:.0f} ms", f"8% 阈值 +{startup['t_ready'].median*0.08:.0f}ms"))
        if startup["private_mb"]:
            cards.append(_card("空启动 Private Bytes", f"{startup['private_mb'].median:.0f} MB", f"成功 {startup['succeeded']}/{startup['planned']}"))
    for sl in slices:
        if sl["wall_ms"]:
            cards.append(_card(f"切片 · {sl['tier']}", f"{sl['wall_ms'].median:.0f} ms",
                               f"{sl['fixture']} · Private {sl['private_mb'].median:.0f} MB"))

    stage_rows = ""
    if startup and startup["stages"]:
        stage_rows = "".join(
            f"<tr><td>{html.escape(st['phase'])}</td><td>{html.escape(st['step'])}</td>"
            f"<td class='num'>{st['step_ms']}</td><td class='num'>{st['total_ms']}</td></tr>"
            for st in startup["stages"]
        )

    slice_rows = ""
    for sl in slices:
        w = sl["wall_ms"]
        pm = sl["private_mb"]
        badge = "<span class='b pass'>可作基线</span>" if sl["baseline_eligible"] else "<span class='b fail'>有失败</span>"
        slice_rows += (
            f"<tr><td><b>{html.escape(sl['tier'])}</b></td><td>{html.escape(sl['fixture'])}</td>"
            f"<td class='num'>{sl['faces']:,}</td><td>{sl['succeeded']}/{sl['planned']} {badge}</td>"
            f"<td class='num'><b>{w.median:.1f}</b></td><td class='num'>{w.minimum:.1f}</td>"
            f"<td class='num'>{w.maximum:.1f}</td><td class='num'>{w.p95:.1f}</td>"
            f"<td class='num'>{w.spread:.1f}</td><td class='num'>{pm.median:.1f}</td></tr>"
            if w else
            f"<tr><td>{html.escape(sl['tier'])}</td><td>{html.escape(sl['fixture'])}</td>"
            f"<td class='num'>{sl['faces']:,}</td><td>0/{sl['planned']} <span class='b fail'>FAIL</span></td>"
            f"<td colspan='6'>失败</td></tr>"
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Snapmaker Orca L1 性能报告</title>
<style>
  body{{margin:0;padding:24px;background:#0b1120;color:#e2e8f0;font-family:"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px}}
  .wrap{{max-width:1280px;margin:0 auto}}
  h1{{margin:0 0 8px;font-size:24px}} h2{{margin:22px 0 10px;font-size:17px;border-left:4px solid #38bdf8;padding-left:10px}}
  .meta{{color:#94a3b8;line-height:1.7;margin-bottom:18px}} code{{background:#1e293b;padding:2px 6px;border-radius:4px}}
  .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:20px}}
  .card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px 16px}}
  .card .k{{color:#94a3b8;font-size:12px}} .card .v{{font-size:24px;font-weight:700;margin:4px 0;color:#38bdf8}} .card .s{{color:#cbd5e1;font-size:12px}}
  table{{width:100%;border-collapse:collapse;background:#1e293b;border:1px solid #334155;border-radius:10px;overflow:hidden;margin-bottom:18px}}
  th,td{{padding:9px 11px;border-bottom:1px solid #334155;text-align:left}} th{{background:#162032;color:#94a3b8}}
  td.num{{text-align:right;font-variant-numeric:tabular-nums}}
  .b{{padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700}} .pass{{background:rgba(34,197,94,.16);color:#22c55e}} .fail{{background:rgba(239,68,68,.16);color:#ef4444}}
</style></head><body><div class="wrap">
<h1>Snapmaker Orca L1 性能测试报告（{html.escape(tag)}）</h1>
<div class="meta">
  日期：{html.escape(meta['date'])} ｜ 构建：<code>{html.escape(meta['exe'])}</code>（DLL {html.escape(meta['dll_mtime'])} · {html.escape(meta['version_str'])}）<br>
  环境：{html.escape(meta['os'])} ｜ 刷新率 {meta['refresh_hz']} Hz ｜ {html.escape(meta['cpu'])} / {meta['ram_gb']}GB ｜ 判退阈值：<b>&gt; 8%</b>（丢弃第 1 次热身）
</div>
<div class="cards">{''.join(cards)}</div>
<h2>切片项（P0 · 三档 CLI 墙钟与 Private Bytes）</h2>
<table><thead><tr><th>档位</th><th>夹具</th><th>面数</th><th>次数</th><th>中位(ms)</th><th>min</th><th>max</th><th>p95</th><th>极差</th><th>Private Bytes(MB)</th></tr></thead>
<tbody>{slice_rows}</tbody></table>
<h2>启动阶段分解（ORCA_STARTUP_PROFILE=1）</h2>
<table><thead><tr><th>阶段</th><th>Step</th><th>step_ms</th><th>total_ms</th></tr></thead>
<tbody>{stage_rows}</tbody></table>
</div></body></html>"""
    html_path.write_text(html_doc, encoding="utf-8")

    def _sdict(s):
        return None if s is None else {
            "n": s.n, "median": round(s.median, 2), "min": round(s.minimum, 2),
            "max": round(s.maximum, 2), "p95": round(s.p95, 2), "spread": round(s.spread, 2),
        }

    payload = {
        "meta": meta,
        "startup": None if not startup else {
            "planned": startup["planned"], "succeeded": startup["succeeded"],
            "baseline_eligible": startup["baseline_eligible"],
            "csv_path": str(startup["csv_path"]),
            "t_show_ms": _sdict(startup["t_show"]),
            "t_ready_ms": _sdict(startup["t_ready"]),
            "empty_private_mb": _sdict(startup["private_mb"]),
            "stages": startup["stages"],
        },
        "slices": [{
            "tier": sl["tier"], "fixture": sl["fixture"], "faces": sl["faces"],
            "planned": sl["planned"], "succeeded": sl["succeeded"],
            "baseline_eligible": sl["baseline_eligible"],
            "csv_path": str(sl["csv_path"]),
            "wall_ms": _sdict(sl["wall_ms"]),
            "private_mb": _sdict(sl["private_mb"]),
        } for sl in slices],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path, html_path, json_path


def main() -> int:
    ap = argparse.ArgumentParser(description="L1 性能测试套件（启动 P0 + 三档切片 P0 + Private Bytes）")
    ap.add_argument("--exe", default=str(DEFAULT_EXE))
    ap.add_argument("--tag", default="bd7057c")
    ap.add_argument("--runs", type=int, default=10, help="正式测量次数（不含 1 次丢弃的热身）")
    ap.add_argument("--only", default="startup,small,multi,tree", help="子集，逗号分隔")
    ap.add_argument("--out-dir", default="data/reports/l1")
    args = ap.parse_args()

    exe = Path(args.exe).resolve()
    if not exe.is_file():
        print(f"被测 exe 不存在: {exe}", file=sys.stderr)
        return 2

    want = {x.strip() for x in args.only.split(",") if x.strip()}
    out_dir = Path(args.out_dir) if Path(args.out_dir).is_absolute() else (PROJECT_ROOT / args.out_dir)
    results_dir = out_dir / "results"
    l1_work = PROJECT_ROOT / "data" / "l1"

    # 清场：确保无残留 snapmaker-orca.exe
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() == "snapmaker-orca.exe":
            try:
                dapp.quit_orca(p.pid, graceful_s=10)
            except Exception:
                pass

    startup_res = None
    if "startup" in want:
        print("=== L1 Startup (P0) ===", flush=True)
        startup_res = run_startup_suite(
            exe, args.runs, l1_work / "datadir_golden", l1_work / "datadir_run",
            results_dir, args.tag,
        )

    slices_res: list[dict] = []
    slice_tiers = [t for t in ("small", "multi", "tree") if t in want]
    if slice_tiers:
        prof_root = exe.parent / "resources" / "profiles" / "Snapmaker"
        prof_tmp = Path(tempfile.mkdtemp(prefix="orca_l1_prof_"))
        try:
            mach = _expand_profile(prof_root / "machine", "Snapmaker U1 (0.4 nozzle)")
            proc = _expand_profile(prof_root / "process", "0.20mm Standard @Snapmaker U1 (0.4 nozzle)")
            fil = _expand_profile(prof_root / "filament", "Generic PLA @U1 0.4 nozzle")
            proc_tree = dict(proc)
            proc_tree["enable_support"] = "1"
            proc_tree["support_type"] = "tree(auto)"

            m_json = prof_tmp / "machine.json"
            p_json = prof_tmp / "process.json"
            pt_json = prof_tmp / "process_tree.json"
            f_json = prof_tmp / "filament.json"
            m_json.write_text(json.dumps(mach), encoding="utf-8")
            p_json.write_text(json.dumps(proc), encoding="utf-8")
            pt_json.write_text(json.dumps(proc_tree), encoding="utf-8")
            f_json.write_text(json.dumps(fil), encoding="utf-8")

            tier_specs = {
                "small": (PROJECT_ROOT / "cases/models/M1/M1_small.stl", 65536, p_json, []),
                "multi": (PROJECT_ROOT / "cases/projects/M7_fullplate.3mf", 100352, p_json, ["--allow-newer-file"]),
                "tree": (PROJECT_ROOT / "cases/models/M2/M2_medium.stl", 490000, pt_json, []),
            }
            for t in slice_tiers:
                fix, faces, pj, ex_args = tier_specs[t]
                print(f"=== L1 Slice [{t}] ({fix.name}) ===", flush=True)
                slices_res.append(run_slice_tier(
                    exe, t, fix, faces, args.runs, m_json, pj, f_json,
                    results_dir, args.tag, extra_args=ex_args,
                ))
        finally:
            shutil.rmtree(prof_tmp, ignore_errors=True)

    dll = exe.parent / "Snapmaker_Orca.dll"
    dll_mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(dll.stat().st_mtime)) if dll.exists() else "unknown"
    v_str = "unknown"
    if startup_res and startup_res.get("version"):
        v = startup_res["version"]
        v_str = f"{v.get('version')} ({v.get('build')})"

    meta = {
        "date": time.strftime("%Y-%m-%d"),
        "exe": str(exe),
        "dll_mtime": dll_mtime,
        "version_str": v_str,
        "os": platform.platform(),
        "refresh_hz": get_display_refresh_hz(),
        "cpu": platform.processor() or platform.machine(),
        "ram_gb": round(psutil.virtual_memory().total / 1024**3, 1),
    }
    md_p, html_p, json_p = write_reports(meta, startup_res, slices_res, out_dir, args.tag)
    print(f"\nL1 报告已生成:\n  MD  : {md_p}\n  HTML: {html_p}\n  JSON: {json_p}", flush=True)
    ok_all = (startup_res is None or startup_res["baseline_eligible"]) and all(s["baseline_eligible"] for s in slices_res)
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
