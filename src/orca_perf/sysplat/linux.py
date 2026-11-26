"""Linux 适配器（骨架：接口就位，手段待 linux 方案立项时补全）。"""
from __future__ import annotations

from orca_perf.sysplat.base import ColdPrepResult, PlatformAdapter


class LinuxAdapter(PlatformAdapter):
    name = "linux"

    def cold_cache_prep(self, settle_s: int) -> ColdPrepResult:
        # echo 3 > /proc/sys/vm/drop_caches 需要 root；测试机可配置 sudoers 白名单
        try:
            with open("/proc/sys/vm/drop_caches", "w") as f:
                f.write("3\n")
            import time; time.sleep(settle_s)
            return ColdPrepResult("drop_caches", True)
        except PermissionError:
            return ColdPrepResult("manual_required", False,
                                   "drop_caches 需要 root：配置 sudoers 白名单或重启系统")

    @property
    def supports_cpu_affinity(self) -> bool:
        return True  # psutil 在 Linux 支持 cpu_affinity；实现复用 Windows 路径

    def limit_cores(self, pid: int, n_cores: int) -> list[int] | None:
        import psutil
        p = psutil.Process(pid)
        affinity = sorted(p.cpu_affinity())[:n_cores]
        p.cpu_affinity(affinity)
        return affinity

    def make_gpu_sampler(self, interval_s: int, counter: str = ""):
        return None  # TODO(linux 方案)：MangoHud / GPU 计数器接入

    def collect_extra_fingerprint(self) -> dict:
        # TODO(linux 方案)：lshw/dmidecode 采集内存频率与磁盘型号
        return {}
