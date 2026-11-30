"""Windows 适配器（本期唯一完整实现）。"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
from pathlib import Path

from orca_perf.sysplat.base import ColdPrepResult, PlatformAdapter


def is_admin() -> bool:
    """当前进程是否已提升（RAMMap -E 与 PresentMon ETW 会话都需要）。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def find_rammap(configured: str = "") -> str:
    """按「配置 → PATH 别名 → winget 包目录」顺序定位 RAMMap。

    winget 安装会写用户 PATH，但已运行的 shell 环境块不会刷新，
    因此这里显式扫 %LOCALAPPDATA%/Microsoft/WinGet/Packages 兜底。
    """
    exe = os.path.expandvars(configured or "")
    if exe and Path(exe).exists():
        return exe
    for name in ("rammap", "RAMMap", "RAMMap64"):
        found = shutil.which(name)
        if found:
            return found
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    for pat in ("Microsoft.Sysinternals.RAMMap_*/RAMMap64.exe",
                "Microsoft.Sysinternals.RAMMap_*/RAMMap.exe"):
        hit = next(iter(base.glob(pat)), None) if base.exists() else None
        if hit:
            return str(hit)
    return ""


class WindowsAdapter(PlatformAdapter):
    name = "windows"

    # ---- 冷态：RAMMap 清 standby 列表；未配置则提示重启 --------------------
    def cold_cache_prep(self, settle_s: int, rammap_exe: str = "") -> ColdPrepResult:
        import time
        exe = find_rammap(rammap_exe)
        if not exe:
            return ColdPrepResult(
                "reboot_required", False,
                "未找到 RAMMap（settings.yaml cold.rammap_exe 或 PATH）："
                "安装 winget install --id Microsoft.Sysinternals.RAMMap，"
                "或冷测前重启系统后继续",
            )
        # RAMMap 清单声明 requireAdministrator：非提升进程启动会弹 UAC 并挂住，
        # 无人值守时等于假死——必须前置拒绝，绝不把挂起当冷态成功。
        if not is_admin():
            return ColdPrepResult(
                "admin_required", False,
                "RAMMap -E 需要管理员权限（当前进程未提升）。"
                "请以管理员身份打开终端后运行 run.bat；冷测拒绝执行以防假 cold",
            )
        try:
            r = subprocess.run([exe, "-E"], check=False, timeout=120,
                               capture_output=True)
        except subprocess.TimeoutExpired:
            return ColdPrepResult(
                "rammap_timeout", False,
                "RAMMap -E 超时 120s（可能被 UAC/安全软件阻塞），本轮冷测拒绝执行",
            )
        if r.returncode != 0:
            tail = (r.stderr or b"").decode("utf-8", "replace")[-200:].strip()
            return ColdPrepResult(
                "rammap_failed", False,
                f"RAMMap -E 返回码 {r.returncode}：{tail or '无 stderr'}",
            )
        time.sleep(settle_s)
        return ColdPrepResult("rammap_empty_standby", True)

    # ---- 页面锁定（VirtualLock） -------------------------------------------
    @property
    def supports_page_lock(self) -> bool:
        return True

    def lock_pages(self, buffer: bytearray) -> bool:
        kernel32 = ctypes.windll.kernel32
        addr = ctypes.addressof(ctypes.c_char.from_buffer(buffer))
        size = ctypes.sizeof(ctypes.c_char * len(buffer))
        # 先尝试扩大进程工作集上限（默认上限仅数百 KB，不扩则 VirtualLock 必失败）
        try:
            hproc = kernel32.GetCurrentProcess()
            cur_min, cur_max = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if kernel32.GetProcessWorkingSetSize(hproc, ctypes.byref(cur_min), ctypes.byref(cur_max)):
                need_min = max(cur_min.value + size, size + 64 * 1024 * 1024)
                need_max = max(cur_max.value + size, need_min + 64 * 1024 * 1024)
                kernel32.SetProcessWorkingSetSizeEx(
                    hproc, ctypes.c_size_t(need_min), ctypes.c_size_t(need_max), 0)
        except Exception:
            pass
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
