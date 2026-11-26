"""工作量证明 —— 方案 4.2（开发评审后新增的防假数据三件套）。

1. 每轮记录 3MF 加载后的实际打印机/喷嘴/耗材/工艺/盘号（不止校验 preset 哈希）；
2. M6 指定主测非空盘与预期可打印对象数；
3. 长稳与满盘循环以产物时间戳更新或参数微调验证每轮确实重算
   （源码全盘路径会跳过已切好的盘，Plater.cpp:21575）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class EffectiveConfig:
    """实际生效配置（从应用读取；TODO(blackbox): 读取通道待接 UIA/快照）。"""

    printer: str = ""
    nozzle: str = ""
    filament: str = ""
    process: str = ""
    plate_index: int = -1
    source: str = "todo_ui_read"


@dataclass
class WorkloadProof:
    effective: EffectiveConfig = field(default_factory=EffectiveConfig)
    preset_sha256: str = ""
    reslice_verified: bool = False
    reslice_evidence: str = ""
    expected_objects: int | None = None
    objects_seen: int | None = None


def verify_reslice(prev_artifact_mtime: float | None, artifact: Path) -> tuple[bool, str]:
    """重算验证（准入条件）：产物时间戳必须更新为本轮时刻。

    返回 (通过, 证据说明)。未通过则该轮数据作废（防「跳过已切盘」计入统计）。
    """
    if not artifact.exists():
        return False, f"产物不存在: {artifact}"
    mtime = artifact.stat().st_mtime
    if prev_artifact_mtime is None:
        return True, f"首轮产物 mtime={mtime:.0f}（作为后续轮的基线）"
    if mtime > prev_artifact_mtime:
        return True, f"产物 mtime {mtime:.0f} > 上轮 {prev_artifact_mtime:.0f}，确实重算"
    return False, (
        f"产物 mtime {mtime:.0f} 未更新（疑似全盘路径跳过已切盘，Plater.cpp:21575）；"
        "需参数微调触发重算后重试，本轮数据作废"
    )


def nudge_suggestion() -> str:
    """推荐的「参数微调」方式：任何会把工程标记为脏的最小改动。"""
    return "层高 0.20→0.205 再切回，或修改任一工艺参数后触发重切片"


def read_effective_config(pid: int) -> EffectiveConfig:
    """从运行中的 Orca 读取实际生效配置。

    TODO(blackbox): 读取通道待实现（UIA 树/参数面板快照/工程另存对比）。
    3MF 内嵌配置可能覆盖 preset——这正是本证明存在的理由。
    """
    return EffectiveConfig(source="todo_ui_read", plate_index=-1)


def check_m6_expected(expected: int | None, seen: int | None) -> tuple[bool, str]:
    """M6 主测非空盘的对象数核对（防空盘/跳过导致的假快数据）。"""
    if expected is None or seen is None:
        return False, "M6 未配置 expected_objects 或未读到对象数，本轮无法证明工作量"
    if seen == expected:
        return True, f"对象数 {seen} == 预期 {expected}"
    return False, f"对象数 {seen} != 预期 {expected}（疑似空盘/对象被跳过），本轮作废"
