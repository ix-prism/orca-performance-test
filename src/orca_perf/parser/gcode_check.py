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


# ---------------------------------------------------------------- 实际预设核对
# Orca 在 G-code 末尾写 `; CONFIG_BLOCK_START` … `; CONFIG_BLOCK_END`，逐行 `; key = value`。
# 被测程序遇到不可用的预设会悄悄换成别的（不报错、退出码 0），只看刀路会把错预设的耗时当成
# 有效数据；导出后读配置块核对工程声明的预设 id，不一致即判该轮无效。
CONFIG_START, CONFIG_END = "; CONFIG_BLOCK_START", "; CONFIG_BLOCK_END"
_TAIL_MAX = 16 * 1024 * 1024


def _tail_text(path: Path) -> str:
    """纯 .gcode 从尾部向前按块读，直到包含 CONFIG_BLOCK_START（最多 16MB）；.gcode.3mf 读内部条目尾部。"""
    if path.name.lower().endswith(".3mf"):
        import zipfile
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".gcode")]
            if not names:
                return ""
            buf = b""
            with zf.open(names[0]) as f:
                while chunk := f.read(READ_CHUNK):
                    buf = (buf + chunk)[-_TAIL_MAX:]
            return buf.decode("utf-8", errors="replace")
    size = path.stat().st_size
    step, data = 256 * 1024, b""
    with open(path, "rb") as f:
        pos = size
        while pos > 0 and len(data) < _TAIL_MAX:
            n = min(step, pos)
            pos -= n
            f.seek(pos)
            data = f.read(n) + data
            if CONFIG_START.encode() in data:
                break
            step *= 2
    return data.decode("utf-8", errors="replace")


def read_config_block(path: Path) -> dict[str, str]:
    """G-code 末尾配置块 → {key: value}（值原样字符串，未找到配置块返回 {}）。"""
    text = _tail_text(Path(path))
    i = text.rfind(CONFIG_START)
    if i < 0:
        return {}
    j = text.find(CONFIG_END, i)
    block = text[i + len(CONFIG_START): j if j >= 0 else len(text)]
    cfg: dict[str, str] = {}
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith(";") or " = " not in line:
            continue
        k, v = line[1:].split(" = ", 1)
        cfg[k.strip()] = v.strip()
    return cfg


def _norm(v: str) -> str:
    v = (v or "").strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        v = v[1:-1]
    return v


def _atoms(v: str) -> list[str]:
    out = []
    for a in _norm(v).split(","):
        a = a.strip().strip('"')
        try:
            out.append(repr(round(float(a.rstrip("%")), 6)) + ("%" if a.endswith("%") else ""))
        except ValueError:
            out.append(a)
    return out


def _same_value(want: str, got: str) -> bool:
    """工程值与 G-code 值同口径比较：逗号分隔逐项、数值按浮点比；G-code 可比工程多出槽位
    （如 U1 按挤出机变体展开 outer_wall_speed = 200,500），只比工程给出的前几项。"""
    w, g = _atoms(want), _atoms(got)
    return len(g) >= len(w) and g[:len(w)] == w


@dataclass
class PresetCheck:
    ok: bool
    actual: dict
    mismatches: list
    checked: int = 0
    reason: str = ""


def verify_presets(path: Path, expect: dict | None, printer_prefix: str = "") -> PresetCheck:
    """核对 G-code 实际使用的预设 / 参数与 post_process（expect 来自 project_norm.expectation）。

    - expect["ids"]：这些 *_settings_id 必须完全一致（工程声明的是系统预设时才有）；
    - expect["values"]：工程改过的参数 + 关键参数逐项一致（G-code 缺该键的跳过）；
    - printer_prefix：非工程输入时只要求 printer_settings_id 以它开头（如「Snapmaker U1」）；
    - post_process 必须为空：非空说明外部脚本已被执行（输入预置漏网），本轮作废。"""
    cfg = read_config_block(Path(path))
    actual = {k: _norm(cfg.get(k, "")) for k in ("printer_settings_id", "print_settings_id", "post_process")}
    if not cfg:
        return PresetCheck(False, actual, [], 0, "G-code 末尾未找到 CONFIG_BLOCK（无法核对实际预设）")
    expect = expect or {}
    mism, checked = [], 0
    for k, want in (expect.get("ids") or {}).items():
        checked += 1
        if _norm(cfg.get(k, "")) != _norm(want):
            mism.append({"key": k, "expected": want, "actual": _norm(cfg.get(k, ""))})
    for k, want in (expect.get("values") or {}).items():
        if k not in cfg:
            continue
        checked += 1
        if not _same_value(want, cfg[k]):
            mism.append({"key": k, "expected": want, "actual": _norm(cfg[k])})
    if printer_prefix:
        checked += 1
        if not actual["printer_settings_id"].startswith(printer_prefix):
            mism.append({"key": "printer_settings_id", "expected": printer_prefix + "*",
                         "actual": actual["printer_settings_id"]})
    if actual["post_process"].strip(' ;"'):
        mism.append({"key": "post_process", "expected": "", "actual": actual["post_process"]})
    reason = "; ".join(f"{m['key']}: 期望 {m['expected']!r} 实际 {m['actual']!r}" for m in mism[:6])
    if len(mism) > 6:
        reason += f"; …共 {len(mism)} 项不一致"
    return PresetCheck(not mism, actual, mism, checked, reason)
