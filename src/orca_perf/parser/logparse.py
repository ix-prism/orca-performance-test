"""应用日志解析 —— 解析层（方案 6.2 / 2.1 日志要点）。

真实日志格式（实测自 %APPDATA%/Snapmaker_Orca/log/）：
  [warning]\t2026-11-19 18:07:13.684550[Thread 0x0000c57c]:消息

能力：
- 定位指定启动时刻对应的日志文件（文件名 = 启动时刻.log.0）；
- 解析行级时间戳（微秒）与线程号；
- 按可配置的阶段关键字做时间戳差分（可拆阶段为待验证项，方案 5.4）；
- 提取版本横幅（环境指纹的版本记录来源）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

LINE_RE = re.compile(
    r"^\[(?P<level>\w+)\]\s+"
    r"(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6})"
    r"\[Thread (?P<tid>0x[0-9a-fA-F]+)\]:"
    r"(?P<msg>.*)$"
)

VERSION_RE = re.compile(r"\[Version\]\s*Snapmaker Orca:\s*(?P<version>[^,]+),\s*Build:\s*(?P<build>\S+)")

# 阶段拆解关键字（待验证项：批次一试采实测后校准；命中即记阶段点）
DEFAULT_STAGE_PATTERNS: dict[str, str] = {
    "app_start": "Snapmaker Orca Version Information",
    "gateway_ready": "port_ready",
    "webview_nav": "navigation_requested",
    "slice_start": "restart background",        # TODO(验证): 切片起点
    "slice_done": "slicing.*completed|process completed",  # TODO(验证)
    "gcode_export": "export gcode",             # TODO(验证)
}


@dataclass
class LogLine:
    level: str
    ts: datetime
    tid: str
    msg: str


def parse_line(line: str) -> LogLine | None:
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    try:
        ts = datetime.strptime(m.group("ts"), "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return None
    return LogLine(level=m.group("level"), ts=ts, tid=m.group("tid"), msg=m.group("msg"))


def parse_file(path: Path) -> list[LogLine]:
    out: list[LogLine] = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            pl = parse_line(line)
            if pl:
                out.append(pl)
    return out


def find_log_for_launch(log_dir: Path, launch_time: datetime) -> Path | None:
    """定位本次启动生成的日志：文件名（YYYY-MM-DD-HH-MM-SS.log[.0]）>= 拉起时刻且最接近。"""
    if not log_dir.exists():
        return None
    best: tuple[float, Path] | None = None
    for p in sorted(log_dir.glob("*.log*")):
        stem = p.name.split(".log")[0]
        try:
            ft = datetime.strptime(stem, "%Y-%m-%d-%H-%M-%S")
        except ValueError:
            continue
        delta = (ft - launch_time).total_seconds()
        if delta >= -5 and (best is None or delta < best[0]):
            best = (delta, p)
    return best[1] if best else None


def extract_version(lines: list[LogLine]) -> dict | None:
    for ln in lines:
        m = VERSION_RE.search(ln.msg)
        if m:
            return {"version": m.group("version").strip(), "build": m.group("build"),
                    "at": ln.ts.isoformat()}
    return None


def _settings_stages() -> dict[str, str] | None:
    """从 settings.yaml 读取阶段关键字校准（方案 5.4：试采后校准的配置入口）。"""
    try:
        from orca_perf.config import get_settings
        stages = get_settings().raw.get("log_stages")
        return stages if isinstance(stages, dict) and stages else None
    except Exception:
        return None


def stage_diff(lines: list[LogLine],
               patterns: dict[str, str] | None = None) -> list[dict]:
    """按阶段关键字做时间戳差分，输出阶段点列表（相邻差即阶段耗时）。

    patterns 优先级：显式入参 > settings.yaml 的 log_stages（校准入口）> 默认表。
    默认表为待验证项（方案 5.4），试采后把校准结果写入 settings.yaml。
    """
    pats = patterns or _settings_stages() or DEFAULT_STAGE_PATTERNS
    hits: list[dict] = []
    for name, pat in pats.items():
        rx = re.compile(pat)
        for ln in lines:
            if rx.search(ln.msg):
                hits.append({"stage": name, "ts": ln.ts.isoformat(), "tid": ln.tid})
                break  # 每阶段取首个命中
    hits.sort(key=lambda h: h["ts"])
    for i in range(1, len(hits)):
        dt = (datetime.fromisoformat(hits[i]["ts"]) - datetime.fromisoformat(hits[i - 1]["ts"])).total_seconds()
        hits[i]["delta_s"] = round(dt, 3)
    return hits


# ------------------------------------------------------------------ 启动里程碑（规范 T_show / T_ready）

ANCHOR_SHOW = "main frame firstly shown"      # GUI_App.cpp，info 级
ANCHOR_READY = "finished post_init"           # GUI_App.cpp，info 级
PROFILE_RE = re.compile(r"\[StartupProfile\] phase=(?P<phase>\S+)(?: step=(?P<step>\S+) step_ms=(?P<ms>[\d.]+))?"
                        r"(?: end total_ms=(?P<total>[\d.]+))?")


def startup_milestones(log_path: Path, process_create_epoch: float) -> dict:
    """规范启动口径：日志行微秒时间戳 − 进程 StartTime（不用"轮询看见日志"的时刻，避免刷盘延迟）。

    返回 {t_show_ms, t_ready_ms, profile:{phase: {step: ms, total_ms}}}；锚点缺失的键不出现。
    日志时间戳是本地时间，按本机时区换算为 epoch 后与 psutil create_time 相减。
    锚点是 info 级日志：golden 配置须 log_severity_level=info（见 core/datadir.REQUIRED_CONF）。
    """
    out: dict = {"log": str(log_path)}
    profile: dict = {}
    for ln in parse_file(log_path):
        ms = (ln.ts.timestamp() - process_create_epoch) * 1000.0
        if "t_show_ms" not in out and ANCHOR_SHOW in ln.msg:
            out["t_show_ms"] = round(ms, 1)
        elif "t_ready_ms" not in out and ANCHOR_READY in ln.msg:
            out["t_ready_ms"] = round(ms, 1)
        m = PROFILE_RE.search(ln.msg)
        if m:
            ph = profile.setdefault(m.group("phase"), {})
            if m.group("step"):
                ph[m.group("step")] = float(m.group("ms"))
            if m.group("total"):
                ph["total_ms"] = float(m.group("total"))
    if profile:
        out["profile"] = profile
    return out


STARTUP_STEP_RE = re.compile(
    r"\[StartupProfile\]\s+(?:phase=)?(?P<phase>\S+)\s+step=(?P<step>.+?)\s+"
    r"step_ms=(?P<step_ms>\d+)\s+total_ms=(?P<total_ms>\d+)"
)
TREE_SUPPORT_RE = re.compile(r"Total time used creating Tree support[^\d]*(\d+(?:\.\d+)?)\s*ms", re.I)


def parse_startup_profile(log_path: Path, process_start_dt: datetime) -> dict:
    """解析 ORCA_STARTUP_PROFILE=1 日志，计算官方双里程碑（T_show / T_ready）与阶段拆解。

    - T_show:  进程 StartTime 到 `main frame firstly shown` 的毫秒差；
    - T_ready: 进程 StartTime 到 `finished post_init` 的毫秒差；
    - stages:  [StartupProfile] 各 step 的 step_ms / total_ms 拆解。
    """
    lines = parse_file(log_path)
    t_show_ms: float | None = None
    t_ready_ms: float | None = None
    stages: list[dict] = []
    for ln in lines:
        if t_show_ms is None and "main frame firstly shown" in ln.msg:
            t_show_ms = round((ln.ts - process_start_dt).total_seconds() * 1000, 1)
        if t_ready_ms is None and "finished post_init" in ln.msg:
            t_ready_ms = round((ln.ts - process_start_dt).total_seconds() * 1000, 1)
        m = STARTUP_STEP_RE.search(ln.msg)
        if m:
            stages.append({
                "phase": m.group("phase"),
                "step": m.group("step").strip(),
                "step_ms": int(m.group("step_ms")),
                "total_ms": int(m.group("total_ms")),
            })
    return {
        "t_show_ms": t_show_ms,
        "t_ready_ms": t_ready_ms,
        "stages": stages,
        "version": extract_version(lines),
    }


def parse_slice_log(text: str) -> dict:
    """解析 CLI 切片日志中的关键分段耗时（如树状支撑创建时间）。"""
    m = TREE_SUPPORT_RE.search(text or "")
    return {
        "tree_support_ms": float(m.group(1)) if m else None,
    }
