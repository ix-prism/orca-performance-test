"""macOS 适配器（骨架：接口就位，手段待批次三立 mac 方案时补全）。"""
from __future__ import annotations

import shutil
import subprocess

from orca_perf.sysplat.base import ColdPrepResult, PlatformAdapter


class MacAdapter(PlatformAdapter):
    name = "darwin"

    def cold_cache_prep(self, settle_s: int) -> ColdPrepResult:
        # macOS 官方清磁盘缓存手段：`purge`（随开发者工具/系统提供）
        if shutil.which("purge"):
            subprocess.run(["purge"], check=False, timeout=120)
            import time; time.sleep(settle_s)
            return ColdPrepResult("purge", True)
        return ColdPrepResult("manual_required", False,
                               "未找到 purge 命令：冷测需重启系统（mac 方案立项后细化）")

    # GPU：powermetrics（需 sudo）；Instruments 为深度分析工具——批次三接入
    def make_gpu_sampler(self, interval_s: int, counter: str = ""):
        return None  # TODO(mac 方案)：powermetrics 采样器

    def collect_extra_fingerprint(self) -> dict:
        # TODO(mac 方案)：system_profiler SPHardwareDataType / SPDisplaysDataType
        return {}
