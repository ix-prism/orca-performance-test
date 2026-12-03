"""纯 Win32 GUI 驱动（S2 打开工程 / S3 切片单盘 / S4 导出 G-code）—— 引擎与批量脚本共用。

来源：scripts/run_gui_baseline_100.py 在真机（含隔离桌面、X99 150% 缩放）上验证过的实现，
合并进引擎后两套驱动只保留这一份：
- 动作全部走窗口消息（PostMessage / SendMessage 到控件 HWND），不依赖前台焦点与屏幕坐标；
- 计时终点全部是控件状态（窗口标题 / 进度窗是否存在 / 按钮 IsWindowEnabled 翻转），零 OCR；
  OCR 只在两处兜底：定位顶栏「文件」菜单坐标（只做一次并缓存）、读取自绘对话框正文（判错误早停）；
- 弹窗统一处理：恢复 / 放弃或保留更改 / 自定义预设 / 配置迁移信息框 / 内存预警自动确认，
  读到错误类正文（读取失败、切片失败、内存不足…）立即早停并返回原文。

对外三个步骤函数返回 dict（t_start / t_end 为 perf_counter，evidence 为终点信号），
计时窗口与原引擎一致：S2 = 点「打开」→ 加载完成；S3 = 点「切片单盘」→「打印/导出」按钮可用；
S4 = 点「保存」→ 产物写入完成（由调用方用 signals.wait_file_write_complete 判定）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from pathlib import Path
from typing import Any, Sequence

u32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.PostMessageW.restype = wt.BOOL
u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.SendMessageW.restype = wt.LPARAM
u32.IsWindow.argtypes = [wt.HWND]
u32.IsWindow.restype = wt.BOOL
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.IsWindowVisible.restype = wt.BOOL
u32.IsWindowEnabled.argtypes = [wt.HWND]
u32.IsWindowEnabled.restype = wt.BOOL
u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.GetWindowRect.restype = wt.BOOL
u32.GetWindowDC.argtypes = [wt.HWND]
u32.GetWindowDC.restype = wt.HDC
u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
u32.ReleaseDC.restype = ctypes.c_int
u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
u32.PrintWindow.restype = wt.BOOL
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.GetWindowThreadProcessId.restype = wt.DWORD
u32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
u32.FindWindowW.restype = wt.HWND
u32.IsZoomed.argtypes = [wt.HWND]
u32.IsZoomed.restype = wt.BOOL
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.ShowWindow.restype = wt.BOOL
u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u32.SetCursorPos.restype = wt.BOOL
u32.GetDlgCtrlID.argtypes = [wt.HWND]
u32.GetDlgCtrlID.restype = ctypes.c_int
u32.GetMenu.argtypes = [wt.HWND]
u32.GetMenu.restype = wt.HMENU
u32.GetMenuItemCount.argtypes = [wt.HMENU]
u32.GetMenuItemCount.restype = ctypes.c_int
u32.GetMenuStringW.argtypes = [wt.HMENU, wt.UINT, wt.LPWSTR, ctypes.c_int, wt.UINT]
u32.GetMenuStringW.restype = ctypes.c_int
u32.GetMenuState.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
u32.GetMenuState.restype = wt.UINT
u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
u32.EnumWindows.restype = wt.BOOL
u32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
u32.EnumChildWindows.restype = wt.BOOL
u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u32.GetClassNameW.restype = ctypes.c_int
u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u32.GetWindowTextW.restype = ctypes.c_int
u32.GetWindowTextLengthW.argtypes = [wt.HWND]
u32.GetWindowTextLengthW.restype = ctypes.c_int
u32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
u32.ClientToScreen.restype = wt.BOOL
if hasattr(u32, "GetDpiForWindow"):
    u32.GetDpiForWindow.argtypes = [wt.HWND]
    u32.GetDpiForWindow.restype = wt.UINT
SW_MAXIMIZE = 3
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, wt.LPVOID, ctypes.c_void_p, wt.UINT]
gdi32.GetDIBits.restype = ctypes.c_int

WM_CLOSE, WM_COMMAND = 0x0010, 0x0111
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_KEYDOWN, WM_KEYUP, WM_CANCELMODE = 0x0100, 0x0101, 0x001F
MK_LBUTTON, MK_RBUTTON = 0x0001, 0x0002
VK_RETURN, VK_ESCAPE, VK_DOWN = 0x0D, 0x1B, 0x28

MN_GETHMENU = 0x01E1
MF_BYPOSITION = 0x0400
MF_GRAYED = 0x0001
MF_DISABLED = 0x0002
MIIM_ID = 0x00000002
MIIM_SUBMENU = 0x00000004

# wxMSW DialogButtons / standard IDs (Dialogs/Widgets/DialogButtons.hpp)
WXID_OK = 5100
WXID_CANCEL = 5101
WXID_APPLY = 5102
WXID_YES = 5103
WXID_NO = 5104

SLICE_PLATE_LABELS = ("切片单盘", "Slice plate")
SLICE_ALL_LABELS = ("切片所有盘", "Slice all")
ALL_SLICE_LABELS = SLICE_PLATE_LABELS + SLICE_ALL_LABELS
ACTION_LABELS = ("打印", "导出G-code文件", "Print plate", "Export G-code file", "Export G-code")
EXPORT_GCODE_LABELS = ("导出G-code文件", "Export G-code file", "Export G-code")


class _MENUITEMINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("fMask", wt.UINT),
        ("fType", wt.UINT),
        ("fState", wt.UINT),
        ("wID", wt.UINT),
        ("hSubMenu", ctypes.c_void_p),
        ("hbmpChecked", ctypes.c_void_p),
        ("hbmpUnchecked", ctypes.c_void_p),
        ("dwItemData", ctypes.c_void_p),
        ("dwTypeData", ctypes.c_void_p),
        ("cch", wt.UINT),
        ("hbmpItem", ctypes.c_void_p),
    ]


u32.GetMenuItemInfoW.argtypes = [wt.HMENU, wt.UINT, wt.BOOL, ctypes.POINTER(_MENUITEMINFO)]
u32.GetMenuItemInfoW.restype = wt.BOOL

ERROR_KEYWORDS = (
    "couldn't be read", "because it's empty", "unable to", "cannot ", "corrupt", "not valid",
    "unsupported", "failed to", "fatal", "out of memory",
    "无法读取", "无法打开", "无法加载", "加载失败", "读取失败", "切片失败", "导出失败", "文件已损坏",
    "为空", "内存不足", "异常", "错误",
)
PROGRESS_TITLE_WORDS = ("载入", "加载", "Loading")


class GuiStepError(RuntimeError):
    """某一步失败；stage 标明阶段（S2_load / S3_precheck / S3_slice / S4_export / S4_gcode_check）。"""

    def __init__(self, stage: str, msg: str, dialogs: list[str] | None = None):
        super().__init__(msg)
        self.stage = stage
        self.dialogs = dialogs or []


# ------------------------------------------------------------------ 低层：窗口枚举 / 消息点击 / 截图

def safe_windows(conn) -> list[Any]:
    try:
        return conn.windows()
    except Exception:
        return []


def safe_descendants(w) -> list[Any]:
    try:
        return w.descendants()
    except Exception:
        return []


def _lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def send_click(hwnd: int, x: int, y: int) -> None:
    lp = _lparam(x, y)
    u32.SendMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.03)
    u32.SendMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.05)
    u32.SendMessageW(hwnd, WM_LBUTTONUP, 0, lp)


def post_click(hwnd: int, x: int, y: int) -> None:
    lp = _lparam(x, y)
    u32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.03)
    u32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.05)
    u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)


def _send_timeout(hwnd: int, msg: int, wp: int, lp: int, timeout_ms: int = 3000) -> bool:
    """SendMessageTimeout：同步投递但不会被目标线程里的嵌套模态框（如路径错误提示）无限卡住。"""
    res = ctypes.c_size_t(0)
    return bool(u32.SendMessageTimeoutW(wt.HWND(hwnd), msg, wt.WPARAM(wp), wt.LPARAM(lp),
                                        0x0002, timeout_ms, ctypes.byref(res)))   # SMTO_ABORTIFHUNG


def press_dialog_button(dlg, btn, settle_s: float = 2.0) -> tuple[float, str]:
    """点系统文件对话框（#32770）里的按钮（打开 / 保存），返回 (点击时刻, 方式)。

    实测 2026-12-02 X99（v2.4.2，150%）：PostMessage 投递的按下/抬起对「打开」按钮不生效，对话框不关；
    SendMessage 同步投递立即生效。先 SendMessage 鼠标消息；settle_s 内对话框仍在且未被提示框
    挡住（对话框仍可用）时补一次 BM_CLICK，计时起点改为这次真正生效的点击。"""
    cx, cy = _center(btn)
    lp = _lparam(cx, cy)
    t0 = time.perf_counter()
    _send_timeout(btn.handle, WM_MOUSEMOVE, 0, lp)
    _send_timeout(btn.handle, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    _send_timeout(btn.handle, WM_LBUTTONUP, 0, lp)
    dl = time.perf_counter() + settle_s
    while time.perf_counter() < dl:
        if not u32.IsWindow(dlg.handle) or not u32.IsWindowVisible(dlg.handle):
            return t0, "send_click"
        time.sleep(0.05)
    if not u32.IsWindowEnabled(dlg.handle):       # 被提示框（路径无效 / 覆盖确认）挡住：交给弹窗扫描
        return t0, "send_click"
    t0 = time.perf_counter()
    _send_timeout(btn.handle, 0x00F5, 0, 0)       # BM_CLICK
    return t0, "bm_click_retry"


def _center(ctrl) -> tuple[int, int]:
    r = ctrl.rectangle()
    return max(1, (r.right - r.left) // 2), max(1, (r.bottom - r.top) // 2)


def send_click_center(ctrl) -> None:
    send_click(ctrl.handle, *_center(ctrl))


def post_click_center(ctrl) -> None:
    post_click(ctrl.handle, *_center(ctrl))


def click(ctrl) -> None:
    """控件点击：先 BM_CLICK 式 click()，失败退回 PostMessage 鼠标消息（不需要前台）。"""
    try:
        ctrl.click()
    except Exception:
        post_click_center(ctrl)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def grab_hwnd(hwnd: int):
    """PrintWindow 截取单个窗口（被遮挡 / 非前台 / 锁屏隔离桌面也能取到内容）。"""
    from PIL import Image

    rect = wt.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    hdc_win = u32.GetWindowDC(hwnd)
    if not hdc_win:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        u32.PrintWindow(hwnd, hdc_mem, 2)  # PW_RENDERFULLCONTENT
        bmi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        u32.ReleaseDC(hwnd, hdc_win)


def ocr_image(img) -> list[tuple[str, tuple[int, int, int, int]]]:
    import winocr

    res = winocr.recognize_pil_sync(img.convert("RGB"), lang="zh-Hans-CN")
    out = []
    for line in res.get("lines", []):
        t = (line.get("text") or "").strip()
        ws = [w for w in line.get("words", []) if w.get("text")]
        if not t or not ws:
            continue
        rs = [w["bounding_rect"] for w in ws]
        out.append((t, (int(min(r["x"] for r in rs)), int(min(r["y"] for r in rs)),
                        int(max(r["x"] + r["width"] for r in rs)), int(max(r["y"] + r["height"] for r in rs)))))
    return out


# ------------------------------------------------------------------ 控件定位

def find_main_window(conn):
    for w in safe_windows(conn):
        try:
            t = w.window_text() or ""
            if w.class_name() == "wxWindowNR" and ("- Snapmaker Orca" in t or t.endswith("Snapmaker Orca")):
                return w
        except Exception:
            continue
    return None


def find_ctrl(main_w, exact_text: str | Sequence[str]):
    targets = (exact_text,) if isinstance(exact_text, str) else tuple(exact_text)
    for c in safe_descendants(main_w):
        try:
            if (c.window_text() or "").strip() in targets:
                return c
        except Exception:
            continue
    return None


def _find_split_and_opt(main_w, labels: Sequence[str]):
    action = None
    for c in safe_descendants(main_w):
        try:
            if c.class_name() == "wxWindowNR" and (c.window_text() or "").strip() in labels \
                    and c.is_visible():
                action = c
                break
        except Exception:
            continue
    if action is None:
        return None, None
    pr = action.rectangle()
    for c in safe_descendants(main_w):
        try:
            if c.handle == action.handle or c.class_name() != "wxWindowNR":
                continue
            r = c.rectangle()
            if abs(r.top - pr.top) <= 6 and abs(r.bottom - pr.bottom) <= 6 and 0 <= (pr.left - r.right) <= 25:
                return action, c
        except Exception:
            continue
    return action, None


def find_action_and_opt(main_w):
    """工具栏 split button：主按钮（「打印」或「导出G-code文件」）+ 其左侧紧邻的下拉小按钮。"""
    return _find_split_and_opt(main_w, ACTION_LABELS)


def find_slice_and_opt(main_w):
    """工具栏切片 split button：主按钮（「切片单盘」或「切片所有盘」）+ 左侧下拉小按钮。"""
    return _find_split_and_opt(main_w, ALL_SLICE_LABELS)


def read_effective_presets(main_w) -> tuple[str, str]:
    """(打印机, 工艺) —— 读左侧面板下拉控件文本（自绘控件的 window_text）。"""
    printer = process = ""
    for c in safe_descendants(main_w):
        try:
            if c.class_name() != "wxWindowNR":
                continue
            t = (c.window_text() or "").strip()
            if not t or len(t) >= 120:
                continue
            if not printer and (t.startswith("Snapmaker U1") or t.startswith("Snapmaker test")
                                or (t.startswith("Bambu Lab") and ("nozzle" in t or "(" in t))):
                printer = t
            elif not process and (("@" in t and "mm" in t) or (t.lstrip("* ").startswith("0.") and "mm" in t)):
                process = t
        except Exception:
            continue
    return printer, process


# ------------------------------------------------------------------ 弹窗

def click_dialog_btn(dlg, accept_words: tuple[str, ...]) -> str | None:
    for c in safe_descendants(dlg):
        try:
            txt = (c.window_text() or "").strip()
            clean = txt.replace("(&Y)", "").replace("(&N)", "").replace("(&O)", "").strip()
            if txt in accept_words or clean in accept_words:
                cls = ""
                try:
                    cls = c.class_name()
                except Exception:
                    pass
                if cls == "wxWindowNR":
                    try:
                        send_click_center(c)
                    except Exception:
                        post_click_center(c)
                else:
                    click(c)
                return txt
        except Exception:
            continue
    return None


def _enum_child_hwnds(parent_hwnd: int) -> list[int]:
    out: list[int] = []

    @WNDENUMPROC
    def _cb(hwnd, _lp):
        out.append(int(hwnd))
        return True

    try:
        u32.EnumChildWindows(wt.HWND(parent_hwnd), _cb, 0)
    except Exception:
        return []
    return out


def _hwnd_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rc = wt.RECT()
    if u32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rc)):
        return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
    return None


def _hwnd_text(hwnd: int) -> str:
    n = int(u32.GetWindowTextLengthW(wt.HWND(hwnd)) or 0)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    u32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
    return buf.value


def click_wx_dialog_button(
    dlg,
    std_id: int = WXID_OK,
    fallback_labels: tuple[str, ...] = ("确认", "确定", "OK"),
    verify_closed_s: float = 2.0,
) -> tuple[bool, str]:
    """点击 wxDialog / DialogButtons 自绘按钮（Widgets/Button，类名 wxWindowNR）。

    依据 Snapmaker Orca 源码 `Widgets/DialogButtons.hpp` 与 `Widgets/Button.cpp`：
    - `wxID_OK=5100, wxID_CANCEL=5101, wxID_APPLY=5102, wxID_YES=5103, wxID_NO=5104`
      直接通过 `GetDlgCtrlID(child_hwnd)` 定位，与界面语言（zh_CN/en_US）无关；
    - 自绘 `Button` 不处理 `BM_CLICK`，但对本控件 `HWND` 的 `WM_LBUTTONDOWN`+`WM_LBUTTONUP`
      （客户区中心）和 `WM_KEYDOWN(VK_RETURN)` 均会触发 `sendButtonEvent()`。
    """
    dlg_hwnd = int(dlg if isinstance(dlg, int) else dlg.handle)

    def _is_closed() -> bool:
        return (not bool(u32.IsWindow(wt.HWND(dlg_hwnd)))) or (not bool(u32.IsWindowVisible(wt.HWND(dlg_hwnd))))

    def _wait_closed(limit_s: float) -> bool:
        dl = time.perf_counter() + max(0.0, limit_s)
        while time.perf_counter() < dl:
            if _is_closed():
                return True
            time.sleep(0.05)
        return _is_closed()

    btn_hwnd: int | None = None
    btn_rect: tuple[int, int, int, int] | None = None
    match_kind = ""

    children = _enum_child_hwnds(dlg_hwnd)
    for ch in children:
        try:
            cid = int(u32.GetDlgCtrlID(wt.HWND(ch)))
        except Exception:
            cid = 0
        if cid == std_id:
            if bool(u32.IsWindowVisible(wt.HWND(ch))) or btn_hwnd is None:
                btn_hwnd = ch
                btn_rect = _hwnd_rect(ch)
                match_kind = f"wx_ctrl_id_{std_id}"
                if bool(u32.IsWindowVisible(wt.HWND(ch))):
                    break

    if btn_hwnd is None and not isinstance(dlg, int):
        for c in safe_descendants(dlg):
            try:
                cid = 0
                try:
                    cid = int(u32.GetDlgCtrlID(wt.HWND(c.handle)))
                except Exception:
                    pass
                txt = (c.window_text() or "").strip()
                clean = txt.replace("(&Y)", "").replace("(&N)", "").replace("(&O)", "").strip()
                if cid == std_id or txt in fallback_labels or clean in fallback_labels:
                    btn_hwnd = int(c.handle)
                    r = c.rectangle()
                    btn_rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
                    match_kind = f"wx_ctrl_id_{std_id}" if cid == std_id else "wx_label"
                    break
            except Exception:
                continue

    if btn_hwnd is None:
        for ch in children:
            txt = _hwnd_text(ch).strip()
            clean = txt.replace("(&Y)", "").replace("(&N)", "").replace("(&O)", "").strip()
            if txt in fallback_labels or clean in fallback_labels:
                btn_hwnd = ch
                btn_rect = _hwnd_rect(ch)
                match_kind = "wx_label"
                break

    if btn_hwnd is not None:
        cx, cy = (max(1, (btn_rect[2] - btn_rect[0]) // 2), max(1, (btn_rect[3] - btn_rect[1]) // 2)) if btn_rect else (20, 12)
        lp = _lparam(cx, cy)
        _send_timeout(btn_hwnd, WM_MOUSEMOVE, 0, lp, timeout_ms=800)
        _send_timeout(btn_hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp, timeout_ms=1500)
        _send_timeout(btn_hwnd, WM_LBUTTONUP, 0, lp, timeout_ms=1500)
        if _wait_closed(verify_closed_s):
            return True, f"{match_kind}_lclick"

        _send_timeout(btn_hwnd, WM_KEYDOWN, VK_RETURN, 1, timeout_ms=1200)
        _send_timeout(btn_hwnd, WM_KEYUP, VK_RETURN, 0xC0000001, timeout_ms=1200)
        if _wait_closed(min(1.0, verify_closed_s)):
            return True, f"{match_kind}_vk_return"

    if std_id:
        _send_timeout(dlg_hwnd, WM_COMMAND, std_id, 0, timeout_ms=1500)
        if _wait_closed(min(1.0, verify_closed_s)):
            return True, f"wm_command_{std_id}"

    return _is_closed(), f"{match_kind or 'not_found'}_unclosed"


def read_dialog_body(w) -> str:
    texts = []
    for c in safe_descendants(w):
        try:
            t = (c.window_text() or "").strip()
            if t and t not in ("确定", "确认", "取消", "是", "否", "OK", "Cancel", "Yes", "No"):
                texts.append(t)
        except Exception:
            continue
    body = " | ".join(dict.fromkeys(texts))
    if len(body) < 8:                      # 正文在自绘 htmlWindow 里：PrintWindow + OCR 兜底
        try:
            im = grab_hwnd(w.handle)
            if im is not None:
                lines = [t.strip() for t, _ in ocr_image(im) if t.strip()]
                if lines:
                    body = (body + " | " if body else "") + " ".join(lines)
        except Exception:
            pass
    return body[:320]


def scan_dialogs(conn, log: list[str], ignore_titles: tuple[str, ...] = ()) -> str | None:
    """处理已知确认框；遇到错误类弹窗返回「标题: 正文」（调用方据此早停），否则 None。"""
    for w in safe_windows(conn):
        try:
            if not w.is_visible():
                continue
            title = (w.window_text() or "").strip()
            cls = w.class_name()
            if cls == "wxWindowNR" and ("- Snapmaker Orca" in title or title.endswith("Snapmaker Orca")
                                        or title in ("panel", "")):
                continue
            if any(ig in title for ig in ignore_titles) or any(k in title for k in PROGRESS_TITLE_WORDS):
                continue
            if "恢复" in title:
                if (b := click_dialog_btn(w, ("否", "No", "不恢复"))):
                    log.append(f"{title}->{b}")
                continue
            if "内存占用预警" in title or "Memory" in title:
                b = click_dialog_btn(w, ("继续", "继续切片", "忽略", "知道了", "确定", "确认", "OK", "Continue",
                                         "Ignore"))
                if not b:
                    try:
                        im = grab_hwnd(w.handle)
                        if im is not None:
                            for text, box in ocr_image(im):
                                t_clean = text.strip().replace(" ", "")
                                if any(k in t_clean for k in ("继续切片", "继续", "忽略", "确定", "确认", "OK", "Continue")):
                                    post_click(w.handle, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
                                    b = f"ocr:{text.strip()}"
                                    break
                    except Exception:
                        pass
                if not b:
                    # 不能按回车：Orca 该框为 wxYES_NO | wxNO_DEFAULT，回车 = 「否，停止」会终止切片。
                    # 直接发「是」：TaskDialog 用 TDM_CLICK_BUTTON，普通 MessageBox 用 WM_COMMAND。
                    IDYES = 6
                    u32.PostMessageW(w.handle, 0x0400 + 102, IDYES, 0)   # TDM_CLICK_BUTTON
                    u32.PostMessageW(w.handle, 0x0111, IDYES, 0)         # WM_COMMAND
                    b = "idyes"
                log.append(f"{title}->{b}")
                continue
            if "放弃或保留" in title or "Discard" in title:
                if (b := click_dialog_btn(w, ("放弃", "Discard", "否"))):
                    log.append(f"{title}->{b}")
                continue
            if "自定义的预设" in title:
                if (b := click_dialog_btn(w, ("确认", "确定", "OK"))):
                    log.append(f"{title}->{b}")
                continue
            if "Snapmaker Orca 信息" in title:
                body = read_dialog_body(w)
                if any(kw in body.lower() for kw in ERROR_KEYWORDS):
                    click_dialog_btn(w, ("确认", "确定", "OK", "是"))
                    return f"{title}: {body}"
                if (b := click_dialog_btn(w, ("确认", "确定", "OK"))):
                    log.append(f"{title}->{b}")
                continue
            body = read_dialog_body(w)
            low = (title + " " + body).lower()
            if cls == "#32770" or any(kw in low for kw in ERROR_KEYWORDS) or "错误" in title or "Error" in title:
                if not title and not body:
                    continue
                if any(kw in low for kw in ERROR_KEYWORDS) or any(k in title.lower() for k in ("error", "错误", "失败", "警告")):
                    click_dialog_btn(w, ("确定", "确认", "OK", "是", "关闭"))
                    return f"{title or cls}: {body}"
                if (b := click_dialog_btn(w, ("继续", "知道了", "忽略", "确认", "确定", "OK", "是", "放弃", "否",
                                              "Continue", "Ignore", "关闭"))):
                    log.append(f"{title or cls}->{b}")
        except Exception:
            continue
    return None


def has_progress_window(conn) -> bool:
    for w in safe_windows(conn):
        try:
            if w.is_visible() and any(k in (w.window_text() or "") for k in PROGRESS_TITLE_WORDS):
                return True
        except Exception:
            continue
    return False


# ------------------------------------------------------------------ 顶栏原生弹出菜单 (#32768 + MN_GETHMENU + WM_COMMAND)

_FILE_MENU_XY: list[tuple[int, int]] = []          # 兼容保留
_TOPBAR_OFFSET_CACHE: dict[str, int] = {}          # DPI 归一化前或实际 x 偏移缓存：menu_kind -> sx_off
_MENU_BROKEN: list[bool] = []                      # 菜单路径失败过一次 → 本进程直接走快捷键兜底

_TOPBAR_MENU_SPECS: dict[str, dict[str, Any]] = {
    "file": {
        "offsets": (44, 32, 56, 20),
        "markers": ("打开项目", "open project", "项目另存为", "save project", "导出", "export"),
        "ocr_keywords": ("文件", "file"),
    },
    "dropdown": {
        "offsets": (84, 96, 74, 110),
        "markers": ("偏好设置", "preferences", "帮助", "help", "编辑", "edit"),
        "ocr_keywords": (),
    },
    "calibration": {
        "offsets": (275, 250, 300, 225, 325),
        "markers": ("温度", "temperature", "压力提前", "pressure", "流量", "flow", "vfa"),
        "ocr_keywords": ("校准", "calibration"),
    },
}


def _is_system_overlay(w) -> bool:
    """过滤同进程下 Windows 输入指示/IME 覆盖窗，避免被误识别为对话框。"""
    try:
        cls = (w.class_name() or "").strip()
        title = (w.window_text() or "").strip()
    except Exception:
        return False
    return cls.startswith("UAC_") or cls in ("MSCTFIME UI", "IME") or title == "UAC Input Indicator"


def _dpi_scale(hwnd: int) -> float:
    try:
        if hasattr(u32, "GetDpiForWindow"):
            dpi = int(u32.GetDpiForWindow(wt.HWND(hwnd)) or 96)
            return max(1.0, dpi / 96.0)
    except Exception:
        pass
    return 1.0


def enum_menu_windows(pid: int) -> list[tuple[tuple[int, int, int, int], int]]:
    """枚举当前进程可见的原生弹出菜单窗口（#32768）。"""
    out: list[tuple[tuple[int, int, int, int], int]] = []

    @WNDENUMPROC
    def _cb(hwnd, _lp):
        try:
            if not u32.IsWindowVisible(wt.HWND(hwnd)):
                return True
            wpid = wt.DWORD(0)
            u32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(wpid))
            if int(wpid.value) != int(pid):
                return True
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(wt.HWND(hwnd), cls, 64)
            if cls.value != "#32768":
                return True
            rc = wt.RECT()
            u32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rc))
            out.append(((int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)), int(hwnd)))
        except Exception:
            pass
        return True

    try:
        u32.EnumWindows(_cb, 0)
    except Exception:
        return []
    return out


def close_menu_windows(pid: int, park_xy: tuple[int, int] | None = None) -> None:
    """关闭仍停留的 #32768 弹出菜单；若传入 park_xy，先将物理光标移离顶栏以防 OnMenuClose 置 skip 标志。"""
    if park_xy is not None:
        try:
            u32.SetCursorPos(int(park_xy[0]), int(park_xy[1]))
            time.sleep(0.02)
        except Exception:
            pass
    for _rect, hwnd in enum_menu_windows(pid):
        _send_timeout(hwnd, WM_CANCELMODE, 0, 0, timeout_ms=400)
        try:
            u32.PostMessageW(wt.HWND(hwnd), WM_KEYDOWN, VK_ESCAPE, 0)
        except Exception:
            pass


def get_menu_hmenu(menu_hwnd: int) -> int:
    """读取 #32768 弹出菜单背后的 Win32 HMENU（MN_GETHMENU）。"""
    h = int(u32.SendMessageW(wt.HWND(menu_hwnd), MN_GETHMENU, 0, 0) or 0)
    if not h:
        h = int(u32.GetMenu(wt.HWND(menu_hwnd)) or 0)
    return h


def _norm_menu_label(label: str) -> str:
    head = (label or "").split("\t", 1)[0]
    head = head.replace("&", "").replace("...", "").replace("…", "")
    return " ".join(head.strip().lower().split())


def read_menu_tree(hmenu: int, max_depth: int = 6) -> list[dict[str, Any]]:
    """递归读取 HMENU 及所有子菜单条目（含 wxNewId 分配的 wID 与禁用状态），无需展开子菜单。"""
    if not hmenu or max_depth <= 0:
        return []
    n = int(u32.GetMenuItemCount(wt.HMENU(hmenu)))
    if n <= 0:
        return []
    items: list[dict[str, Any]] = []
    for i in range(n):
        buf = ctypes.create_unicode_buffer(256)
        ln = int(u32.GetMenuStringW(wt.HMENU(hmenu), i, buf, 256, MF_BYPOSITION) or 0)
        raw = buf.value[:ln] if ln > 0 else buf.value
        state = int(u32.GetMenuState(wt.HMENU(hmenu), i, MF_BYPOSITION) or 0)
        info = _MENUITEMINFO()
        info.cbSize = ctypes.sizeof(_MENUITEMINFO)
        info.fMask = MIIM_ID | MIIM_SUBMENU
        ok = bool(u32.GetMenuItemInfoW(wt.HMENU(hmenu), i, True, ctypes.byref(info)))
        w_id = int(info.wID) if ok else 0
        sub_h = int(info.hSubMenu or 0) if ok else 0
        items.append({
            "index": i,
            "raw_label": raw,
            "label": _norm_menu_label(raw),
            "wID": w_id,
            "state": state,
            "disabled": bool(state & (MF_GRAYED | MF_DISABLED)),
            "hmenu": int(hmenu),
            "submenu": read_menu_tree(sub_h, max_depth=max_depth - 1) if sub_h else [],
        })
    return items


def _label_matches(clean_label: str, aliases: Sequence[str]) -> bool:
    if not clean_label:
        return False
    for a in aliases:
        na = _norm_menu_label(a)
        if na and na in clean_label:
            return True
    return False


def find_menu_item_id(
    tree: list[dict[str, Any]],
    path_candidates: Sequence[Sequence[str]],
    allow_disabled: bool = False,
) -> tuple[int, str] | None:
    """按多级中英别名路径在 read_menu_tree 结果中查找目标项，返回 (wID, raw_label)。"""
    if not tree or not path_candidates:
        return None
    head_aliases = path_candidates[0]
    rest = path_candidates[1:]
    for it in tree:
        if _label_matches(it.get("label", ""), head_aliases):
            if rest:
                hit = find_menu_item_id(it.get("submenu") or [], rest, allow_disabled=allow_disabled)
                if hit is not None:
                    return hit
            else:
                if (allow_disabled or not it.get("disabled")) and it.get("wID"):
                    return int(it["wID"]), str(it.get("raw_label") or it.get("label") or "")
    # 单层路径在顶层未命中时递归下钻子菜单
    if len(path_candidates) == 1:
        for it in tree:
            sub = it.get("submenu") or []
            if sub:
                hit = find_menu_item_id(sub, path_candidates, allow_disabled=allow_disabled)
                if hit is not None:
                    return hit
    return None


def find_topbar_hwnd(main_w) -> tuple[int, tuple[int, int, int, int]] | None:
    """定位 BBLTopbar 子窗口，过滤已滚出主框上缘之外的左侧面板行控件。"""
    if main_w is None:
        return None
    try:
        mr = main_w.rectangle()
        ftop, _fleft = int(mr.top), int(mr.left)
    except Exception:
        frc = _hwnd_rect(int(main_w.handle))
        if not frc:
            return None
        ftop = frc[1]
    scale = _dpi_scale(int(main_w.handle))
    max_bottom = ftop + int(120 * scale)
    max_h = int(80 * scale)
    best_ctrl: tuple[int, int, tuple[int, int, int, int]] | None = None
    best_wide: tuple[int, int, tuple[int, int, int, int]] | None = None
    for c in safe_descendants(main_w):
        try:
            if not c.is_visible():
                continue
            r = c.rectangle()
            w = int(r.right - r.left)
            h = int(r.bottom - r.top)
            if r.top < ftop or r.bottom > max_bottom or w < 400 or h <= 0 or h > max_h:
                continue
            rect_t = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            if (c.window_text() or "").strip() == "control":
                if best_ctrl is None or r.top < best_ctrl[0]:
                    best_ctrl = (int(r.top), int(c.handle), rect_t)
            elif best_wide is None or r.top < best_wide[0]:
                best_wide = (int(r.top), int(c.handle), rect_t)
        except Exception:
            continue
    chosen = best_ctrl or best_wide
    return (chosen[1], chosen[2]) if chosen else None


def _tree_has_markers(tree: list[dict[str, Any]], markers: Sequence[str]) -> bool:
    for it in tree:
        lbl = it.get("label", "")
        if any(m in lbl for m in markers):
            return True
        if _tree_has_markers(it.get("submenu") or [], markers):
            return True
    return False


def _wait_menu_window(pid: int, timeout_s: float = 0.6) -> int:
    dl = time.perf_counter() + timeout_s
    while time.perf_counter() < dl:
        found = enum_menu_windows(pid)
        if found:
            return int(found[-1][1])
        time.sleep(0.04)
    return 0


def open_topbar_menu(main_w, pid: int, menu_kind: str, timeout_s: float = 2.0) -> tuple[int, int, list[dict[str, Any]]]:
    """用 SetCursorPos + 非阻塞消息点击打开 BBLTopbar 原生菜单并读取 HMENU 树。

    依据 `BBLTopbar.cpp:618-625`：`OnMouseLeftDown` 调用 `::wxGetMousePosition()` 命中工具，
    必须在发送 `WM_LBUTTONDOWN/UP` 前将物理光标移至工具上，否则被当成标题栏拖拽。
    """
    spec = _TOPBAR_MENU_SPECS.get(menu_kind)
    if spec is None:
        raise GuiStepError("TOPBAR_MENU", f"未知顶栏菜单类型: {menu_kind!r}")
    tb = find_topbar_hwnd(main_w)
    if tb is None:
        raise GuiStepError("TOPBAR_MENU", "未定位到 BBLTopbar 子窗口")
    tb_hwnd, tb_rect = tb
    scale = _dpi_scale(int(main_w.handle))
    tb_w = max(1, tb_rect[2] - tb_rect[0])
    tb_h = max(1, tb_rect[3] - tb_rect[1])
    cy = tb_h // 2
    sy = tb_rect[1] + cy

    cand_offsets: list[int] = []
    if menu_kind in _TOPBAR_OFFSET_CACHE:
        cand_offsets.append(_TOPBAR_OFFSET_CACHE[menu_kind])
    for base_off in spec["offsets"]:
        sx_off = int(round(base_off * scale))
        if sx_off not in cand_offsets and sx_off < tb_w:
            cand_offsets.append(sx_off)

    # 若预设偏移都没命中，用 OCR 在 topbar 内补找按钮 x 坐标
    def _try_ocr_offset() -> int | None:
        kws = spec.get("ocr_keywords") or ()
        if not kws:
            return None
        try:
            im = grab_hwnd(tb_hwnd)
            if im is None:
                return None
            for t, box in ocr_image(im):
                norm = t.strip().lower().replace(" ", "")
                if any(k in norm for k in kws):
                    return max(4, (box[0] + box[2]) // 2)
        except Exception:
            pass
        return None

    def _probe_once(sx_off: int) -> tuple[int, int, list[dict[str, Any]]] | None:
        sx = tb_rect[0] + sx_off
        park_y = tb_rect[3] + 24
        close_menu_windows(pid, park_xy=(sx, park_y))
        u32.SetCursorPos(int(sx), int(sy))
        time.sleep(0.05)
        for _click_try in range(2):  # 二次点击清除 BBLTopbar::OnMenuClose 可能遗留的 m_skip_popup_* 标志
            post_click(tb_hwnd, sx_off, cy)
            menu_hwnd = _wait_menu_window(pid, timeout_s=min(0.8, timeout_s))
            if menu_hwnd:
                hmenu = get_menu_hmenu(menu_hwnd)
                tree = read_menu_tree(hmenu)
                if _tree_has_markers(tree, spec["markers"]):
                    _TOPBAR_OFFSET_CACHE[menu_kind] = sx_off
                    return menu_hwnd, hmenu, tree
                close_menu_windows(pid, park_xy=(sx, park_y))
                return None
            time.sleep(0.05)
        close_menu_windows(pid, park_xy=(sx, park_y))
        return None

    for off in cand_offsets:
        res = _probe_once(off)
        if res is not None:
            return res

    ocr_off = _try_ocr_offset()
    if ocr_off is not None and ocr_off not in cand_offsets:
        res = _probe_once(ocr_off)
        if res is not None:
            return res

    raise GuiStepError("TOPBAR_MENU", f"未能在顶栏打开 {menu_kind} 原生弹出菜单（offsets={cand_offsets}）")


def invoke_topbar_command(
    main_w,
    pid: int,
    menu_kind: str,
    path_candidates: Sequence[Sequence[str]],
    timeout_s: float = 3.0,
) -> tuple[int, str]:
    """打开顶栏原生菜单、按中英别名路径解析 wID，并向主窗派发 WM_COMMAND(wID)。"""
    _menu_hwnd, _hmenu, tree = open_topbar_menu(main_w, pid, menu_kind, timeout_s=min(2.5, timeout_s))
    hit = find_menu_item_id(tree, path_candidates, allow_disabled=False)
    tb = find_topbar_hwnd(main_w)
    park_xy = ((tb[1][0] + 120, tb[1][3] + 24) if tb else None)
    if hit is None:
        close_menu_windows(pid, park_xy=park_xy)
        raise GuiStepError("TOPBAR_MENU", f"顶栏 {menu_kind} 菜单未找到可用项: {path_candidates!r}")
    w_id, matched_label = hit
    if park_xy is not None:
        try:
            u32.SetCursorPos(int(park_xy[0]), int(park_xy[1]))
        except Exception:
            pass
    _send_timeout(int(main_w.handle), WM_COMMAND, w_id, 0, timeout_ms=int(timeout_s * 1000))
    close_menu_windows(pid)
    return w_id, matched_label


# ------------------------------------------------------------------ S2：打开工程 / 等加载完成


def _find_open_dialog(conn, timeout_s: float):
    dl = time.perf_counter() + timeout_s
    while time.perf_counter() < dl:
        dlg = next((w for w in safe_windows(conn)
                    if not _is_system_overlay(w) and w.is_visible()
                    and any(k in (w.window_text() or "") for k in ("选择一个文件", "Open", "打开"))),
                   None)
        if dlg is not None:
            return dlg
        time.sleep(0.15)
    return None


def _find_import_dialog(conn, main_hwnd: int, timeout_s: float):
    dl = time.perf_counter() + timeout_s
    while time.perf_counter() < dl:
        dlg = next((w for w in safe_windows(conn)
                    if int(w.handle) != int(main_hwnd)
                    and not _is_system_overlay(w)
                    and w.is_visible()
                    and any(k in (w.window_text() or "")
                            for k in ("选择一个或多个文件", "Select one or more", "Open", "打开"))),
                   None)
        if dlg is not None:
            return dlg
        time.sleep(0.15)
    return None


def open_import_dialog(conn, main_w, pid: int, timeout_s: float = 8.0):
    """唤起「选择一个或多个文件」：优先 File -> Import -> Import 3MF/STL/STEP，失败退回 Ctrl+I。"""
    ensure_maximized(main_w)
    prep = find_ctrl(main_w, ("准备", "Prepare"))
    if prep is not None:
        click(prep)
        time.sleep(0.4)
    if not _MENU_BROKEN:
        for _ in range(2):
            try:
                invoke_topbar_command(
                    main_w, pid, "file",
                    [("导入", "Import"), ("3MF/STL/STEP",)],
                    timeout_s=3.0,
                )
                dlg = _find_import_dialog(conn, int(main_w.handle), timeout_s)
                if dlg is not None:
                    return dlg
            except GuiStepError:
                close_menu_windows(pid)
            time.sleep(0.3)
    import pywinauto.keyboard as kb
    from orca_perf.driver.app import _focus_main
    for _ in range(3):
        _focus_main(conn)
        time.sleep(0.2)
        kb.send_keys("^i")
        dlg = _find_import_dialog(conn, int(main_w.handle), timeout_s)
        if dlg is not None:
            return dlg
    raise GuiStepError("S2_load", "文件对话框未出现（导入菜单与 Ctrl+I 快捷键均失败）")


def open_project_dialog(conn, main_w, pid: int, timeout_s: float = 5.0):
    """唤起「选择一个文件」：先走顶栏原生 #32768 + MN_GETHMENU + WM_COMMAND，失败退回 Ctrl+O。

    SetCursorPos 将物理光标移到 BBLTopbar「文件」按钮上再触发弹出菜单，
    直接从 HMENU 读取 wID 并派发 WM_COMMAND，无需盲按方向键与 OCR。"""
    if not _MENU_BROKEN:
        try:
            return _open_dialog_via_menu(conn, main_w, pid, timeout_s, attempts=2)
        except GuiStepError:
            _MENU_BROKEN.append(True)
    import pywinauto.keyboard as kb
    from orca_perf.driver.app import _focus_main
    for _ in range(3):
        _focus_main(conn)
        time.sleep(0.2)
        kb.send_keys("^o")
        dlg = _find_open_dialog(conn, 8.0)
        if dlg is not None:
            return dlg
    raise GuiStepError("S2_load", "「选择一个文件」对话框未出现（文件菜单与 Ctrl+O 均失败）")


def ensure_maximized(main_w) -> bool:
    """若主窗口未最大化则通过 Win32 ShowWindow(SW_MAXIMIZE) 最大化，返回是否触发了最大化。"""
    if main_w is None:
        return False
    if not bool(u32.IsZoomed(main_w.handle)):
        u32.ShowWindow(main_w.handle, SW_MAXIMIZE)
        time.sleep(0.4)
        _FILE_MENU_XY.clear()
        _TOPBAR_OFFSET_CACHE.clear()
        return True
    return False


def _open_dialog_via_menu(conn, main_w, pid: int, timeout_s: float, attempts: int = 3):
    ensure_maximized(main_w)
    prep = find_ctrl(main_w, ("准备", "Prepare"))
    if prep is not None:
        click(prep)
        time.sleep(0.4)
    last_err: Exception | None = None
    for _ in range(attempts):
        try:
            invoke_topbar_command(main_w, pid, "file", [("打开项目", "Open Project")], timeout_s=3.0)
            dlg = _find_open_dialog(conn, timeout_s)
            if dlg is not None:
                return dlg
        except GuiStepError as e:
            last_err = e
            close_menu_windows(pid)
        time.sleep(0.3)
    raise GuiStepError("S2_load", f"连续 {attempts} 次未能从「文件」菜单唤起「选择一个文件」对话框 ({last_err})")


def fill_and_open(dlg, model_path: Path, button_word: str = "打开") -> float:
    """在文件对话框填路径并点按钮；返回点击前一刻（四要素 start）。"""
    from orca_perf.driver.app import _filename_edit

    edit = _filename_edit(dlg)
    if edit is None:
        raise GuiStepError("S2_load", "文件对话框未找到文件名输入框")
    edit.set_edit_text(str(Path(model_path).resolve()))
    btn = next((c for c in safe_descendants(dlg)
                if c.friendly_class_name() == "Button" and button_word in (c.window_text() or "")), None)
    if btn is None:
        raise GuiStepError("S2_load", f"文件对话框未找到「{button_word}」按钮")
    t0, _how = press_dialog_button(dlg, btn)
    return t0


def wait_load_done(conn, main_w, proc_alive, t_start: float, title_before: str, timeout_s: float,
                   dialogs: list[str], require_title: bool = True) -> dict:
    """加载完成状态机：进度窗消失（或标题变成新文件名）且「切片单盘」可见、无阻塞弹窗。

    require_title=False（导入：导入到已有命名工程时标题不变）允许兜底：既没观测到进度窗、标题也没变时，
    「切片单盘」可用且静止 1s 记为完成（t_end 取静止起点），evidence 注明。"""
    progress_seen = progress_gone = False
    quiet_since = None
    deadline = t_start + timeout_s
    while time.perf_counter() < deadline:
        if not proc_alive():
            raise GuiStepError("S2_load", "加载期间进程异常退出", dialogs)
        err = scan_dialogs(conn, dialogs, ignore_titles=("选择一个文件", "选择一个或多个文件"))
        if err:
            raise GuiStepError("S2_load", err, dialogs)
        if time.perf_counter() - t_start > 5.0 and any(
                w.is_visible() and any(k in (w.window_text() or "") for k in ("选择一个文件", "选择一个或多个文件"))
                for w in safe_windows(conn)):
            # 点「打开」没生效（点击落空 / 焦点被抢 / 路径无效提示）：快速失败，别空等到超时
            raise GuiStepError("S2_load", "点「打开」5s 后文件对话框仍未关闭（点击未生效或路径无效）", dialogs)
        prog = has_progress_window(conn)
        if prog:
            progress_seen = True
            quiet_since = None
        elif progress_seen:
            progress_gone = True
        cur = main_w.window_text() or ""
        title_changed = bool(cur and cur != title_before and not cur.startswith("未命名")
                             and not cur.lstrip().startswith("-"))
        sbtn = find_ctrl(main_w, ALL_SLICE_LABELS)
        ready = sbtn is not None and sbtn.is_visible() and not prog
        # 标题变成新文件名 = 加载完成（导入到「未命名」空工程时也成立）；进度窗出现过又消失同理
        if ready and (progress_gone or title_changed):
            t_end = time.perf_counter()
            if scan_dialogs(conn, dialogs, ignore_titles=("选择一个文件", "选择一个或多个文件")) is None:
                return {"t_end": t_end, "progress_seen": progress_seen,
                        "evidence": "win32_progress_gone" if progress_gone else "win32_title_changed"}
        if ready and not require_title and not progress_seen:
            quiet_since = quiet_since or time.perf_counter()
            if time.perf_counter() - quiet_since >= 1.0:
                return {"t_end": quiet_since, "progress_seen": False,
                        "evidence": "win32_ready_no_progress_window(小文件加载过快，未观测到进度窗)"}
        time.sleep(0.15)
    raise GuiStepError("S2_load", f"加载超时 >{timeout_s:.0f}s", dialogs)


def open_project(conn, main_w, pid: int, model_path: Path, timeout_s: float, proc_alive) -> dict:
    """S2（3MF 工程）：文件菜单打开 → 计时 → 状态机终点 → 窗口外 2.5s 处理晚到的预设弹窗。"""
    dialogs: list[str] = []
    dlg = open_project_dialog(conn, main_w, pid)
    title_before = main_w.window_text() or ""
    t_start = fill_and_open(dlg, model_path)
    r = wait_load_done(conn, main_w, proc_alive, t_start, title_before, timeout_s, dialogs, require_title=True)
    settle = time.perf_counter() + 2.5              # 计时窗口外：项目预设异步落地 + 晚到弹窗
    while time.perf_counter() < settle:
        err = scan_dialogs(conn, dialogs)
        if err:
            raise GuiStepError("S2_load", err, dialogs)
        time.sleep(0.25)
    printer, process = read_effective_presets(main_w)
    return {"t_start": t_start, "t_end": r["t_end"], "evidence": r["evidence"],
            "progress_seen": r["progress_seen"], "project_dialogs": dialogs,
            "title_before": title_before, "title_after": main_w.window_text() or "",
            "printer": printer, "process": process}


# ------------------------------------------------------------------ S3：切片单盘 / 切片所有盘 / M4 细分弹窗


def switch_slice_mode(conn, main_w, mode: str = "plate"):
    """切换主工具栏切片按钮到单盘（plate）或全盘（all）（MainFrame.cpp:1849 m_slice_option_btn）。"""
    want_labels = SLICE_ALL_LABELS if mode == "all" else SLICE_PLATE_LABELS
    sbtn, opt = find_slice_and_opt(main_w)
    if sbtn is None:
        raise GuiStepError("S3_precheck", f"未找到切片按钮（期望模式={mode}）")
    if (sbtn.window_text() or "").strip() in want_labels:
        return sbtn
    if opt is None:
        raise GuiStepError("S3_precheck", f"未找到切片下拉按钮（无法切换至 {want_labels[0]}）")
    for _ in range(3):
        before = {w.handle for w in safe_windows(conn)}
        click(opt)
        panels = []
        dl = time.perf_counter() + 2.5
        while time.perf_counter() < dl and not panels:
            panels = [w for w in safe_windows(conn)
                      if w.handle not in before and w.is_visible() and (w.window_text() or "") == "panel"]
            time.sleep(0.08)
        for pw in panels:
            item = next((c for c in safe_descendants(pw)
                         if (c.window_text() or "").strip() in want_labels), None)
            if item is not None:
                send_click_center(item)
                dl2 = time.perf_counter() + 3.0
                while time.perf_counter() < dl2:
                    if (sbtn.window_text() or "").strip() in want_labels:
                        return sbtn
                    time.sleep(0.1)
        time.sleep(0.25)
    raise GuiStepError("S3_precheck", f"未能将切片按钮切换到 {want_labels[0]}（当前={(sbtn.window_text() or '')!r}）")


def slice_plate(conn, main_w, timeout_s: float, proc_alive, slice_all: bool = False) -> dict:
    """点「切片单盘 / 切片所有盘」→ 等「打印/导出」主按钮可用且切片按钮禁用（50ms 轮询 HWND）。

    切片未启动（4s 内按钮状态没翻转）自动重点一次并记录；句柄重建（换页）会重新定位；
    错误弹窗早停。返回 {t_start, t_end, evidence, retried, dialogs, slice_mode}。"""
    dialogs: list[str] = []
    slice_mode = "all" if slice_all else "plate"
    if slice_all:
        sbtn = switch_slice_mode(conn, main_w, "all")
    else:
        sbtn = find_ctrl(main_w, SLICE_PLATE_LABELS)
        if sbtn is None:
            cur_sbtn, _opt = find_slice_and_opt(main_w)
            if cur_sbtn is not None and (cur_sbtn.window_text() or "").strip() in SLICE_ALL_LABELS:
                sbtn = switch_slice_mode(conn, main_w, "plate")
            else:
                sbtn = cur_sbtn
    action, opt = find_action_and_opt(main_w)
    if sbtn is None or not bool(u32.IsWindowEnabled(sbtn.handle)):
        printer, _ = read_effective_presets(main_w)
        label_name = SLICE_ALL_LABELS[0] if slice_all else SLICE_PLATE_LABELS[0]
        raise GuiStepError("S3_precheck", f"「{label_name}」按钮不可用（打印机={printer!r}）")
    if action is None:
        raise GuiStepError("S3_precheck", "未找到工具栏「打印 / 导出G-code文件」按钮")
    ph, sh = action.handle, sbtn.handle
    reloc_labels = SLICE_ALL_LABELS if slice_all else SLICE_PLATE_LABELS

    def _arm():
        t_arm = time.perf_counter() + 3.0
        while time.perf_counter() < t_arm and bool(u32.IsWindowEnabled(ph)):
            time.sleep(0.05)

    t_start = time.perf_counter()
    click(sbtn)
    _arm()
    retried = False
    deadline = t_start + timeout_s
    aborted_since = lost_since = None
    last_scan = 0.0
    while time.perf_counter() < deadline:
        if not proc_alive():
            raise GuiStepError("S3_slice", "切片期间进程异常退出", dialogs)
        if not u32.IsWindow(ph) or not u32.IsWindow(sh):
            s2, (a2, _o2) = find_ctrl(main_w, reloc_labels) or find_ctrl(main_w, ALL_SLICE_LABELS), find_action_and_opt(main_w)
            if s2 is not None and a2 is not None and u32.IsWindow(a2.handle) and u32.IsWindow(s2.handle):
                sbtn, action, ph, sh = s2, a2, a2.handle, s2.handle
                lost_since = None
            else:
                lost_since = lost_since or time.perf_counter()
                if time.perf_counter() - lost_since > 5.0:
                    raise GuiStepError("S3_slice", "切片期间主工具栏句柄连续失效 >5s", dialogs)
                time.sleep(0.1)
                continue
        pe, se = bool(u32.IsWindowEnabled(ph)), bool(u32.IsWindowEnabled(sh))
        if pe and not se:
            return {"t_start": t_start, "t_end": time.perf_counter(), "evidence": "win32_action_btn_enabled",
                    "retried": retried, "dialogs": dialogs, "slice_mode": slice_mode}
        now = time.perf_counter()
        if (not pe) and se and now - t_start > 2.5:
            aborted_since = aborted_since or now
            if now - aborted_since > 4.0:
                err = scan_dialogs(conn, dialogs)
                if err:
                    raise GuiStepError("S3_slice", err, dialogs)
                if retried:
                    raise GuiStepError("S3_slice", f"切片未产生结果（重试后「{reloc_labels[0]}」仍可用、主按钮仍禁用）", dialogs)
                retried = True
                dialogs.append("S3_retry_click")
                aborted_since = None
                t_start = time.perf_counter()
                deadline = t_start + timeout_s
                click(sbtn)
                _arm()
                continue
        else:
            aborted_since = None
        if now - last_scan >= 0.4:
            last_scan = now
            err = scan_dialogs(conn, dialogs)
            if err:
                raise GuiStepError("S3_slice", err, dialogs)
        time.sleep(0.05)
    raise GuiStepError("S3_slice", f"切片超时 >{timeout_s:.0f}s", dialogs)


def trigger_subdivision_and_check_warning(
    conn,
    main_w,
    pid: int,
    accept_warning: bool = False,
    timeout_s: float = 15.0,
) -> dict:
    """触发对象右键菜单「细分网格 / Subdivision mesh」并检测是否弹出 >100 万面确认弹窗。

    源码依据 (`GUI_Factories.cpp:1997`, `GUI_ObjectList.cpp:5805-5815`)：
    1. 切回「准备」页并全选对象（顶栏 Edit -> Select All，失败退回 Ctrl+A）；
    2. 对 3D 画布右击弹出 `#32768` 上下文菜单，走 `MN_GETHMENU` 查找「细分网格 / Subdivision mesh」；
    3. 派发 `WM_COMMAND(wID)`，捕获 `WarningDialog`（含 1000000 / 百万 / subdivision / triangles 关键词）；
    4. 用 `click_wx_dialog_button(WXID_YES=5103 / WXID_NO=5104)` 确认或取消弹窗。
    """
    ensure_maximized(main_w)
    prep = find_ctrl(main_w, ("准备", "Prepare"))
    if prep is not None:
        click(prep)
        time.sleep(0.35)
    try:
        invoke_topbar_command(
            main_w, pid, "dropdown",
            [("编辑", "Edit"), ("全选", "选中所有", "Select All", "Select all")],
            timeout_s=2.0,
        )
    except GuiStepError:
        try:
            import pywinauto.keyboard as kb
            from orca_perf.driver.app import _focus_main
            _focus_main(conn)
            kb.send_keys("^a")
        except Exception:
            pass
    time.sleep(0.25)

    try:
        mr = main_w.rectangle()
        left, top, right, bottom = int(mr.left), int(mr.top), int(mr.right), int(mr.bottom)
    except Exception:
        frc = _hwnd_rect(int(main_w.handle))
        if not frc:
            raise GuiStepError("S3_subdivision", "无法获取主窗口矩形以定位 3D 画布")
        left, top, right, bottom = frc

    cx = left + int((right - left) * 0.58)
    cy = top + int((bottom - top) * 0.52)
    pt = wt.POINT(cx, cy)
    rc_hwnd = int(main_w.handle)
    u32.SetCursorPos(cx, cy)
    time.sleep(0.05)

    # 优先挑覆盖中心点的最深子窗口（跳过透明层），发送右键按下抬起打开对象上下文菜单
    for _ in range(8):
        children = _enum_child_hwnds(rc_hwnd)
        deeper = None
        for ch in children:
            try:
                if not u32.IsWindowVisible(wt.HWND(ch)):
                    continue
                cr = _hwnd_rect(ch)
                if cr and cr[0] <= cx <= cr[2] and cr[1] <= cy <= cr[3]:
                    deeper = ch
            except Exception:
                continue
        if deeper is None or deeper == rc_hwnd:
            break
        rc_hwnd = deeper

    cr = _hwnd_rect(rc_hwnd) or (left, top, right, bottom)
    lp = _lparam(cx - cr[0], cy - cr[1])
    close_menu_windows(pid)
    _send_timeout(rc_hwnd, WM_RBUTTONDOWN, MK_RBUTTON, lp, timeout_ms=500)
    _send_timeout(rc_hwnd, WM_RBUTTONUP, 0, lp, timeout_ms=500)
    menu_hwnd = _wait_menu_window(pid, timeout_s=2.0)
    if not menu_hwnd:
        raise GuiStepError("S3_subdivision", "3D 画布右键未弹出对象上下文菜单 (#32768)")

    tree = read_menu_tree(get_menu_hmenu(menu_hwnd))
    hit = find_menu_item_id(tree, [("细分网格", "Subdivision mesh")], allow_disabled=False)
    if hit is None:
        close_menu_windows(pid)
        raise GuiStepError("S3_subdivision", "上下文菜单未找到可用的「细分网格 / Subdivision mesh」菜单项")

    w_id, label = hit
    before_hwnds = {w.handle for w in safe_windows(conn)}
    t_start = time.perf_counter()
    _send_timeout(int(main_w.handle), WM_COMMAND, w_id, 0, timeout_ms=2000)
    close_menu_windows(pid)

    warn_kws = ("1000000", "1,000,000", "百万", "subdivision", "细分", "triangles", "三角")
    dl = t_start + timeout_s
    while time.perf_counter() < dl:
        for w in safe_windows(conn):
            try:
                if w.handle in before_hwnds or _is_system_overlay(w) or not w.is_visible():
                    continue
                cls = w.class_name()
                if cls == "#32768":
                    continue
                title = (w.window_text() or "").strip()
                body = read_dialog_body(w)
                low = (title + " " + body).lower()
                if cls == "#32770" or any(k in low for k in warn_kws) or "警告" in title or "Warning" in title:
                    dur_ms = round((time.perf_counter() - t_start) * 1000, 2)
                    std_id = WXID_YES if accept_warning else WXID_NO
                    lbls = ("是", "确认", "继续", "Yes", "OK") if accept_warning else ("否", "取消", "No", "Cancel")
                    closed, how = click_wx_dialog_button(w, std_id=std_id, fallback_labels=lbls, verify_closed_s=2.0)
                    if not closed:
                        _send_timeout(int(w.handle), WM_CLOSE, 0, 0, timeout_ms=800)
                    return {
                        "dialog_triggered": True,
                        "menu_item": label,
                        "dialog_title": title,
                        "dialog_body": body,
                        "duration_ms": dur_ms,
                        "action": f"{'yes' if accept_warning else 'no'}:{how}",
                    }
            except Exception:
                continue
        time.sleep(0.05)

    return {
        "dialog_triggered": False,
        "menu_item": label,
        "dialog_title": "",
        "dialog_body": "",
        "duration_ms": round((time.perf_counter() - t_start) * 1000, 2),
        "action": "timeout_no_dialog",
    }


# ------------------------------------------------------------------ S4：导出 G-code / 3MF / STL


def _wait_save_dialog(conn, main_hwnd: int, timeout_s: float = 20.0):
    dl = time.perf_counter() + timeout_s
    while time.perf_counter() < dl:
        save_dlg = next(
            (w for w in safe_windows(conn)
             if int(w.handle) != int(main_hwnd)
             and not _is_system_overlay(w)
             and w.is_visible()
             and any(k in (w.window_text() or "") for k in ("另存为", "Save", "导出", "Export"))),
            None,
        )
        if save_dlg is not None:
            return save_dlg
        time.sleep(0.15)
    return None


def _fill_and_save_dialog(save_dlg, out_path: Path, stage: str = "S4_export",
                          select_gcode_filter: bool = False) -> tuple[float, str]:
    from orca_perf.driver.app import _filename_edit

    dr = save_dlg.rectangle()
    mid_y = (dr.top + dr.bottom) // 2
    save_type = ""
    if select_gcode_filter:
        for c in safe_descendants(save_dlg):
            try:
                if c.friendly_class_name() == "ComboBox" and c.rectangle().top > mid_y:
                    items = [str(x) for x in c.item_texts()]
                    want = next((i for i, x in enumerate(items)
                                 if "*" in x and "gcode" in x.lower() and "3mf" not in x.lower()), None)
                    if want is not None:
                        c.select(want)
                        time.sleep(0.2)
                        save_type = items[want]
                    break
            except Exception:
                continue
    edit = _filename_edit(save_dlg, min_top=mid_y)
    if edit is None:
        raise GuiStepError(stage, f"「{save_dlg.window_text() or '另存为'}」对话框未找到文件名输入框")
    edit.set_edit_text(str(Path(out_path).resolve()))
    save_btn = next((c for c in safe_descendants(save_dlg)
                     if c.friendly_class_name() == "Button"
                     and any(k in (c.window_text() or "") for k in ("保存", "Save"))), None)
    if save_btn is None:
        raise GuiStepError(stage, f"「{save_dlg.window_text() or '另存为'}」对话框未找到「保存」按钮")
    t_start, _how = press_dialog_button(save_dlg, save_btn)
    return t_start, save_type


def switch_to_export_gcode(conn, main_w):
    """把工具栏主按钮切到「导出G-code文件」（下拉小按钮 → 弹层 panel 里的「导出G-code文件」）。"""
    action, opt = find_action_and_opt(main_w)
    if action is None:
        raise GuiStepError("S4_export", "未找到工具栏「打印 / 导出G-code文件」按钮")
    if (action.window_text() or "").strip() in EXPORT_GCODE_LABELS:
        return action
    if opt is None:
        raise GuiStepError("S4_export", "未找到工具栏主按钮左侧的下拉按钮")
    for _ in range(3):
        before = {w.handle for w in safe_windows(conn)}
        click(opt)
        panels = []
        dl = time.perf_counter() + 2.5
        while time.perf_counter() < dl and not panels:
            panels = [w for w in safe_windows(conn)
                      if w.handle not in before and w.is_visible() and (w.window_text() or "") == "panel"]
            time.sleep(0.08)
        for pw in panels:
            item = next((c for c in safe_descendants(pw)
                         if ("导出" in (c.window_text() or "") or "export" in (c.window_text() or "").lower())
                         and ("g-code" in (c.window_text() or "").lower() or "gcode" in (c.window_text() or "").lower())),
                        None)
            if item is not None:
                send_click_center(item)
                dl = time.perf_counter() + 3.0
                while time.perf_counter() < dl:
                    if (action.window_text() or "").strip() in EXPORT_GCODE_LABELS:
                        return action
                    time.sleep(0.1)
        time.sleep(0.3)
    raise GuiStepError("S4_export", f"未能把主按钮切到「导出G-code文件」（当前={(action.window_text() or '')!r}）")


def export_gcode(conn, main_w, out_path: Path, dialog_timeout_s: float = 20.0) -> dict:
    """主按钮切到导出 → 点击 → 「G-code文件另存为」填路径 → 点「保存」。返回 {t_start, save_type}；
    写入完成由调用方 signals.wait_file_write_complete(out_path) 判定（四要素 end）。"""
    action = switch_to_export_gcode(conn, main_w)
    post_click_center(action)
    save_dlg = _wait_save_dialog(conn, int(main_w.handle), timeout_s=dialog_timeout_s)
    if save_dlg is None:
        raise GuiStepError("S4_export", "「G-code文件另存为」对话框未弹出")
    t_start, save_type = _fill_and_save_dialog(save_dlg, out_path, stage="S4_export", select_gcode_filter=True)
    return {"t_start": t_start, "save_type": save_type or "默认（*.gcode）", "channel": "win32_split_button"}


def export_project_3mf(
    conn,
    main_w,
    pid: int,
    out_path: Path,
    compact: bool = False,
    dialog_timeout_s: float = 20.0,
) -> dict:
    """导出 3MF：compact=False 走 File -> Save Project as (常规另存，兜底 Ctrl+Shift+S)；
    compact=True 走 File -> Export -> Export Generic 3MF (精简通用 3MF)。"""
    ensure_maximized(main_w)
    if compact:
        invoke_topbar_command(
            main_w, pid, "file",
            [("导出", "Export"), ("导出通用 3MF", "Export Generic 3MF")],
            timeout_s=3.0,
        )
        channel = "win32_menu_export_generic_3mf"
        fmt = "3mf_compact"
    else:
        try:
            invoke_topbar_command(main_w, pid, "file", [("项目另存为", "Save Project as")], timeout_s=3.0)
            channel = "win32_menu_save_project_as"
        except GuiStepError:
            import pywinauto.keyboard as kb
            from orca_perf.driver.app import _focus_main
            _focus_main(conn)
            time.sleep(0.2)
            kb.send_keys("^+s")
            channel = "shortcut_ctrl_shift_s"
        fmt = "3mf_normal"

    save_dlg = _wait_save_dialog(conn, int(main_w.handle), timeout_s=dialog_timeout_s)
    if save_dlg is None:
        raise GuiStepError("S4_export", f"3MF 导出另存对话框未弹出（format={fmt}）")
    t_start, save_type = _fill_and_save_dialog(save_dlg, out_path, stage="S4_export", select_gcode_filter=False)
    return {"t_start": t_start, "save_type": save_type or f"*.3mf ({fmt})", "channel": channel, "format": fmt}


def export_stl(
    conn,
    main_w,
    pid: int,
    out_path: Path,
    dialog_timeout_s: float = 20.0,
) -> dict:
    """导出 STL：走 File -> Export -> Export all objects as one STL。"""
    ensure_maximized(main_w)
    invoke_topbar_command(
        main_w, pid, "file",
        [("导出", "Export"), ("导出所有对象为一个STL", "Export all objects as one STL")],
        timeout_s=3.0,
    )
    save_dlg = _wait_save_dialog(conn, int(main_w.handle), timeout_s=dialog_timeout_s)
    if save_dlg is None:
        raise GuiStepError("S4_export", "STL 导出另存对话框未弹出")
    t_start, save_type = _fill_and_save_dialog(save_dlg, out_path, stage="S4_export", select_gcode_filter=False)
    return {"t_start": t_start, "save_type": save_type or "*.stl", "channel": "win32_menu_export_stl", "format": "stl"}


# ------------------------------------------------------------------ S6：高频对话框首帧可交互响应

S6_DIALOG_SPECS: dict[str, dict[str, Any]] = {
    "preferences": {
        "menu_kind": "dropdown",
        "path": [("偏好设置", "Preferences")],
        "shortcut": "^p",
        "title_keywords": ("偏好设置", "Preferences"),
    },
    "about": {
        "menu_kind": "dropdown",
        "path": [("帮助", "Help"), ("关于", "About")],
        "shortcut": None,
        "title_keywords": ("关于", "About"),
    },
    "calib_temp": {
        "menu_kind": "calibration",
        "path": [("温度", "Temperature")],
        "shortcut": None,
        "title_keywords": ("温度", "Temperature"),
    },
    "calib_pa": {
        "menu_kind": "calibration",
        "path": [("压力提前", "Pressure advance")],
        "shortcut": None,
        "title_keywords": ("压力提前", "Pressure"),
    },
    "calib_retraction": {
        "menu_kind": "calibration",
        "path": [("回抽测试", "Retraction test")],
        "shortcut": None,
        "title_keywords": ("回抽", "Retraction"),
    },
    "calib_max_flow": {
        "menu_kind": "calibration",
        "path": [("最大体积流量", "Max flowrate")],
        "shortcut": None,
        "title_keywords": ("最大体积流量", "Max flowrate", "Volumetric"),
    },
}


def measure_dialog_open(
    conn,
    main_w,
    pid: int,
    dialog_key: str,
    timeout_s: float = 15.0,
    via: str = "menu",
) -> dict:
    """测量触发高频对话框 → 对话框窗口可见且 IsWindowEnabled 的纯 GUI 耗时（四要素：S6）。

    为避免把顶栏探测时间计入对话框响应窗口，当 `via="menu"` 时先打开弹出菜单并解析 `wID`，
    再以派发 `WM_COMMAND(wID)` 之前一刻为 `t_start`。
    """
    spec = S6_DIALOG_SPECS.get(dialog_key)
    if spec is None:
        raise GuiStepError("S6_dialog", f"未知对话框键 {dialog_key!r}，可选: {sorted(S6_DIALOG_SPECS)}")

    ensure_maximized(main_w)
    # 只记录触发前「可见」的窗口：部分对话框（如 Temp_Calibration_Dlg）为单例隐藏复用意图，关闭后仍留在桌面树里
    before_hwnds = {w.handle for w in safe_windows(conn) if w.is_visible()}
    shortcut = spec.get("shortcut")

    if via == "shortcut" and shortcut:
        import pywinauto.keyboard as kb
        from orca_perf.driver.app import _focus_main
        _focus_main(conn)
        time.sleep(0.1)
        t_start = time.perf_counter()
        kb.send_keys(shortcut)
    else:
        menu_kind = spec["menu_kind"]
        _menu_hwnd, _hmenu, tree = open_topbar_menu(main_w, pid, menu_kind, timeout_s=min(3.0, timeout_s))
        hit = find_menu_item_id(tree, spec["path"], allow_disabled=False)
        tb = find_topbar_hwnd(main_w)
        park_xy = ((tb[1][0] + 120, tb[1][3] + 24) if tb else None)
        if hit is None:
            close_menu_windows(pid, park_xy=park_xy)
            if shortcut:
                import pywinauto.keyboard as kb
                from orca_perf.driver.app import _focus_main
                _focus_main(conn)
                time.sleep(0.1)
                t_start = time.perf_counter()
                kb.send_keys(shortcut)
            else:
                raise GuiStepError("S6_dialog", f"菜单 {menu_kind} 未找到可用项 {spec['path']!r}")
        else:
            w_id, _lbl = hit
            if park_xy is not None:
                try:
                    u32.SetCursorPos(int(park_xy[0]), int(park_xy[1]))
                except Exception:
                    pass
            t_start = time.perf_counter()
            u32.PostMessageW(wt.HWND(int(main_w.handle)), WM_COMMAND, wt.WPARAM(w_id), 0)

    dl = t_start + timeout_s
    target_dlg = None
    dlg_title = ""
    dlg_cls = ""
    kws = tuple(k.lower() for k in spec["title_keywords"])
    while time.perf_counter() < dl:
        for w in safe_windows(conn):
            try:
                if (w.handle in before_hwnds or int(w.handle) == int(main_w.handle)
                        or _is_system_overlay(w) or not w.is_visible()):
                    continue
                cls = w.class_name()
                if cls in ("#32768",) or (w.window_text() or "").strip() == "panel":
                    continue
                if not bool(u32.IsWindowEnabled(int(w.handle))):
                    continue
                title = (w.window_text() or "").strip()
                low = title.lower()
                if cls == "#32770" or any(k in low for k in kws) or title:
                    target_dlg = w
                    dlg_title = title
                    dlg_cls = cls
                    break
            except Exception:
                continue
        if target_dlg is not None:
            break
        time.sleep(0.01)

    if target_dlg is None:
        close_menu_windows(pid)
        raise GuiStepError("S6_dialog", f"触发 {dialog_key} 后 {timeout_s:.1f}s 内未出现可见且可用的对话框")

    t_end = time.perf_counter()
    duration_ms = round((t_end - t_start) * 1000, 2)

    u32.PostMessageW(wt.HWND(int(target_dlg.handle)), WM_CLOSE, 0, 0)
    close_method = "wm_close"
    closed = False
    dl_c = time.perf_counter() + 1.5
    while time.perf_counter() < dl_c:
        if not u32.IsWindow(int(target_dlg.handle)) or not u32.IsWindowVisible(int(target_dlg.handle)):
            closed = True
            break
        time.sleep(0.03)
    if not closed:
        ok_cancel, cancel_how = click_wx_dialog_button(
            target_dlg,
            std_id=WXID_CANCEL,
            fallback_labels=("取消", "关闭", "Cancel", "Close"),
            verify_closed_s=1.0,
        )
        close_method = f"wm_close+{cancel_how}" if ok_cancel else f"wm_close_unclosed+{cancel_how}"
    close_menu_windows(pid)
    time.sleep(0.15)

    return {
        "dialog": dialog_key,
        "t_start": t_start,
        "t_end": t_end,
        "duration_ms": duration_ms,
        "title": dlg_title,
        "class_name": dlg_cls,
        "evidence": "win32_dialog_visible_enabled",
        "close_method": close_method,
    }
