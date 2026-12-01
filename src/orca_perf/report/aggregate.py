"""原始 run 聚合 —— 报告层（方案 6.2）。

从 data/runs/ 聚合出：
- 每组指标汇总（中位数/P90/CV，保留原值）；
- 试采三验收的数据基础：终点可从原始记录复核（events.jsonl 齐全）、
  同版本自然波动（CV/极差）、每条用例实际用时；
- 基线建设需要的身份信息：被测构建（版本 + build_id + 渠道）、环境指纹、设备、执行人、
  指纹漂移与自检留痕——基线校验据此拒绝"混构建 / 混环境 / 有失败轮"的组（方案 7.1/7.2）。

分组键 = 场景 / 样本 / 缓存 / 变体（S7_FPS 的 op、S2 的 via 等）。
主值按场景取：S7_FPS 取每轮帧时间 p95（metrics.frames.p95_ms，指标类 fps），
其余取 duration_ms（指标类 time）。内存附带 Private Bytes（指标类 memory）：优先操作完成后的
常驻值 private_after_mb（X99 实测 3 轮 1625–1632MB），没有时退回 1Hz 采样峰值（同批 1619–1770MB，噪声大）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from orca_perf.stats.metrics import summarize


def run_value(meta: dict, result: dict) -> tuple[float | None, str, str]:
    """(主值, 指标类, 单位)。S7_FPS：帧时间 p95（ms，越大越差，按帧率口径判定）。"""
    m = result.get("metrics") or {}
    if meta.get("scenario") == "S7_FPS":
        fr = m.get("frames") or {}
        return fr.get("p95_ms"), "fps", "ms(frame p95)"
    dur = result.get("duration_ms")
    return (float(dur) if dur is not None else None), "time", "ms"


def run_variant(meta: dict, result: dict) -> str:
    m = result.get("metrics") or {}
    if meta.get("scenario") == "S7_FPS":
        return f"{m.get('op', '?')}@{(m.get('frames') or {}).get('frame_source', '?')}"
    return str(m.get("via") or "")


def build_id(meta: dict) -> str:
    v = meta.get("orca_version") or {}
    return str(v.get("build_id") or v.get("orca_commit") or v.get("version") or "?")


@dataclass
class ScenarioAggregate:
    scenario: str
    sample: str | None
    cache_mode: str
    variant: str = ""
    metric: str = "time"
    unit: str = "ms"
    durations_ms: list[float] = field(default_factory=list)
    private_peak_mb: list[float] = field(default_factory=list)   # 内存判定值序列（见 mem_metric）
    mem_metric: str = "private_peak_mb"
    run_ids: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    timing_events_complete: bool = True   # 验收 1：每轮 start/end 事件齐全
    builds: dict = field(default_factory=dict)          # build_id -> orca_version
    fingerprints: dict = field(default_factory=dict)    # fingerprint_id -> fingerprint
    devices: set = field(default_factory=set)
    operators: set = field(default_factory=set)
    drift: list[str] = field(default_factory=list)
    dates: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        base = {
            "scenario": self.scenario, "sample": self.sample, "cache": self.cache_mode,
            "variant": self.variant, "metric": self.metric, "unit": self.unit,
            "run_ids": self.run_ids, "failures": self.failures,
            "events_complete": self.timing_events_complete,
            "builds": self.builds, "fingerprint_ids": sorted(self.fingerprints),
            "fingerprints": self.fingerprints,
            "devices": sorted(d for d in self.devices if d),
            "operators": sorted(o for o in self.operators if o),
            "drift": sorted(set(self.drift)),
            "first_run": min(self.dates) if self.dates else None,
            "last_run": max(self.dates) if self.dates else None,
        }
        if self.private_peak_mb:
            ms = summarize(self.private_peak_mb)
            base["memory"] = {"metric": self.mem_metric, "n": ms.n, "median": round(ms.median, 1),
                              "cv_pct": round(ms.cv_pct, 2), "raw": [round(x, 1) for x in ms.raw]}
        if not self.durations_ms:
            base.update({"n": 0, "median_ms": None, "p90_ms": None, "cv_pct": None,
                         "min_ms": None, "max_ms": None, "raw_ms": [], "natural_spread_pct": None})
            return base
        s = summarize(self.durations_ms)
        base.update({
            "n": s.n, "median_ms": round(s.median, 2), "p90_ms": round(s.p90, 2),
            "cv_pct": round(s.cv_pct, 2), "min_ms": s.minimum, "max_ms": s.maximum,
            "raw_ms": [round(x, 2) for x in s.raw],       # 保留原值（术语表：报告值）
            "natural_spread_pct": round((s.maximum - s.minimum) / s.median * 100, 2)
            if s.median else None,                        # 验收 2：同版本自然波动
        })
        return base


def _load(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def group_key(row: dict) -> str:
    key = f"{row.get('scenario')}/{row.get('sample') or '-'}/{row.get('cache') or '-'}"
    return key + (f"/{row['variant']}" if row.get("variant") else "")


def aggregate(runs_root: Path, run_ids: list[str] | None = None) -> list[dict]:
    """聚合 runs_root 下的 run；run_ids 给定时只统计这些 run（候选/基线可各自取数）。"""
    allowed = set(run_ids) if run_ids else None
    groups: dict[tuple, ScenarioAggregate] = {}
    for run_dir in sorted(runs_root.iterdir() if runs_root.exists() else []):
        if allowed is not None and run_dir.name not in allowed:
            continue
        meta = _load(run_dir / "meta.json")
        result = _load(run_dir / "result.json")
        if not meta:
            continue
        value, metric, unit = run_value(meta, result or {})
        variant = run_variant(meta, result or {}) if result else ""
        key = (meta.get("scenario", "?"), meta.get("sample"), meta.get("cache_mode", "none"), variant)
        agg = groups.setdefault(key, ScenarioAggregate(
            scenario=key[0], sample=key[1], cache_mode=key[2], variant=variant, metric=metric, unit=unit))
        rid = meta.get("run_id", run_dir.name)
        agg.run_ids.append(rid)
        agg.dates.append(rid[:15])
        agg.builds.setdefault(build_id(meta), meta.get("orca_version") or {})
        if meta.get("fingerprint_id"):
            agg.fingerprints.setdefault(meta["fingerprint_id"], meta.get("fingerprint") or {})
        agg.devices.add(meta.get("device_id") or meta.get("hostname") or "")
        agg.operators.add(meta.get("operator") or "")
        agg.drift.extend(meta.get("fingerprint_drift") or [])
        if not result:
            agg.failures.append(f"{run_dir.name}: 缺 result.json")
            continue
        if result.get("failure"):
            agg.failures.append(f"{run_dir.name}: {result['failure'][:80]}")
            continue
        if value is None:
            agg.failures.append(f"{run_dir.name}: 无主值（{unit}）")
            continue
        agg.durations_ms.append(float(value))
        smp = (result.get("metrics") or {}).get("sampling") or {}
        # 内存判定口径：操作完成后的常驻 Private Bytes（稳定）；没有时退回 1Hz 采样峰值（噪声大）
        mem = smp.get("private_after_mb")
        agg.mem_metric = "private_after_mb" if mem is not None else "private_peak_mb"
        mem = mem if mem is not None else smp.get("private_peak_mb")
        if mem is not None:
            agg.private_peak_mb.append(float(mem))
        # 验收 1：四要素事件齐全（start 与 end）
        ev = [json.loads(l) for l in
              (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()] \
            if (run_dir / "events.jsonl").exists() else []
        names = {e.get("name") for e in ev}
        if not {"start", "end"} <= names:
            agg.timing_events_complete = False
    return [g.summary() for g in groups.values()]
