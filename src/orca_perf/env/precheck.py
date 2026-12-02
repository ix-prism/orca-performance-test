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
    blocking: bool = True      # False：只提示不拦截（如仅个别场景需要的外部工具）


@dataclass
class PrecheckReport:
    items: list[PrecheckItem] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(i.passed for i in self.items if i.blocking)

    def summary(self) -> str:
        lines = [f"[{'PASS' if self.passed else 'FAIL'}] 环境自检"]
        lines += [f"  {'√' if i.passed else ('×' if i.blocking else '!')} {i.name}: {i.detail}"
                  + ("" if i.blocking else "（不拦截）") for i in self.items]
        return "\n".join(lines)


def _check_interactive_session(require_foreground: bool = False) -> PrecheckItem:
    """桌面会话可交互检查：锁屏/RDP 断开时 GUI 自动化不可用。

    GetForegroundWindow()==0 或截屏 BitBlt 被拒（WinError 5）是会话锁定的
    典型信号；但若输入桌面仍为 Default（纯 Win32 HWND 消息驱动 S1–S4 可用），
    仅当 require_foreground=True（SendInput/S7 帧率类场景）才按拦截失败处理。
    """
    try:
        import ctypes
        from orca_perf.driver.input_drive import input_desktop_name
        # X99 实测：锁屏时前台窗口是 LockApp（"Windows 默认锁屏界面"）、截屏也成功——
        # 只看前台窗口/截屏会放行；必须看输入桌面是不是 Default。
        desk = input_desktop_name()
        if desk is None or desk.lower() != "default":
            return PrecheckItem("桌面会话", False,
                                f"输入桌面为 {desk or '不可访问'}（锁屏/UAC 安全桌面），先解锁到桌面")
        fg = ctypes.windll.user32.GetForegroundWindow()
        if fg == 0:
            if require_foreground:
                return PrecheckItem("桌面会话", False,
                                    "无前台窗口（SendInput/S7 帧率场景需前台交互）", blocking=True)
            return PrecheckItem("桌面会话", False,
                                "输入桌面 Default，无前台窗口（纯 Win32 消息场景可用；SendInput/S7 需前台）",
                                blocking=False)
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        try:
            if psutil.Process(pid.value).name().lower() == "lockapp.exe":
                return PrecheckItem("桌面会话", False, "前台是锁屏界面（LockApp.exe），先解锁")
        except psutil.Error:
            pass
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


HIGH_PERF_GUIDS = {"8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",   # 高性能
                   "e9a42b02-d5df-448d-aa00-03f14749eb61"}   # 卓越性能


def _check_power_plan() -> PrecheckItem:
    """方案 3.2：插电 + 高性能模式。不阻断（记录在案），正式基线前应切到高性能。"""
    try:
        from orca_perf.env.fingerprint import collect_environment
        plan = collect_environment().get("power_plan", "")
    except Exception:
        plan = ""
    ok = any(g in plan.lower() for g in HIGH_PERF_GUIDS)
    return PrecheckItem("电源计划", ok, plan or "未知", blocking=False)


def _check_presentmon() -> PrecheckItem:
    """S7 帧率/视图操作的规范指标依赖 PresentMon；缺失只提示（其余场景不受影响）。

    不在每轮自检里试采（耗时 ~2s 且占 ETW 会话）；采样能力由 `run.bat setup-tools` 试采验证，
    S7_FPS 场景在采样失败时自带权限方向提示。
    """
    from orca_perf.config import get_settings
    from orca_perf.env import tools

    try:
        exe = tools.find_presentmon(get_settings().ui.get("selectors", {}))
    except Exception:
        exe = tools.find_presentmon()
    if exe:
        return PrecheckItem("PresentMon", True, f"已安装 {exe}", blocking=False)
    return PrecheckItem("PresentMon", False, "未安装：S7 帧率指标不可用，执行 run.bat setup-tools 自动安装",
                        blocking=False)


def run(process_names: list[str], workdir: str = ".",
        min_free_mem_gb: float | None = None,
        allow_pids: set[int] | None = None,
        require_foreground: bool = False) -> PrecheckReport:
    """执行自检并返回报告；不通过时由调用方中止本轮。

    min_free_mem_gb：梯度等故意压内存的场景放宽可用内存阈值（方案 5.6）。
    """
    report = PrecheckReport(
        items=[
            _check_interactive_session(require_foreground=require_foreground),
            _check_ac_power(),
            _check_free_mem(min_free_mem_gb),
            _check_disk(workdir),
            _check_privilege(),
            _check_orca_leftover(process_names, allow_pids),
            PrecheckItem("后台进程数", True, f"{len(psutil.pids())} 个（记录在案，供漂移对比）"),
            _check_power_plan(),
            _check_presentmon(),
        ]
    )
    return report
