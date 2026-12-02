# -*- coding: utf-8 -*-
"""双版本 100 模型真实 GUI 基线对比与 8% 回归判定工具。

读取两份由 run_gui_baseline_100.py 生成的 JSON 报告（base 与 cand），
输出 S1 启动、S2 加载、S3 切片速度（核心重点）、S4 导出、Private Bytes 内存峰值
以及逐模型成对差异（新增失败、Top 10 退化、Top 10 加速），并按规范判定 PASS/REGRESSION。

用法：
  python scripts/compare_gui_baselines.py --base base.json --cand cand.json
  python scripts/compare_gui_baselines.py --base base.json --cand cand.json --out diff.md --json-out diff.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def load_report(path: Path) -> dict[str, Any]:
    """加载 run_gui_baseline_100.py 产出的 JSON 报告。"""
    return json.loads(path.read_text(encoding="utf-8"))


def _pct_delta(base_val: float, cand_val: float) -> float:
    if base_val == 0:
        return 0.0
    return round((cand_val - base_val) / base_val * 100.0, 2)


def _metric_diff(base_val: float, cand_val: float, ndigits: int = 2) -> dict[str, Any]:
    delta = round(cand_val - base_val, ndigits)
    return {
        "base": round(base_val, ndigits),
        "cand": round(cand_val, ndigits),
        "delta": delta,
        "delta_pct": _pct_delta(base_val, cand_val),
    }


def _stat_group_diff(base_blk: dict[str, Any], cand_blk: dict[str, Any], keys: tuple[str, ...], ndigits: int = 2) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in keys:
        bv = float(base_blk.get(k, 0.0) or 0.0)
        cv = float(cand_blk.get(k, 0.0) or 0.0)
        out[k] = _metric_diff(bv, cv, ndigits)
    return out


def compare_reports(
    base: dict[str, Any],
    cand: dict[str, Any],
    *,
    time_threshold_pct: float = 8.0,
    mem_threshold_pct: float = 5.0,
    min_abs_delta_s: float = 0.5,
) -> dict[str, Any]:
    """对比两份 GUI 基线 JSON 并按 8%（时间）/ 5%（内存）门槛给出判定。"""
    base_sum = base.get("summary") or {}
    cand_sum = cand.get("summary") or {}
    base_s1 = base.get("s1_hot_startup") or {}
    cand_s1 = cand.get("s1_hot_startup") or {}

    s1_diff: dict[str, Any] = {}
    if base_s1.get("valid_n", 0) and cand_s1.get("valid_n", 0):
        s1_diff = {
            "visible_s_median": _metric_diff(
                float((base_s1.get("visible_s") or {}).get("median", 0.0)),
                float((cand_s1.get("visible_s") or {}).get("median", 0.0)),
            ),
            "interactive_s_median": _metric_diff(
                float((base_s1.get("interactive_s") or {}).get("median", 0.0)),
                float((cand_s1.get("interactive_s") or {}).get("median", 0.0)),
            ),
            "private_peak_mb_median": _metric_diff(
                float((base_s1.get("private_peak_mb") or {}).get("median", 0.0)),
                float((cand_s1.get("private_peak_mb") or {}).get("median", 0.0)),
                1,
            ),
        }

    summary_diff = {
        "passed": {
            "base": int(base_sum.get("passed", 0)),
            "cand": int(cand_sum.get("passed", 0)),
            "delta": int(cand_sum.get("passed", 0)) - int(base_sum.get("passed", 0)),
            "base_total": int(base_sum.get("total", 0)),
            "cand_total": int(cand_sum.get("total", 0)),
        },
        "s3_slice_s": _stat_group_diff(
            base_sum.get("s3_slice_s") or {},
            cand_sum.get("s3_slice_s") or {},
            ("median", "mean", "p90", "p95", "max"),
        ),
        "s2_load_s": _stat_group_diff(
            base_sum.get("s2_load_s") or {},
            cand_sum.get("s2_load_s") or {},
            ("median", "p90"),
        ),
        "s4_export_s": _stat_group_diff(
            base_sum.get("s4_export_s") or {},
            cand_sum.get("s4_export_s") or {},
            ("median",),
        ),
        "private_peak_mb": _stat_group_diff(
            base_sum.get("private_peak_mb") or {},
            cand_sum.get("private_peak_mb") or {},
            ("median", "p90", "max"),
            ndigits=1,
        ),
    }

    base_rows = {r["id"]: r for r in (base.get("rows") or []) if isinstance(r, dict) and r.get("id")}
    cand_rows = {r["id"]: r for r in (cand.get("rows") or []) if isinstance(r, dict) and r.get("id")}
    shared_ids = sorted(set(base_rows) & set(cand_rows))

    new_failures: list[dict[str, Any]] = []
    new_passes: list[dict[str, Any]] = []
    paired_pass: list[dict[str, Any]] = []

    for cid in shared_ids:
        br, cr = base_rows[cid], cand_rows[cid]
        b_ok, c_ok = bool(br.get("ok")), bool(cr.get("ok"))
        if b_ok and (not c_ok):
            new_failures.append({
                "id": cid,
                "file": cr.get("file", ""),
                "printer": cr.get("printer", ""),
                "fail_stage": cr.get("fail_stage", ""),
                "reason": cr.get("reason", ""),
                "base_s3_s": float(br.get("s3_slice_s", 0.0)),
            })
        elif (not b_ok) and c_ok:
            new_passes.append({
                "id": cid,
                "file": cr.get("file", ""),
                "printer": cr.get("printer", ""),
                "base_fail_stage": br.get("fail_stage", ""),
                "cand_s3_s": float(cr.get("s3_slice_s", 0.0)),
            })
        elif b_ok and c_ok:
            bs3 = float(br.get("s3_slice_s", 0.0))
            cs3 = float(cr.get("s3_slice_s", 0.0))
            bs2 = float(br.get("s2_load_s", 0.0))
            cs2 = float(cr.get("s2_load_s", 0.0))
            bs4 = float(br.get("s4_export_s", 0.0))
            cs4 = float(cr.get("s4_export_s", 0.0))
            bpriv = float(br.get("private_peak_mb", 0.0))
            cpriv = float(cr.get("private_peak_mb", 0.0))
            paired_pass.append({
                "id": cid,
                "file": cr.get("file", ""),
                "printer": cr.get("printer", ""),
                "base_s3_s": round(bs3, 2),
                "cand_s3_s": round(cs3, 2),
                "s3_delta_s": round(cs3 - bs3, 2),
                "s3_delta_pct": _pct_delta(bs3, cs3),
                "s2_delta_s": round(cs2 - bs2, 2),
                "s4_delta_s": round(cs4 - bs4, 2),
                "base_priv_mb": round(bpriv, 1),
                "cand_priv_mb": round(cpriv, 1),
                "priv_delta_mb": round(cpriv - bpriv, 1),
                "priv_delta_pct": _pct_delta(bpriv, cpriv),
            })

    s3_regressions = sorted(
        [x for x in paired_pass if x["s3_delta_pct"] > time_threshold_pct and x["s3_delta_s"] >= min_abs_delta_s],
        key=lambda x: x["s3_delta_pct"],
        reverse=True,
    )
    s3_improvements = sorted(
        [x for x in paired_pass if x["s3_delta_pct"] < -time_threshold_pct and x["s3_delta_s"] <= -min_abs_delta_s],
        key=lambda x: x["s3_delta_pct"],
    )

    reasons: list[str] = []
    if new_failures:
        reasons.append(f"新增失败用例 {len(new_failures)} 条: {', '.join(x['id'] for x in new_failures[:5])}")

    s3_med = summary_diff["s3_slice_s"]["median"]
    if s3_med["delta_pct"] > time_threshold_pct:
        reasons.append(
            f"S3 切片耗时中位数劣化 {s3_med['delta_pct']:+.2f}% > {time_threshold_pct:.1f}% "
            f"({s3_med['base']}s -> {s3_med['cand']}s)"
        )

    if s1_diff:
        s1_int = s1_diff["interactive_s_median"]
        if s1_int["delta_pct"] > time_threshold_pct:
            reasons.append(
                f"S1 热启动可交互中位数劣化 {s1_int['delta_pct']:+.2f}% > {time_threshold_pct:.1f}% "
                f"({s1_int['base']}s -> {s1_int['cand']}s)"
            )

    priv_med = summary_diff["private_peak_mb"]["median"]
    if priv_med["delta_pct"] > mem_threshold_pct:
        reasons.append(
            f"Private Bytes 峰值中位数劣化 {priv_med['delta_pct']:+.2f}% > {mem_threshold_pct:.1f}% "
            f"({priv_med['base']}MB -> {priv_med['cand']}MB)"
        )

    verdict = "REGRESSION" if reasons else "PASS"
    return {
        "verdict": verdict,
        "reasons": reasons,
        "thresholds": {
            "time_threshold_pct": time_threshold_pct,
            "mem_threshold_pct": mem_threshold_pct,
            "min_abs_delta_s": min_abs_delta_s,
        },
        "base_meta": base.get("meta") or {},
        "cand_meta": cand.get("meta") or {},
        "s1_hot_startup": s1_diff,
        "summary": summary_diff,
        "shared_count": len(shared_ids),
        "paired_pass_count": len(paired_pass),
        "new_failures": new_failures,
        "new_passes": new_passes,
        "paired_pass": paired_pass,
        "s3_regressions": s3_regressions,
        "s3_improvements": s3_improvements,
    }


def _fmt_delta(d: dict[str, Any], unit: str = "") -> str:
    return f"{d['base']}{unit} -> {d['cand']}{unit} ({d['delta']:+.2f}{unit}, {d['delta_pct']:+.2f}%)"


def render_markdown(diff: dict[str, Any], base_label: str, cand_label: str) -> str:
    """生成便于审阅的 Markdown A/B 性能对比报告（突出 S3 切片速度）。"""
    th = diff["thresholds"]
    lines = [
        f"# Snapmaker Orca GUI 性能基线对比：{cand_label} vs {base_label}",
        "",
        f"- **最终判定**：**{diff['verdict']}**（时间红线 `>{th['time_threshold_pct']}%`，内存红线 `>{th['mem_threshold_pct']}%`，单模型波动过滤 `>={th['min_abs_delta_s']}s`）",
        f"- **对比样本**：共 {diff['shared_count']} 条共享 ID，其中双通过成对样本 {diff['paired_pass_count']} 条",
    ]
    if diff["reasons"]:
        lines.append("- **触发回退原因**：")
        for r in diff["reasons"]:
            lines.append(f"  - {r}")
    else:
        lines.append("- **触发回退原因**：无（全部核心聚合指标未触发红线且无新增失败）")

    lines.extend([
        "",
        "## 1. S3 切片速度核心对比",
        "",
        "| S3 切片耗时指标 | 基线 (" + base_label + ") | 候选 (" + cand_label + ") | 绝对变化 | 相对变化 |",
        "|---|---:|---:|---:|---:|",
    ])
    for k, label in (("median", "中位数 (Median)"), ("mean", "均值 (Mean)"), ("p90", "P90"), ("p95", "P95"), ("max", "Max")):
        d = diff["summary"]["s3_slice_s"][k]
        lines.append(f"| **{label}** | {d['base']}s | {d['cand']}s | {d['delta']:+.2f}s | {d['delta_pct']:+.2f}% |")

    lines.extend([
        "",
        "## 2. S1 / S2 / S4 / Private Bytes 汇总对比",
        "",
        "| 维度指标 | 对比结果（基线 -> 候选） |",
        "|---|---|",
    ])
    p_info = diff["summary"]["passed"]
    lines.append(f"| 通过用例数 | {p_info['base']}/{p_info['base_total']} -> {p_info['cand']}/{p_info['cand_total']} ({p_info['delta']:+d}) |")
    if diff["s1_hot_startup"]:
        s1 = diff["s1_hot_startup"]
        lines.append(f"| S1 热启动可见中位数 | {_fmt_delta(s1['visible_s_median'], 's')} |")
        lines.append(f"| S1 热启动可交互中位数 | {_fmt_delta(s1['interactive_s_median'], 's')} |")
        lines.append(f"| S1 启动期 Private Bytes 中位数 | {_fmt_delta(s1['private_peak_mb_median'], 'MB')} |")
    lines.append(f"| S2 打开加载中位数 / P90 | {_fmt_delta(diff['summary']['s2_load_s']['median'], 's')} ｜ P90: {_fmt_delta(diff['summary']['s2_load_s']['p90'], 's')} |")
    lines.append(f"| S4 纯 G-code 导出中位数 | {_fmt_delta(diff['summary']['s4_export_s']['median'], 's')} |")
    lines.append(f"| Private Bytes 峰值中位数 / Max | {_fmt_delta(diff['summary']['private_peak_mb']['median'], 'MB')} ｜ Max: {_fmt_delta(diff['summary']['private_peak_mb']['max'], 'MB')} |")

    lines.extend(["", "## 3. 状态翻转明细（PASS ↔ FAIL）", ""])
    if not diff["new_failures"] and not diff["new_passes"]:
        lines.append("- 无 PASS/FAIL 状态翻转。")
    else:
        for item in diff["new_failures"]:
            lines.append(f"- **[新增失败]** `{item['id']}` ({item['printer']}) `{item['file']}` — `{item['fail_stage']}`: `{item['reason']}` (原 S3={item['base_s3_s']}s)")
        for item in diff["new_passes"]:
            lines.append(f"- **[修复通过]** `{item['id']}` ({item['printer']}) `{item['file']}` — 原失败 `{item['base_fail_stage']}`, 现 S3={item['cand_s3_s']}s")

    lines.extend(["", "## 4. Top 10 S3 切片退化模型", ""])
    if not diff["s3_regressions"]:
        lines.append("- 无超过阈值（" + f">{th['time_threshold_pct']}% 且 >={th['min_abs_delta_s']}s" + "）的 S3 退化模型。")
    else:
        lines.extend([
            "| ID | 文件名 | 机型 | 基线 S3(s) | 候选 S3(s) | 变化 | 内存变化(MB) |",
            "|---|---|---|---:|---:|---:|---:|",
        ])
        for x in diff["s3_regressions"][:10]:
            lines.append(
                f"| `{x['id']}` | {x['file']} | {x['printer']} | {x['base_s3_s']} | {x['cand_s3_s']} | "
                f"{x['s3_delta_s']:+.2f}s ({x['s3_delta_pct']:+.2f}%) | {x['priv_delta_mb']:+.1f} |"
            )

    lines.extend(["", "## 5. Top 10 S3 切片加速模型", ""])
    if not diff["s3_improvements"]:
        lines.append("- 无超过阈值（" + f"<-{th['time_threshold_pct']}% 且 <=-{th['min_abs_delta_s']}s" + "）的 S3 加速模型。")
    else:
        lines.extend([
            "| ID | 文件名 | 机型 | 基线 S3(s) | 候选 S3(s) | 变化 | 内存变化(MB) |",
            "|---|---|---|---:|---:|---:|---:|",
        ])
        for x in diff["s3_improvements"][:10]:
            lines.append(
                f"| `{x['id']}` | {x['file']} | {x['printer']} | {x['base_s3_s']} | {x['cand_s3_s']} | "
                f"{x['s3_delta_s']:+.2f}s ({x['s3_delta_pct']:+.2f}%) | {x['priv_delta_mb']:+.1f} |"
            )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare two Snapmaker Orca GUI baseline JSON reports")
    ap.add_argument("--base", required=True, help="基线版本 JSON 报告路径")
    ap.add_argument("--cand", required=True, help="候选版本 JSON 报告路径")
    ap.add_argument("--base-label", default=None, help="基线展示名称")
    ap.add_argument("--cand-label", default=None, help="候选展示名称")
    ap.add_argument("--out", default=None, help="Markdown 对比报告输出路径")
    ap.add_argument("--json-out", default=None, help="结构化 JSON 对比结果输出路径")
    ap.add_argument("--time-threshold-pct", type=float, default=8.0, help="耗时回归红线百分比（默认 8.0）")
    ap.add_argument("--mem-threshold-pct", type=float, default=5.0, help="Private Bytes 回归红线百分比（默认 5.0）")
    ap.add_argument("--min-abs-delta-s", type=float, default=0.5, help="单模型明晰变化过滤阈值秒数（默认 0.5）")
    ap.add_argument("--no-fail-exit", action="store_true", help="即使 REGRESSION 也返回退出码 0")
    args = ap.parse_args(argv)

    base_p = Path(args.base)
    cand_p = Path(args.cand)
    if not base_p.is_file():
        print(f"ERROR: 基线 JSON 不存在: {base_p}", file=sys.stderr)
        return 2
    if not cand_p.is_file():
        print(f"ERROR: 候选 JSON 不存在: {cand_p}", file=sys.stderr)
        return 2

    base = load_report(base_p)
    cand = load_report(cand_p)
    base_label = args.base_label or base_p.stem
    cand_label = args.cand_label or cand_p.stem

    diff = compare_reports(
        base,
        cand,
        time_threshold_pct=args.time_threshold_pct,
        mem_threshold_pct=args.mem_threshold_pct,
        min_abs_delta_s=args.min_abs_delta_s,
    )
    md = render_markdown(diff, base_label, cand_label)

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")

    s3m = diff["summary"]["s3_slice_s"]["median"]
    pm = diff["summary"]["private_peak_mb"]["median"]
    print(
        f"[{diff['verdict']}] {cand_label} vs {base_label} | "
        f"S3 median={s3m['base']}s -> {s3m['cand']}s ({s3m['delta_pct']:+.2f}%) | "
        f"Priv median={pm['base']}MB -> {pm['cand']}MB ({pm['delta_pct']:+.2f}%) | "
        f"new_fail={len(diff['new_failures'])} reg={len(diff['s3_regressions'])} imp={len(diff['s3_improvements'])}",
        flush=True,
    )
    if diff["verdict"] == "REGRESSION" and not args.no_fail_exit:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
