"""飞书多维表格幂等同步 —— 报告层（方案 6.1 / 7.3）。

通道：lark-cli（认证复用本机 lark-cli 会话，仓库不保存任何密钥）。
配置：config/feishu.yaml 仅存 base_token / table_id / 多维表格 URL。
纪律：
- 每轮先本地持久化（storage），同步失败可凭 run_id 补传；
- 幂等：运行记录按 run_id 查询 → 有则更新（--record-id）、无则创建，
  成功后写 synced.flag；基线汇总按「基线ID+场景+样本+设备」幂等。
- lark-cli 不可用/未登录时不阻塞测试：返回失败原因，本地数据完整保留。

表结构（方案 7.1 基线记录字段）：
  运行记录：run_id、场景、样本、缓存模式、设备、指纹ID、被测版本、耗时ms、
            通过、失败原因、有效采样数、中位数ms、P90ms、CV%、执行人、
            执行时间、备注、原始数据
  基线汇总：基线ID、场景、样本、设备、有效采样数、中位数ms、P90ms、CV%、
            原始数据链接、执行人、执行日期、备注
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import yaml

from orca_perf.config import PROJECT_ROOT

CFG_PATH = PROJECT_ROOT / "config" / "feishu.yaml"


def _cfg() -> dict:
    if not CFG_PATH.exists():
        return {}
    return yaml.safe_load(CFG_PATH.read_text(encoding="utf-8")) or {}


def _cli_cmd(cfg: dict) -> list[str]:
    """解析 lark-cli 调用方式。

    Windows 下 npm 的 lark-cli.cmd 经 cmd /c 转发会破坏含引号的 JSON 参数，
    优先直接用 node 执行 npm 包入口（APPDATA/npm/node_modules/@larksuite/cli）。
    """
    configured = (cfg.get("cli") or "").strip()
    if configured:
        p = Path(os.path.expandvars(configured))
        if p.exists():
            return [str(p)]
    npm = Path(os.environ.get("APPDATA", "")) / "npm"
    run_js = npm / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
    node = shutil.which("node")
    if node and run_js.exists():
        return [node, str(run_js)]
    for name in ("lark-cli.cmd", "lark-cli"):
        found = shutil.which(name)
        if found:
            return [found]
    return ["lark-cli"]


def _cli(args: list[str], timeout: int = 90) -> tuple[bool, str]:
    """执行 lark-cli 子命令，返回 (ok, stdout 或错误文本)。"""
    cfg = _cfg()
    cmd = [*_cli_cmd(cfg), *args, "--as", cfg.get("identity", "user")]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        return False, "未找到 lark-cli / node（安装并登录 lark-cli 后重试）"
    except subprocess.TimeoutExpired:
        return False, f"lark-cli 超时 {timeout}s"
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        return False, (r.stderr or out or f"exit {r.returncode}")[:500]
    return True, out


def _cli_json(args: list[str], timeout: int = 90) -> tuple[bool, dict, str]:
    ok, out = _cli(args, timeout)
    if not ok:
        return False, {}, out
    try:
        return True, json.loads(out), ""
    except json.JSONDecodeError:
        return False, {}, f"lark-cli 输出非 JSON: {out[:200]}"


def _tables() -> tuple[str, str, str]:
    cfg = _cfg()
    return (cfg.get("base_token", ""), cfg.get("records_table", ""),
            cfg.get("baseline_table", ""))


def _find_record(table: str, conditions: list[list], keys: list[str],
                 limit: int = 5) -> tuple[bool, list[dict], str]:
    """按条件查询记录，返回 [{record_id, <key>: value...}]。"""
    base, _, _ = _tables()
    args = ["base", "+record-list", "--base-token", base, "--table-id", table,
            "--limit", str(limit), "--format", "json",
            "--filter-json", json.dumps({"logic": "and", "conditions": conditions},
                                        ensure_ascii=False)]
    for k in keys:
        args += ["--field-id", k]
    ok, data, err = _cli_json(args)
    if not ok:
        return False, [], err
    d = data.get("data") or {}
    fields = d.get("fields") or []
    rows = d.get("data") or []
    rids = d.get("record_id_list") or []
    out = []
    for rid, row in zip(rids, rows):
        item = {"record_id": rid}
        for k, v in zip(fields, row):
            item[k] = v
        out.append(item)
    return True, out, ""


# ---------------------------------------------------------------------------
# 运行记录

def _version_str(v) -> str:
    if not v:
        return ""
    if isinstance(v, dict):
        for k in ("version", "tag", "name"):
            if v.get(k):
                return str(v[k])
        return json.dumps(v, ensure_ascii=False)[:80]
    return str(v)


def _run_fields(run_dir: Path) -> dict:
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    rp = run_dir / "result.json"
    res = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(run_dir.stat().st_mtime))
    ok = res.get("duration_ms") is not None and not res.get("failure")
    f: dict = {
        "run_id": meta.get("run_id") or run_dir.name,
        "场景": meta.get("scenario") or "",
        "样本": meta.get("sample") or "",
        "设备": meta.get("device_id") or meta.get("hostname") or "",
        "指纹ID": meta.get("fingerprint_id") or "",
        "被测版本": _version_str(meta.get("orca_version")),
        "通过": bool(ok),
        "失败原因": (res.get("failure") or "")[:1500],
        "执行人": meta.get("operator") or "",
        "执行时间": ts,
        "备注": (meta.get("notes") or "")[:1500],
        "原始数据": str(run_dir),
    }
    if meta.get("cache_mode") in ("hot", "cold"):
        f["缓存模式"] = meta["cache_mode"]
    if res.get("duration_ms") is not None:
        f["耗时ms"] = round(float(res["duration_ms"]), 1)
    sm = (res.get("metrics") or {}).get("sampling") or {}
    for src, dst in (("n", "有效采样数"), ("median_ms", "中位数ms"),
                     ("p90_ms", "P90ms"), ("cv_pct", "CV%")):
        if sm.get(src) is not None:
            f[dst] = sm[src]
    return {k: v for k, v in f.items() if v not in (None, "")}


def _already_synced(run_dir: Path) -> bool:
    return (run_dir / "synced.flag").exists()


def _write_flag(run_dir: Path, record_id: str) -> None:
    base, table, _ = _tables()
    (run_dir / "synced.flag").write_text(json.dumps({
        "synced_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base_token": base, "table_id": table, "record_id": record_id,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def sync_run(run_dir: Path) -> tuple[bool, str]:
    """同步单个 run（幂等：按 run_id 查重后更新或创建）。"""
    base, table, _ = _tables()
    if not (base and table):
        return False, "飞书同步未配置（config/feishu.yaml: base_token/records_table）"
    if _already_synced(run_dir):
        return True, "already synced (skipped)"
    try:
        fields = _run_fields(run_dir)
    except (OSError, json.JSONDecodeError) as e:
        return False, f"本地数据读取失败: {e}"
    rid = fields.get("run_id")
    ok, rows, err = _find_record(table, [["run_id", "==", rid]], ["run_id"], limit=1)
    if not ok:
        return False, f"查询失败: {err}"
    args = ["base", "+record-upsert", "--base-token", base, "--table-id", table,
            "--json", json.dumps(fields, ensure_ascii=False)]
    if rows:
        args += ["--record-id", rows[0]["record_id"]]
    ok, out = _cli(args)
    if not ok:
        return False, f"写入失败: {out}"
    record_id = ""
    try:
        data = json.loads(out).get("data") or {}
        rl = (data.get("record") or {}).get("record_id_list") or []
        record_id = rl[0] if rl else ""
    except (json.JSONDecodeError, IndexError, AttributeError):
        pass
    if rows:
        _write_flag(run_dir, rows[0]["record_id"])
        return True, f"updated {rid} (record={rows[0]['record_id']})"
    _write_flag(run_dir, record_id)
    return True, f"created {rid} (record={record_id or '?'})"


# ---------------------------------------------------------------------------
# 基线汇总

def _baseline_rows(baseline: dict) -> list[dict]:
    rows = []
    tier = baseline.get("tier") or "unknown"
    created = baseline.get("created") or ""
    try:
        dt = time.strftime("%Y-%m-%d %H:%M",
                           time.strptime(created[:19], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        dt = ""
    for key, g in (baseline.get("groups") or {}).items():
        parts = str(key).split("/")
        scen = parts[0] if parts else ""
        sample = parts[1] if len(parts) > 1 else ""
        device, operator = "", ""
        for rid in (g.get("run_ids") or [])[:1]:
            mp = PROJECT_ROOT / "data" / "runs" / rid / "meta.json"
            if mp.exists():
                m = json.loads(mp.read_text(encoding="utf-8"))
                device = m.get("device_id") or m.get("hostname") or ""
                operator = m.get("operator") or ""
        if baseline.get("device_id"):
            device = baseline["device_id"]
        ov = baseline.get("orca_version") or {}
        ident = ""
        if baseline.get("schema") == 2:
            # 方案 7.1 字段：环境指纹 ID、被测版本与渠道、评审人（基线表无对应列时并入备注）
            ident = (f"[{tier}] 版本 {ov.get('version')} build {baseline.get('build_id')} "
                     f"渠道 {ov.get('channel') or '—'}/{ov.get('install_method') or '—'}；"
                     f"指纹 {baseline.get('fingerprint_id')}；评审 {baseline.get('reviewer') or '—'}。")
        row = {
            "基线ID": f"{baseline.get('baseline_id') or tier}/{scen}/{sample}",
            "场景": scen,
            "样本": sample,
            "设备": device,
            "有效采样数": g.get("n"),
            "中位数ms": round(g["median_ms"], 1) if g.get("median_ms") is not None else None,
            "P90ms": round(g["p90_ms"], 1) if g.get("p90_ms") is not None else None,
            "CV%": g.get("cv_pct"),
            "原始数据链接": ", ".join((g.get("run_ids") or [])[:20]),
            "执行人": operator,
            "备注": (ident + (baseline.get("note") or ""))[:1500],
        }
        if dt:
            row["执行日期"] = dt
        rows.append({k: v for k, v in row.items() if v not in (None, "")})
    return rows


def sync_baseline(baseline_path: Path) -> list[tuple[str, bool, str]]:
    """把基线汇总写入「基线汇总」表（按 基线ID+场景+样本+设备 幂等）。"""
    base, _, table = _tables()
    if not (base and table):
        return [(baseline_path.name, False,
                 "飞书同步未配置（config/feishu.yaml: base_token/baseline_table）")]
    data = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    results = []
    for row in _baseline_rows(data):
        conds = [["基线ID", "==", row["基线ID"]]]
        for k in ("场景", "样本", "设备"):
            if row.get(k):
                conds.append([k, "==", row[k]])
        ok, rows, err = _find_record(table, conds,
                                     ["基线ID", "场景", "样本", "设备"], limit=1)
        if not ok:
            results.append((row["基线ID"], False, f"查询失败: {err}"))
            continue
        args = ["base", "+record-upsert", "--base-token", base, "--table-id", table,
                "--json", json.dumps(row, ensure_ascii=False)]
        if rows:
            args += ["--record-id", rows[0]["record_id"]]
        ok, out = _cli(args)
        results.append((row["基线ID"], ok, "updated" if rows else "created"
                        if ok else out[:300]))
    return results


# ---------------------------------------------------------------------------
# 批量入口

def sync_all(runs_root: Path,
             run_ids: list[str] | None = None) -> list[tuple[str, bool, str]]:
    """同步 runs_root 下全部 run；run_ids 非空时只同步指定 run（按批推送）。"""
    root = Path(runs_root)
    if run_ids:
        dirs = [root / r for r in run_ids if (root / r).is_dir()]
        missing = [r for r in run_ids if not (root / r).is_dir()]
        results = [(r, False, "本地不存在该 run 目录") for r in missing]
    else:
        dirs = sorted(d for d in root.iterdir() if d.is_dir())
        results = []
    for run_dir in dirs:
        ok, msg = sync_run(run_dir)
        results.append((run_dir.name, ok, msg))
    return results


def export_batch_json(runs_root: Path, out: Path) -> Path:
    """无凭据时的离线交换格式：全部 run 打包为一个 JSON（人工/后续导入）。"""
    runs = []
    for run_dir in sorted(Path(runs_root).iterdir()):
        if not run_dir.is_dir():
            continue
        item: dict = {"run_id": run_dir.name}
        for name in ("meta.json", "result.json"):
            p = run_dir / name
            if p.exists():
                item[name[:-5]] = json.loads(p.read_text(encoding="utf-8"))
        runs.append(item)
    out.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
