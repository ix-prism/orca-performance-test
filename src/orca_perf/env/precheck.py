"""执行前自检 —— 方案 3.2"执行前自检"。

检查项：后台进程数、可用内存、电源状态、磁盘剩余空间、Orca 残留进程。
不通过则中止本轮、数据作废（6.1）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import psutil

MIN_FREE_MEM_GB = 8.0      # 常规场景可用内存下限（梯度/长稳场景另行约定）
MIN_DISK_FREE_GB = 20.0
MAX_BG_PROCESS_DELTA = 40  # 相对建档基线的后台进程数容忍增量


@dataclass
class PrecheckItem:
    name: str
    passed: bool
    detail: str


@dataclass
class PrecheckReport:
    items: list[PrecheckItem] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(i.passed for i in self.items)

    def summary(self) -> str:
        lines = [f"[{'PASS' if self.passed else 'FAIL'}] 环境自检"]
        lines += [f"  {'√' if i.passed else '×'} {i.name}: {i.detail}" for i in self.items]
        return "\n".join(lines)


def _check_interactive_session() -> PrecheckItem:
    """桌面会话可交互检查：锁屏/RDP 断开时 GUI 自动化不可用。

    GetForegroundWindow()==0 或截屏 BitBlt 被拒（WinError 5）是会话锁定的
    典型信号——此时按键会丢失、OCR 取不到画面，任何启动/加载计时都无意义，
    必须中止本轮而非产出脏数据。
    """
    try:
        import ctypes
        fg = ctypes.windll.user32.GetForegroundWindow()
        if fg == 0:
            return PrecheckItem("桌面会话", False,
                                "无前台窗口（锁屏或远程会话断开），GUI 自动化不可用")
        import mss
        with mss.mss() as sct:
            sct.grab(sct.monitors[1])
        return PrecheckItem("桌面会话", True, "可交互（前台窗口与截屏可用）")
    except Exception as e:
        return PrecheckItem("桌面会话", False, f"截屏不可用: {str(e)[:60]}")


def _check_ac_power() -> PrecheckItem:
    bat = psutil.sensors_battery()
    if bat is None:
        return PrecheckItem("电源", True, "台式机（无电池）")
    ok = bat.power_plugged
    return PrecheckItem("电源", ok, f"笔记本插电={ok}, 电量={bat.percent}%")


def _check_free_mem(threshold_gb: float | None = None) -> PrecheckItem:
    limit = threshold_gb if threshold_gb is not None else MIN_FREE_MEM_GB
    vm = psutil.virtual_memory()
    free_gb = vm.available / 1024**3
    return PrecheckItem(
        "可用内存", free_gb >= limit, f"{free_gb:.1f}GB (阈值 {limit}GB)"
    )


def _check_disk(path: str = ".") -> PrecheckItem:
    du = psutil.disk_usage(path)
    free_gb = du.free / 1024**3
    return PrecheckItem(
        "磁盘剩余", free_gb >= MIN_DISK_FREE_GB, f"{free_gb:.1f}GB @ {path} (阈值 {MIN_DISK_FREE_GB}GB)"
    )


def _check_privilege() -> PrecheckItem:
    """权限信息项（不拦截常规场景）：冷测 RAMMap 与 S7 帧率 PresentMon 需管理员。"""
    try:
        import ctypes
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        admin = False
    return PrecheckItem(
        "权限级别", True,
        "管理员（冷测/帧率可执行）" if admin
        else "标准用户（冷测 RAMMap / S7 帧率 PresentMon 需管理员终端）")


def _check_orca_leftover(process_names: list[str],
                         allow_pids: set[int] | None = None) -> PrecheckItem:
    allowed = allow_pids or set()
    found = []
    for p in psutil.process_iter(["name"]):
        name = (p.info.get("name") or "").lower()
        if any(n.lower() == name for n in process_names) and p.pid not in allowed:
            found.append(f"{p.pid}:{name}")
    return PrecheckItem("Orca 残留进程", not found, ", ".join(found) or "无")


def run(process_names: list[str], workdir: str = ".",
        min_free_mem_gb: float | None = None,
        allow_pids: set[int] | None = None) -> PrecheckReport:
    """执行自检并返回报告；不通过时由调用方中止本轮。

    min_free_mem_gb：梯度等故意压内存的场景放宽可用内存阈值（方案 5.6）。
    """
    report = PrecheckReport(
        items=[
            _check_interactive_session(),
            _check_ac_power(),
            _check_free_mem(min_free_mem_gb),
            _check_disk(workdir),
            _check_privilege(),
            _check_orca_leftover(process_names, allow_pids),
            PrecheckItem("后台进程数", True, f"{len(psutil.pids())} 个（记录在案，供漂移对比）"),
        ]
    )
    return report
