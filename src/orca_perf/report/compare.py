"""基线管理与回归判定 —— 方案第 7 章（基线记录字段 / 三层基线 / 阈值表 / 晋级规则）。

三层基线：候选（本轮测得）、上一批准（approved）、锚点 v1（首个冻结基线）。
- 基线文件带完整身份：基线 ID、设备、环境指纹 ID、被测版本与渠道（含 build_id）、执行人、日期、
  每组 有效采样数 / 中位数 / P90 / CV / 原值 / run_id（原始数据链接）/ 备注。
- 建立时逐组校验（validate_group）：采样数达标、无失败轮、CV ≤ 10%、事件齐全、
  单一构建、单一环境指纹、无指纹漂移。不合格组标 valid=false 并写明原因。
- 晋级（promote）只能人工执行并记录评审人：候选 → approved；v1 一经冻结不可覆盖（除非显式 replace）。
  compare 只读基线，永不自动晋级（避免连续小幅劣化累积而永不触线）。
- 对比（dual_compare）同时给出相对 approved 与相对 v1 的增量；环境指纹不一致时不做判定
  （ENV_CHANGED：须在新环境建立新设备基线，方案 3.3）。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from orca_perf.report.aggregate import group_key
from orca_perf.stats.metrics import summarize
from orca_perf.stats.significance import mann_whitney_u, min_samples
from orca_perf.stats.verdict import Comparison, judge

TIERS = ("candidate", "approved", "v1")
SCHEMA = 2


# ------------------------------------------------------------------ 建立与校验

def validate_group(row: dict, tier: str, min_n: int, cv_limit_pct: float) -> list[str]:
    """基线组准入（方案 8.1 批次一退出条件 + 测量说明"10 次里有失败，整次记录不能当基线"）。"""
    issues: list[str] = []
    n = row.get("n") or 0
    if tier in ("approved", "v1") and n < min_n:
        issues.append(f"有效采样 {n} < {min_n}")
    if row.get("failures"):
        issues.append(f"{len(row['failures'])} 轮失败（有失败轮的组不能当基线）")
    cv = row.get("cv_pct")
    if cv is not None and cv > cv_limit_pct:
        issues.append(f"CV {cv}% > {cv_limit_pct}%")
    if not row.get("events_complete", True):
        issues.append("计时事件不全（终点不可复核）")
    if len(row.get("builds") or {}) > 1:
        issues.append(f"混入 {len(row['builds'])} 个构建：{', '.join(row['builds'])}")
    if len(row.get("fingerprint_ids") or []) > 1:
        issues.append(f"混入 {len(row['fingerprint_ids'])} 个环境指纹")
    drift = [d for d in (row.get("drift") or []) if "未在 devices.yaml 登记" not in d]
    unregistered = len(drift) < len(row.get("drift") or [])
    if drift:
        issues.append("环境指纹漂移：" + "; ".join(drift)[:200])
    if unregistered and tier in ("approved", "v1"):
        issues.append("设备未在 config/devices.yaml 登记：无法做指纹漂移比对，先登记再建基线")
    for b in (row.get("builds") or {}).values():
        if not b.get("channel") and tier in ("approved", "v1"):
            issues.append("被测版本缺渠道/安装方式（settings.yaml orca.channel / install_method）")
            break
    return issues


def _one(values) -> str:
    vals = [v for v in values if v]
    return vals[0] if len(vals) == 1 else ("mixed" if vals else "")


def build_baseline(rows: list[dict], tier: str, device_id: str = "", note: str = "",
                   min_n: int = 10, cv_limit_pct: float = 10.0) -> dict:
    """aggregate 行 → 基线文档（不落盘）。"""
    groups: dict = {}
    builds: dict = {}
    fps: dict = {}
    devices, operators = set(), set()
    for r in rows:
        if not r.get("raw_ms") and not r.get("failures"):
            continue
        issues = validate_group(r, tier, min_n, cv_limit_pct)
        groups[group_key(r)] = {
            "scenario": r.get("scenario"), "sample": r.get("sample"), "cache": r.get("cache"),
            "variant": r.get("variant", ""), "metric": r.get("metric", "time"), "unit": r.get("unit", "ms"),
            "n": r.get("n"), "median_ms": r.get("median_ms"), "p90_ms": r.get("p90_ms"),
            "cv_pct": r.get("cv_pct"), "min_ms": r.get("min_ms"), "max_ms": r.get("max_ms"),
            "raw_ms": r.get("raw_ms") or [], "run_ids": r.get("run_ids", []),
            "failures": r.get("failures", []), "memory": r.get("memory"),
            "build_ids": sorted(r.get("builds") or {}), "fingerprint_ids": r.get("fingerprint_ids", []),
            "valid": not issues, "issues": issues,
        }
        builds.update(r.get("builds") or {})
        fps.update(r.get("fingerprints") or {})
        devices.update(r.get("devices") or [])
        operators.update(r.get("operators") or [])
    device = device_id or _one(sorted(devices))
    created = time.strftime("%Y-%m-%d %H:%M:%S")
    return {
        "schema": SCHEMA,
        "baseline_id": f"{device or 'device'}-{tier}-{time.strftime('%Y%m%d-%H%M%S')}",
        "tier": tier, "created": created, "note": note,
        "device_id": device,
        "fingerprint_id": _one(sorted(fps)), "fingerprint": next(iter(fps.values()), {}) if len(fps) == 1 else {},
        "orca_version": next(iter(builds.values()), {}) if len(builds) == 1 else {"mixed": sorted(builds)},
        "build_id": _one(sorted(builds)),
        "operators": sorted(o for o in operators if o),
        "criteria": {"min_n": min_n if tier in ("approved", "v1") else None, "cv_limit_pct": cv_limit_pct},
        "groups": groups,
    }


def save_baseline(rows: list[dict], path: Path, tier: str, note: str = "", **kw) -> Path:
    doc = build_baseline(rows, tier, note=note, **kw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ------------------------------------------------------------------ 注册表与晋级

def registry_dir(root: Path, device_id: str) -> Path:
    return Path(root) / (device_id or "device")


def load_index(root: Path, device_id: str) -> dict:
    p = registry_dir(root, device_id) / "index.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"device_id": device_id, "v1": None, "approved": None, "history": []}


def current(root: Path, device_id: str, tier: str) -> dict | None:
    idx = load_index(root, device_id)
    f = idx.get(tier)
    if not f:
        return None
    return json.loads((registry_dir(root, device_id) / f).read_text(encoding="utf-8"))


def promote(doc_path: Path, root: Path, tier: str, reviewer: str,
            allow_partial: bool = False, replace_v1: bool = False) -> tuple[Path, list[str]]:
    """人工晋级：候选/基线文件 → approved 或 v1。返回 (登记文件, 被剔除的不合格组)。"""
    if tier not in ("approved", "v1"):
        raise ValueError("只能晋级为 approved 或 v1")
    if not reviewer:
        raise ValueError("晋级必须记录评审人（--reviewer）：禁止逐版自动晋级")
    doc = json.loads(Path(doc_path).read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA:
        raise ValueError("旧格式基线文件（无身份字段），请用 baseline create 重新生成")
    if not doc.get("fingerprint_id") or doc["fingerprint_id"] == "mixed":
        raise ValueError("基线混入多个环境指纹（或缺指纹），不能晋级；按设备分别建立")
    if not doc.get("build_id") or doc["build_id"] == "mixed":
        raise ValueError("基线混入多个被测构建，不能晋级")
    bad = {k: g["issues"] for k, g in doc["groups"].items() if not g.get("valid")}
    # 候选文件按候选口径校验；晋级时按目标层口径（采样数等）复核
    min_n = (doc.get("criteria") or {}).get("min_n") or 0
    from orca_perf.config import get_settings
    want_n = get_settings().raw.get("sample_sizes", {}).get("baseline_v1" if tier == "v1" else "screening", 5)
    for k, g in doc["groups"].items():
        if g.get("valid") and (g.get("n") or 0) < want_n:
            bad[k] = [f"有效采样 {g.get('n')} < {tier} 要求 {want_n}"]
    if bad and not allow_partial:
        raise ValueError("存在不合格组，拒绝晋级（--allow-partial 可只晋级合格组）：\n" +
                         "\n".join(f"  {k}: {'; '.join(v)}" for k, v in bad.items()))
    idx = load_index(root, doc.get("device_id", ""))
    if tier == "v1" and idx.get("v1") and not replace_v1:
        raise ValueError(f"锚点 v1 已冻结（{idx['v1']}）；确需重建（环境/方法变化）请加 --replace-v1")
    for k in bad:
        doc["groups"].pop(k, None)
    if not doc["groups"]:
        raise ValueError("没有可晋级的合格组")
    doc.update({"tier": tier, "promoted_at": time.strftime("%Y-%m-%d %H:%M:%S"), "reviewer": reviewer,
                "promoted_from": str(doc_path), "dropped_groups": bad, "criteria": {**(doc.get("criteria") or {}),
                                                                                  "min_n": max(min_n, want_n)}})
    doc["baseline_id"] = f"{doc.get('device_id') or 'device'}-{tier}-{time.strftime('%Y%m%d-%H%M%S')}"
    d = registry_dir(root, doc.get("device_id", ""))
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{doc['baseline_id']}.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    idx[tier] = out.name
    idx.setdefault("history", []).append({"tier": tier, "file": out.name, "at": doc["promoted_at"],
                                          "reviewer": reviewer, "from": str(doc_path),
                                          "build_id": doc.get("build_id"),
                                          "version": (doc.get("orca_version") or {}).get("version")})
    (d / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, list(bad)


# ------------------------------------------------------------------ 对比

def _summ(vals):
    return summarize([float(v) for v in vals])


def _judge_row(cand: dict, base: dict, thresholds: dict) -> dict:
    metric = cand.get("metric", "time")
    if metric == "fps":     # 每轮帧时间 p95 → 帧率口径（下降为劣化）
        b = _summ([1000.0 / v for v in base["raw_ms"] if v])
        c = _summ([1000.0 / v for v in cand["raw_ms"] if v])
    else:
        b, c = _summ(base["raw_ms"]), _summ(cand["raw_ms"])
    v = judge(Comparison(metric=metric, baseline=b, candidate=c), thresholds)
    delta = (cand["median_ms"] - base["median_ms"]) / base["median_ms"] * 100 if base.get("median_ms") else 0.0
    out = {"level": v.level.value, "reasons": v.reasons, "baseline_median": base.get("median_ms"),
           "delta_pct": round(delta, 2),
           "mann_whitney": mann_whitney_u(list(base["raw_ms"]), list(cand["raw_ms"]))}
    bm, cm = base.get("memory"), cand.get("memory")
    if bm and cm and bm.get("raw") and cm.get("raw"):
        mv = judge(Comparison(metric="memory", baseline=_summ(bm["raw"]), candidate=_summ(cm["raw"])), thresholds)
        out["memory"] = {"level": mv.level.value, "reasons": mv.reasons,
                         "baseline_median_mb": bm["median"], "candidate_median_mb": cm["median"],
                         "delta_pct": round((cm["median"] - bm["median"]) / bm["median"] * 100, 2) if bm["median"] else 0.0}
    return out


def compare(candidate_rows: list[dict], baseline_doc: dict, thresholds: dict) -> list[dict]:
    """候选 vs 单个基线（保持旧接口）：逐组判定。"""
    base_groups = baseline_doc.get("groups", {})
    base_fp = baseline_doc.get("fingerprint_id")
    out: list[dict] = []
    seen = set()
    for r in candidate_rows:
        key = group_key(r)
        if key not in base_groups or not r.get("raw_ms"):
            continue
        seen.add(key)
        b = base_groups[key]
        row = {"group": key, "candidate_median_ms": r.get("median_ms"), "candidate_n": r.get("n"),
               "candidate_cv_pct": r.get("cv_pct"), "baseline_median_ms": b.get("median_ms")}
        cfps = r.get("fingerprint_ids") or []
        if base_fp and base_fp != "mixed" and cfps and cfps != [base_fp]:
            row.update({"level": "ENV_CHANGED", "delta_pct": None,
                        "reasons": [f"环境指纹 {','.join(cfps)} ≠ 基线 {base_fp}：不判定，须在新环境建立设备基线"]})
        else:
            j = _judge_row(r, b, thresholds)
            row.update(j)
            row["baseline_median_ms"] = j["baseline_median"]
        out.append(row)
    for key in base_groups:
        if key not in seen:
            out.append({"group": key, "level": "NO_CANDIDATE", "reasons": ["本轮无该组数据，无法对比"]})
    return out


def dual_compare(candidate_rows: list[dict], approved: dict | None, v1: dict | None,
                 thresholds: dict, red_pct: float | None = None, floor_n: int = 5) -> list[dict]:
    """三层报告：每组同时给相对上一批准与相对锚点 v1 的判定（任一缺失则该列为空）。"""
    red = red_pct if red_pct is not None else thresholds["time"]["red_pct"]
    by_key: dict[str, dict] = {}
    for r in candidate_rows:
        if not r.get("raw_ms"):
            continue
        by_key[group_key(r)] = {"group": group_key(r), "metric": r.get("metric", "time"),
                                "candidate": {"n": r["n"], "median_ms": r["median_ms"], "p90_ms": r["p90_ms"],
                                              "cv_pct": r["cv_pct"], "failures": len(r.get("failures") or [])},
                                "suggested_n": min_samples(r.get("cv_pct"), red, floor_n)}
    for name, doc in (("approved", approved), ("v1", v1)):
        if not doc:
            continue
        for v in compare(candidate_rows, doc, thresholds):
            if v["group"] in by_key:
                by_key[v["group"]][name] = v
            else:
                by_key.setdefault(v["group"], {"group": v["group"]})[name] = v
    return list(by_key.values())


_SEV = {"PASS": 0, "OBSERVE": 1, "RETEST": 2, "REGRESSION": 3, "ENV_CHANGED": 2, "NO_CANDIDATE": 1}


def overall_level(row: dict) -> str:
    """以相对上一批准为主判据；无 approved 时用 v1。"""
    for name in ("approved", "v1"):
        if name in row:
            lvl = row[name]["level"]
            mem = (row[name].get("memory") or {}).get("level")
            if mem and _SEV.get(mem, 0) > _SEV.get(lvl, 0):
                lvl = mem
            return lvl
    return "NO_BASELINE"


def format_report(rows: list[dict], approved: dict | None, v1: dict | None,
                  candidate_identity: dict | None = None) -> str:
    def ident(doc):
        if not doc:
            return "（无）"
        ov = doc.get("orca_version") or {}
        return (f"`{doc.get('baseline_id')}` 版本 {ov.get('version')} build {doc.get('build_id')} "
                f"渠道 {ov.get('channel') or '—'}，指纹 {doc.get('fingerprint_id')}，"
                f"评审人 {doc.get('reviewer') or '—'}")

    lines = ["# 基线对比报告（三层：候选 / 上一批准 / 锚点 v1）", ""]
    if candidate_identity:
        lines.append(f"- 候选：版本 {candidate_identity.get('version')} build {candidate_identity.get('build_id')} "
                     f"渠道 {candidate_identity.get('channel') or '—'}，指纹 {candidate_identity.get('fingerprint_id')}")
    lines += [f"- 上一批准：{ident(approved)}", f"- 锚点 v1：{ident(v1)}", "",
              "| 组 | 候选中位 (n, CV) | vs 上一批准 | vs v1 | 内存 Private Bytes | MWU p | 建议 n | 判定 |",
              "|---|---|---|---|---|---|---|---|"]

    def cell(v):
        if not v:
            return "—"
        if v["level"] in ("NO_CANDIDATE", "ENV_CHANGED"):
            return v["level"]
        return f"{v['delta_pct']:+.1f}% {v['level']}"

    for r in rows:
        c = r.get("candidate") or {}
        main = r.get("approved") or r.get("v1") or {}
        mem = main.get("memory")
        mwu = (main.get("mann_whitney") or {}).get("p_two_sided")
        cand_cell = (f"{c['median_ms']} ms ({c['n']}, {c['cv_pct']}%)" if c else "—（本轮无数据）")
        lines.append(
            f"| {r['group']} | {cand_cell} | "
            f"{cell(r.get('approved'))} | {cell(r.get('v1'))} | "
            f"{(str(mem['delta_pct']) + '% ' + mem['level']) if mem else '—'} | "
            f"{mwu if mwu is not None else '—'} | {r.get('suggested_n') or '—'} | **{overall_level(r)}** |")
    red = [r["group"] for r in rows if overall_level(r) == "REGRESSION"]
    yellow = [r["group"] for r in rows if overall_level(r) in ("OBSERVE", "RETEST")]
    env = [r["group"] for r in rows if overall_level(r) == "ENV_CHANGED"]
    lines += ["", f"- 红线命中：{len(red)} 组" + (f"（{'; '.join(red)}）" if red else ""),
              f"- 黄线 / 需交替复测：{len(yellow)} 组" + (f"（{'; '.join(yellow)}）" if yellow else ""),
              f"- 环境变化未判定：{len(env)} 组" + (f"（{'; '.join(env)}）" if env else ""),
              "", "说明：主判据为中位数（阈值表见 settings.yaml thresholds）；P90 小样本不单独触线；"
              "MWU 为 Mann-Whitney U 精确双侧 p，仅供评审参考；建议 n = 16×(CV÷红线差)²（方案 6.1）。"
              "黄线 / RETEST 组用 `retest` 命令同机交替复测基线版与候选版后再判定。"]
    return "\n".join(lines)
