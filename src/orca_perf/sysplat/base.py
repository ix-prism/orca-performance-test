"""平台适配器接口 —— 业务层只依赖本文件的抽象。"""
from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class ColdPrepResult:
    method: str                 # 实际手段（rammap_empty_standby / purge / drop_caches / reboot_required）
    ok: bool                    # False 表示本平台/本配置无法自动完成冷态（如需重启）
    hint: str = ""


class PlatformAdapter(ABC):
    """平台能力抽象。默认实现为「不支持」，各平台按能力覆盖。"""

    name = "base"

    # ---- 冷态准备（术语表"冷/热缓存"的平台手段） --------------------------
    @abstractmethod
    def cold_cache_prep(self, settle_s: int) -> ColdPrepResult:
        raise NotImplementedError

    # ---- 内存预占用 --------------------------------------------------------
    @property
    def supports_page_lock(self) -> bool:
        """VirtualLock 仅 Windows；mac/linux 依赖 malloc + 触碰（可能被换出，报告中注明）。"""
        return False

    def lock_pages(self, buffer: "bytearray") -> bool:
        return False

    # ---- CPU 亲和性 --------------------------------------------------------
    @property
    def supports_cpu_affinity(self) -> bool:
        return False

    def limit_cores(self, pid: int, n_cores: int) -> "list[int] | None":
        return None

    # ---- GPU 采样 ----------------------------------------------------------
    def make_gpu_sampler(self, interval_s: int, counter: str = ""):
        """返回平台 GPU 采样器（无实现时返回 None，业务层跳过 GPU 指标）。"""
        return None

    # ---- 额外指纹项 ---------------------------------------------------------
    def collect_extra_fingerprint(self) -> dict:
        """平台特定的指纹采集（内存实际频率、GPU 驱动、磁盘型号等）。"""
        return {}


def get() -> PlatformAdapter:
    """按当前操作系统返回适配器；未注册平台给出可操作的扩展指引。"""
    key = sys.platform  # windows / darwin / linux
    from orca_perf.sysplat import _REGISTRY
    if key not in _REGISTRY:
        raise NotImplementedError(
            f"平台 {key} 未注册适配器：在 sysplat/ 下新增 adapter 并注册到 _REGISTRY"
        )
    return _REGISTRY[key]()
