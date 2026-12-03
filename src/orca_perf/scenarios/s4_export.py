"""S4 多格式导出场景 —— 纯 G-code / 3MF 常规另存 / 3MF 精简通用 / STL。

四要素：start = 点「保存」时刻；end = 本轮唯一新路径文件写入完成
（文件出现且句柄释放、大小稳态）；成功证据 = 按格式校验产物完整性（在计时窗口外执行）；
超时 = 600s（yaml）。确认弹窗等待移出计时窗口；记录产物大小与写盘吞吐（export_mb_s）。
"""
from __future__ import annotations

import struct
import time
import zipfile
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.driver import signals
from orca_perf.parser import gcode_check
from orca_perf.monitor.sampler import sampling_window
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult

_EXT_MAP: dict[str, str] = {
    "gcode": ".gcode",
    "3mf_normal": ".3mf",
    "3mf_compact": ".3mf",
    "stl": ".stl",
}


def _verify_3mf(path: Path, compact: bool) -> tuple[bool, float, str]:
    if not path.exists():
        return False, 0.0, "文件不存在"
    size_bytes = path.stat().st_size
    size_mb = round(size_bytes / (1024 * 1024), 3)
    if size_bytes <= 0:
        return False, 0.0, "3MF 文件大小为 0"
    try:
        with zipfile.ZipFile(path, "r") as z:
            names = set(z.namelist())
    except (OSError, zipfile.BadZipFile) as e:
        return False, size_mb, f"ZIP 结构损坏: {e}"
    has_model = any(n.lower().endswith(".model") for n in names)
    if not has_model:
        return False, size_mb, "3MF 缺少 .model 几何条目"
    if not compact and "Metadata/project_settings.config" not in names:
        return False, size_mb, "常规 3MF 缺少 Metadata/project_settings.config"
    return True, size_mb, f"3mf_entries={len(names)}"


def _verify_stl(path: Path) -> tuple[bool, float, str]:
    if not path.exists():
        return False, 0.0, "文件不存在"
    size_bytes = path.stat().st_size
    size_mb = round(size_bytes / (1024 * 1024), 3)
    if size_bytes == 0:
        return False, 0.0, "STL 文件大小为 0"
    head = path.read_bytes()[:4096]
    if head.lstrip().startswith(b"solid"):
        raw = path.read_bytes()
        if b"facet" in raw and b"endsolid" in raw:
            return True, size_mb, "ascii_stl"
    if size_bytes < 84:
        return False, size_mb, f"二进制 STL 长度不足 84 字节（{size_bytes}）"
    tri_count = struct.unpack("<I", head[80:84])[0]
    expected = 84 + 50 * tri_count
    if tri_count == 0 or expected != size_bytes:
        return False, size_mb, f"二进制 STL 三角面数={tri_count} 与文件长度={size_bytes} 不符（期望 {expected}）"
    return True, size_mb, f"binary_stl_triangles={tri_count}"


class S4Export(Scenario):
    scenario_id = "S4"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, fe = ctx.store, ctx.four_elements
        pid = int(ctx.params["pid"])
        sample = ctx.params.get("sample", "sample")
        fmt = str(ctx.params.get("format", "gcode")).lower()
        if fmt not in _EXT_MAP:
            return ScenarioResult(ok=False, failure=f"未知导出格式: {fmt!r}")

        out_dir = (Path(ctx.params["out_dir"]) if ctx.params.get("out_dir")
                   else store.dir / "product")
        out_dir.mkdir(parents=True, exist_ok=True)
        unique_path = out_dir / f"{sample}_{time.strftime('%H%M%S')}_{store.run_id[-6:]}{_EXT_MAP[fmt]}"

        with sampling_window(ctx, pid, settle_s=0.0):  # 1Hz 采样；退出时（计时已结束）汇总
            try:
                r = (dapp.export_gcode(pid, unique_path, timeout_s=fe.timeout_s)
                     if fmt == "gcode"
                     else dapp.export_file(pid, unique_path, fmt=fmt, timeout_s=fe.timeout_s))
                store.append_event(TimingEvent("start", r["t_start"], time.time(),
                                               detail=f"{r['channel']} fmt={fmt} out={unique_path.name}"))
                t_end = signals.wait_file_write_complete(unique_path, timeout_s=fe.timeout_s)
                store.append_event(TimingEvent("end", t_end, time.time(),
                                               detail="unique_path_write_complete"))
                duration_ms = (t_end - r["t_start"]) * 1000
                prep = ctx.params.get("prep") or ctx.params.get("effective_prep") or {}

                if fmt == "gcode":
                    # 成功证据（计时窗口外）：产物可解析且含目标盘有效刀路
                    chk = gcode_check.check(unique_path)
                    export_mb_s = round(chk.size_mb / max(duration_ms / 1000.0, 1e-6), 2)
                    metrics = {
                        "format": fmt,
                        "process_preset": prep.get("process") or "",
                        "out_path": str(unique_path),
                        "size_mb": chk.size_mb,
                        "export_mb_s": export_mb_s,
                        "motion_segments": chk.motion_segments,
                        "has_end_mark": chk.has_end_mark,
                    }
                    if prep:
                        metrics["effective_prep"] = prep
                    if not chk.ok:
                        return ScenarioResult(ok=False,
                                              failure=f"产物校验未过: {chk.reason}",
                                              metrics=metrics)
                    # 实际预设核对（计时窗口外）：工程声明的系统预设 id + 改过的参数 + 关键参数 + post_process 为空
                    expect = prep.get("expect") or {}
                    pc = gcode_check.verify_presets(unique_path, expect,
                                                    printer_prefix="" if expect else "Snapmaker U1")
                    metrics["preset_check"] = {"ok": pc.ok, "checked": pc.checked, "actual": pc.actual,
                                               "mismatches": pc.mismatches}
                    if not pc.ok:
                        return ScenarioResult(ok=False, failure=f"实际预设与预期不符: {pc.reason}",
                                              metrics=metrics)
                    return ScenarioResult(ok=True, duration_ms=round(duration_ms, 2), metrics=metrics)

                if fmt in ("3mf_normal", "3mf_compact"):
                    ok, size_mb, detail = _verify_3mf(unique_path, compact=(fmt == "3mf_compact"))
                else:
                    ok, size_mb, detail = _verify_stl(unique_path)
                export_mb_s = round(size_mb / max(duration_ms / 1000.0, 1e-6), 2)
                metrics = {
                    "format": fmt,
                    "channel": r.get("channel", ""),
                    "process_preset": prep.get("process") or "",
                    "out_path": str(unique_path),
                    "size_mb": size_mb,
                    "export_mb_s": export_mb_s,
                    "artifact_detail": detail,
                }
                if prep:
                    metrics["effective_prep"] = prep
                if not ok:
                    return ScenarioResult(ok=False, failure=f"{fmt} 产物校验未过: {detail}", metrics=metrics)
                return ScenarioResult(ok=True, duration_ms=round(duration_ms, 2), metrics=metrics)
            except Exception as e:
                return ScenarioResult(ok=False, failure=str(e))
