"""资源受限实验工具 —— 方案 5.6。

内存预占用：锁定页面且零 CPU 占用（避免污染测量）；按绝对可用内存设档
（0/25/50/75%，条件悬崖档 80–85%），结论口径为「32GB 机器在指定可用内存下的
压力表现」，每档记录实测可用内存与提交上限。

CPU 可用核限制：进程亲和性（4 核 vs 全核），与内存梯度解耦、不叠加；
不采用后台 CPU 压力占用（调度噪声 + 信息量低）。
平台差异经 sysplat 适配（亲和性/锁页能力探测）。
"""
from __future__ import annotations

from dataclasses import dataclass

import psutil

PAGE = 4096
CHUNK = 64 * 1024 * 1024  # 64MB 一块，控制单次提交粒度


@dataclass
class GradientRecord:
    """每档须记录的实测环境量（方案 5.6）。"""

    target_pct: float
    target_gb: float
    free_before_gb: float
    free_after_gb: float
    commit_limit_gb: float
    committed_gb: float
    pagefile_note: str = "see system settings"
    locked_chunks: int = 0
    total_chunks: int = 0


class MemoryHog:
    """内存预占用工具：分配 → 触碰 → VirtualLock（可选），期间零 CPU。

    用后必须 release()；建议配合 try/finally 或上下文管理器使用。
    """

    def __init__(self, lock_pages: bool = True):
        from orca_perf.sysplat import get as get_adapter
        self.lock_pages = lock_pages
        self._adapter = get_adapter()
        self._chunks: list[bytearray] = []
        self.locked_chunks: int = 0
        self.total_chunks: int = 0

    @staticmethod
    def target_bytes_for(percent: float) -> int:
        total = psutil.virtual_memory().total
        return int(total * percent / 100)

    def occupy(self, nbytes: int) -> int:
        """占用 nbytes 字节（触碰每页使其驻留，可锁定）。返回实际占用字节数。"""
        from orca_perf.sysplat import get as get_adapter
        adapter = get_adapter()
        occupied = 0
        while occupied < nbytes:
            size = min(CHUNK, nbytes - occupied)
            try:
                buf = bytearray(size)
            except MemoryError:
                break
            # 触碰每页（写入使页面驻留物理内存）
            mv = memoryview(buf)
            for off in range(0, size, PAGE):
                mv[off] = 1
            self.total_chunks += 1
            if self.lock_pages and adapter.supports_page_lock:
                if adapter.lock_pages(buf):
                    self.locked_chunks += 1
            self._chunks.append(buf)
            occupied += size
        return occupied

    def occupy_percent(self, percent: float) -> GradientRecord:
        """按物理内存百分比占用并返回实测记录（可用内存、提交上限等）。"""
        vm_before = psutil.virtual_memory()
        target_gb = self.target_bytes_for(percent) / 1024**3
        self.occupy(self.target_bytes_for(percent))
        vm_after = psutil.virtual_memory()
        swap = psutil.swap_memory()
        return GradientRecord(
            target_pct=percent,
            target_gb=round(target_gb, 2),
            free_before_gb=round(vm_before.available / 1024**3, 2),
            free_after_gb=round(vm_after.available / 1024**3, 2),
            commit_limit_gb=round((vm_after.total + swap.total) / 1024**3, 2),
            committed_gb=round((vm_after.total - vm_after.available) / 1024**3, 2),
            locked_chunks=self.locked_chunks,
            total_chunks=self.total_chunks,
        )

    def release(self) -> None:
        self._chunks.clear()

    def __enter__(self) -> "MemoryHog":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def limit_cpu_cores(pid: int, n_cores: int) -> list[int]:
    """把目标进程限制到前 n_core 个逻辑核（亲和性），返回生效的核列表。

    平台能力经 sysplat 探测；macOS 暂不支持（psutil 限制，mac 方案立项时
    以 taskpolicy 替代）。注意：在进程拉起后立即应用；子进程继承亲和性。
    """
    from orca_perf.sysplat import get as get_adapter
    adapter = get_adapter()
    if not adapter.supports_cpu_affinity:
        raise NotImplementedError(f"平台 {adapter.name} 暂不支持 CPU 亲和性限制")
    affinity = adapter.limit_cores(pid, n_cores)
    if affinity is None:
        raise RuntimeError("亲和性限制失败")
    return affinity


def restore_cpu_affinity(pid: int) -> list[int]:
    """恢复全部逻辑核。"""
    p = psutil.Process(pid)
    all_cores = list(range(psutil.cpu_count() or 1))
    p.cpu_affinity(all_cores)
    return all_cores
