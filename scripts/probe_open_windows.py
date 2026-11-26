# -*- coding: utf-8 -*-
"""打开项目窗口全量诊断 —— 记录点击打开后 20s 内所有窗口标题变化。

用于排查：为何有时项目未加载且无已知弹窗（可能弹了其他错误/选择框）。

用法：
  python scripts/probe_open_windows.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp

MODEL = Path(sys.argv[1]).resolve()


def main_wins(conn):
    out = []
    try:
        for w in conn.windows():
            try:
                if w.is_visible():
                    out.append((w.window_text() or "", w.class_name()))
            except Exception:
                continue
    except Exception:
        pass
    return out


def main() -> int:
    s = get_settings()
    print(f"launch ... {MODEL.name}")
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main = dapp._focus_main(conn)
        print("启动后窗口:", main_wins(conn))
        time.sleep(0.3)
        kb.send_keys("^o")
        dlg = dapp._dialog_by_title(conn, "选择一个文件", timeout_s=8)
        if dlg is None:
            print("!! open 对话框未出现")
            return 1
        edits = [c for c in dlg.descendants()
                 if c.friendly_class_name() == "Edit"
                 and (c.rectangle().right - c.rectangle().left) > 500]
        name_edit = max(edits, key=lambda c: c.rectangle().right - c.rectangle().left)
        name_edit.set_edit_text(str(MODEL))
        print("对话框文件名输入值:", repr(name_edit.window_text()[:120]))
        btn = next(c for c in dlg.descendants()
                   if c.friendly_class_name() == "Button" and "打开" in (c.window_text() or ""))
        t0 = time.perf_counter()
        btn.click_input()
        print(f"[{0.0:5.2f}] 已点打开")
        seen: set[str] = set()
        for _ in range(80):                 # 40s
            dt = time.perf_counter() - t0
            for t, cls in main_wins(conn):
                key = f"{t}|{cls}"
                if t and key not in seen:
                    seen.add(key)
                    print(f"[{dt:5.2f}] +窗口 {t!r} class={cls}")
            time.sleep(0.5)
        print(f"=== 40s 后主窗标题: {dapp._main_window_title(conn)!r}")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
