"""原始 run 聚合 —— 报告层（方案 6.2）。

从 data/runs/ 聚合出：
- 每场景指标汇总（中位数/P90/CV，保留原值）；
- 试采三验收的数据基础：终点可从原始记录复核（events.jsonl 齐全）、
  同版本自然波动（CV/极差）、每条用例实际用时。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from orca_perf.stats.metrics import summarize


@dataclass
class ScenarioAggregate:
    scenario: str
    sample: str | None
    cache_mode: str
    durations_ms: list[float] = field(default_factory=list)
    run_ids: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    timing_events_complete: bool = True   # 验收 1：每轮 start/end 事件齐全

    def summary(self) -> dict:
        if not self.durations_ms:
            return {
                "scenario": self.scenario, "sample": self.sample, "cache": self.cache_mode,
                "n": 0, "median_ms": None, "p90_ms": None, "cv_pct": None,
                "min_ms": None, "max_ms": None, "raw_ms": [],
                "run_ids": self.run_ids, "failures": self.failures,
                "events_complete": self.timing_events_complete,
                "natural_spread_pct": None,
            }
        s = summarize(self.durations_ms)
        return {
            "scenario": self.scenario, "sample": self.sample, "cache": self.cache_mode,
            "n": s.n, "median_ms": round(s.median, 2), "p90_ms": round(s.p90, 2),
            "cv_pct": round(s.cv_pct, 2), "min_ms": s.minimum, "max_ms": s.maximum,
            "raw_ms": [round(x, 2) for x in s.raw],       # 保留原值（术语表：报告值）
            "run_ids": self.run_ids, "failures": self.failures,
            "events_complete": self.timing_events_complete,
            "natural_spread_pct": round((s.maximum - s.minimum) / s.median * 100, 2)
            if s.median else None,                        # 验收 2：同版本自然波动
        }


def _load(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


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
        key = (meta.get("scenario", "?"), meta.get("sample"), meta.get("cache_mode", "none"))
        agg = groups.setdefault(key, ScenarioAggregate(
            scenario=key[0], sample=key[1], cache_mode=key[2]))
        agg.run_ids.append(meta.get("run_id", run_dir.name))
        if not result:
            agg.failures.append(f"{run_dir.name}: 缺 result.json")
            continue
        if result.get("failure"):
            agg.failures.append(f"{run_dir.name}: {result['failure'][:80]}")
            continue
        dur = result.get("duration_ms")
        if dur is None:
            agg.failures.append(f"{run_dir.name}: 无 duration_ms")
            continue
        agg.durations_ms.append(float(dur))
        # 验收 1：四要素事件齐全（start 与 end）
        ev = [json.loads(l) for l in
              (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()] \
            if (run_dir / "events.jsonl").exists() else []
        names = {e.get("name") for e in ev}
        if not {"start", "end"} <= names:
            agg.timing_events_complete = False
    return [g.summary() for g in groups.values()]
