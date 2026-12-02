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
            "os_build": _os_build(),
            "cpu_name": run_ps("Get-CimInstance Win32_Processor | "
                               "Select-Object -First 1 -ExpandProperty Name"),
            "memory_speed_mt_s": int(speed) if speed.isdigit() else None,
            "gpu": gpu,
            "disk_model": run_ps("Get-PhysicalDisk | Select-Object -First 1 "
                                 "-ExpandProperty FriendlyName") or "unknown",
        }


def _os_build() -> str:
    """操作系统版本与补丁级别：CurrentBuild.UBR（如 26200.9711）+ DisplayVersion（如 25H2）。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            def q(name):
                try:
                    return winreg.QueryValueEx(k, name)[0]
                except OSError:
                    return ""
            return f"{q('CurrentBuild')}.{q('UBR')} {q('DisplayVersion')}".strip()
    except Exception:
        return ""


def collect_environment() -> dict:
    """受控环境项（方案 3.2：分辨率 / 缩放 / 刷新率 / 电源计划）。入档但不进指纹 ID——
    它们是"管控项"，由自检检查是否符合要求，而不是硬件身份。"""
    import ctypes
    from ctypes import wintypes

    env: dict = {"displays": [], "power_plan": ""}
    try:
        r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, timeout=15)
        try:
            raw_out = r.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raw_out = r.stdout.decode("mbcs", "replace")
        env["power_plan"] = raw_out.strip().split(":", 1)[-1].strip()
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        shcore = ctypes.windll.shcore
        try:
            shcore.SetProcessDpiAwareness(2)   # 未感知 DPI 的进程拿到的恒为 96（100%）
        except Exception:
            pass

        class DEVMODEW(ctypes.Structure):
            _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                        ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                        ("_pos", ctypes.c_byte * 16), ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                        ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                        ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                        ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                        ("_tail", ctypes.c_byte * 32)]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

        MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                                             ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def cb(hmon, _hdc, _rc, _lp):
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
            dm = DEVMODEW()
            dm.dmSize = ctypes.sizeof(DEVMODEW)
            user32.EnumDisplaySettingsW(mi.szDevice, -1, ctypes.byref(dm))
            dx, dy = ctypes.c_uint(), ctypes.c_uint()
            scale = None
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                scale = round(dx.value * 100 / 96)
            env["displays"].append({"device": mi.szDevice, "width": dm.dmPelsWidth, "height": dm.dmPelsHeight,
                                    "refresh_hz": dm.dmDisplayFrequency, "scale_pct": scale,
                                    "primary": bool(mi.dwFlags & 1)})
            return 1

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    except Exception as e:
        env["displays_error"] = str(e)[:120]
    return env
