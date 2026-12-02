# -*- coding: utf-8 -*-
"""工艺下拉点击诊断 —— 为什么该项目点击后不出现 panel。

用法：
  python scripts/probe_process_click.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp
from orca_perf.driver import ocr

MODEL = Path(sys.argv[1]).resolve()


def main() -> int:
    s = get_settings()
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main = dapp._focus_main(conn)
        time.sleep(0.3)
        kb.send_keys("^o")
        dlg = dapp._dialog_by_title(conn, "选择一个文件", timeout_s=8)
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        max(edits, key=lambda c: c.rectangle().right - c.rectangle().left) \
            .set_edit_text(str(MODEL))
        next(c for c in dlg.descendants()
             if c.friendly_class_name() == "Button"
             and "打开" in (c.window_text() or "")).click_input()
        handled: list[str] = []
        t0 = time.perf_counter()
        stem = MODEL.stem[:6]
        while time.perf_counter() - t0 < 45:
            dapp._handle_project_dialogs(conn, handled)
            if stem in dapp._main_window_title(conn):
                break
            time.sleep(0.3)
        print(f"加载完成 dialogs={handled} title={dapp._main_window_title(conn)!r}")
        time.sleep(3.0)

        ctl = None
        for c in main.descendants():
            try:
                t = c.window_text() or ""
                if c.class_name() == "wxWindowNR" and "@" in t and "mm" in t:
                    ctl = c
                    break
            except Exception:
                continue
        if ctl is None:
            print("!! 找不到工艺控件")
            return 1
        rc = ctl.rectangle()
        print(f"工艺控件 rect={rc.left},{rc.top},{rc.right},{rc.bottom} "
              f"text={ctl.window_text()[:50]!r}")
        print(f"主窗 rect={main.rectangle()}")
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = main.handle
        print(f"前台={u32.GetForegroundWindow()} 主窗={hwnd} 一致={u32.GetForegroundWindow()==hwnd}")
        dapp._ensure_foreground(conn)
        time.sleep(0.3)
        print(f"转后前台={u32.GetForegroundWindow()} 一致={u32.GetForegroundWindow()==hwnd}")
        ctl.click_input()
        print("已点击，等待 1.2s")
        time.sleep(1.2)
        print("可见顶层窗口:")
        for w in conn.windows():
            try:
                if w.is_visible():
                    r = w.rectangle()
                    print(f"  {w.class_name():14s} {w.window_text()!r} "
                          f"{r.left},{r.top},{r.right},{r.bottom}")
            except Exception:
                pass
        img = ocr.grab()
        Path("data/cache").mkdir(parents=True, exist_ok=True)
        img.resize((1520, 855)).save("data/cache/process_click.png")
        print("截图: data/cache/process_click.png")
        texts = ocr.get_engine().recognize(ocr.grab())
        print("OCR 命中(工艺/耗材/层):",
              [t for t, _ in texts if any(k in t for k in ("工艺", "耗材", "层高"))][:10])
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
