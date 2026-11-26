# -*- coding: utf-8 -*-
"""打印机/工艺下拉综合探测 —— 配置稳定时机 + 工艺下拉弹层形态。

背景（2026-11-26 实测）：项目打开后配置异步应用——先显示上次使用的打印机，
数秒后被项目自带值覆盖；工艺下拉点击后未出现名为 panel 的顶层弹层。
本脚本：打开项目 → 等 3s（配置稳定）→ 打印当前下拉文本 → 切打印机 →
读工艺文本 → 点工艺下拉 → dump 全部窗口与相关控件 → 截图。

用法：
  python scripts/probe_process_dropdown.py <3mf路径>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from orca_perf.config import get_settings
from orca_perf.driver import app as dapp
from orca_perf.driver import ocr

MODEL = Path(sys.argv[1]).resolve()


def dropdowns(main_w):
    out = []
    for c in main_w.descendants():
        try:
            if c.class_name() != "wxWindowNR":
                continue
            t = c.window_text() or ""
            if t and len(t) < 140 and ("nozzle(" in t or "@" in t or "mm " in t):
                r = c.rectangle()
                out.append((t, f"{r.left},{r.top},{r.right},{r.bottom}"))
        except Exception:
            continue
    return out


def read_labels(main_w) -> tuple[str, str]:
    printer = process = ""
    for t, _ in dropdowns(main_w):
        if "nozzle(" in t or t.startswith(("Bambu", "Snapmaker")):
            printer = printer or t
        if "@" in t and "mm" in t:
            process = process or t
    return printer, process


def main() -> int:
    s = get_settings()
    print(f"launch ... {MODEL.name}")
    lr = dapp.launch(s.exe_path, s.process_names)
    pid = lr.pid
    import pywinauto.keyboard as kb
    try:
        conn = dapp._connect(pid)
        main_w = dapp._focus_main(conn)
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
        print(f"[{time.perf_counter()-t0:5.2f}] 加载完成 dialogs={handled}")
        for i in range(4):
            time.sleep(1.0)
            pr, ps = read_labels(main_w)
            print(f"  +{i+1}s printer={pr[:52]!r} process={ps[:52]!r}")

        # 切打印机（若仍是 Bambu）
        pr, ps = read_labels(main_w)
        if not pr.startswith("Snapmaker U1"):
            print("=== 切换打印机 ===")
            ctl = next((c for c in main_w.descendants()
                        if c.class_name() == "wxWindowNR"
                        and (c.window_text() or "").startswith(("Bambu", "Snapmaker"))
                        and "nozzle(" in (c.window_text() or "")), None)
            if ctl is None:
                print("!! 找不到打印机控件")
                return 1
            ctl.click_input()
            time.sleep(1.0)
            panel = next((w for w in conn.windows()
                          if (w.window_text() or "") == "panel" and w.is_visible()), None)
            print(f"  打印机 panel={None if panel is None else panel.rectangle()}")
            if panel is not None:
                prect = panel.rectangle()
                img = ocr.grab({"left": prect.left, "top": prect.top,
                                "width": prect.right - prect.left,
                                "height": prect.bottom - prect.top})
                texts = ocr.get_engine().recognize(img)
                hit = next(((t, b) for t, b in texts
                            if "snapmakeru1" in t.replace(" ", "").lower()), None)
                print(f"  OCR={[t for t, _ in texts][:8]} hit={hit}")
                if hit:
                    _, (l, top, r, b) = hit
                    import pywinauto.mouse as mouse
                    mouse.click(button="left",
                                coords=(prect.left + (l + r) // 2,
                                        prect.top + (top + b) // 2))
            time.sleep(3.0)
            pr, ps = read_labels(main_w)
            print(f"  切换后 printer={pr[:52]!r} process={ps[:52]!r}")

        # 点工艺下拉并 dump
        print("=== 点击工艺下拉 ===")
        ctl = next((c for c in main_w.descendants()
                    if c.class_name() == "wxWindowNR"
                    and "@" in (c.window_text() or "")
                    and "mm" in (c.window_text() or "")), None)
        if ctl is None:
            print("!! 找不到工艺控件")
            return 1
        print(f"  工艺控件文本={ctl.window_text()[:60]!r}")
        ctl.click_input()
        time.sleep(1.2)
        print("  可见窗口:")
        for w in conn.windows():
            try:
                if w.is_visible():
                    rr = w.rectangle()
                    print(f"    {w.class_name():14s} {w.window_text()!r} "
                          f"{rr.left},{rr.top},{rr.right},{rr.bottom}")
            except Exception:
                pass
        print("  主窗内含 0.20mm/工艺 的控件（前 12）:")
        n = 0
        for c in main_w.descendants():
            try:
                t = c.window_text() or ""
                if ("0.20mm" in t or "工艺" == t) and n < 12:
                    rr = c.rectangle()
                    print(f"    {c.friendly_class_name():12s} {t[:64]!r} "
                          f"{rr.left},{rr.top},{rr.right},{rr.bottom}")
                    n += 1
            except Exception:
                continue
        img = ocr.grab()
        img.resize((1520, 855)).save("data/cache/process_dropdown.png")
        print("  截图: data/cache/process_dropdown.png")
    finally:
        try:
            dapp.quit_orca(pid, graceful_s=20)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
