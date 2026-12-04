"""Orca 进程/窗口控制 —— 驱动层（方案 6.2）。

真值来自 2026-11-25 实测录屏 + 活体探测：
- 导入模型：Ctrl+I → "选择一个或多个文件（3mf/step/stl/svg/obj/amf）"
- 打开工程：Ctrl+O → "选择一个文件（3mf）"，Project files (*.3mf)
- 切片：Ctrl+R（切片单盘）
- 导出（双通道）：
  · 工具栏「导出G-code文件」按钮 → "G-code文件另存为："（G-code files (*.gcode)，纯 gcode，S4 采用）
  · Ctrl+G → "切片文件另存为："（*.gcode.3mf 封装，非标准导出，不使用）
- 加载进度弹窗："载入中..." + "加载文件: xxx"（OCR 消失型终点）
- 启动恢复弹窗："Snapmaker Orca - 恢复"，按钮为 wxWindowNR 自绘控件，按文本点"否"
- 退出必须优雅（WM_CLOSE→处理保存确认→等自然退出→超时才强杀）
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from orca_perf.driver.signals import TimeoutError_


@dataclass
class LaunchResult:
    pid: int
    t_start: float                 # 进程创建时刻（perf_counter，四要素 start=process_create）
    t_visible: float | None        # 主窗口可见里程碑
    t_interactive: float | None    # 主窗口可交互里程碑
    log_path_hint: str | None      # 本次启动对应的日志文件（启动后 newest）
    startup_dialogs: list = None   # 启动时处理的恢复/登录类弹窗（异常证据）
    datadir: str | None = None     # 本次启动的 --datadir（黄金副本）；None = 用户目录


def _find_orca_pids(process_names: list[str]) -> list[int]:
    names = {n.lower() for n in process_names}
    return [
        p.pid for p in psutil.process_iter(["name"])
        if (p.info.get("name") or "").lower() in names
    ]


def _connect(pid: int, backend: str = "win32", timeout: int = 15):
    from pywinauto import Application
    return Application(backend=backend).connect(process=pid, timeout=timeout)


def launch(exe_path: str, process_names: list[str], args: list[str] | None = None,
           title_re: str = ".*Orca.*", visible_timeout_s: int = 120,
           on_pid=None, use_golden: bool | None = None) -> LaunchResult:
    """拉起 Orca 并等待窗口双里程碑（S1 四要素终点）。

    通过拉起前后进程集合差分确定新 PID（比依赖返回 PID 更稳，启动器可能转生）。
    恢复/登录类弹窗会阻塞主窗（标题为空），必须先处理再等主窗就绪。
    on_pid: 可选回调 on_pid(pid)，在发现新进程 PID 后立刻调用（供 S1 启动期采样）。
    """
    # 黄金 datadir：复制副本在 t0（S1 计时起点）之前完成，不进入计时窗口
    run_datadir = None
    if use_golden is None:
        from orca_perf.config import get_settings
        use_golden = get_settings().datadir_mode == "golden_copy"
    if use_golden and not any(a == "--datadir" for a in (args or [])):
        from orca_perf.config import get_settings
        from orca_perf.core import datadir as _dd
        s = get_settings()
        run_datadir = _dd.current() or _dd.arm(_dd.prepare_run_copy(s.golden_datadir, s.run_datadir_root))
        args = ["--datadir", str(run_datadir), *(args or [])]
    before = set(_find_orca_pids(process_names))
    t0 = time.perf_counter()
    subprocess.Popen([exe_path, *(args or [])], close_fds=True)

    pid = None
    deadline = time.perf_counter() + 30
    while time.perf_counter() < deadline and pid is None:
        new = set(_find_orca_pids(process_names)) - before
        if len(new) == 1:
            pid = new.pop()
        elif new:
            pid = sorted(new)[0]     # 多实例场景取最小 PID，调用方应自行校验
        time.sleep(0.2)
    if pid is None:
        raise RuntimeError("30 秒内未发现新 Orca 进程（检查 exe_path / process_names）")
    if on_pid is not None:
        try:
            on_pid(pid)
        except Exception:
            pass

    from orca_perf.driver import win32gui as g

    t_visible = t_interactive = None
    startup_dialogs: list[str] = []
    deadline = time.perf_counter() + visible_timeout_s
    main_ready = False
    while time.perf_counter() < deadline:
        # ① 处理阻塞弹窗：恢复→"否"（纯 Win32 消息，不依赖前台）
        try:
            conn32 = _connect(pid, backend="win32", timeout=5)
            for w in g.safe_windows(conn32):
                title = w.window_text() or ""
                if "恢复" in title and w.is_visible():
                    clicked = g.click_dialog_btn(w, ("否", "No", "不恢复"))
                    if clicked:
                        startup_dialogs.append(f"恢复:{clicked}")
            # ② Win32 主窗可见 + 「准备」控件启用（避免顶栏/主页未构造完就返回）
            main_w = g.find_main_window(conn32)
            if main_w is not None and main_w.is_visible():
                if t_visible is None:
                    t_visible = time.perf_counter()
                prep = g.find_ctrl(main_w, "准备")
                if prep is not None and prep.is_visible() and bool(g.u32.IsWindowEnabled(prep.handle)):
                    if not any("恢复" in (w.window_text() or "") and w.is_visible() for w in g.safe_windows(conn32)):
                        t_interactive = time.perf_counter()
                        main_ready = True
                        break
        except Exception:
            pass
        # ③ 非中文界面兜底：已见到主窗口 5s 后按 UIA 标题判定就绪
        if t_visible is not None and (time.perf_counter() - t_visible) > 5.0:
            try:
                from pywinauto import Application as _App
                conn = _App("uia").connect(process=pid, timeout=5)
                for w in conn.windows():
                    t = w.window_text() or ""
                    if "Orca" in t:
                        t_interactive = time.perf_counter()
                        main_ready = True
                        break
            except Exception:
                pass
        if main_ready:
            break
        time.sleep(0.3)

    if not main_ready:
        raise RuntimeError(f"{visible_timeout_s}s 内主窗口未就绪（弹窗处理记录: {startup_dialogs}）")
    if t_visible is None:
        t_visible = time.perf_counter()
    if t_interactive is None:
        t_interactive = time.perf_counter()

    lr = LaunchResult(pid=pid, t_start=t0, t_visible=t_visible,
                      t_interactive=t_interactive, log_path_hint=None,
                      startup_dialogs=list(startup_dialogs),
                      datadir=str(run_datadir) if run_datadir else None)
    try:
        extra = dismiss_startup_dialogs(pid, wait_s=10)
        if extra:
            lr.startup_dialogs.extend(extra)
    except Exception:
        pass
    return lr


def quit_orca(pid: int, graceful_s: float = 30.0) -> str:
    """优雅退出被测实例（返回所用方式：graceful / terminated / killed）。

    强杀会让 Orca 下次启动弹「恢复」框——既污染 S1 启动计时，又形成
    杀→恢复→再杀的死循环（2026-11-25 实测教训）。
    """
    import time as _t
    p = psutil.Process(pid)

    def _close_and_answer() -> bool:
        handled = False
        try:
            conn = _connect(pid, backend="win32", timeout=5)
            for w in conn.windows():
                title = w.window_text() or ""
                if not title.strip():
                    continue
                if any(k in title for k in ("保存", "Save")) or w.class_name() == "#32770":
                    for c in w.descendants():
                        try:
                            txt = (c.window_text() or "").strip()
                            if any(k in txt for k in
                                   ("不保存", "放弃", "Don't Save")) or txt.rstrip("(&N)") == "否":
                                try:
                                    c.click()
                                except Exception:
                                    c.click_input()
                                handled = True
                                break
                        except Exception:
                            continue
                    if not handled:
                        try:
                            w.close(); handled = True
                        except Exception:
                            pass
        except Exception:
            pass
        return handled

    try:
        conn = _connect(pid, backend="win32", timeout=5)
        main = conn.window(title_re=".*Snapmaker Orca.*")
        main.close()
    except Exception:
        pass

    deadline = _t.perf_counter() + graceful_s
    while _t.perf_counter() < deadline:
        try:
            if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                return "graceful"
        except psutil.NoSuchProcess:
            return "graceful"
        _close_and_answer()
        _t.sleep(0.5)

    try:
        p.terminate()
        try:
            p.wait(timeout=5)
            return "terminated"
        except psutil.TimeoutExpired:
            pass
    except psutil.NoSuchProcess:
        return "graceful"
    for child in p.children(recursive=True):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    p.kill()
    p.wait(timeout=5)
    return "killed"


def dismiss_startup_dialogs(pid: int, wait_s: int = 25) -> list[str]:
    """启动卫生：等待并关闭恢复/登录类阻塞弹窗（恢复框点"否"）。"""
    import time as _t
    dismissed: list[str] = []
    deadline = _t.perf_counter() + wait_s
    while _t.perf_counter() < deadline:
        conn = _connect(pid)
        handled = False
        for w in conn.windows():
            title = (w.window_text() or "")
            if "恢复" not in title:
                continue
            for c in w.descendants():
                try:
                    # 实测：恢复框按钮是 wxWindowNR 自绘控件（非标准 Button），按文本匹配
                    txt = (c.window_text() or "").strip()
                    if txt in ("否", "No", "不恢复") or txt.rstrip("(&N)") == "否":
                        c.click_input()
                        dismissed.append(f"恢复对话框:点击'{txt}'")
                        handled = True
                        break
                except Exception:
                    continue
            if not handled:
                try:
                    w.close(); dismissed.append("恢复对话框:close()")
                    handled = True
                except Exception:
                    pass
        if handled:
            _t.sleep(2)
            deadline = min(deadline, _t.perf_counter() + 8)
        else:
            break
    return dismissed



def _main_window(conn):
    """主窗 spec：优先 class=wxWindowNR 且标题以 ' - Snapmaker Orca' 结尾。

    打开项目时弹窗标题也含 Snapmaker Orca，宽匹配 title_re 会 ElementAmbiguous
    （弹窗销毁瞬间同样命中）——必须用类 + 后缀精确识别。
    """
    for w in conn.windows():
        try:
            if (w.class_name() == "wxWindowNR"
                    and (w.window_text() or "").endswith("- Snapmaker Orca")):
                return w
        except Exception:
            continue
    return conn.window(title_re=".*Snapmaker Orca.*")


def _focus_main(conn):
    """取得主窗口并确保获得前台（Windows 前台锁定策略的稳健处理）。

    顺序：set_focus → Win32 AttachThreadInput 强制置前（经典绕锁技巧）
    → 点击标题栏区域兜底。任何一步失败都不抛错，但会再次校验前台窗口。
    """
    import ctypes
    import time as _t
    main = _main_window(conn)
    try:
        main.set_focus()
    except Exception:
        pass
    try:
        u32 = ctypes.windll.user32
        hwnd = main.handle
        fg = u32.GetForegroundWindow()
        if fg != hwnd:
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            fg_tid = u32.GetWindowThreadProcessId(fg, None)
            u32.AttachThreadInput(fg_tid, cur_tid, True)
            u32.SetForegroundWindow(hwnd)
            u32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:
        pass
    try:
        if ctypes.windll.user32.GetForegroundWindow() != main.handle:
            r = main.rectangle()
            import pywinauto.mouse as mouse
            mouse.click("left", ((r.left + r.right) // 2, r.top + 12))  # 标题栏（安全区域）
    except Exception:
        pass
    # 强制最大化：工具栏为自绘控件，坐标按最大化布局标定——不强制则换分辨率/
    # 窗口还原时绝对坐标静默失效（SW_MAXIMIZE=3, IsZoomed 校验）
    try:
        u32 = ctypes.windll.user32
        hwnd = main.handle
        if not u32.IsZoomed(hwnd):
            u32.ShowWindow(hwnd, 3)
            _t.sleep(0.4)
    except Exception:
        pass
    _t.sleep(0.15)
    return main

def _main_window_title(conn) -> str:
    """主窗标题：按 class=wxWindowNR 且以 ' - Snapmaker Orca' 结尾识别。

    打开项目时弹窗标题（如「Snapmaker Orca 信息」）也匹配 .*Snapmaker Orca.*，
    直接用主窗 spec 的 window_text() 会 ElementAmbiguousError（实测卡住项目打开）。
    """
    try:
        for w in conn.windows():
            try:
                t = w.window_text() or ""
                if w.class_name() == "wxWindowNR" and t.endswith("- Snapmaker Orca"):
                    return t
            except Exception:
                continue
    except Exception:
        pass
    return ""


def _dialog_by_title(conn, keyword: str, timeout_s: float = 30):
    """按标题关键词查找对话框；timeout_s=0 表示立即快照一次（不等待）。

    注意：必须先枚举再判超时——while 条件先判会让 timeout_s=0 时一次都不查，
    导致"弹窗处理/对话框已关闭"判断静默失效（2026-11-26 实测踩坑）。
    """
    import time as _t
    deadline = _t.perf_counter() + max(0.0, timeout_s)
    while True:
        try:
            for w in conn.windows():
                try:
                    if keyword in (w.window_text() or ""):
                        return w
                except Exception:      # 句柄在枚举间隙失效（弹窗切换）：跳过
                    continue
        except Exception:
            pass
        if _t.perf_counter() >= deadline:
            return None
        _t.sleep(0.4)


# ---------------------------------------------------------------------------
# 场景动作

def confirm_step_import_dialog(conn, timeout_s: float = 4.0,
                               settle_s: float = 30.0) -> str:
    """确认 STEP 导入参数对话框（StepMeshDialog）。

    返回 "absent"（未出现，enable_step_mesh_setting 已关闭）/
    "confirmed"（已点确认并关闭）/ "stuck"（出现但未能关闭——必须判失败）。

    依据 `StepMeshDialog.cpp:75, 265-283` 与 `DialogButtons.hpp:54-59`：
    标题固定英文 "Step file import parameters"；OK 按钮为自定义 `Widgets/Button`
    (`wxWindowNR`, 不响应 BM_CLICK)，但固定分配 `GetDlgCtrlID() == wxID_OK (5100)`，
    向该按钮 HWND 发中心 `WM_LBUTTONDOWN/UP`（或 `VK_RETURN`）即可零 OCR / 跨语言确认。
    """
    from orca_perf.driver import win32gui as g

    dlg = _dialog_by_title(conn, "Step file import parameters", timeout_s=timeout_s)
    if dlg is None:
        return "absent"
    closed, _how = g.click_wx_dialog_button(
        dlg,
        std_id=g.WXID_OK,
        fallback_labels=("确认", "确定", "OK"),
        verify_closed_s=settle_s,
    )
    return "confirmed" if closed else "stuck"


def _handle_project_dialogs(conn, handled: list[str]) -> None:
    """打开项目后的确认类弹窗：配置迁移信息框 / 自定义预设框。

    实测（2026-11-26）：两者标题为「Snapmaker Orca 信息」「自定义的预设」，
    正文在自绘 htmlWindow（UIA 无文本），按钮是 wxWindowNR「确认」；
    不处理会永久阻塞加载（Bambu 项目必现）。已处理过的标题不重复点。
    """
    for kw, accept in (("Snapmaker Orca 信息", ("确认", "确定", "OK")),
                       ("自定义的预设", ("确认", "确定", "OK")),
                       # 切换打印机/工艺时问是否保存旧预设修改——不保存，丢弃即可
                       ("放弃或保留更改", ("放弃", "Discard"))):
        if kw in handled:
            continue
        dlg = _dialog_by_title(conn, kw, timeout_s=0)
        if dlg is None:
            continue
        try:
            btn = next((c for c in dlg.descendants()
                        if (c.window_text() or "").strip() in accept), None)
            if btn is not None:
                btn.click_input()
                handled.append(kw)
        except Exception:
            continue


def _proc_alive(pid: int):
    def alive() -> bool:
        try:
            p = psutil.Process(pid)
            return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False
    return alive


def load_model(pid: int, model_path: Path, via: str = "import",
               progress_words: list[str] | None = None,
               grace_s: float | None = None,
               timeout_s: int = 600) -> dict:
    """S2：加载模型。via=open_project（3MF 工程）| import（STL / STEP / 裸 3MF，Ctrl+I）。

    终点统一走 win32gui 的控件状态机（零 OCR）：进度窗（标题含 载入/加载）消失或窗口标题变为
    新文件名，且「切片单盘」可见、无阻塞弹窗；错误类弹窗早停。
    - open_project：顶栏「文件」菜单打开（PostMessage，不依赖前台），四要素 start = 点「打开」；
      配置迁移 / 自定义预设等确认框在窗口内自动处理（记 project_dialogs），
      计时结束后 2.5s 窗口外等待项目预设异步落地，再读实际打印机 / 工艺；
    - import：Ctrl+I 打开「选择一个或多个文件」；STEP 网格化参数框自动确认（记 step_dialog_ms）。
    progress_words / grace_s 为旧 OCR 实现的参数，保留签名兼容，不再使用。
    """
    import time as _t
    import pywinauto.keyboard as kb

    from orca_perf.driver import win32gui as g

    model_path = Path(model_path).resolve()   # 相对路径会在文件对话框中按错误目录解析
    if via == "import":
        from orca_perf.core.project_norm import project_printer
        if project_printer(model_path):
            via = "open_project"              # 带工程配置的 3MF 走「打开项目」（Ctrl+I 只导几何、口径不同）
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    alive = _proc_alive(pid)
    try:
        if via == "open_project":
            r = g.open_project(conn, main_w, pid, model_path, timeout_s, alive)
            r.update({"step_param_dialog": False, "step_dialog_ms": None})
            return r

        title_before = main_w.window_text() or ""
        dlg = g.open_import_dialog(conn, main_w, pid, timeout_s=8.0)
        t_start = g.fill_and_open(dlg, model_path)
        step_dialog, step_dialog_ms = False, None
        if model_path.suffix.lower() in (".step", ".stp"):
            _t0 = _t.perf_counter()
            state = confirm_step_import_dialog(conn, timeout_s=4.0)
            step_dialog_ms = round((_t.perf_counter() - _t0) * 1000, 1)
            if state == "stuck":
                raise RuntimeError(
                    "STEP 导入参数框出现但未能关闭（自绘「确认」按钮点击失效）——"
                    "本轮作废；可在 Orca 设置关闭 enable_step_mesh_setting 后重试")
            step_dialog = state == "confirmed"
        dialogs: list[str] = []
        w = g.wait_load_done(conn, main_w, alive, t_start, title_before, timeout_s, dialogs, require_title=False)
        return {"t_start": t_start, "t_end": w["t_end"], "evidence": w["evidence"],
                "progress_seen": w["progress_seen"], "step_param_dialog": step_dialog,
                "step_dialog_ms": step_dialog_ms, "project_dialogs": dialogs,
                "title_before": title_before, "title_after": main_w.window_text() or ""}
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e


def prepare_for_slice(pid: int, src: Path, work_dir: Path, exe_path: str, timeout_s: int = 600) -> dict:
    """S3/S4 预置（计时窗口外）：按工程机型选输入（原生 Snapmaker 原样；第三方 U1 标准化副本），
    打开 / 导入后核对实际打印机必须是 Snapmaker U1。返回 prep（写进 metrics.effective_prep）。

    取代旧 ensure_printer 的下拉切换：高 DPI 150% 缩放下工艺下拉弹层易失效；原生工程的工艺本就
    固定在工程文件里（sha256 锁定），不再强行改成 0.20mm Standard。"""
    from orca_perf.core.project_norm import prepare_input

    pi = prepare_input(Path(src), Path(work_dir), exe_path)
    path, mode, src_printer = pi["path"], pi["config_mode"], pi["source_printer"]
    via = "open_project" if path.suffix.lower() == ".3mf" and src_printer else "import"
    r = load_model(pid, path, via=via, timeout_s=timeout_s)
    from orca_perf.driver import win32gui as g
    conn = _connect(pid)
    printer, process = g.read_effective_presets(g.find_main_window(conn) or _main_window(conn))
    prep = {"config_mode": mode, "source_printer": src_printer, "printer": printer, "process": process,
            "via": via, "input": str(path), "dialogs": r.get("project_dialogs", []),
            "changed": mode != "native", "post_process_blanked": pi["post_process_blanked"],
            "expect": pi["expect"]}
    if not printer.startswith("Snapmaker U1"):
        raise RuntimeError(f"预置后打印机不是 Snapmaker U1（{printer!r}，config_mode={mode}）——本轮作废")
    return prep


def slice_plate(pid: int, timeout_s: int = 1800, slice_all: bool = False) -> dict:
    """S3：「切片单盘 / 切片所有盘」+ 控件状态机终点（win32gui.slice_plate）。
    返回 {t_start, t_end, evidence, retried, dialogs, slice_mode}。"""
    from orca_perf.driver import win32gui as g
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    try:
        return g.slice_plate(conn, main_w, timeout_s, _proc_alive(pid), slice_all=slice_all)
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e


def export_gcode(pid: int, unique_out_path: Path, timeout_s: float = 60) -> dict:
    """S4：工具栏 split button 切到「导出G-code文件」→ 另存为 → 点「保存」（win32gui.export_gcode）。
    返回 {t_start, save_type, channel}；写盘完成由调用方判定。"""
    from orca_perf.driver import win32gui as g
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    try:
        return g.export_gcode(conn, main_w, Path(unique_out_path), dialog_timeout_s=min(float(timeout_s), 30.0))
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e


def export_file(pid: int, unique_out_path: Path, fmt: str = "gcode", timeout_s: float = 60) -> dict:
    """S4 多格式导出分发：gcode | 3mf_normal | 3mf_compact | stl。"""
    from orca_perf.driver import win32gui as g

    key = (fmt or "gcode").lower()
    if key == "gcode":
        return export_gcode(pid, unique_out_path, timeout_s=timeout_s)
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    dlg_to = min(float(timeout_s), 30.0)
    try:
        if key == "3mf_normal":
            return g.export_project_3mf(conn, main_w, pid, Path(unique_out_path), compact=False, dialog_timeout_s=dlg_to)
        if key == "3mf_compact":
            return g.export_project_3mf(conn, main_w, pid, Path(unique_out_path), compact=True, dialog_timeout_s=dlg_to)
        if key == "stl":
            return g.export_stl(conn, main_w, pid, Path(unique_out_path), dialog_timeout_s=dlg_to)
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e
    raise ValueError(f"不支持的导出格式: {fmt!r}（仅支持 gcode / 3mf_normal / 3mf_compact / stl）")


def trigger_subdivision_check(pid: int, accept_warning: bool = False, timeout_s: float = 15.0) -> dict:
    """S3 M4：触发「细分网格」并检测 >100 万面确认弹窗（零 OCR）。"""
    from orca_perf.driver import win32gui as g
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    try:
        return g.trigger_subdivision_and_check_warning(
            conn, main_w, pid, accept_warning=accept_warning, timeout_s=timeout_s,
        )
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e


def measure_dialog(pid: int, dialog_key: str, timeout_s: float = 15.0, via: str = "menu") -> dict:
    """S6：测量高频对话框首帧可见且可交互延迟，并自动关闭对话框。"""
    from orca_perf.driver import win32gui as g
    conn = _connect(pid)
    main_w = g.find_main_window(conn) or _main_window(conn)
    try:
        return g.measure_dialog_open(conn, main_w, pid, dialog_key, timeout_s=timeout_s, via=via)
    except g.GuiStepError as e:
        raise RuntimeError(f"[{e.stage}] {e}") from e


def _filename_edit(dlg, min_top: int | None = None):
    """通用文件对话框的文件名输入框：可见的 Edit（排除搜索框等其他类），优先控件 ID 1148
    （文件名组合框 cmb13），其次父控件为 ComboBox，再取最宽。

    不用固定像素阈值：在较窄屏幕/对话框（约 1128px 宽）上文件名框只有 449px，旧规则 >500px 找不到；
    同一对话框里还有不可见的 Edit（403px），必须按可见性排除。
    min_top：只取该纵坐标以下的控件（另存对话框把文件名框放在下半部）。
    """
    cands = []
    for c in dlg.descendants():
        try:
            if c.class_name() != "Edit" or not c.is_visible():
                continue
            r = c.rectangle()
            if min_top is not None and r.top <= min_top:
                continue
            try:
                in_combo = c.parent().class_name() == "ComboBox"
            except Exception:
                in_combo = False
            try:
                std_id = c.control_id() == 1148      # 通用对话框文件名组合框 cmb13（Windows 实测固定为 1148）
            except Exception:
                std_id = False
            cands.append((std_id, in_combo, r.right - r.left, c))
        except Exception:
            continue
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return cands[0][3]


def _find_win32_ctrl(main_w, text: str):
    """在主窗口 Win32 子控件树中按精确文本定位控件（非插装纯控件定位）。"""
    try:
        for c in main_w.descendants():
            try:
                if (c.window_text() or "").strip() == text:
                    return c
            except Exception:
                continue
    except Exception:
        pass
    return None


def trigger_slice(pid: int) -> float:
    """S3：纯控件触发切片。返回四要素 start。

    优先 Win32 点击「切片单盘」（带文本的 wxWindowNR，btn.click() 发 WM_LBUTTONDOWN/UP，
    不依赖前台焦点与坐标）；空启动停留在首页时先点「准备」页签。
    找不到/点不动时回退：焦点点回画布中心再 Ctrl+R——项目类 3MF 打开后焦点可能在
    项目树/下拉，直接 Ctrl+R 会被吞（实测切片不启动）。
    """
    import time as _t
    import pywinauto.keyboard as kb
    import pywinauto.mouse as mouse
    conn = _connect(pid)
    main = _focus_main(conn)
    _t.sleep(0.2)
    btn = _find_win32_ctrl(main, "切片单盘")
    if btn is not None and not btn.is_visible():
        prep_tab = _find_win32_ctrl(main, "准备")
        if prep_tab is not None:
            try:
                prep_tab.click()
            except Exception:
                prep_tab.click_input()
            _t.sleep(0.6)
            btn = _find_win32_ctrl(main, "切片单盘")
    t_start = _t.perf_counter()
    if btn is not None and btn.is_visible():
        try:
            btn.click()
            return t_start
        except Exception:
            try:
                btn.click_input()
                return t_start
            except Exception:
                pass
    mouse.click("left", (main.rectangle().left + 600,
                         main.rectangle().top + 400))
    kb.send_keys("^r")
    return t_start


def _ensure_foreground(conn) -> None:
    """主窗不在前台时置前（OCR 判终点依赖窗口可见；用户切走窗口会等不到）。"""
    try:
        import ctypes
        main = _main_window(conn)
        if ctypes.windll.user32.GetForegroundWindow() != main.handle:
            _focus_main(conn)
    except Exception:
        pass


def wait_slice_done(timeout_s: int = 1800, pid: int | None = None) -> float:
    """S3 终点：优先纯 Win32 句柄状态机（「打印」按钮 IsWindowEnabled 翻转 False→True），
    无 pid 或找不到控件时回退 UIA（「切片单盘」禁用+「打印」可用）/ OCR「走线类型」面板。

    快路径缓存 HWND 直接轮询 user32.IsWindowEnabled（50ms 精度、O(1) 开销），
    避免切片期间反复 descendants() 遇到临时句柄销毁抛出 InvalidWindowHandle。
    回退路径给定 pid 时保持被测窗口前台（每 1.5s 最多纠正一次）：项目类 3MF 打开后
    前台焦点可能被其他窗口夺走，OCR 截图看不到 Orca 就会空等到超时。
    """
    import ctypes
    import time as _t

    if pid is not None:
        try:
            conn = _connect(pid)
            main_w = _main_window(conn)
            print_btn = _find_win32_ctrl(main_w, "打印")
            slice_btn = _find_win32_ctrl(main_w, "切片单盘")
            if print_btn is not None:
                u32 = ctypes.windll.user32
                ph = print_btn.handle
                sh = slice_btn.handle if slice_btn is not None else None
                deadline = _t.perf_counter() + timeout_s
                # 若触发瞬间旧状态尚未复位，先等 print 变为 disabled 或 slice 变为 disabled（最多 2s）
                t_arm = _t.perf_counter() + 2.0
                while _t.perf_counter() < t_arm:
                    if not bool(u32.IsWindowEnabled(ph)):
                        break
                    _t.sleep(0.05)
                while _t.perf_counter() < deadline:
                    if not u32.IsWindow(ph):
                        break  # 句柄失效，转回退逻辑
                    pe = bool(u32.IsWindowEnabled(ph))
                    se = bool(u32.IsWindowEnabled(sh)) if (sh and u32.IsWindow(sh)) else False
                    if pe and not se:
                        return _t.perf_counter()
                    _t.sleep(0.05)
                if _t.perf_counter() >= deadline:
                    raise TimeoutError_(f"等待切片完成超时 {timeout_s}s（Win32 控件「打印」未变为可用）")
        except TimeoutError_:
            raise
        except Exception:
            pass

    from orca_perf.config import get_settings
    from orca_perf.driver import ocr

    cfg = (get_settings().ui or {}).get("ocr", {})
    ocr.configure_low_impact(cfg.get("low_impact_cores", 0))
    words = cfg.get("words", {}).get("slice_done", ["走线类型"])
    poll_s = float(cfg.get("poll_s", 0.25))
    region = cfg.get("region")
    conn = _connect(pid) if pid else None
    main_w = _main_window(conn) if conn is not None else None
    last_focus = 0.0
    last_err = None
    hit = 0
    deadline = _t.perf_counter() + timeout_s
    while _t.perf_counter() < deadline:
        if conn is not None and _t.perf_counter() - last_focus > 1.5:
            _ensure_foreground(conn)
            last_focus = _t.perf_counter()
        done = False
        # 主判据（UIA，不依赖前台/视图）：切片完成后「切片单盘」禁用、「打印」可用；
        # 预览页右侧统计面板可能显示「耗材丝」而非「走线类型」，OCR 不能单独作判据。
        if main_w is not None:
            try:
                sb = pb = None
                for c in main_w.descendants():
                    t = (c.window_text() or "").strip()
                    if t == "切片单盘":
                        sb = c
                    elif t == "打印":
                        pb = c
                    if sb is not None and pb is not None:
                        break
                if (sb is not None and not sb.is_enabled()
                        and pb is not None and pb.is_enabled()):
                    done = True
            except Exception:
                pass
        if not done:
            try:
                img = ocr.grab(region)
                for text, _box in ocr.get_engine().recognize(img):
                    squeezed = text.replace(" ", "")
                    if any(w in squeezed or w in text for w in words):
                        done = True
                        break
            except Exception as e:
                last_err = str(e)
        if done:
            hit += 1
            if hit >= 2:                 # 连续两次（≥1 个轮询周期）避免瞬时态误判
                return _t.perf_counter()
        else:
            hit = 0
        _t.sleep(poll_s)
    raise TimeoutError_(f"等待切片完成超时 {timeout_s}s（词: {words}; 最后错误: {last_err}）")


def trigger_export(pid: int, unique_out_path: Path,
                   timeout_s: float = 60) -> dict:
    """S4：导出纯 G-code 文件（*.gcode，2026-11-25 实测闭环）。

    机制（源码 MainFrame.cpp 确认）：
    - "打印"按钮是 split button：左侧 14px 小按钮（m_print_option_btn）
      弹出选项菜单（打印 / 导出G-code文件）；
    - 菜单选择"导出G-code文件"后主按钮动作切换（m_print_select=eExportGcode，
      注意：会话级记忆，重启后复位）；
    - 再点主体按钮 → "G-code文件另存为："（保存类型默认即 G-code files (*.gcode)）。
    动作入口坐标经 settings.ui.selectors（print_option_xy / print_btn_xy），
    窗口需最大化（3072×1920 基准，分辨率不同需校准）。
    四要素 start = 点击"保存(&S)"时刻；写盘完成由调用方判定。
    """
    import time as _t
    import pywinauto.mouse as mouse
    from orca_perf.config import get_settings
    from orca_perf.driver import ocr

    cfg = get_settings().ui["selectors"]
    conn = _connect(pid)
    main = _focus_main(conn)          # 内部已强制最大化
    _t.sleep(0.3)

    # 坐标按「窗口右缘/顶缘偏移」锚定（3072×1920 最大化实测值）：
    # 工具栏为右侧固定宽度布局，相对右缘的偏移不随屏幕宽度变化
    dx_opt, dy_opt = cfg.get("print_option_offset", (269, 108))
    dx_main, dy_main = cfg.get("print_btn_offset", (164, 108))
    wr = main.rectangle()
    option_xy = (wr.right - dx_opt, wr.top + dy_opt)
    main_btn_xy = (wr.right - dx_main, wr.top + dy_main)

    def _ocr_find(word: str):
        img = ocr.grab(None)
        for t, b in ocr.get_engine().recognize(img):
            if word in t.replace(" ", ""):
                return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2), t, b
        return None, None, None

    # ① 打开选项菜单（每次触发都走一遍：选导出是幂等动作，避免依赖会话记忆）
    menu_item = None
    for attempt in range(3):
        mouse.click("left", option_xy)
        _t.sleep(0.9)
        center, text, box = _ocr_find("导出")
        if center:
            menu_item = (center, text)
            break
        _t.sleep(0.5)
    if menu_item is None:
        ocr.grab(None).save("data/cache/export_menu_fail.png")
        raise TimeoutError_(
            f"导出选项菜单未出现（下拉按钮坐标 {option_xy} 可能需按窗口尺寸校准）"
        )

    # ② 选择"导出G-code文件"（主按钮动作切换）
    mouse.click("left", menu_item[0])
    _t.sleep(0.6)

    # ③ 点主体按钮触发导出
    mouse.click("left", main_btn_xy)
    dlg = _dialog_by_title(conn, "G-code文件另存为", timeout_s=timeout_s)
    if dlg is None:
        ocr.grab(None).save("data/cache/export_dialog_fail.png")
        raise TimeoutError_("G-code 另存对话框未出现（主体按钮坐标可能需校准）")

    # ④ 若存在可切的类型 ComboBox（含纯 gcode 项）则强制切换；本通道默认即 *.gcode
    # 用对话框相对纵坐标（下半区）代替写死的 top > 900，兼容 1080P/高 DPI 缩放屏
    dr = dlg.rectangle()
    mid_y = dr.top + (dr.bottom - dr.top) // 2
    save_type = ""
    for c in dlg.descendants():
        try:
            if c.friendly_class_name() == "ComboBox" and c.rectangle().top > mid_y:
                items = [str(x) for x in c.item_texts()]
                want = next((i for i, x in enumerate(items)
                             if "*" in x and "gcode" in x.lower() and "3mf" not in x.lower()),
                            None)
                if want is not None:
                    c.select(want)
                    _t.sleep(0.3)
                save_type = (c.window_text() or "").strip() or (items[want] if want is not None else "")
                if not items:
                    save_type = save_type or "filename_combo(默认 *.gcode)"
                break
        except Exception:
            continue

    name_edit = _filename_edit(dlg, min_top=mid_y)
    if name_edit is None:
        raise RuntimeError("另存对话框中未找到文件名输入框")
    name_edit.set_edit_text(str(unique_out_path))
    save_btn = next((c for c in dlg.descendants()
                     if c.friendly_class_name() == "Button"
                     and "保存" in (c.window_text() or "")), None)
    if save_btn is None:
        raise RuntimeError("另存对话框中未找到'保存'按钮")

    t_start = _t.perf_counter()            # 四要素 start：触发导出写盘
    save_btn.click_input()
    return {"t_start": t_start, "out_path": str(unique_out_path),
            "channel": "option_menu_export", "menu_item": menu_item[1],
            "save_type": save_type}


# ---------------------------------------------------------------------------
# S7 辅助动作

def nudge_layer_height(pid: int, value: str = "0.205") -> str:
    """参数微调触发重算（防源码跳过已切盘）：修改左面板「层高」输入框并回车。

    返回实际写入值。找不到控件时抛错（调用方应将该轮标记为无法证明重算）。
    """
    import pywinauto.keyboard as kb
    conn = _connect(pid)
    main = _focus_main(conn)
    target = None
    for c in main.descendants():
        try:
            if c.friendly_class_name() == "Edit":
                r = c.rectangle()
                if ((c.window_text() or "").strip() in ("0.2", "0.20", "0.205", "0.21", "0.210")
                        and r.left < 600 and (r.right - r.left) < 200):
                    target = c
                    break
        except Exception:
            continue
    if target is None:
        raise RuntimeError("未找到「层高」输入框（左侧参数面板），无法执行参数微调")
    # 键盘路径写入 + 读回校验（set_edit_text 对 wx SpinCtrl 偶发不提交）
    target.click_input()
    kb.send_keys("^a")
    kb.send_keys(value)
    kb.send_keys("{ENTER}")
    import time as _t
    _t.sleep(0.4)
    actual = (target.window_text() or "").strip()
    if actual != value:
        # 退一步：在控件上按 Up/Down 尝试步进提交，再读回
        target.set_edit_text(value)
        kb.send_keys("{ENTER}")
        _t.sleep(0.4)
        actual = (target.window_text() or "").strip()
    if actual != value:
        raise RuntimeError(f"层高微调未生效（期望 {value}，读回 '{actual}'）")
    return actual


def rotate_viewport(pid: int, seconds: float = 15.0, radius: int = 260,
                    steps_per_rev: int = 24, rps: float = 0.5) -> None:
    """驱动 3D 视口匀速旋转（FPS 场景用）：按住左键在视口中心画圆。"""
    import math
    import time as _t
    import pywinauto.mouse as mouse
    conn = _connect(pid)
    main = _focus_main(conn)
    r = main.rectangle()
    cx = (r.left + r.right) // 2
    cy = (r.top + r.bottom) // 2
    start = _t.perf_counter()
    mouse.press(button="left", coords=(cx + radius, cy))
    i = 0
    try:
        while _t.perf_counter() - start < seconds:
            ang = 2 * math.pi * i / steps_per_rev
            mouse.move(coords=(int(cx + radius * math.cos(ang)),
                               int(cy + radius * math.sin(ang))))
            i += 1
            _t.sleep(1.0 / (steps_per_rev * rps))
    finally:
        mouse.release(button="left")


def goto_prepare_tab(pid: int) -> None:
    """切回「准备」页（长稳每轮切片前调用，避免预览页残留面板伪造终点）。"""
    import time as _t
    conn = _connect(pid)
    # 优先纯 Win32 控件点击「准备」（无需硬件鼠标焦点）
    try:
        main_w = _main_window(conn)
        prep = _find_win32_ctrl(main_w, "准备")
        if prep is not None:
            prep.click()
            _t.sleep(0.3)
            return
    except Exception:
        pass
    # UIA 回退：页签为 Pane，标题含"准备"
    try:
        from pywinauto import Application
        uia = Application(backend="uia").connect(process=pid, timeout=10)
        win = uia.window(title_re=".*Snapmaker Orca.*")
        for c in win.descendants(control_type="Pane"):
            try:
                if "准备" in (c.window_text() or ""):
                    c.click_input()
                    return
            except Exception:
                continue
    except Exception:
        pass
    # 坐标兜底（最大化 3072×1920：准备页签中心 ≈ (168, 90)）
    import pywinauto.mouse as mouse
    import time as _t
    mouse.click("left", (168, 90))
    _t.sleep(0.3)


def _ensure_foreground(conn) -> None:
    """主窗不在前台时置前（下拉弹层与 OCR 依赖窗口在前台）。"""
    try:
        import ctypes
        main = _main_window(conn)
        if ctypes.windll.user32.GetForegroundWindow() != main.handle:
            _focus_main(conn)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 项目配置归一化（项目类 3MF：Bambu 等机型 → 统一 Snapmaker U1）

def _find_dropdown(main_w, pred) -> object | None:
    """准备页自绘下拉：class=wxWindowNR、文本不为空且较短。"""
    for c in main_w.descendants():
        try:
            if c.class_name() != "wxWindowNR":
                continue
            t = c.window_text() or ""
            if t and len(t) < 120 and pred(t):
                return c
        except Exception:
            continue
    return None


def _norm_label(s: str) -> str:
    """OCR/控件文本归一化：全角标点转半角、去空格、小写。

    WinRT OCR 会把 "0.20mm" 识别成 "0．20mm"（全角点）、"（0.4 nozzle）" 全角括号；
    下拉项还会被截断成 ".."。因此匹配用「去空格 + 转半角 + 忽略括号后缀」。
    """
    for a, b in (("．", "."), ("（", "("), ("）", ")"), ("，", ","),
                 ("：", ":"), ("＇", "'"), ("　", ""), (" ", "")):
        s = s.replace(a, b)
    return s.lower()


def _label_key(s: str) -> str:
    """标签匹配键：归一化后去掉括号后缀（喷嘴/项目名不参与匹配）。"""
    return _norm_label(s).split("(")[0]


def _click_text_ocr(conn, needle: str) -> bool:
    """OCR 定位屏幕文本并点击（UIA 坐标不可靠时的降级路径）。

    多盘项目左侧面板被对象列表占用时，UIA 报的控件坐标与视觉位置不一致，
    直接 click_input 会点到别的控件上；OCR 以屏幕实际渲染为准。
    """
    import pywinauto.mouse as mouse

    from orca_perf.driver import ocr

    try:
        img = ocr.grab()
        for text, (l, top, r, b) in ocr.get_engine().recognize(img):
            if needle in _norm_label(text):
                mouse.click(button="left", coords=((l + r) // 2, (top + b) // 2))
                return True
    except Exception:
        pass
    return False


def _select_dropdown(conn, ctl, target: str) -> bool:
    """在自绘下拉（panel 弹层）里按 OCR 文本选中目标项。"""
    import time as _t
    import pywinauto.mouse as mouse

    from orca_perf.driver import ocr

    import pywinauto.keyboard as kb

    want = _label_key(target)
    for attempt in range(1, 4):
        # 点击/展开可能触发「放弃或保留更改」等确认框（会挡住下拉层）→ 先清掉；
        # 并确保 Orca 在前台（点击落在后台窗口上会静默无效，实测踩坑）
        _handle_project_dialogs(conn, [])
        _ensure_foreground(conn)
        _t.sleep(0.2)
        try:
            if attempt == 1:
                ctl.click_input()
            else:
                # 多盘项目 UIA 坐标偏移：退回按屏幕文本点击（工艺文本含 @Snapmaker U1）
                if not _click_text_ocr(conn, "@snapmakeru1"):
                    ctl.click_input()
        except Exception as e:
            print(f"    [dropdown] 点击失败(第{attempt}次): {e}", flush=True)
            _t.sleep(0.5)
            continue
        panel = None
        dl = _t.perf_counter() + 2.5
        while _t.perf_counter() < dl:
            _handle_project_dialogs(conn, [])
            panels = [w for w in conn.windows()
                      if (w.window_text() or "") == "panel" and w.is_visible()]
            if panels:
                panel = panels[-1]
                break
            _t.sleep(0.2)
        if panel is None:
            try:
                rc = ctl.rectangle()
                where = f"{rc.left},{rc.top},{rc.right},{rc.bottom}"
            except Exception:
                where = "?"
            print(f"    [dropdown] 第{attempt}次未见 panel（当前="
                  f"{ctl.window_text()[:32]!r} rect={where}）", flush=True)
            continue
        pr = panel.rectangle()
        img = ocr.grab({"left": pr.left, "top": pr.top,
                        "width": pr.right - pr.left, "height": pr.bottom - pr.top})
        texts = ocr.get_engine().recognize(img)
        hit = next(((t, b) for t, b in texts if want in _label_key(t)), None)
        print(f"    [dropdown] 第{attempt}次 panel={pr.left},{pr.top},{pr.right},"
              f"{pr.bottom} OCR={[t for t, _ in texts][:8]} hit={hit[0][:32] if hit else None}",
              flush=True)
        if hit is not None:
            _, (l, top, r, b) = hit
            cx, cy = pr.left + (l + r) // 2, pr.top + (top + b) // 2
            mouse.click(button="left", coords=(cx, cy))
            return True
        try:
            kb.send_keys("{ESC}")       # 关闭未被用的弹层，重试
        except Exception:
            pass
        _t.sleep(0.4)
    return False


def ensure_printer(pid: int, target: str = "Snapmaker U1",
                   target_process: str = "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
                   timeout_s: float = 25.0, strict: bool = True) -> dict:
    """把项目打印机切到 target、工艺切到 target_process（预置动作，计时窗口外）。

    项目类 3MF（Bambu 项目等）打开后打印机/工艺是项目自带配置；切片/导出前必须
    归一化，否则口径不一致。实测要点（2026-11-26/27）：
    - 打印机/工艺下拉是自绘控件，弹层为顶层 panel（UIA 无内容）→ OCR 选项点击；
    - 切换会弹「放弃或保留更改」→ 选「放弃」；随后还可能弹配置迁移提示；
    - 工艺在切换打印机后自动跟随，但不保证是统一 preset → 显式切换并等生效；
    - strict=False（--allow-project-preset）时工艺切换失败保留项目工艺并写 warning。

    返回 {"changed", "process_changed", "printer", "process", "dialogs"}；
    strict=True 时任一步未就绪抛 RuntimeError。
    """
    import time as _t

    conn = _connect(pid)
    main_w = _focus_main(conn)

    def _printer_ctl():
        # 打印机：Bambu Lab 机型或 Snapmaker U1；排除耗材（Bambu PLA Matte…）
        return _find_dropdown(
            main_w,
            lambda t: ("nozzle(" in t and t.startswith("Bambu Lab"))
            or t.startswith("Snapmaker U1") or t.startswith("Snapmaker test"))

    def _process_ctl():
        return _find_dropdown(main_w, lambda t: "@" in t and "mm" in t)

    extra_dialogs: list[str] = []
    state = {"printer": "", "process": ""}

    def _read() -> tuple[str, str]:
        p2 = _printer_ctl()
        pc2 = _process_ctl()
        state["printer"] = (p2.window_text() or "") if p2 is not None else ""
        state["process"] = (pc2.window_text() or "") if pc2 is not None else ""
        return state["printer"], state["process"]

    def _wait(cond, timeout: float = timeout_s) -> bool:
        dl = _t.perf_counter() + timeout
        while _t.perf_counter() < dl:
            _handle_project_dialogs(conn, extra_dialogs)
            pr, ps = _read()
            if cond(pr, ps):
                return True
            _t.sleep(0.4)
        return False

    # 项目配置异步应用（实测 1–4s 才落到项目自带机型）：标签需稳定 ≥2.5s
    # 且连续 3 次一致才可信，之后才判断是否需要切换（原生项目直接跳过）。
    t_wait = _t.perf_counter()
    prev = None
    stable = 0
    while _t.perf_counter() - t_wait < 12:
        _handle_project_dialogs(conn, extra_dialogs)
        cur = _read()
        stable = stable + 1 if (cur[0] and cur == prev) else 0
        prev = cur
        if stable >= 2 and _t.perf_counter() - t_wait >= 2.5:
            break
        _t.sleep(0.8)

    p = _printer_ctl()
    if p is None:
        raise RuntimeError("准备页未找到打印机下拉控件（UI 结构变化？换版本先重标）")
    before = (p.window_text() or "")
    changed = False
    if not before.startswith(target):
        if not _select_dropdown(conn, p, target):
            raise RuntimeError(f"打印机下拉未找到「{target}」（OCR 未命中或弹层未展开）")
        changed = True
        if not _wait(lambda pr, ps: pr.startswith(target)):
            raise RuntimeError(f"打印机未切换成功（当前 {state['printer']!r}）")

    pc = _process_ctl()
    process_changed = False
    proc_key = _label_key(target_process)
    if pc is not None and proc_key not in _norm_label(pc.window_text() or ""):
        if _select_dropdown(conn, pc, target_process):
            process_changed = True
    if not _wait(lambda pr, ps: proc_key in _norm_label(ps)):
        if strict:
            raise RuntimeError(f"工艺未切换成功（当前 {state['process']!r}）")
        # 放宽模式（多盘项目左侧面板被对象列表占用，工艺下拉点不开）：
        # 保留项目自带工艺继续，实际工艺写入 metrics 供报告标注口径偏差
        return {"changed": changed, "process_changed": process_changed,
                "printer": state["printer"], "process": state["process"],
                "dialogs": extra_dialogs,
                "warning": f"工艺非统一 preset（保持项目值 {state['process']!r}）"}
    return {"changed": changed, "process_changed": process_changed,
            "printer": state["printer"], "process": state["process"],
            "dialogs": extra_dialogs}
