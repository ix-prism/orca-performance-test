"""三层基线对比 —— 方案 7.2（候选 / 上一批准 / 锚点 v1）。

用法（CLI 封装见 cli.py）：
  save_baseline(rows, path, tier="v1")   将 aggregate 行固化为基线 JSON
  compare(candidate_rows, baseline, thresholds) → 逐组判定（verdict.judge，耗时类）

判定口径：以耗时中位数为主判据；P90 小样本不单独触线（verdict 内已实现）；
报告同时给相对基线增量——三层对比时分别调用（候选 vs 上批准、候选 vs 锚点 v1）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from orca_perf.stats.metrics import summarize
from orca_perf.stats.verdict import Comparison, judge


def group_key(row: dict) -> str:
    return f"{row.get('scenario')}/{row.get('sample') or '-'}/{row.get('cache') or '-'}"


def save_baseline(rows: list[dict], path: Path, tier: str, note: str = "") -> Path:
    """将 aggregate 结果固化为基线文件（保留原始数组以便重建统计）。"""
    groups = {}
    for r in rows:
        if not r.get("raw_ms"):
            continue
        groups[group_key(r)] = {
            "n": r["n"], "median_ms": r["median_ms"], "p90_ms": r["p90_ms"],
            "cv_pct": r["cv_pct"], "raw_ms": r["raw_ms"],
            "run_ids": r.get("run_ids", []),
        }
    doc = {"tier": tier, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
           "note": note, "groups": groups}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def compare(candidate_rows: list[dict], baseline_doc: dict,
            thresholds: dict) -> list[dict]:
    """候选结果 vs 基线：逐组按耗时类判定，返回判定明细。"""
    base_groups = baseline_doc.get("groups", {})
    out: list[dict] = []
    seen = set()
    for r in candidate_rows:
        key = group_key(r)
        if key not in base_groups or not r.get("raw_ms"):
            continue
        seen.add(key)
        b = base_groups[key]
        cmp = Comparison(metric="time",
                         baseline=summarize(list(b["raw_ms"])),
                         candidate=summarize(list(r["raw_ms"])))
        v = judge(cmp, thresholds)
        delta = ((cmp.candidate.median - cmp.baseline.median) /
                 cmp.baseline.median * 100) if cmp.baseline.median else 0.0
        out.append({
            "group": key,
            "baseline_median_ms": round(cmp.baseline.median, 1),
            "candidate_median_ms": round(cmp.candidate.median, 1),
            "delta_pct": round(delta, 2),
            "level": v.level.value,
            "reasons": v.reasons,
        })
    # 候选缺失的基线组（无法判定，明确列出而非静默）
    for key in base_groups:
        if key not in seen:
            out.append({"group": key, "level": "NO_CANDIDATE",
                        "reasons": ["本轮无该组数据，无法对比"]})
    return out


def format_report(verdicts: list[dict], baseline_name: str) -> str:
    lines = [f"# 基线对比报告（vs {baseline_name}）", "",
             "| 组 | 基线中位 | 候选中位 | 变化 | 判定 |", "|---|---|---|---|---|"]
    for v in verdicts:
        if v["level"] == "NO_CANDIDATE":
            lines.append(f"| {v['group']} | — | — | — | NO_CANDIDATE |")
            continue
        lines.append(f"| {v['group']} | {v['baseline_median_ms']} ms | "
                     f"{v['candidate_median_ms']} ms | {v['delta_pct']:+.1f}% | "
                     f"**{v['level']}** |")
    red = [v for v in verdicts if v["level"] == "REGRESSION"]
    lines += ["", f"红线命中：{len(red)} 组" +
              ("（" + "; ".join(v["group"] for v in red) + "）" if red else "")]
    return "\n".join(lines)
