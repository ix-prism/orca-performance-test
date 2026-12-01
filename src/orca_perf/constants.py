"""枚举与常量 —— 与方案编号对齐。"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Scenario(str, Enum):
    S1 = "S1"  # 启动速度
    S2 = "S2"  # 模型加载速度
    S3 = "S3"  # 切片速度
    S4 = "S4"  # G-code 与工程导出
    S5 = "S5"  # 运行时资源占用
    S6 = "S6"  # UI 对话框响应
    S7 = "S7"  # 扩展场景


class Sample(str, Enum):
    M1 = "M1"; M2 = "M2"; M3 = "M3"; M4 = "M4"
    M5 = "M5"; M6 = "M6"; M7 = "M7"; M8 = "M8"; M9 = "M9"


class CacheMode(str, Enum):
    """冷 / 热缓存（术语表口径）。冷测单次仅标注为探测值。"""

    COLD = "cold"
    HOT = "hot"


class VerdictLevel(str, Enum):
    """判定级别（7.2 阈值表 + 观察区语义）。"""

    PASS = "PASS"
    OBSERVE = "OBSERVE"          # 观察区（诊断信号，须结合耗时/产物判定）
    RETEST = "RETEST"            # 触发交替复测取证（含 P90 小样本命中、CV>10%）
    REGRESSION = "REGRESSION"    # 红线（回归成立）


class BaselineTier(str, Enum):
    """基线三层（7.2）：候选 / 上一批准 / 锚点 v1。"""

    CANDIDATE = "candidate"
    LAST_APPROVED = "last_approved"
    ANCHOR_V1 = "anchor_v1"


@dataclass(frozen=True)
class FourElements:
    """四要素（方案 5.1）：每个计时场景必须定义且终点为脚本可判定信号。"""

    start: str
    end: tuple[str, ...]
    evidence: str
    timeout_s: int


# 内存采样口径（规范：内存项用进程 Private Bytes）：psutil 在 Windows 上 memory_info().private =
# PrivateUsage（= Private Bytes，与 vms/pagefile 同值）；rss 是工作集，仅备查。
MEM_METRIC_NOTE = "private=Private Bytes (primary), rss=working_set (reference)"
