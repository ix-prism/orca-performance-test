"""G-code 产物校验 —— S3/S4 四要素的成功证据。

「产物可解析且含目标盘有效刀路」：
- 纯 .gcode：逐行流式扫描（支持 >100MB）；
- Orca 实际导出格式 *.gcode.3mf（3MF 封装的 gcode，实测 2026-11-25）：
  以 zip 容器打开，流式校验内部 gcode 条目；
- 该校验在计时窗口之外执行（成功证据不占用终点计时）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MOTION_RE = re.compile(r"^(G0|G1)\s")
END_MARKS = ("; total filament used", "; filament used", "; MODEL END", "M104 S0")
READ_CHUNK = 4 * 1024 * 1024


@dataclass
class GcodeCheckResult:
    ok: bool
    path: Path
    size_mb: float
    lines: int
    motion_segments: int
    has_end_mark: bool
    reason: str = ""


def _scan_stream(text_stream) -> tuple[int, int, bool]:
    """流式扫描 gcode 文本：返回 (行数, 运动段数, 是否含结束标记)。"""
    lines = 0
    motion = 0
    end = False
    tail = ""
    while True:
        chunk = text_stream.read(READ_CHUNK)
        if isinstance(chunk, bytes):
            chunk = chunk.decode("utf-8", errors="replace")
        if not chunk:
            break
        data = tail + chunk
        nl = data.rfind("\n")
        tail = data[nl + 1:] if nl >= 0 else data
        block = data[:nl + 1] if nl >= 0 else ""
        lines += block.count("\n")
        for line in block.splitlines():
            if MOTION_RE.match(line):
                motion += 1
        if not end and any(mark in data for mark in END_MARKS):
            end = True
    if tail:
        lines += 1
        if MOTION_RE.match(tail):
            motion += 1
    return lines, motion, end


def _check_3mf(path: Path, min_motion_segments: int) -> GcodeCheckResult:
    """*.gcode.3mf：zip 容器内校验第一个 gcode 条目。"""
    import zipfile
    with zipfile.ZipFile(path) as zf:
        gcode_names = [n for n in zf.namelist() if n.lower().endswith(".gcode")]
        if not gcode_names:
            return GcodeCheckResult(False, path, round(path.stat().st_size / 1024 / 1024, 2),
                                    0, 0, False, "3MF 内未找到 gcode 条目")
        with zf.open(gcode_names[0]) as f:
            lines, motion, end = _scan_stream(f)
    reasons = []
    if motion < min_motion_segments:
        reasons.append(f"运动段不足（{motion} < {min_motion_segments}，疑似空盘或截断）")
    if not end and path.stat().st_size < 1024 * 1024:
        reasons.append("无结束标记且体积极小（疑似中途停写）")
    return GcodeCheckResult(
        ok=not reasons, path=path,
        size_mb=round(path.stat().st_size / 1024 / 1024, 2),
        lines=lines, motion_segments=motion, has_end_mark=end,
        reason="; ".join(reasons))


def check(path: Path, min_motion_segments: int = 50) -> GcodeCheckResult:
    size_mb = path.stat().st_size / 1024 / 1024 if path.exists() else 0.0
    if not path.exists() or path.stat().st_size == 0:
        return GcodeCheckResult(False, path, size_mb, 0, 0, False, "文件不存在或为空")

    if path.name.lower().endswith(".3mf"):
        return _check_3mf(path, min_motion_segments)

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines, motion, end = _scan_stream(f)

    reasons = []
    if motion < min_motion_segments:
        reasons.append(f"运动段不足（{motion} < {min_motion_segments}，疑似空盘或截断）")
    if not end and size_mb < 1.0:
        reasons.append("无结束标记且体积极小（疑似中途停写）")
    return GcodeCheckResult(
        ok=not reasons, path=path, size_mb=round(size_mb, 2), lines=lines,
        motion_segments=motion, has_end_mark=end, reason="; ".join(reasons))
