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
from typing import Any

u32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.PostMessageW.restype = wt.BOOL
u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.SendMessageW.restype = wt.LPARAM
u32.IsWindow.argtypes = [wt.HWND]
u32.IsWindow.restype = wt.BOOL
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

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
WM_KEYDOWN, WM_CANCELMODE = 0x0100, 0x001F
MK_LBUTTON = 0x0001
VK_RETURN, VK_ESCAPE, VK_DOWN = 0x0D, 0x1B, 0x28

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


def find_ctrl(main_w, exact_text: str):
    for c in safe_descendants(main_w):
        try:
            if (c.window_text() or "").strip() == exact_text:
                return c
        except Exception:
            continue
    return None


def find_action_and_opt(main_w):
    """工具栏 split button：主按钮（「打印」或「导出G-code文件」）+ 其左侧紧邻的下拉小按钮。"""
    action = None
    for c in safe_descendants(main_w):
        try:
            if c.class_name() == "wxWindowNR" and (c.window_text() or "").strip() in ("打印", "导出G-code文件") \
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
                click(c)
                return txt
        except Exception:
            continue
    return None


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


# ------------------------------------------------------------------ S2：打开工程 / 等加载完成

_FILE_MENU_XY: list[tuple[int, int]] = []          # 顶栏「文件」坐标（OCR 一次后缓存，进程内共享）
_MENU_BROKEN: list[bool] = []                      # 菜单消息路径失败过一次 → 本进程直接走 Ctrl+O


def _find_open_dialog(conn, timeout_s: float):
    dl = time.perf_counter() + timeout_s
    while time.perf_counter() < dl:
        dlg = next((w for w in safe_windows(conn)
                    if w.is_visible() and "选择一个文件" in (w.window_text() or "")), None)
        if dlg is not None:
            return dlg
        time.sleep(0.15)
    return None


def open_project_dialog(conn, main_w, pid: int, timeout_s: float = 5.0):
    """唤起「选择一个文件」：先走纯消息路径（不依赖前台，隔离桌面可用），失败退回 Ctrl+O 快捷键。

    纯消息路径：点「准备」→ PostMessage 点顶栏「文件」→ 本进程 #32768 菜单 DOWN×2 + ENTER。
    实测：部分机器 / 构建上顶栏不响应消息点击（菜单不弹出，2026-12-02 本机 175% 缩放），
    此时用 SendInput 快捷键（需要可交互桌面）。计时从对话框里点「打开」开始，与唤起方式无关。"""
    if not _MENU_BROKEN:
        try:
            return _open_dialog_via_menu(conn, main_w, pid, timeout_s, attempts=2)
        except GuiStepError:
            _MENU_BROKEN.append(True)   # 本机顶栏不响应消息点击（本机 175%、X99 150% 均如此）：进程内不再重试
    import pywinauto.keyboard as kb
    from orca_perf.driver.app import _focus_main
    for _ in range(3):
        _focus_main(conn)
        time.sleep(0.2)
        kb.send_keys("^o")
        dlg = _find_open_dialog(conn, 8.0)
        if dlg is not None:
            return dlg
    raise GuiStepError("S2_load", "「选择一个文件」对话框未出现（文件菜单消息点击与 Ctrl+O 均失败）")


def ensure_maximized(main_w) -> bool:
    """若主窗口未最大化则通过 Win32 ShowWindow(SW_MAXIMIZE) 最大化，返回是否触发了最大化。"""
    if main_w is None:
        return False
    if not bool(u32.IsZoomed(main_w.handle)):
        u32.ShowWindow(main_w.handle, SW_MAXIMIZE)
        time.sleep(0.4)
        _FILE_MENU_XY.clear()
        return True
    return False


def _open_dialog_via_menu(conn, main_w, pid: int, timeout_s: float, attempts: int = 3):
    ensure_maximized(main_w)
    prep = find_ctrl(main_w, "准备")
    if prep is not None:
        click(prep)
        time.sleep(0.7)
    for _ in range(attempts):
        cands = [c for c in safe_descendants(main_w)
                 if c.is_visible() and c.rectangle().bottom < main_w.rectangle().top + 120
                 and (c.window_text() or "") == "control"]
        topbar = min(cands, key=lambda c: c.rectangle().top) if cands else None
        if topbar is None:
            time.sleep(0.5)
            continue
        if not _FILE_MENU_XY:
            im = grab_hwnd(topbar.handle)
            if im is not None:
                box = next((b for t, b in ocr_image(im) if "文件" in t.replace(" ", "")), None)
                if box:
                    _FILE_MENU_XY.append(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
        fx, fy = _FILE_MENU_XY[0] if _FILE_MENU_XY else (77, 26)
        post_click(topbar.handle, fx, fy)
        h_menu = 0
        dl = time.perf_counter() + 2.5
        while time.perf_counter() < dl:
            cand = u32.FindWindowW("#32768", None)
            if cand:
                wpid = wt.DWORD(0)
                u32.GetWindowThreadProcessId(cand, ctypes.byref(wpid))
                if wpid.value == pid:
                    h_menu = cand
                    break
            time.sleep(0.08)
        if h_menu:
            for vk in (VK_DOWN, VK_DOWN, VK_RETURN):
                u32.PostMessageW(h_menu, WM_KEYDOWN, vk, 0)
                time.sleep(0.08)
            dlg = _find_open_dialog(conn, timeout_s)
            if dlg is not None:
                return dlg
            if u32.IsWindow(h_menu):
                u32.PostMessageW(h_menu, WM_CANCELMODE, 0, 0)
                u32.PostMessageW(main_w.handle, WM_KEYDOWN, VK_ESCAPE, 0)
        time.sleep(0.4)
    raise GuiStepError("S2_load", "连续 3 次未能从「文件」菜单唤起「选择一个文件」对话框")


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
        sbtn = find_ctrl(main_w, "切片单盘")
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


# ------------------------------------------------------------------ S3：切片单盘

def slice_plate(conn, main_w, timeout_s: float, proc_alive) -> dict:
    """点「切片单盘」→ 等「打印/导出」主按钮可用且「切片单盘」禁用（50ms 轮询 HWND）。

    切片未启动（4s 内按钮状态没翻转）自动重点一次并记录；句柄重建（换页）会重新定位；
    错误弹窗早停。返回 {t_start, t_end, evidence, retried, dialogs}。"""
    dialogs: list[str] = []
    sbtn = find_ctrl(main_w, "切片单盘")
    action, opt = find_action_and_opt(main_w)
    if sbtn is None or not bool(u32.IsWindowEnabled(sbtn.handle)):
        printer, _ = read_effective_presets(main_w)
        raise GuiStepError("S3_precheck", f"「切片单盘」按钮不可用（打印机={printer!r}）")
    if action is None:
        raise GuiStepError("S3_precheck", "未找到工具栏「打印 / 导出G-code文件」按钮")
    ph, sh = action.handle, sbtn.handle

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
            s2, (a2, _o2) = find_ctrl(main_w, "切片单盘"), find_action_and_opt(main_w)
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
                    "retried": retried, "dialogs": dialogs}
        now = time.perf_counter()
        if (not pe) and se and now - t_start > 2.5:
            aborted_since = aborted_since or now
            if now - aborted_since > 4.0:
                err = scan_dialogs(conn, dialogs)
                if err:
                    raise GuiStepError("S3_slice", err, dialogs)
                if retried:
                    raise GuiStepError("S3_slice", "切片未产生结果（重试后「切片单盘」仍可用、主按钮仍禁用）", dialogs)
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


# ------------------------------------------------------------------ S4：导出纯 G-code

def switch_to_export_gcode(conn, main_w):
    """把工具栏主按钮切到「导出G-code文件」（下拉小按钮 → 弹层 panel 里的「导出G-code文件」）。"""
    action, opt = find_action_and_opt(main_w)
    if action is None:
        raise GuiStepError("S4_export", "未找到工具栏「打印 / 导出G-code文件」按钮")
    if (action.window_text() or "").strip() == "导出G-code文件":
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
                         if "导出" in (c.window_text() or "")
                         and ("g-code" in (c.window_text() or "").lower() or "gcode" in (c.window_text() or "").lower())),
                        None)
            if item is not None:
                send_click_center(item)
                dl = time.perf_counter() + 3.0
                while time.perf_counter() < dl:
                    if (action.window_text() or "").strip() == "导出G-code文件":
                        return action
                    time.sleep(0.1)
        time.sleep(0.3)
    raise GuiStepError("S4_export", f"未能把主按钮切到「导出G-code文件」（当前={(action.window_text() or '')!r}）")


def export_gcode(conn, main_w, out_path: Path, dialog_timeout_s: float = 20.0) -> dict:
    """主按钮切到导出 → 点击 → 「G-code文件另存为」填路径 → 点「保存」。返回 {t_start, save_type}；
    写入完成由调用方 signals.wait_file_write_complete(out_path) 判定（四要素 end）。"""
    from orca_perf.driver.app import _filename_edit

    action = switch_to_export_gcode(conn, main_w)
    post_click_center(action)
    save_dlg = None
    dl = time.perf_counter() + dialog_timeout_s
    while time.perf_counter() < dl and save_dlg is None:
        save_dlg = next((w for w in safe_windows(conn)
                         if w.is_visible() and ("另存为" in (w.window_text() or "") or "Save" in (w.window_text() or ""))),
                        None)
        time.sleep(0.15)
    if save_dlg is None:
        raise GuiStepError("S4_export", "「G-code文件另存为」对话框未弹出")
    dr = save_dlg.rectangle()
    mid_y = (dr.top + dr.bottom) // 2
    save_type = ""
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
        raise GuiStepError("S4_export", "「G-code文件另存为」对话框未找到文件名输入框")
    edit.set_edit_text(str(Path(out_path).resolve()))
    save_btn = next((c for c in safe_descendants(save_dlg)
                     if c.friendly_class_name() == "Button" and "保存" in (c.window_text() or "")), None)
    if save_btn is None:
        raise GuiStepError("S4_export", "「G-code文件另存为」对话框未找到「保存」按钮")
    t_start, _how = press_dialog_button(save_dlg, save_btn)
    return {"t_start": t_start, "save_type": save_type or "默认（*.gcode）", "channel": "win32_split_button"}
