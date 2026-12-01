"""run_id 与本地原始持久化 —— 方案执行点 a（先本地后云端，幂等同步）。

每轮测试在执行机本地落一个目录 data/runs/<run_id>/：
  meta.json    环境、版本、场景、样本、缓存模式、执行人
  samples.jsonl 监控采样序列（1Hz 原始值）
  events.jsonl 计时事件（四要素各里程碑的原始时间戳）
  result.json   本轮结果（指标值、工作量证明、判定）
  synced.flag   同步标记（含目标表与记录键，凭 run_id 幂等补传）
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path


def new_run_id() -> str:
    """UTC 时间 + 短随机，全局唯一且可按时间排序。"""
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:8]


@dataclass
class RunMeta:
    run_id: str
    scenario: str
    sample: str | None
    cache_mode: str                 # cold / hot / none
    repeat_index: int               # 组内第几次
    hostname: str
    fingerprint_id: str
    fingerprint: dict
    orca_version: dict | None = None
    device_id: str = ""
    operator: str = ""
    notes: str = ""
    # P0 修复：自检每轮留痕（通过也记录，供漂移对比）；指纹漂移与冷态准备入档
    precheck_summary: str = ""
    fingerprint_drift: list = field(default_factory=list)
    cold_prep: dict | None = None
    datadir: dict | None = None       # 黄金副本 / 用户目录（可复现性留档）
    environment: dict | None = None   # 受控环境项：显示分辨率/缩放/刷新率、电源计划（不进指纹 ID）


@dataclass
class TimingEvent:
    name: str                       # start / window_visible / window_interactive / end / ...
    t_perf: float                   # perf_counter 原始值（不换算，保留原值）
    t_wall: float                   # epoch 秒
    detail: str = ""


@dataclass
class RunResult:
    duration_ms: float | None = None
    metrics: dict = field(default_factory=dict)      # 峰值/稳态等附加指标
    workload_proof: dict = field(default_factory=dict)
    gcode_check: dict | None = None
    log_stages: list | None = None
    verdict: str = ""
    failure: str = ""


class RunStore:
    """单个 run 的本地持久化（原子写，先落盘后同步）。"""

    def __init__(self, root: Path, run_id: str | None = None):
        self.root = Path(root)
        self.run_id = run_id or new_run_id()
        self.dir = self.root / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)

    # -- 原始流 ------------------------------------------------------------
    def append_event(self, ev: TimingEvent) -> None:
        with open(self.dir / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(ev), ensure_ascii=False) + "\n")

    def append_sample(self, sample: dict) -> None:
        with open(self.dir / "samples.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")

    # -- 结构化落盘 ---------------------------------------------------------
    def _write_json(self, name: str, data: dict) -> None:
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.dir / name)   # 原子替换

    def write_meta(self, meta: RunMeta) -> None:
        self._write_json("meta.json", asdict(meta))

    def write_result(self, result: RunResult) -> None:
        self._write_json("result.json", asdict(result))

    # -- 幂等同步标记 ---------------------------------------------------------
    def mark_synced(self, target: str, record_key: str) -> None:
        self._write_json("synced.flag", {"target": target, "record_key": record_key,
                                         "synced_at": time.time()})

    @property
    def is_synced(self) -> bool:
        return (self.dir / "synced.flag").exists()


def iter_runs(root: Path) -> list[Path]:
    """列出全部本地 run 目录（报告层聚合入口）。"""
    root = Path(root)
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else []
