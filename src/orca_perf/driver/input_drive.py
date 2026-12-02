"""定速真实输入驱动（L2 帧时间测量用）。

Orca 的 3D 画布按需渲染：只有输入/状态把画布置脏才会出帧。拖动期间的帧间隔因此
受输入事件速率支配——旧实现每秒仅 12 次鼠标移动，测出来的"帧时间"其实是输入间隔。
本模块用 SendInput 以固定频率（默认 240Hz，应 ≥ 显示刷新率）注入真实鼠标事件，
并以 QueryPerformanceCounter（与 PresentMon --qpc_time、ORCA_PERF_TRACE 同一时钟）
记录注入窗口，供帧数据按时间窗对齐。注入达成率/抖动随结果返回，未达标的数据应作废。
"""
from __future__ import annotations

import ctypes
import math
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def qpc_now() -> int:
    v = ctypes.c_int64()
    kernel32.QueryPerformanceCounter(ctypes.byref(v))
    return v.value


def qpc_freq() -> int:
    v = ctypes.c_int64()
    kernel32.QueryPerformanceFrequency(ctypes.byref(v))
    return v.value


def _send(flags: int, x: int = 0, y: int = 0, data: int = 0) -> None:
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx=x, dy=y, mouseData=ctypes.c_uint32(data).value, dwFlags=flags, time=0, dwExtraInfo=0)
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise OSError(ctypes.get_last_error(), "SendInput failed (UIPI / 桌面锁定？)")


def _to_abs(x: int, y: int) -> tuple[int, int]:
    """屏幕像素 → SendInput 绝对坐标（虚拟桌面 0..65535）。"""
    vx, vy = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw, vh = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (int(round((x - vx) * 65535 / max(1, vw - 1))), int(round((y - vy) * 65535 / max(1, vh - 1))))


def move_abs(x: int, y: int) -> None:
    ax, ay = _to_abs(x, y)
    _send(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)


@dataclass
class DriveResult:
    op: str
    target_hz: float
    events: int
    qpc_start: int          # 第一个注入事件之前
    qpc_end: int            # 最后一个注入事件之后（按键松开前）
    qpc_freq: int
    achieved_hz: float
    interval_p99_ms: float  # 注入间隔 p99：远大于 1000/target_hz 说明注入本身抖动
    interval_max_ms: float

    def to_dict(self) -> dict:
        return asdict(self)


def _paced_loop(seconds: float, hz: float, step) -> tuple[int, int, int, list[float]]:
    """按 hz 定速调用 step(i, t)；1ms 系统时钟精度 + 最后 1.5ms 忙等，降低调度抖动。"""
    period = 1.0 / hz
    winmm.timeBeginPeriod(1)
    try:
        q0 = qpc_now()
        t0 = time.perf_counter()
        n = int(seconds * hz)
        stamps: list[float] = []
        for i in range(n):
            target = t0 + i * period
            while True:
                rem = target - time.perf_counter()
                if rem <= 0:
                    break
                if rem > 0.0015:
                    time.sleep(rem - 0.0012)
            step(i, i * period)
            stamps.append(time.perf_counter())
        q1 = qpc_now()
    finally:
        winmm.timeEndPeriod(1)
    gaps = sorted((b - a) * 1000.0 for a, b in zip(stamps, stamps[1:]))
    return q0, q1, n, gaps


def _result(op, hz, q0, q1, n, gaps) -> DriveResult:
    f = qpc_freq()
    dur = max(1e-9, (q1 - q0) / f)
    p99 = gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))] if gaps else 0.0
    return DriveResult(op=op, target_hz=hz, events=n, qpc_start=q0, qpc_end=q1, qpc_freq=f,
                       achieved_hz=round(n / dur, 1), interval_p99_ms=round(p99, 3),
                       interval_max_ms=round(gaps[-1], 3) if gaps else 0.0)


def drag_rotate(cx: int, cy: int, seconds: float, hz: float = 240.0,
                radius: int = 220, rps: float = 0.5) -> DriveResult:
    """左键按住绕 (cx,cy) 画圆：Orca 视口旋转。"""
    move_abs(cx + radius, cy)
    _send(MOUSEEVENTF_LEFTDOWN)
    try:
        def step(_i, t):
            a = 2 * math.pi * rps * t
            move_abs(int(cx + radius * math.cos(a)), int(cy + radius * math.sin(a)))
        q0, q1, n, gaps = _paced_loop(seconds, hz, step)
    finally:
        _send(MOUSEEVENTF_LEFTUP)
    return _result("rotate", hz, q0, q1, n, gaps)


def drag_pan(cx: int, cy: int, seconds: float, hz: float = 240.0,
             amplitude: int = 220, period_s: float = 2.0) -> DriveResult:
    """右键按住水平往返拖动：Orca 视口平移。"""
    move_abs(cx, cy)
    _send(MOUSEEVENTF_RIGHTDOWN)
    try:
        def step(_i, t):
            move_abs(int(cx + amplitude * math.sin(2 * math.pi * t / period_s)), cy)
        q0, q1, n, gaps = _paced_loop(seconds, hz, step)
    finally:
        _send(MOUSEEVENTF_RIGHTUP)
    return _result("pan", hz, q0, q1, n, gaps)


def wheel_zoom(cx: int, cy: int, seconds: float, hz: float = 240.0,
               notches_per_dir: int = 60) -> DriveResult:
    """滚轮往返缩放（每个事件一格，方向每 notches_per_dir 格翻转，避免缩到极限停帧）。

    与拖动一样须以 ≥ 刷新率的频率注入：60Hz 滚轮在 120Hz 屏上实测帧间隔恒为 16.7ms、
    超预算 100%——那是输入间隔，不是渲染能力。"""
    move_abs(cx, cy)

    def step(i, _t):
        direction = 1 if (i // notches_per_dir) % 2 == 0 else -1
        _send(MOUSEEVENTF_WHEEL, data=120 * direction)
    q0, q1, n, gaps = _paced_loop(seconds, hz, step)
    return _result("zoom", hz, q0, q1, n, gaps)


def input_desktop_name() -> str | None:
    """当前接收输入的桌面名：'Default' = 正常桌面；'Winlogon' / None = 锁屏、UAC 安全桌面或无权访问。"""
    DESKTOP_READOBJECTS, UOI_NAME = 0x0001, 2
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    h = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(256)
        need = wintypes.DWORD()
        if not user32.GetUserObjectInformationW(wintypes.HANDLE(h), UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(need)):
            return None
        return buf.value
    finally:
        user32.CloseDesktop(wintypes.HANDLE(h))


def _session_id() -> int | None:
    """当前进程的会话号（0 = 服务会话，无可交互桌面）；查询失败返回 None。"""
    sid = wintypes.DWORD()
    if ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid)):
        return sid.value
    return None


def wait_unlocked(max_wait_s: float, poll_s: float = 15.0, log=print) -> bool:
    """等输入桌面回到 Default（解锁）。返回是否已解锁；超时返回 False。

    批量采样中途锁屏（X99 实测：GameViewer 断开 / 手动锁屏）时，与其让剩余轮次全部判
    "自检未通过"，不如暂停等待解锁，超时再整批中止。"""
    import time as _t
    if _session_id() == 0:
        log("[lock] 当前进程在 Session 0（SSH / 服务），没有可交互桌面，等待解锁无意义：直接中止。"
            "请在已登录桌面会话内运行（如 schtasks /IT）")
        return False
    deadline = _t.monotonic() + max_wait_s
    warned = False
    while True:
        desk = input_desktop_name()
        if desk is not None and desk.lower() == "default":
            if warned:
                log("[lock] 已解锁，继续")
            return True
        if _t.monotonic() >= deadline:
            return False
        if not warned:
            log(f"[lock] 输入桌面为 {desk or '不可访问'}（锁屏），暂停等待解锁，最长 {max_wait_s / 60:.0f} 分钟…")
            warned = True
        _t.sleep(poll_s)


def _window_owner(x: int, y: int) -> tuple[int, str, str]:
    """(pid, 顶层窗口类名, 标题) —— 屏幕点 (x,y) 下实际接收鼠标的窗口。"""
    user32.WindowFromPoint.restype = wintypes.HWND
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not h:
        return 0, "", ""
    root = user32.GetAncestor(wintypes.HWND(h), 2) or h       # GA_ROOT
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(root), ctypes.byref(pid))
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(wintypes.HWND(root), cls, 128)
    title = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(wintypes.HWND(root), title, 256)
    return pid.value, cls.value, title.value


def check_input_target(pid: int, points: list[tuple[int, int]]) -> str:
    """注入前置检查：桌面未锁定、每个落点下的窗口都属于被测进程。返回空串 = 通过，否则为失败原因。

    实测坑（X99）：锁屏时 Ctrl+I 对话框永不出现；计划任务的 cmd 控制台弹在屏幕中央挡住画布，
    拖动全落在控制台上、Orca 不出帧——两者都会产出"看似成功"的空数据，必须在注入前拦下。"""
    desk = input_desktop_name()
    if desk is None or desk.lower() != "default":
        return f"输入桌面不可用（{desk or '无法打开'}）：机器处于锁屏/安全桌面，先解锁到桌面再测"
    for x, y in points:
        wpid, cls, title = _window_owner(x, y)
        if wpid != pid:
            return (f"注入点 ({x},{y}) 被其他窗口遮挡：pid={wpid} class={cls} title={title[:40]!r}"
                    "（计划任务请用 'cmd /c start /min ...' 启动，或把遮挡窗口移开）")
    return ""


def rotate_points(cx: int, cy: int, radius: int = 220, n: int = 8) -> list[tuple[int, int]]:
    """drag_rotate 轨迹上的采样点（含起点）。"""
    return [(cx, cy)] + [(int(cx + radius * math.cos(2 * math.pi * k / n)),
                          int(cy + radius * math.sin(2 * math.pi * k / n))) for k in range(n)]


def refresh_rate_for_window(hwnd: int) -> int | None:
    """窗口所在显示器的当前刷新率（Hz）；帧预算按它计算。"""

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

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
    try:
        mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return None
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not user32.EnumDisplaySettingsW(mi.szDevice, -1, ctypes.byref(dm)):  # ENUM_CURRENT_SETTINGS
            return None
        return int(dm.dmDisplayFrequency) or None
    except Exception:
        return None
