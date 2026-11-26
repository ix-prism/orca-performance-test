"""飞书多维表格幂等同步 —— 报告层（方案 6.1 / 7.3）。

纪律：每轮先本地持久化（storage），同步失败可凭 run_id 补传；
已同步的 run 以 synced.flag 跳过（幂等）。基线库结构：每场景一张数据表
+ 一张基线汇总表，每台设备一张视图。

TODO: 填入应用凭据与多维表格 token 后启用（lark-oapi）。
"""
from __future__ import annotations

import json
from pathlib import Path

# TODO: pip install lark-oapi 后填入
APP_ID = ""
APP_SECRET = ""
RECORDS_TABLE_TOKEN = ""    # 每场景原始记录表（字段 = 方案 7.1 基线记录字段）
BASELINE_TABLE_TOKEN = ""   # 基线汇总表


def _already_synced(run_dir: Path) -> bool:
    return (run_dir / "synced.flag").exists()


def sync_run(run_dir: Path) -> tuple[bool, str]:
    """同步单个 run 到多维表格（幂等：凭 run_id upsert 记录）。"""
    if _already_synced(run_dir):
        return True, "already synced (skipped)"
    if not (APP_ID and APP_SECRET and RECORDS_TABLE_TOKEN):
        return False, ("飞书凭据未配置（report/feishu_sync.py 顶部 TODO）——"
                       "本地数据已持久化，可随时补传")
    # TODO(lark-oapi): 按 run_id 查询记录是否存在 → 存在则跳过，不存在则写入
    # meta + result + 采样汇总（原始 samples.csv 留本地，记录附 run_id 供回溯）。
    raise NotImplementedError("待填入凭据后实现 upsert")


def sync_all(runs_root: Path) -> list[tuple[str, bool, str]]:
    results = []
    for run_dir in sorted(Path(runs_root).iterdir()):
        if run_dir.is_dir():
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
