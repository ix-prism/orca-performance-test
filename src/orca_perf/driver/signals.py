"""终点信号判定 —— 四要素的 end/evidence 实现（方案 5.1 总则）。

终点必须是脚本可判定的信号；自绘控件可能不在 UIA 树内，按 orca-blackbox
走查结论选替代信号。事后确认等待一律移出计时窗口。
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

import psutil


class TimeoutError_(RuntimeError):
    """四要素超时：记失败，不静默重试。"""


# ---------------------------------------------------------------------------
# 终点信号注册表：四要素声明名 → 可执行判定器。
# 场景 yaml 声明的 end 名称必须能在此找到实现（引擎校验），声明与执行不再脱钩。
# 新增信号 = 新增一个函数并登记，业务代码零改动。

def _wait_window_visible(pid: int) -> float:
    """主窗口可见（S1 里程碑 1）。"""
    return _wait_window_milestone(pid, interactive=False)


def _wait_window_interactive(pid: int) -> float:
    """主窗口可交互（S1 里程碑 2）。"""
    return _wait_window_milestone(pid, interactive=True)


def _wait_window_milestone(pid: int, interactive: bool) -> float:
    try:
        from pywinauto import Application
        app = Application("uia").connect(process=pid, timeout=10)
        win = app.window(title_re=".*Orca.*")
        win.wait("visible ready", timeout=30)
        if interactive:
            win.set_focus()
        return time.perf_counter()
    except ImportError:
        import psutil
        psutil.Process(pid)  # 无 pywinauto 时的降级口径（正式执行必须安装）
        return time.perf_counter()



def _wait_load_progress_closed(pid: int) -> float:
    """S2 终点（OCR fallback）：加载进度特征词从画面消失。"""
    from orca_perf.config import get_settings
    from orca_perf.driver import ocr
    cfg = (get_settings().ui or {}).get("ocr", {})
    ocr.configure_low_impact(cfg.get("low_impact_cores", 0))
    res = ocr.wait_disappear(
        words=cfg.get("words", {}).get("load_progress", ["Loading"]),
        timeout_s=int(cfg.get("timeout_s", 600)),
        poll_s=float(cfg.get("poll_s", 0.25)),
        region=cfg.get("region"),
    )
    return res.t_detected


def _wait_result_exportable(pid: int) -> float:
    """S3 状态型终点（纯 Win32 控件）：切片完成且「打印」按钮可用。"""
    from orca_perf.driver import app as dapp
    return dapp.wait_slice_done(timeout_s=1800, pid=pid)


WAITERS: dict[str, object] = {
    "window_visible": _wait_window_visible,
    "window_interactive": _wait_window_interactive,
    # OCR 消失型终点（S2）：加载进度窗文字消失——UIA 不可见时的 fallback 信号。
    # 判定精度 = ± 轮询周期（settings ui.ocr.poll_s）；超时与关键词均可配置。
    "load_progress_closed": _wait_load_progress_closed,
    # S3 状态型终点（纯 Win32 控件 IsWindowEnabled 翻转）
    "result_exportable": _wait_result_exportable,
}



def resolve_waiter(name: str):
    fn = WAITERS.get(name)
    if fn is None:
        raise KeyError(
            f"终点信号 '{name}' 未实现（driver/signals.WAITERS）——"
            f"已实现: {sorted(WAITERS)}；待接入的黑盒信号见注释"
        )
    return fn


def wait_file_write_complete(path: Path, timeout_s: int,
                             min_stable_s: float = 1.0,
                             poll_s: float = 0.1) -> float:
    """S4 终点：本轮唯一新路径的文件写入完成。

    口径（对应方案 5.1 G-code 导出时长行）：
    - 以「文件出现且句柄关闭、大小进入稳态」为完成信号；
    - 「连续 2 秒不变」仅作辅助探测（防中途停写），不作终点定义；
    - 完成后的产物解析与刀路校验（成功证据）不占用计时窗口。
    返回完成时刻（perf_counter）。
    """
    deadline = time.perf_counter() + timeout_s
    last_size, last_change = -1, time.perf_counter()
    existed = False
    while time.perf_counter() < deadline:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            last_size = -1
            time.sleep(poll_s)
            continue
        except OSError:
            time.sleep(poll_s)
            continue
        existed = True
        if size != last_size:
            last_size, last_change = size, time.perf_counter()
        stable_for = time.perf_counter() - last_change
        if size > 0 and stable_for >= min_stable_s and not _file_locked(path) and path.exists():
            # 返回最后一次写入完成的时刻（剔除 min_stable_s 稳态确认等待）
            return last_change
        time.sleep(poll_s)
    raise TimeoutError_(
        f"等待文件写入完成超时 {timeout_s}s（existed={existed}, last_size={last_size}）"
    )


def _file_locked(path: Path) -> bool:
    """Windows 下用 dwShareMode=0 独占打开探测文件是否仍被写入方持有。"""
    if sys.platform == "win32":
        from ctypes import wintypes as wt

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE,
        ]
        k32.CreateFileW.restype = wt.HANDLE
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        OPEN_EXISTING = 3
        FILE_ATTRIBUTE_NORMAL = 0x80
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        h = k32.CreateFileW(
            str(path), GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None
        )
        if h == INVALID_HANDLE_VALUE:
            return True
        k32.CloseHandle(h)
        return False
    try:
        with open(path, "ab"):
            return False
    except OSError:
        return True


def wait_process_exit(pid: int, timeout_s: int) -> float:
    """等待进程退出（退出类场景的终点信号）。"""
    p = psutil.Process(pid)
    p.wait(timeout=timeout_s)
    return time.perf_counter()


def wait_cpu_quiet(pid: int, timeout_s: int, quiet_pct: float = 10.0,
                   quiet_s: float = 3.0, interval_s: float = 0.5) -> float:
    """CPU 回落信号：自绘控件不可见时的替代终点（blackbox 走查前的临时口径）。

    进程 CPU 连续 quiet_s 秒低于 quiet_pct 视为阶段结束；仅适用于一次性动作
    （加载完成、切片结束）的粗粒度判定，正式口径以 blackbox 结论替换。
    """
    p = psutil.Process(pid)
    p.cpu_percent(interval=None)  # 预热
    deadline = time.perf_counter() + timeout_s
    quiet_since: float | None = None
    while time.perf_counter() < deadline:
        cpu = p.cpu_percent(interval=interval_s)
        if cpu < quiet_pct:
            quiet_since = quiet_since or time.perf_counter()
            if time.perf_counter() - quiet_since >= quiet_s:
                return time.perf_counter()
        else:
            quiet_since = None
    raise TimeoutError_(f"等待 CPU 回落超时 {timeout_s}s（quiet<{quiet_pct}% 持续 {quiet_s}s）")
