"""Windows 适配器（本期唯一完整实现）。"""
from __future__ import annotations

import ctypes
import json
import subprocess
from pathlib import Path

from orca_perf.sysplat.base import ColdPrepResult, PlatformAdapter


class WindowsAdapter(PlatformAdapter):
    name = "windows"

    # ---- 冷态：RAMMap 清 standby 列表；未配置则提示重启 --------------------
    def cold_cache_prep(self, settle_s: int, rammap_exe: str = "") -> ColdPrepResult:
        import time
        if rammap_exe and Path(rammap_exe).exists():
            subprocess.run([rammap_exe, "-E"], check=False, timeout=120)
            time.sleep(settle_s)
            return ColdPrepResult("rammap_empty_standby", True)
        return ColdPrepResult(
            "reboot_required", False,
            "未配置 RAMMap（settings.yaml cold.rammap_exe）：冷测前需重启系统后继续",
        )

    # ---- 页面锁定（VirtualLock） -------------------------------------------
    @property
    def supports_page_lock(self) -> bool:
        return True

    def lock_pages(self, buffer: bytearray) -> bool:
        kernel32 = ctypes.windll.kernel32
        addr = ctypes.addressof(ctypes.c_char.from_buffer(buffer))
        size = ctypes.sizeof(ctypes.c_char * len(buffer))
        return bool(kernel32.VirtualLock(ctypes.c_void_p(addr), ctypes.c_size_t(size)))

    # ---- CPU 亲和性（psutil Windows 支持） -----------------------------------
    @property
    def supports_cpu_affinity(self) -> bool:
        return True

    def limit_cores(self, pid: int, n_cores: int) -> list[int] | None:
        import psutil
        p = psutil.Process(pid)
        affinity = sorted(p.cpu_affinity())[:n_cores]
        p.cpu_affinity(affinity)
        return affinity

    # ---- GPU：typeperf GPU Engine 计数器 ------------------------------------
    def make_gpu_sampler(self, interval_s: int, counter: str = ""):
        from orca_perf.monitor.sampler import GpuEngineSampler
        if not counter:
            counter = r"\GPU Engine(*)\Utilization Percentage"
        return GpuEngineSampler(counter, interval_s)

    # ---- 额外指纹（PowerShell / CIM） ---------------------------------------
    def collect_extra_fingerprint(self) -> dict:
        def run_ps(cmd: str) -> str:
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                                   capture_output=True, text=True, timeout=30)
                return (r.stdout or "").strip()
            except Exception:
                return ""

        speed = run_ps("Get-CimInstance Win32_PhysicalMemory | "
                       "Select-Object -First 1 -ExpandProperty ConfiguredClockSpeed")
        gpu_raw = run_ps("Get-CimInstance Win32_VideoController | "
                         "Select-Object Name,DriverVersion | ConvertTo-Json -Compress")
        gpu: list[dict] = []
        if gpu_raw:
            try:
                data = json.loads(gpu_raw)
                gpu = data if isinstance(data, list) else [data]
            except json.JSONDecodeError:
                pass
        return {
            "cpu_name": run_ps("Get-CimInstance Win32_Processor | "
                               "Select-Object -First 1 -ExpandProperty Name"),
            "memory_speed_mt_s": int(speed) if speed.isdigit() else None,
            "gpu": gpu,
            "disk_model": run_ps("Get-PhysicalDisk | Select-Object -First 1 "
                                 "-ExpandProperty FriendlyName") or "unknown",
        }
